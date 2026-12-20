"""Disposable 14.2 lab. Start a loopback vault in its own process, then stop it."""
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from multiprocessing import get_context
import base64
import json
from pathlib import Path
import secrets
import sqlite3
import tempfile
import time
from unittest.mock import patch

import team_factory_backup as snapshots
import team_factory_vault as storage
from team_shared_wbs import SharedWBS
import team_spec_registry as registry


def host(root, control):
    vault = storage.Vault(root,'trial','sample','pc1')
    with storage.serve(vault) as port:
        control.send((port,vault.authorize('pc1','lab')))
        control.recv()


@contextmanager
def server(root):
    ctx = get_context('spawn')
    local, remote = ctx.Pipe()
    process = ctx.Process(target=host,args=(root,remote))
    process.start()
    remote.close()
    try:
        yield process, storage.Client(*local.recv(),1)
    finally:
        if process.is_alive():
            local.send('stop')
        local.close()
        process.join()
        process.close()


def trial():
    keys = {actor:secrets.token_urlsafe(32) for actor in ('lead','dev','review')}
    config = json.dumps(dict(users=[dict(id=k,token=v) for k,v in keys.items()],
        projects={'sample':dict(manager='lead',approver='review',members=list(keys),specs=['demo'])}))

    def update(folder, actor, op):
        app = SharedWBS(folder,config)
        try:
            app.request('Bearer '+keys[actor],dict(project='sample',item='task',**op))
        finally:
            app.lifecycle.close()

    report = {'fixture':'synthetic','network':'127.0.0.1','steps':[]}
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        store = root/'vault'
        with server(store) as (process,client):
            with tempfile.TemporaryDirectory() as original:
                src = Path(original).resolve()
                update(src,'lead',dict(action='assign',owner='dev',revision=0))
                # Only this disposable fixture has a simulated specification approval.
                with patch.object(registry,'DATABASE',src/snapshots.SPECS), patch('sys.stdin.isatty',return_value=True), \
                        patch('builtins.input',return_value='demo@1'),patch('builtins.print'):
                    registry.register(dict(spec='demo@1',kind='app',required=['total'],
                        cases=[dict(criterion='total',inputs=[1,2],expected=3)]))
                plan = snapshots.plan(src,[],'trial','lab-v1')
                snapshots.backup(src,root/'seed',plan,'start')
                seed = root/'seed'/'00000001'
                r = client.apply(dict(id='initial',previous=0,request={'action':'init'}),lambda _:None,seed)
                assert r['seq']==1
                report['steps'].append('initial-confirmed')

            op = dict(id='submit',previous=1,request=dict(action='submit',revision=1,proposal='example'))
            pending = client.send('begin',op)
            assert pending['state']=='reserved'
            # Cut the service off while the body of an actual snapshot is incomplete.
            partial = dict(op,attempt=pending['attempt'],epoch=1)
            raw = storage.encode(dict(partial,manifest=dict(snapshots.verify(seed),trigger='update'),
                files={name:base64.b64encode((seed/name).read_bytes()).decode() for name in snapshots.DATABASES}))
            with closing(HTTPConnection('127.0.0.1',client.port,timeout=5)) as http:
                http.putrequest('POST','/commit')
                http.putheader('Authorization','Bearer '+client.key)
                http.putheader('Content-Length',str(len(raw)))
                http.endheaders()
                http.send(raw[:len(raw)//2])
                process.terminate()
                process.join()
            assert client.send('status',op)['state']=='checking'
            report['steps'].append('transfer-interrupted')

        vault = storage.Vault(store,'trial','sample','pc1')
        with server(store) as (_,client):
            assert client.send('status',op)['state']=='pending'
            vault.cancel_pending(op['id'],pending['attempt'])
            assert client.send('status',op)['state']=='aborted'
            report['steps'].append('interruption-confirmed')
            for actor, command in [('dev',op),('review',dict(id='approval',previous=2,
                                   request=dict(action='approve',revision=2)))]:
                start = time.perf_counter()
                result = client.apply(command,lambda f:update(f,actor,command['request']))
                assert result['seq']==command['previous']+1
                assert client.send('status',command)==result
                manifest, _ = vault.read(result['seq'])
                report['steps'].append(dict(seq=result['seq'],action=command['id'],
                    elapsed_ms=round(1000*(time.perf_counter()-start),1),
                    snapshot_bytes=sum(f['size'] for f in manifest['files'].values())))
        assert vault.freeze(1)==3
        assert vault.restore(root/'restored')==3
        with closing(sqlite3.connect(root/'restored'/snapshots.WBS)) as db:
            states = db.execute('SELECT state FROM revisions ORDER BY revision').fetchall()
            assert states==[('assigned',),('submitted',),('approved',)]
        report['steps'].append('restored-three-revisions')
    return report


if __name__=='__main__':
    print(json.dumps(trial(),ensure_ascii=False,indent=2))
