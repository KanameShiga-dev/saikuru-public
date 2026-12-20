"""Dedicated, local-only service for fictional WBS work."""
import json, os, secrets, sys, threading, shutil
from pathlib import Path
from urllib.parse import urlparse

here=Path(__file__).resolve().parent
build=here/'Build'
sys.path[:0]=[str(build),str(build/'tests')]
home=Path.home()
if home.parent.parent!=here or home.name!='profile' or not (home.parent.name=='Trial' or home.parent.name.startswith('Verification-')):
    raise SystemExit('Use the trial controller.')
import server,team_claude_auth
from team_notifications import Notifications
from team_cli_update import CliUpdateMonitor
from team_usage import UsageMonitor
from test_factory_board import BoardTests

data=home/'lab'
data.mkdir(exist_ok=True)
team_claude_auth._read_credential=lambda target:(False,None,None,None)
for cls in (UsageMonitor,CliUpdateMonitor,Notifications):
    cls.start=lambda self:None
server.App.auth_loop=lambda self:None
keys={role:secrets.token_hex(32) for role in ('pm','dev','qa')}
policy=dict(manager='pm',approver='qa',members=list(keys),specs=['orders'])
os.environ['SAIKURU_WBS_ACCESS']=json.dumps(dict(users=[dict(id=k,token=v) for k,v in keys.items()],projects={'sample':policy}))
seed=home/'seed'/'00000001'
ledger=data/'factory-vault'/'vault.sqlite3'
if not ledger.exists() and not seed.exists() and not (home/'initialized').exists():
    fixture=BoardTests()
    try:
        fixture.setUp()
        shutil.copytree(fixture.seed,seed)
    finally:
        fixture.doCleanups()
os.environ['SAIKURU_WBS_VAULT_SEED']='resume' if ledger.exists() or (home/'initialized').exists() else str(seed)
project=home/'SaikuruProjects'/'sample'
project.mkdir(parents=True,exist_ok=True)
allowed={'list','queue','assign','submit','approve','add','cancel','cancel_extra','approve_extra',
         'link','template','calendar_plan','calendar_progress','vault_status','vault_cancel'}
class TrialHandler(server.Handler):
    def do_GET(self):
        path=urlparse(self.path).path
        if path in ('/trial.js','/trial.css'):
            try:self.common()
            except PermissionError:return self.send(403,{'error':'試用端末限定です。'})
            return self.send(200,(here/path[1:]).read_bytes(),'text/javascript; charset=utf-8' if path.endswith('js') else 'text/css; charset=utf-8')
        if path.startswith('/api/') and path not in ('/api/state','/api/notifications','/api/ledger','/api/context-optimization','/api/project-history','/api/decision-wait-stats'):
            return self.send(403,{'error':'試用対象外です。'})
        super().do_GET()

    def send(self,status,value,content_type='application/json; charset=utf-8',set_cookie=False):
        if status==200 and isinstance(value,bytes) and content_type.startswith('text/html'):
            value=value.replace(b'<meta charset="utf-8">',b'<meta charset="utf-8"><link rel="stylesheet" href="/trial.css"><script defer src="/trial.js"></script>',1)
        super().send(status,value,content_type,set_cookie)

    def do_POST(self):
        if self.path!='/api/shared-wbs':
            return self.send(403,{'error':'試用版では共通WBSの操作のみ保存できます。'})
        role=self.headers.get('Authorization','').removeprefix('Bearer trial-')
        if role in keys and self.authorized() and self.headers.get('Origin')==self.app.origin:
            self.headers.replace_header('Authorization','Bearer '+keys[role])
        super().do_POST()

server.Handler=TrialHandler
original=server.make_server
def make(directory,port):
    instance=original(directory,port)
    board=instance.app.shared_wbs
    request=board.request
    from wbs_ai import Jobs
    jobs=Jobs(here/'Delivery' if home.parent.name=='Trial' else home.parent/'Delivery')
    def safe_request(auth,body):
        if body.get('action') in ('ai_build','ai_status') and body.get('project')=='sample':
            return jobs.handle(request,auth,body)
        if body.get('action') not in allowed:
            raise PermissionError('試用版では外部実行や統合操作は利用できません。')
        result=request(auth,body)
        item=body.get('item')
        if body.get('project')=='sample' and body.get('action')=='approve' and isinstance(item,str) and jobs.marker(item).exists():
            # Approval has committed. Only a newer owner-authored revision with the opt-in tag is eligible.
            def resume():
                try:
                    jobs.handle(request,'Bearer '+keys['dev'],dict(action='ai_retry',item=item,revision=body['revision']+1))
                except PermissionError:
                    return  # Owner or approved revision changed before dispatch.
            threading.Thread(target=resume,daemon=True).start()
        return result
    board.request=safe_request
    if board.sequence==1 and not (home/'initialized').exists():
        request('Bearer '+keys['pm'],dict(project='sample',item='demo01',action='assign',revision=0,
                                          owner='dev',vault_previous=1,vault_id=secrets.token_hex(16)))
    (home/'initialized').touch()
    if str(project) not in instance.app.config['approved_roots']:
        instance.app.save_config(dict(instance.app.config,approved_roots=[str(project)]))
    def wait_for_stop():
        sys.stdin.readline()
        instance.shutdown()
    threading.Thread(target=wait_for_stop,daemon=True).start()
    return instance
server.make_server=make
sys.argv=['server.py','--port','0','--data',str(data)]
server.main()
print('trial-closed',flush=True)
