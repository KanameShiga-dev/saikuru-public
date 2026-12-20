"""Offline AEL evaluator for a fixed source slice. Never import the source being checked."""
import hashlib,json,os,subprocess,shutil,tempfile
from pathlib import Path

SPEC='WBS-VM@1'
FILES=('team_shared_wbs.py','team_vm.py','team_vm_assets.py','ael_wbs/system.k','ael_wbs/kcl.mod')
SCOPES={
    SPEC:FILES,
    'QUEUE@1':('team_vm_queue.py','team_changes.py',FILES[2],'ael_wbs/queue.k',FILES[4]),
    'RECEIPT@1':('team_acceptance.py','team_integration.py',FILES[2],'ael_wbs/receipt.k',FILES[4]),
}

def sources(root,spec=SPEC):
    return {name:(root/name).read_text(encoding='utf8') for name in SCOPES[spec]}

def hashes(files,spec=SPEC):
    return {name:hashlib.sha256(files[name].encode()).hexdigest() for name in SCOPES[spec]}

def evaluate(files,tool,spec=SPEC):
    names=SCOPES[spec]
    result=dict(spec=spec,hashes=hashes(files,spec),status='inconclusive',runs=[])
    with tempfile.TemporaryDirectory(dir=Path('output').resolve()) as tmp:
        work=Path(tmp)
        env=dict(os.environ,HOME=tmp,XDG_CACHE_HOME=str(work/'cache'),NO_COLOR='1',RAYON_NUM_THREADS='2')
        def command(*args):
            return subprocess.run(args,cwd=work,env=env,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=10)
        version=command(tool,'--version')
        result['version']=version.stdout.strip()
        if version.returncode or result['version']!='ael 0.2.0':return result
        if shutil.which('git'):
            command('git','init','-q').check_returncode()
        else:
            for d in ('.git/objects','.git/refs/heads'):(work/d).mkdir(parents=True)
            (work/'.git/HEAD').write_text('ref: refs/heads/main\n')
        (work/'.ael').mkdir()
        for name,target in zip(names,(*names[:3],'.ael/system.k','.ael/kcl.mod')):
            (work/target).write_text(files[name],encoding='utf8')
        if shutil.which('git'):command('git','add','.ael',*names[:3]).check_returncode()
        for case,extra in [('current',''),('direct','import team_vm_assets'),('alias','import team_vm_assets as media'),('symbol','from team_vm_assets import recover'),('comment','# import team_vm_assets')]:
            (work/names[0]).write_text(files[names[0]]+'\n'+extra+'\n' if extra else files[names[0]],encoding='utf8')
            r=command(tool,'check','--yes')
            verdict='clean' if r.returncode==0 else ('violation' if 'arch/forbidden-dep' in r.stdout else 'error')
            result['runs'].append([case,r.returncode,verdict])
        flags=[r[2] for r in result['runs']]
        if flags[0]=='violation':result['status']='failed'
        elif flags==['clean','violation','violation','violation','clean']:result['status']='passed'
        return result
