"""Translate a statically resolved set of tables and pure SQL arithmetic functions."""
import re,ast

def function(db,ns,name,n):
    # Only metadata is read. Never invoke the source function.
    rows=db.execute("""SELECT p.proargnames,p.prosrc,p.proargtypes::oid[],l.lanname,p.provolatile,
      p.prorettype,p.prosecdef,p.proconfig,p.proretset,p.proargmodes,p.prokind
      FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace s ON p.pronamespace=s.oid
      JOIN pg_catalog.pg_language l ON l.oid=p.prolang
      WHERE s.nspname=%s AND p.proname=%s AND p.pronargs=%s""",(ns,name,n)).fetchall()
    if len(rows)!=1:raise ValueError('ambiguous function')
    args,src,types,lang,vol,ret,priv,opts,many,modes,kind=rows[0]
    if lang!='sql' or kind!='f' or vol!='i' or ret!=20 or priv or opts or many or modes or set(types)!={20}:raise ValueError('function not portable')
    delegate=re.fullmatch(r'\s*SELECT\s+([a-z_][a-z_0-9]*)\.([a-z_][a-z_0-9]*)\(([a-z_0-9, ]+)\)\s*;?\s*',src,re.I)
    if delegate and args and [v.strip() for v in delegate[3].split(',')]==list(args):
        return ['external',delegate[1],delegate[2]]
    m=re.fullmatch(r'\s*SELECT\s+([\w$+*()\s-]+?)\s*;?\s*',src,re.I)
    if not m or '--' in src:raise ValueError('SQL expression')
    text=re.sub(r'\$(\d+)',lambda x:'param'+str(int(x[1])-1),m[1])
    def convert(node):
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id.lower()=='abs' and len(node.args)==1 and not node.keywords:
            return ['abs',convert(node.args[0])]
        if isinstance(node,ast.Name):
            if node.id in (args or []):return ['arg',args.index(node.id)]
            if re.fullmatch('param[0-9]+',node.id) and int(node.id[5:])<n:return ['arg',int(node.id[5:])]
        if isinstance(node,ast.Constant) and type(node.value)==int and 0<=node.value<=2147483647:return ['number',node.value]
        if isinstance(node,ast.BinOp) and type(node.op) in (ast.Add,ast.Sub,ast.Mult):
            return [{ast.Add:'+',ast.Sub:'-',ast.Mult:'*'}[type(node.op)],convert(node.left),convert(node.right)]
        raise ValueError('unsupported expression')
    return convert(ast.parse(text.strip(),mode='eval').body)

def split_args(text):
    depth=start=0
    for j,c in enumerate(text):
        if c=='(':depth+=1
        if c==')':depth-=1
        if c==',' and depth==0:
            yield text[start:j].strip()
            start=j+1
    if depth:raise ValueError('unbalanced')
    yield text[start:].strip()

def dynamic(source,tables,schema,variables,db):
    m=re.match(r"EXECUTE format\(\s*'INSERT INTO (\w+)\.%I\s*\(([\w, ]+)\) VALUES\s*\(([\d$, ]+)\)'\s*,\s*(.*?)\) USING ([^;]+);\s*",source,re.I)
    if not m or m[1]!=schema:raise ValueError('dynamic template')
    choice=re.fullmatch(r"CASE WHEN (\w+)\s*=\s*(-?\d+) THEN '(\w+)' ELSE '(\w+)' END",m[4],re.I)
    single=re.fullmatch(r"'(\w+)'",m[4])
    if choice:selector=[variables.index(choice[1]),int(choice[2])];targets=[choice[3],choice[4]]
    elif single:selector=None;targets=[single[1]]
    else:raise ValueError('unknown target')
    columns=[c.strip() for c in m[2].split(',')]
    slots=[v.strip() for v in m[3].split(',')]
    values=[]
    for expr in split_args(m[5]):
        f=re.fullmatch(r'(\w+)\.(\w+)\(([^()]*)\)',expr)
        if f:
            ids=[variables.index(v.strip()) for v in f[3].split(',')]
            values.append(['call',ids,function(db,f[1],f[2],len(ids))])
        else:values.append(['value',variables.index(expr)])
    if slots!=['$'+str(k+1) for k in range(len(values))] or len(slots)!=len(columns):raise ValueError('parameters')
    plans=[]
    for name in targets:
        i=[t['name'] for t in tables].index(name)
        fields=list(tables[i]['fields'])
        if sorted(fields)!=sorted(columns):raise ValueError('shape mismatch')
        plans.append([i,[fields.index(c) for c in columns]])
    return ['dynamic',selector,plans,values],source[m.end():]

def arithmetic(tree,refs):
    if tree[0]=='arg':return refs[tree[1]]
    if tree[0]=='abs':return 'abs('+arithmetic(tree[1],refs)+')'
    if tree[0]=='number':return str(int(tree[1]))
    if tree[0] not in ('+','-','*'):raise ValueError('operator')
    return '('+arithmetic(tree[1],refs)+tree[0]+arithmetic(tree[2],refs)+')'

def statements(step,table):
    _,selector,plans,values=step
    def arg(k):return 'a'+str(int(k))
    exprs=[]
    for v in values:
        if v[0]=='service':exprs.append('ext'+str(int(v[1])))
        elif v[0]=='value':exprs.append(arg(v[1]))
        else:exprs.append(arithmetic(v[2],[arg(j) for j in v[1]]))
    for j,(i,cols) in enumerate(plans):
        q='INSERT INTO '+table(int(i))+' ('+','.join('c'+str(int(c)) for c in cols)+') SELECT '+','.join(exprs)
        if selector:q+=' WHERE '+arg(selector[0])+('<>' if j else '=')+str(int(selector[1]))
        yield q
