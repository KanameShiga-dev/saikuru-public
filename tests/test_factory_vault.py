"""14.2 lab: synthetic data only. All network traffic uses loopback."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import team_factory_backup as snapshots
import team_factory_vault as service
import team_spec_registry as registry
from team_shared_wbs import SharedWBS
import test_factory_backup as fixtures
import test_factory_integration as integration


def operation(name, previous, **request):
    return dict(id=name, previous=previous, request=dict(action=name, **request))


class VaultTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.vault = service.Vault(self.root/'vault','lab','sample','first')
        self.http = service.serve(self.vault)
        port = self.http.__enter__()
        self.addCleanup(self.http.__exit__,None,None,None)
        self.client = service.Client(port,self.vault.authorize('first','worker'),1)
        self.source = self.root/'input'
        self.source.mkdir()
        self.users = {k:secrets.token_urlsafe(32) for k in ['pm','dev','qa']}
        self.config = json.dumps(dict(users=[dict(id=k,token=v) for k,v in self.users.items()],
            projects={'sample':dict(manager='pm',approver='qa',members=list(self.users),specs=['orders'])}))
        wbs = SharedWBS(self.source,self.config)
        self.request(wbs,'pm','assign',revision=0,owner='dev')
        wbs.lifecycle.close()
        with patch.object(registry,'DATABASE',self.source/snapshots.SPECS):
            self.register('orders@1')
        (self.source/'submission').mkdir()
        (self.source/'submission/first.txt').write_text('synthetic')
        plan = snapshots.plan(self.source,['submission/first.txt'],'lab','v1')
        snapshots.backup(self.source,self.root/'seed',plan,'start')
        self.seed = self.root/'seed'/'00000001'
        self.initial = operation('initial',0)
        self.assertEqual(self.client.apply(self.initial,lambda _:None,self.seed)['seq'],1)

    module = integration.AcceptanceTests.module
    register = integration.AcceptanceTests.register

    def request(self, wbs, user, action, **fields):
        return wbs.request('Bearer '+self.users[user],dict(project='sample',item='demo',action=action,**fields))

    def change(self, user, action, **fields):
        def mutate(folder):
            wbs = SharedWBS(folder,self.config)
            try:
                self.request(wbs,user,action,**fields)
            finally:
                wbs.lifecycle.close()
        return mutate

    def test_02_service_offline_during_transfer(self):
        op = operation('offline',1)
        reservation = self.client.send('begin',op)
        ticket = dict(op,attempt=reservation['attempt'])
        plan = snapshots.plan(self.source,['submission/first.txt'],'lab','v1')
        self.http.__exit__(None,None,None)
        self.assertEqual(self.client.save(ticket,self.source,plan)['state'],'checking')
        self.assertEqual(self.client.send('status',op)['state'],'checking')
        with service.serve(self.vault) as port:
            self.client.port = port
            self.assertEqual(self.client.send('status',op)['state'],'pending')
            self.assertEqual(self.client.send('begin',operation('other',1))['state'],'pending')
            self.assertEqual(self.client.send('abort',ticket)['state'],'aborted')
        self.assertEqual(self.vault.restore(self.root/'restored'),1)

    def test_03_lost_reply_and_reopen(self):
        op = operation('submit',1)
        send = self.client.send
        def lose(action,body):
            result = send(action,body)
            return dict(state='checking') if action=='commit' else result
        with patch.object(self.client,'send',side_effect=lose):
            result = self.client.apply(op,self.change('dev','submit',revision=1,proposal='demo'))
        self.assertEqual(result['state'],'checking')
        reopened = service.Vault(self.vault.root,'lab','sample','first')
        with service.serve(reopened) as port:
            new = service.Client(port,reopened.authorize('first','worker'),1)
            self.assertEqual(new.send('status',op)['seq'],2)
            self.assertEqual(new.apply(op,self.fail)['seq'],2)
        self.assertEqual(reopened.restore(self.root/'restored'),2)

    def test_04_same_previous_competition(self):
        ops = [operation(n,1) for n in ('a','b')]
        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(lambda op:self.client.send('begin',op),ops))
        self.assertCountEqual([r['state'] for r in result],['reserved','pending'])
        i = next(i for i,r in enumerate(result) if r['state']=='reserved')
        ticket = dict(ops[i],attempt=result[i]['attempt'])
        self.client.save(ticket,self.source,snapshots.plan(self.source,['submission/first.txt'],'lab','v1'))
        with self.assertRaises(service.Conflict):
            self.client.send('begin',ops[1-i])

    def test_05_lifecycle_registry_schedule_calendar(self):
        def publish(name, previous, mutate):
            def isolated(folder):
                mutate(folder)
                before = self.root/name
                self.assertEqual(self.vault.restore(before),previous)
            result = self.client.apply(operation(name,previous),isolated)
            self.assertEqual(result['seq'],previous+1)
            self.assertEqual(self.vault.read(previous+1)[0]['operation'],name)

        def waiting(folder):
            with closing(sqlite3.connect(folder/snapshots.WBS)) as db, db:
                db.execute("""INSERT INTO vm_queue(project,item,revision,actor,vm,operation,
                    dependencies,state,reason,input_hash) VALUES
                    ('sample','demo',1,'dev','mock','run','[]','waiting','','input')""")

        def start(folder):
            waiting(folder)
            wbs = SharedWBS(folder,self.config)
            wbs.lifecycle.close()

        def stop(folder):
            wbs = SharedWBS(folder,self.config)
            waiting(folder)
            wbs.lifecycle.close()

        def register(folder):
            with patch.object(registry,'DATABASE',folder/snapshots.SPECS):
                self.register('orders@2')

        publish('startup',1,start)
        publish('register',2,register)
        publish('calendar',3,self.change('pm','calendar_plan',revision=1,serial=0,
                                        start='2026-12-16',end='2026-12-17',prior=[]))
        publish('shutdown',4,stop)
        self.vault.restore(self.root/'final')
        with closing(sqlite3.connect(self.root/'final'/snapshots.WBS)) as db:
            self.assertEqual(db.execute('SELECT state FROM vm_queue').fetchall(), [('paused',),('paused',)])
        with closing(sqlite3.connect(self.root/'calendar'/snapshots.WBS)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM wbs_calendar').fetchone()[0],0)
        with closing(sqlite3.connect(self.root/'shutdown'/snapshots.WBS)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM wbs_calendar').fetchone()[0],1)

    def test_06_stale_device_after_freeze(self):
        op = operation('late',1)
        ticket = dict(op,attempt=self.client.send('begin',op)['attempt'])
        self.assertEqual(self.vault.freeze(1),1)
        self.assertEqual(self.vault.restore(self.root/'second'),1)
        self.vault.activate(2,'second',1)
        with self.assertRaises(service.Conflict):
            self.client.save(ticket,self.source,snapshots.plan(self.source,['submission/first.txt'],'lab','v1'))
        self.client.epoch = 2
        with self.assertRaises(service.Conflict):
            self.client.send('begin',op)
        second = service.Client(self.client.port,self.vault.authorize('second','worker'),2)
        self.assertEqual(second.apply(op,lambda _:None)['seq'],2)

    def test_07_replay_after_later_commit(self):
        self.client.apply(operation('second',1),lambda _:None)
        self.assertEqual(self.client.apply(self.initial,self.fail)['seq'],1)
        self.assertEqual(self.vault.restore(self.root/'copy'),2)

    def test_08_changed_request_and_revocation(self):
        with self.assertRaises(service.Conflict):
            self.client.send('begin',operation('initial',0,other=True))
        other = service.Client(self.client.port,self.vault.authorize('first','other'),1)
        with self.assertRaises(PermissionError):
            other.send('status',self.initial)
        self.vault.revoke(self.client.key)
        with self.assertRaises(PermissionError):
            self.client.send('status',self.initial)

    def test_09_retry_only_after_cancel(self):
        op = operation('retry',1)
        ticket = dict(op,attempt=self.client.send('begin',op)['attempt'])
        self.assertEqual(self.client.apply(op,self.fail)['state'],'pending')
        self.vault.cancel_pending('retry',ticket['attempt'])
        new = self.client.send('begin',op)
        self.assertEqual(new['attempt'],2)
        with self.assertRaises(service.Conflict):
            self.client.send('abort',ticket)
        self.assertEqual(self.client.send('abort',dict(op,attempt=2))['state'],'aborted')
        self.assertEqual(self.client.apply(op,lambda _:None)['seq'],2)

    def corrupt(self, sql, params=()):
        with closing(sqlite3.connect(self.vault.path)) as db, db:
            db.execute(sql, params)

    def test_missing_base_after_reservation_blocks_commit(self):
        self.client.apply(operation('two',1), self.change('dev','submit',revision=1,proposal='demo'))
        op = operation('three',2)
        def lose_base(folder):
            self.change('qa','approve',revision=2)(folder)
            self.corrupt('DELETE FROM generations WHERE seq=1')
        with self.assertRaises(service.Conflict):
            self.client.apply(op,lose_base)
        with closing(sqlite3.connect(self.vault.path)) as db:
            self.assertEqual(db.execute('SELECT seq FROM head').fetchone(),(2,))
            self.assertEqual(db.execute("SELECT state FROM operations WHERE op='three'").fetchone(),('pending',))
        with self.assertRaises(service.Conflict):
            self.client.send('status',operation('two',1))

    def test_regressed_head_cannot_freeze_restore_or_replay(self):
        op = operation('submit',1)
        self.client.apply(op,self.change('dev','submit',revision=1,proposal='demo'))
        self.corrupt('UPDATE head SET seq=1')
        with self.assertRaises(service.Conflict):
            self.vault.restore(self.root/'old')
        self.assertFalse((self.root/'old').exists())
        with self.assertRaises(service.Conflict):
            self.vault.freeze(1)
        with self.assertRaises(service.Conflict):
            self.client.send('status',op)

    def test_swapped_result_never_returned(self):
        self.client.apply(operation('two',1),lambda _:None)
        self.corrupt("UPDATE operations SET result=(SELECT result FROM operations WHERE op='two') WHERE op='initial'")
        for action in ('status','begin'):
            with self.subTest(action=action), self.assertRaises(service.Conflict):
                self.client.send(action,self.initial)
        with self.assertRaises(service.Conflict):
            self.vault.restore(self.root/'bad')

    def test_missing_committed_operation_blocks_new_reservation(self):
        self.corrupt("DELETE FROM operations WHERE op='initial'")
        with self.assertRaises(service.Conflict):
            self.client.send('begin',self.initial)

    def test_lost_historical_content_blocks_next_save(self):
        self.client.apply(operation('replace',1),lambda f:(f/'submission/first.txt').write_text('new'))
        self.corrupt('DELETE FROM objects WHERE digest=?',(service.checksum(b'synthetic'),))
        with self.assertRaises(service.Conflict):
            self.client.send('begin',operation('next',2))

    def test_delta_replay_add_replace_remove_and_corruption(self):
        def change(folder):
            (folder/'submission/first.txt').write_text('replacement')
            (folder/'submission/second.txt').write_text('new')
        self.client.apply(operation('add',1),change)
        self.client.apply(operation('remove',2),lambda f:(f/'submission/first.txt').unlink())
        dest = self.root/'output'
        self.assertEqual(self.vault.restore(dest),3)
        self.assertFalse((dest/'submission/first.txt').exists())
        self.assertEqual((dest/'submission/second.txt').read_text(),'new')
        with self.assertRaises(service.Conflict):
            self.vault.restore(dest)
        with closing(sqlite3.connect(self.vault.path)) as db, db:
            db.execute('DELETE FROM generations WHERE seq=2')
        with self.assertRaises(service.Conflict):
            self.vault.restore(self.root/'damaged')
        self.assertFalse((self.root/'damaged').exists())


class ReceiptVaultTests(fixtures.BackupFixture):
    fields = integration.AcceptanceTests.fields
    status = integration.AcceptanceTests.status

    def test_01_restore_without_original_machine(self):
        self.keys.update(audit=secrets.token_urlsafe(32),buyer=secrets.token_urlsafe(32))
        config = json.loads(self.config)
        config['projects']['sample'].update(members=list(self.keys), reviewer='audit', recipient='buyer')
        config['users'] = [dict(id=k,token=v) for k,v in self.keys.items()]
        self.config = json.dumps(config)
        self.wbs.lifecycle.close()
        source = self.wbs.path.parent
        self.wbs = SharedWBS(source,self.config)
        with patch.object(registry,'DATABASE',source/snapshots.SPECS):
            self.register('orders@1')
            self.register('stock@1')
        self.integrate(0, checks=self.checks)
        self.wbs.lifecycle.close()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            vault = service.Vault(root/'store','lab','sample','pc')
            with service.serve(vault) as port:
                authorized = {who:service.Client(port,vault.authorize('pc',who),1) for who in self.keys}
                with tempfile.TemporaryDirectory() as base:
                    seed = Path(base).resolve()
                    snapshots.backup(source,seed,snapshots.plan(source,[],'lab','v1'),'start')
                    authorized['pm'].apply(operation('seed',0),lambda _:None,seed/'00000001')
                # Separate the original DB pair from its original path, within the fixture.
                offline = source/'offline'
                offline.mkdir()
                for name in snapshots.DATABASES:
                    (source/name).rename(offline/name)
                def publish(seq,user,action,**body):
                    def apply(folder):
                        self.wbs = SharedWBS(folder,self.config)
                        try:
                            if action in ('review_release','accept_release'):
                                self.call(user,action,**self.fields(user))
                            else:
                                self.call(user,action,**body)
                        finally:
                            self.wbs.lifecycle.close()
                    op = operation(action,seq,fields=body)
                    result = authorized[user].apply(op,apply)
                    self.assertEqual(result['seq'],seq+1)
                    self.assertEqual(authorized[user].apply(op,self.fail),result)

                publish(1,'pm','assign',item='fresh',revision=0,owner='dev')
                publish(2,'dev','submit',item='fresh',revision=1,proposal='demo')
                publish(3,'qa','approve',item='fresh',revision=2)
                publish(4,'audit','review_release')
                publish(5,'buyer','accept_release')
            self.assertEqual(vault.freeze(1),6)
            self.assertEqual(vault.restore(root/'restored'),6)
            self.wbs = SharedWBS(root/'restored',self.config)
            try:
                self.assertEqual(self.status()['state'],'受領済み')
                rows = self.call('pm','list')['items']
                self.assertEqual(next(r for r in rows if r['item']=='fresh')['state'],'approved')
                self.assertEqual(len(self.status()['history']),2)
            finally:
                self.wbs.lifecycle.close()

    def test_05_scheduled_completion_isolated(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            source = self.wbs.path.parent
            with patch.object(registry,'DATABASE',source/snapshots.SPECS):
                self.register('orders@1')
            self.wbs.lifecycle.close()
            snapshots.backup(source,root/'seed',snapshots.plan(source,[],'lab','v1'),'start')
            vault = service.Vault(root/'store','lab','sample','pc')
            with service.serve(vault) as port:
                client = service.Client(port,vault.authorize('pc','pm'),1)
                client.apply(operation('seed',0),lambda _:None,root/'seed'/'00000001')
                def complete(folder):
                    import time
                    self.wbs = SharedWBS(folder,self.config)
                    try:
                        ticket = self.call('pm','schedule',item='pm',id=self.vm,revision=self.rev,
                                           operation='run',base=self.base,files={**self.base,'extra.txt':'1'},after=[])['ticket']
                        for _ in range(100):
                            status = next(r for r in self.call('pm','queue')['queue'] if r['ticket']==ticket)
                            if status['state']=='success':
                                break
                            time.sleep(.02)
                        self.assertEqual(status['state'],'success')
                        self.assertEqual(vault.read(1)[0]['summary']['counts'][snapshots.WBS]['vm_reports'],2)
                    finally:
                        self.wbs.lifecycle.close()
                client.apply(operation('schedule',1),complete)
                self.assertEqual(vault.read(2)[0]['summary']['counts'][snapshots.WBS]['vm_reports'],3)
