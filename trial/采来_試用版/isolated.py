import sys,os,subprocess,tempfile,json,re
from pathlib import Path
here=Path(__file__).resolve().parent
build=here/'Build'
def environment(home):
 env={k:v for k,v in os.environ.items() if k.upper() in ['SYSTEMROOT','WINDIR','COMSPEC','PATHEXT','NUMBER_OF_PROCESSORS','PROCESSOR_ARCHITECTURE','OS']}
 for k in ('HOME','USERPROFILE','APPDATA','LOCALAPPDATA','TEMP','TMP','CODEX_HOME','CLAUDE_CONFIG_DIR','COPILOT_HOME'):
  f=home/('profile' if k in ('HOME','USERPROFILE') else k)
  f.mkdir(exist_ok=True,parents=True)
  env[k]=str(f)
 env['PATH']=os.pathsep.join([str(Path(sys.executable).parent),env['SYSTEMROOT']+'\\System32',env['SYSTEMROOT']+'\\System32\\WindowsPowerShell\\v1.0'])
 env['PYTHONDONTWRITEBYTECODE']='1'
 env['PYTHONUTF8']='1'
 import shutil
 for provider in ('codex','claude'):
  shutil.copytree(build/'shared-agents'/'agents'/provider,home/'profile'/('.'+provider)/'agents')
 return env
if __name__=='__main__':
 results=json.loads((here/'regression.json').read_text()) if len(sys.argv)>1 else {}
 with tempfile.TemporaryDirectory(dir=here) as t:
  env=environment(Path(t))
  env['PATH']+=os.pathsep+r'C:\Program Files\Git\cmd'+os.pathsep+r'C:\Program Files/nodejs'
  env['SAIKURU_WORKSPACE_TOOLS_ROOT']=str(here.parents[3])
  for pattern in ['test_factory*.py','test_deployment_recovery.py','test_startup_db_pair.py','test_wbs_entry.py','test_wbs_rework.py','test_workflow_api.py','test_ledger_http.py','test_team_egress_guard.py']:
   if len(sys.argv)>1 and pattern not in sys.argv[1:]:continue
   proc=subprocess.run([sys.executable,'-B','-m','unittest','discover','-s','tests','-p',pattern],cwd=build,env=env,capture_output=True,text=True,errors='replace')
   number=re.search('Ran (\\d+) test',proc.stderr)
   results[pattern]=[proc.returncode,int(number[1]) if number else 0,re.findall(r'(?:ERROR|FAIL): (\w+)',proc.stderr),re.findall('skipped=([0-9]+)',proc.stderr)]
   print(pattern,results[pattern][:2],flush=True)
   (here/'regression.json').write_text(json.dumps(results,indent=2))
