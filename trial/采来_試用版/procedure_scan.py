"""Read supported PL/pgSQL into a data-only instruction list."""
import re

def parse(name,args,source,tables,schema,db=None):
    if not re.fullmatch(r'\w+',name) or not args or len(set(args))!=len(args):raise ValueError('procedure arguments')
    indexes={t['name']:i for i,t in enumerate(tables)}
    def tbl(n):
        if '.' in n:
            ns,n=n.split('.',1)
            if ns!=schema:raise ValueError('cross-schema')
        return indexes[n]
    def field(i,n):return list(tables[i]['fields']).index(n)
    variables=list(args)
    def arg(n):return variables.index(n)
    def expr(s):
        tokens=re.fullmatch(r'(\w+)(?:\s*([+*-])\s*(\w+))?',s.strip())
        if not tokens:raise ValueError('expression')
        return [arg(tokens[1]),tokens[2],arg(tokens[3]) if tokens[2] else None]
    body=' '.join(source.split())
    outer=re.fullmatch(r'BEGIN (.*) END;?',body,re.I)
    if not outer:raise ValueError('block')
    rest=outer[1]
    steps=[]
    transition=None
    while rest:
        loop=re.match(r'FOR (\w+) IN 1\s*\.\.\s*(\w+) LOOP ',rest,re.I)
        if loop:
            if len(variables)-len(args)>=8 or loop[1] in variables or loop[2] not in args:raise ValueError('loop bounds')
            steps.append(['for',arg(loop[2]),len(variables)])
            variables.append(loop[1]);rest=rest[loop.end():];continue
        end=re.match(r'END LOOP;\s*',rest,re.I)
        if end:
            if len(variables)==len(args):raise ValueError('loop')
            steps.append(['end']);variables.pop();rest=rest[end.end():];continue
        recursive=re.match(r"IF (\w+)\s*(<>|>=|<=|=|>|<)\s*(-?\d{1,12}) THEN CALL ([\w.]+)\(([^;]*)\); END IF;\s*",rest,re.I)
        if recursive:
            from transitions import parse_transition
            key,op,b,name_ref,passed=recursive.groups()
            if key not in args or len(variables)!=len(args) or ('.' in name_ref and name_ref.split('.')[0]!=schema):raise ValueError('recursion')
            actual=[v.strip() for v in passed.split(',')]
            if len(actual)!=len(args) or any(x!=v for x,v in zip(actual,args) if v!=key) or rest[recursive.end():]:raise ValueError('not a tail call')
            expr=parse_transition(actual[arg(key)],args)
            if expr==['arg',arg(key)]:raise ValueError('unchanged call')
            if [op,int(b),expr]!=['>',1,['-',['arg',arg(key)],['const',1]]]:
                transition=[op,int(b),expr]
            target=name_ref.split('.')[-1]
            steps.append(['recur',arg(key)] if target==name else ['recur',arg(key),target])
            rest=rest[recursive.end():];continue
        if rest.upper().startswith('EXECUTE '):
            from batch_sql import dynamic
            step,rest=dynamic(rest,tables,schema,variables,db)
            steps.append(step);continue
        def take(pattern):return re.match(pattern+r'\s*;\s*',rest,re.I)
        m=take(r"IF (\w+)\s*(<=|>=|<>|=|<|>)\s*(-?\d{1,12}) THEN RAISE EXCEPTION '[^'%]*'; END IF")
        if m:steps.append(['guard',arg(m[1]),m[2],int(m[3])])
        else:
            m=take(r"UPDATE ([\w.]+) SET (\w+)\s*=\s*(\w+)\s*([+-])\s*(\w+) WHERE (\w+)\s*=\s*(\w+)(?: AND (\w+)\s*(>=|<=|=|>|<)\s*(\w+))?\s*; IF NOT FOUND THEN RAISE EXCEPTION '[^'%]*'; END IF")
            if m:
                i=tbl(m[1])
                if m[2]!=m[3] or m[6]!=tables[i]['key'] or tables[i]['fields'][m[2]]!='integer':raise ValueError('update')
                steps.append(['update',i,field(i,m[2]),m[4],arg(m[5]),arg(m[7]),[field(i,m[8]),m[9],arg(m[10])] if m[8] else None])
            else:
                m=take(r'INSERT INTO ([\w.]+)\s*\(([^()]+)\) VALUES\s*\(([^()]+)\)')
                if not m:raise ValueError('unsupported statement')
                i=tbl(m[1])
                cols=[field(i,k.strip()) for k in m[2].split(',')]
                if sorted(cols)!=list(range(len(tables[i]['fields']))):raise ValueError('insert columns')
                steps.append(['insert',i,[[j,expr(v)] for j,v in zip(cols,m[3].split(','),strict=True)]])
        rest=rest[m.end():]
    if len(variables)!=len(args):raise ValueError("unfinished loop")
    if not steps:raise ValueError('empty')
    result=dict(name=name,args=args,steps=steps)
    if transition:result["transition"]=transition
    return result

def inspect(db,schema,tables):
    procs=[]
    sql="""SELECT p.proname,p.proargnames,p.prosrc,l.lanname,p.prosecdef,p.proconfig,p.proargmodes,
    p.proargtypes::oid[],p.pronargdefaults FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
    JOIN pg_language l ON l.oid=p.prolang WHERE n.nspname=%s AND p.prokind='p' ORDER BY p.proname"""
    for name,args,src,lang,priv,settings,modes,types,defaults in db.execute(sql,(schema,)):
        if lang!='plpgsql' or priv or settings or modes or defaults or set(types)!={20}:raise ValueError('IN bigint の通常プロシージャだけが対象です')
        try:procs.append(parse(name,args,src,tables,schema,db))
        except (ValueError,KeyError,IndexError,SyntaxError) as e:raise ValueError('未対応のプロシージャです。自動移植を中止しました。') from e
    link(procs)
    if procs:tables[0]['procedures']=procs
    return tables

def link(procs):
    names=[p['name'] for p in procs]
    if len(set(names))!=len(names):raise ValueError('overloaded procedure')
    for i,p in enumerate(procs):
        edge=p['steps'][-1]
        if edge[0]!='recur' or len(edge)==2:continue
        if edge[2] not in names:raise ValueError('unknown call')
        index=names.index(edge[2])
        target=procs[index]
        child=target['steps'][-1]
        if bool(target.get('transition'))!=bool(p.get('transition')):raise ValueError('mixed recursion')
        if len(target['args'])!=len(p['args']) or child[:2]!=edge[:2] or len(child)!=3:
            raise ValueError('incompatible recursion')
        edge[2]=index
    for i,p in enumerate(procs):
        edge=p['steps'][-1]
        if edge[0]!='recur' or len(edge)==2:continue
        seen=set()
        j=i
        while j not in seen:
            seen.add(j)
            j=procs[j]['steps'][-1][2]
        if j!=i:raise ValueError('not a closed cycle')
