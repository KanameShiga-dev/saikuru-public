"""Integer transitions shared by the analyzer, preflight, and PostgreSQL emitter."""
import ast,operator
COMPARE={'=':operator.eq,'<>':operator.ne,'>':operator.gt,'<':operator.lt,'>=':operator.ge,'<=':operator.le}
class ExecutionLimit(ValueError):pass

def parse_transition(text,args):
    def visit(node):
        if isinstance(node,ast.Name) and node.id in args:return ['arg',args.index(node.id)]
        if isinstance(node,ast.Constant) and type(node.value)==int and 0<=node.value<2**31:return ['const',node.value]
        ops={ast.Add:'+',ast.Sub:'-',ast.Mult:'*',ast.Div:'/',ast.Mod:'%'}
        if isinstance(node,ast.BinOp) and type(node.op) in ops:
            return [ops[type(node.op)],visit(node.left),visit(node.right)]
        raise ValueError('unsupported integer transition')
    if '--' in text or '/*' in text:raise ValueError('unsupported expression')
    return visit(ast.parse(text.strip(),mode='eval').body)

def compute(tree,values):
    k=tree[0]
    if k=='arg':return values[tree[1]]
    if k=='const':return tree[1]
    x,y=compute(tree[1],values),compute(tree[2],values)
    if k in ('/','%'):
        if not y:raise ExecutionLimit('再帰式の除数が0です。')
        q=(abs(x)//abs(y))*(-1 if (x<0)!=(y<0) else 1)
        result=q if k=='/' else x-y*q
    else:result={'+':operator.add,'-':operator.sub,'*':operator.mul}[k](x,y)
    if not -(2**63)<=result<2**63:raise ExecutionLimit('再帰式の整数範囲を超えました。')
    return result

def sql(tree):
    k=tree[0]
    if k=='arg':return 'a'+str(int(tree[1]))
    if k=='const':return str(int(tree[1]))+'::bigint'
    if k not in ('+','-','*','/','%'):raise ValueError('unknown arithmetic')
    l,r=sql(tree[1]),sql(tree[2])
    return f'mod({l},{r})' if k=='%' else f'({l} {k} {r})'

def condition(proc,q):
    op,n,_=proc.get('transition',['>',1,None])
    if op not in COMPARE:raise ValueError('comparison')
    return 'a'+str(int(q))+' '+op+' '+str(int(n))
