"""Build isolated local contracts from a numeric expression. No WBS-provided network or loader parameters."""
import re,os,ctypes,hashlib,http.client,json,subprocess,sys
from pathlib import Path

def validate(node,n,depth=0):
    if depth>32 or type(node)!=list or len(node) not in (2,3):raise ValueError('expression')
    op=node[0]
    if op in ('arg','number'):
        if len(node)!=2 or type(node[1])!=int or not 0<=node[1]<(n if op=='arg' else 2**31):raise ValueError('operand')
        return
    if op not in ('abs','+','-','*') or len(node)!=(2 if op=='abs' else 3):raise ValueError('operation')
    for child in node[1:]:validate(child,n,depth+1)

def contract(expr,n,kind):
    validate(expr,n)
    tag=hashlib.sha256(json.dumps([expr,n,kind],separators=(',',':')).encode()).hexdigest()[:24]
    return 'auto_'+tag

def evaluate(expr,args,absolute):
    op=expr[0]
    if op=='arg':return args[expr[1]]
    if op=='number':return expr[1]
    a=evaluate(expr[1],args,absolute)
    if op=='abs':value=absolute(a)
    else:
        b=evaluate(expr[2],args,absolute)
        value={'+':a+b,'-':a-b,'*':a*b}[op]
    if not -(2**63)<value<2**63:raise ValueError('out of range')
    return value

def system_absolute():
    # Resolve the Windows C runtime ABI from System32, not the current directory.
    dll=ctypes.CDLL('ucrtbase.dll',winmode=0x800)
    for symbol in ('llabs','_abs64'):
        func=getattr(dll,symbol,None)
        if func is not None:
            func.argtypes=[ctypes.c_longlong]
            func.restype=ctypes.c_longlong
            if func(-2147483649)==2147483649:return func
    raise ValueError('64 bit abs unavailable')

def endpoint():
    from http.server import BaseHTTPRequestHandler,HTTPServer
    import secrets
    expr,n=json.loads(sys.stdin.readline())
    validate(expr,n)
    path='/v1/'+contract(expr,n,'API')
    token=secrets.token_hex(24)
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def setup(self):
            self.request.settimeout(3)
            super().setup()
        def do_POST(self):
            if self.path!=path or not secrets.compare_digest(self.headers.get('Authorization',''),token):
                self.send_error(403);return
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=8192:self.send_error(400);return
            args=json.loads(self.rfile.read(size))
            if len(args)!=n or not all(type(x)==int for x in args):self.send_error(400);return
            result=json.dumps(evaluate(expr,args,abs)).encode()
            self.send_response(200)
            self.send_header('Content-Length',str(len(result)))
            self.end_headers();self.wfile.write(result)
    with HTTPServer(('127.0.0.1',0),Handler) as server:
        server.timeout=6
        print(json.dumps([server.server_port,token]),flush=True)
        server.handle_request()

def remote(url,values,method=None,response_path=None):
    from urllib.parse import urlsplit
    dest=urlsplit(url)
    if not dest.hostname or dest.username or dest.password or dest.fragment or dest.query or not dest.path.startswith('/') or dest.path.startswith('//'):
        raise ValueError('invalid service address')
    if dest.scheme=='https':client=http.client.HTTPSConnection(dest.hostname,dest.port or 443,timeout=4)
    elif dest.scheme=='http' and dest.hostname=='127.0.0.1':
        client=http.client.HTTPConnection('127.0.0.1',dest.port or 80,timeout=4)
    else:raise ValueError('TLS required')
    try:
        payload=values if response_path is not None else list(values)
        if method:
            import secrets
            if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.]{0,79}',method):raise ValueError('RPC method')
            payload=dict(jsonrpc='2.0',id=secrets.token_hex(12),method=method,params=payload)
        client.request('POST',dest.path,json.dumps(payload),{'Content-Type':'application/json','Accept':'application/json'})
        response=client.getresponse()
        if response.status!=200 or response.headers.get_content_type()!='application/json':
            raise ValueError('service contract rejected')
        result=json.loads(response.read(4096))
        if method:
            if not isinstance(result,dict) or result.get('jsonrpc')!='2.0' or result.get('id')!=payload['id'] or 'error' in result:raise ValueError('RPC response')
            result=result.get('result')
        for part in response_path or ():
            if not isinstance(result,dict) or part not in result:raise ValueError('response shape')
            result=result[part]
        if type(result)!=int:raise ValueError('numeric result required')
        return result
    finally:client.close()

def invoke(expr,kind,values):
    n=len(values)
    key=contract(expr,n,kind)
    if kind=='DLL':return evaluate(expr,values,system_absolute())
    if kind!='API':raise ValueError('kind')
    # Only an operator-configured address for this exact numeric contract is accepted.
    address=os.environ.get('SAI_APPROVED_'+key.upper())
    method=os.environ.get('SAI_RPC_METHOD_'+key.upper())
    if method and not address:raise ValueError('missing approved endpoint')
    if address:return remote(address,values,method)
    with subprocess.Popen([str(Path(sys.executable).with_name('python.exe')),'-B','-I',str(Path(__file__).resolve())],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,creationflags=subprocess.CREATE_NO_WINDOW) as child:
        try:
            child.stdin.write(json.dumps([expr,n])+'\n');child.stdin.flush()
            port,token=json.loads(child.stdout.readline())
            client=http.client.HTTPConnection('127.0.0.1',port,timeout=4)
            try:
                client.request('POST','/v1/'+key,json.dumps(values),{'Authorization':token,'Content-Type':'application/json'})
                r=client.getresponse()
                if r.status!=200:raise ValueError('quote')
                result=json.loads(r.read(128))
            finally:client.close()
            if child.wait(timeout=4):raise ValueError('exit')
            return result
        finally:
            if child.poll() is None:child.kill()
if __name__=='__main__':endpoint()
