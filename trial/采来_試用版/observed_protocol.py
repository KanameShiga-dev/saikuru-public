"""Use an inferred numeric mapping without loading the source DLL or contacting the source host."""
import os

def invoke(key,rule,values):
    op=rule['operation']
    x=values[0]
    if op=='source':
        from autolink import evaluate
        if rule.get('number')=='safe_integer':
            def checked(t):
                if t[0] in ('+','-','*'):checked(t[1]);checked(t[2])
                if abs(evaluate(t,values,abs))>9007199254740991:raise ValueError('unsafe integer')
            checked(rule['formula'])
        calculated=evaluate(rule['formula'],values,abs)
    elif op=='identity':calculated=x
    elif op=='absolute':calculated=abs(x)
    elif op=='product':calculated=x*values[1]
    elif op=='sum':calculated=x+values[1]
    elif op=='difference':calculated=x-values[1]
    elif op=='reverse':calculated=values[1]-x
    else:raise ValueError('unsupported operation')
    calculated+=rule['offset']
    if rule['kind']=='DLL':return calculated
    from autolink import remote
    request={}
    for path,val in zip(rule['request'],values,strict=True):
        dest=request
        for item in path[:-1]:dest=dest.setdefault(item,{})
        dest[path[-1]]=val
    url=os.environ.get('SAI_APPROVED_'+key.upper())
    if url:return remote(url,request,response_path=rule['response'])
    return calculated
