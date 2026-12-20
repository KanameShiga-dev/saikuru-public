import sys,json,threading,os
from pathlib import Path
from http.server import BaseHTTPRequestHandler,HTTPServer
from unittest.mock import patch
root=Path(sys.argv[1])
sys.path.insert(0,str(root))
import observed_protocol
from trial_services import expected
reports=[]
design=json.loads((root/'design.json').read_text('utf8'))
contracts={k:v for p in design['tables'][0]['procedures'] for k,v in p['observed'].items()}
class Responder(BaseHTTPRequestHandler):
    def log_message(self,*a):pass
    def do_POST(self):
        data=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        args=[]
        for path in rule['request']:
            obj=data
            for key in path:obj=obj[key]
            args.append(obj)
        response=expected(rule['formula'],args)
        for key in reversed(rule['response']):response={key:response}
        if self.path=='/invalid':response={'invalid':[]}
        raw=json.dumps(response).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(raw)
with HTTPServer(('127.0.0.1',0),Responder) as server:
    worker=threading.Thread(target=server.serve_forever,args=(0.05,),daemon=True)
    worker.start()
    try:
        for tag,rule in contracts.items():
            values=[7,19][:rule['arity']]
            if rule['kind']=='DLL':
                for a in ([-13,7],[0,1],[17,-3]):
                    vals=a[:rule['arity']]
                    assert observed_protocol.invoke(tag,rule,vals)==expected(rule['formula'],vals)
                reports.append(dict(kind='DLL',test='数値代替処理のみ',cases=3));continue
            addr='http://127.0.0.1:'+str(server.server_port)
            env='SAI_APPROVED_'+tag.upper()
            with patch.dict(os.environ,{env:addr+'/ok'}):
                assert observed_protocol.invoke(tag,rule,values)==expected(rule['formula'],values)
            with patch.dict(os.environ,{env:addr+'/invalid'}):
                try:observed_protocol.invoke(tag,rule,values)
                except ValueError:pass
                else:raise AssertionError('invalid response accepted')
            reports.append(dict(kind='API',test='推定形式のローカル往復と不正応答の拒否',cases=2))
    finally:server.shutdown();worker.join()
(root/'通信試験.json').write_text(json.dumps(reports,ensure_ascii=False,indent=2),'utf8')
