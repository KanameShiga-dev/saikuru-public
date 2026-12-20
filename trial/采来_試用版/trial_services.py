"""Approved, stateless trial integrations. WBS text cannot supply a URL, DLL path or symbol."""
import ctypes,json,os,secrets,threading
from http.client import HTTPConnection,HTTPException
from http.server import BaseHTTPRequestHandler,HTTPServer
from contextlib import closing

class PriceAPI(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_POST(self):
        self.connection.settimeout(2)
        if self.path!='/quote' or not secrets.compare_digest(self.headers.get('Authorization',''),self.server.ticket):
            self.send_error(403);return
        size=int(self.headers.get('Content-Length','0'))
        if not 1<=size<=128:self.send_error(400);return
        data=json.loads(self.rfile.read(size))
        result=data['units']*data['price']+25
        raw=json.dumps({'amount':result}).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

def quote(units,price):
    with HTTPServer(('127.0.0.1',0),PriceAPI) as server:
        server.ticket=secrets.token_hex(24)
        thread=threading.Thread(target=server.serve_forever,args=(0.05,),daemon=True)
        thread.start()
        try:
            with closing(HTTPConnection('127.0.0.1',server.server_port,timeout=3)) as client:
                client.request('POST','/quote',json.dumps(dict(units=units,price=price)),{'Authorization':server.ticket,'Content-Type':'application/json'})
                response=client.getresponse()
                if response.status!=200:raise ValueError('price API')
                amount=json.loads(response.read(256))['amount']
                if type(amount)!=int or not -(2**63)<=amount<2**63:raise ValueError('amount')
                return amount
        finally:
            server.shutdown()
            thread.join()

def magnitude(n):
    dll=ctypes.CDLL('msvcrt.dll',winmode=0x800)
    absolute=dll._abs64
    absolute.argtypes=[ctypes.c_longlong]
    absolute.restype=ctypes.c_longlong
    return absolute(n)

# Operator-owned registry. The schema may select a verified contract, never a path or URL.
REGISTRY={}
def register(key,kind,arity,formula,handler):
    if key in REGISTRY or kind not in ('API','DLL') or not callable(handler) or arity<1:
        raise ValueError('invalid adapter')
    if any(rec[:3]==(kind,arity,formula) for rec in REGISTRY.values()):
        raise ValueError('ambiguous adapter')
    REGISTRY[key]=(kind,arity,formula,handler)

register('quote','API',2,['+',['*',['arg',0],['arg',1]],['number',25]],quote)
register('magnitude','DLL',1,['abs',['arg',0]],magnitude)

def expected(tree,values):
    if tree[0]=='arg':return values[tree[1]]
    if tree[0]=='number':return tree[1]
    left=expected(tree[1],values)
    if tree[0]=='abs':return abs(left)
    right=expected(tree[2],values)
    return {'+':left+right,'-':left-right,'*':left*right}[tree[0]]

def connect_plan(proc,requested,auto=False,evidence=None):
    changed={s[1] for s in proc['steps'] if s[0]=='recur'}
    for step in proc['steps']:
        if step[0]!='dynamic':continue
        for item in step[3]:
            if item[0]!='call':continue
            matches=[key for key,(kind,arity,expr,_) in REGISTRY.items()
                     if kind in requested and arity==len(item[1]) and expr==item[2]]
            if auto:
                from autolink import contract
                if evidence is not None:
                    kinds=[c['kind'] for c in evidence['contracts'] if c['formula']==item[2] and c['arity']==len(item[1])]
                    if len(kinds)!=1:raise ValueError('ambiguous evidence')
                    kind=kinds[0]
                else:kind='DLL' if 'DLL' in requested and 'abs' in repr(item[2]) else 'API'
                if kind not in requested:continue
                key=contract(item[2],len(item[1]),kind)
                proc.setdefault('contracts',{})[key]=[kind,len(item[1]),item[2]]
                matches=[key]
            if len(matches)>1:raise ValueError('ambiguous contract')
            if not matches:continue
            if any(x>=len(proc['args']) or x in changed for x in item[1]):raise ValueError('nonconstant integration input')
            slots=proc.setdefault('services',[])
            slots.append([matches[0],item[1]])
            item[:]=['service',len(slots)-1,item[1]]

def unify(procs):
    done=set()
    for i in range(len(procs)):
        if i in done:continue
        group=[]
        while i not in done:
            done.add(i);group.append(procs[i])
            edge=procs[i]['steps'][-1]
            if edge[0]!='recur' or len(edge)==2:break
            i=edge[2]
        if len(group)<2:continue
        slots=[];contracts={}
        for p in group:
            contracts.update(p.get('contracts',{}))
            for binding in p.get('services',[]):
                if binding not in slots:slots.append(binding)
        for p in group:
            for step in p['steps']:
                if step[0]=='dynamic':
                    for v in step[3]:
                        if v[0]=='service':v[1]=slots.index(p['services'][v[1]])
            p['services']=slots
            p['contracts']=contracts

def binding(proc,key):
    if key in REGISTRY:return REGISTRY[key]
    from autolink import contract,invoke
    kind,n,tree=proc.get('contracts',{})[key]
    if contract(tree,n,kind)!=key:raise ValueError('contract mismatch')
    if key in proc.get('observed',{}):
        import observed_protocol
        return kind,n,tree,lambda *values:observed_protocol.invoke(key,proc['observed'][key],values)
    if proc.get('runtime_bridge'):
        from runtime_bridge import invoke
    return kind,n,tree,lambda *values:invoke(tree,kind,values)

def resolve(proc,args):
    result=[]
    for key,indexes in proc.get('services',[]):
        kind,arity,expr,handler=binding(proc,key)
        values=[args[j] for j in indexes]
        if len(values)!=arity:raise ValueError('arity')
        try:output=handler(*values)
        except (OSError,HTTPException,KeyError,AttributeError) as e:raise ValueError('integration unavailable') from e
        if type(output)!=int or not -(2**63)<=output<2**63 or output!=expected(expr,values):
            raise ValueError('integration result mismatch')
        result.append(output)
    return result
