import os,secrets,socket,subprocess,sys,tempfile
from pathlib import Path
from contextlib import contextmanager
BASE=Path(__file__).resolve().parent/'PGTest'
KIT=BASE.parent.parent/'TrialPGKit'
BIN=KIT/'pginstall/bin'
@contextmanager
def cluster():
    with tempfile.TemporaryDirectory(dir=KIT,ignore_cleanup_errors=True) as t:
        def call(command,*args):
            r=subprocess.run([str(BIN/(command+'.exe')),*args],cwd=t,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=50,creationflags=subprocess.CREATE_NO_WINDOW)
            if r.returncode:
                print(command,r.returncode)
                raise RuntimeError(command)
        pw=secrets.token_hex(24)
        import _winapi as w
        pipe=r'\\.\pipe\trialpg-'+secrets.token_hex(20)
        h=w.CreateNamedPipe(pipe,2|0x40000000,8,1,512,512,0,0)
        try:
            wait=w.ConnectNamedPipe(h,overlapped=True)
            with subprocess.Popen([str(BIN/'initdb.exe'),'-D','data','--no-locale','-E','UTF8','-U','trialadmin','--auth=scram-sha-256','--pwfile='+pipe],cwd=t,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW) as proc:
                if w.WaitForSingleObject(wait.event,20000)!=0:
                    proc.kill()
                    raise RuntimeError('initdb pipe')
                wait.GetOverlappedResult(True)
                w.WriteFile(h,(pw+'\n').encode(),overlapped=True)[0].GetOverlappedResult(True)
                _,err=proc.communicate(timeout=60)
                if proc.returncode:raise RuntimeError('initdb')
        finally:w.CloseHandle(h)
        with socket.socket() as s:
            s.bind(('127.0.0.1',0))
            port=str(s.getsockname()[1])
        call('pg_ctl','-D','data','-l','server.log','-o',f'-h 127.0.0.1 -p {port}','-w','start')
        try:
            sys.path.insert(0,str(BASE/'driver'))
            import psycopg
            with psycopg.connect(host='127.0.0.1',port=port,dbname='postgres',user='trialadmin',password=pw,autocommit=True) as db:
                db.execute('SET log_statement TO none')
                db.execute('CREATE ROLE trialapp LOGIN')
                from psycopg import sql
                token=secrets.token_hex(24)
                db.execute(sql.SQL('ALTER ROLE trialapp PASSWORD {}').format(sql.Literal(token)))
                db.execute('CREATE SCHEMA trial AUTHORIZATION trialapp')
                db.execute('CREATE SCHEMA pricing AUTHORIZATION trialapp')
            yield dict(SAI_DB_HOST='127.0.0.1',SAI_DB_PORT=port,SAI_DB_USER='trialapp',SAI_DB_NAME='postgres',SAI_DB_PASSWORD=token)
        finally:call('pg_ctl','-D','data','-m','fast','-w','stop')
if __name__=='__main__':
    with cluster():print('connected')
