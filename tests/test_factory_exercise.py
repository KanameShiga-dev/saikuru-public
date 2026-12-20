"""Fictional clock and users, real local WBS, receipt, freeze and restore."""
import json
from contextlib import closing
import secrets
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_factory_vault as fixtures
from team_factory_exercise import Exercise
from team_factory_restore import reference,restore
from team_factory_vault import Vault,Client,Conflict,serve
from team_shared_wbs import SharedWBS
import team_factory_backup as backup
import team_spec_registry as registry


def exercise():
    return Exercise('lab-v1','ops','deputy',('pm','dev'))


class ExerciseTests(unittest.TestCase):
    def setUp(self):
        self.runbook=exercise()
        self.runbook.stop(0,'利用不能')
        self.runbook.stop(60,'受付停止')
        for t in (300,1200,2100,3000):
            self.runbook.report(t,'ops')
        self.metrics=dict(finish=3600,saved_loss=0,duplicates=0,losses={'pm':600,'dev':900})

    def prepare(self):
        c=self.lab=fixtures.ReceiptVaultTests()
        self.addCleanup(c.doCleanups)
        c.setUp()
        c.keys.update(audit=secrets.token_urlsafe(32),buyer=secrets.token_urlsafe(32))
        cfg=json.loads(c.config)
        cfg['projects']['sample'].update(members=list(c.keys),reviewer='audit',recipient='buyer')
        cfg['users']=[dict(id=k,token=v) for k,v in c.keys.items()]
        c.config=json.dumps(cfg)
        c.wbs.lifecycle.close()
        source=c.wbs.path.parent
        c.wbs=SharedWBS(source,c.config)
        with patch.object(registry,'DATABASE',source/backup.SPECS):
            c.register('orders@1')
            c.register('stock@1')
        c.integrate(0,checks=c.checks)
        c.wbs.lifecycle.close()
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=self.root=Path(tmp.name).resolve()
        self.vault=Vault(root/'store','lab','sample','board')
        http=serve(self.vault)
        self.port=http.__enter__()
        self.addCleanup(http.__exit__,None,None,None)
        self.users={u:Client(self.port,self.vault.authorize('board',u),1) for u in c.keys}
        backup.backup(source,root/'seed',backup.plan(source,[],'lab','v1'),'start')
        seed=root/'seed'/'00000001'
        self.users['pm'].apply(fixtures.operation('seed',0),lambda _:None,seed)
        for n in backup.DATABASES:
            (source/n).rename(source/(n+'.offline'))
        def change(user,action,fields):
            def mutate(folder):
                c.wbs=SharedWBS(folder,c.config)
                try:
                    if action in ('review_release','accept_release'):
                        fields.update(c.fields(user))
                    c.call(user,action,**fields)
                finally:
                    c.wbs.lifecycle.close()
            return mutate
        for i,(user,action,fields) in enumerate([
                ('pm','assign',dict(item='new',revision=0,owner='dev')),
                ('dev','submit',dict(item='new',revision=1,proposal='demo')),
                ('qa','approve',dict(item='new',revision=2)),
                ('audit','review_release',{})],1):
            self.users[user].apply(fixtures.operation(action,i),change(user,action,fields))
        buyer=self.users['buyer']
        send=buyer.send
        def lose(action,body):
            reply=send(action,body)
            return dict(state='checking') if action=='commit' else reply
        with patch.object(buyer,'send',side_effect=lose):
            response=buyer.apply(fixtures.operation('accept_release',5),change('buyer','accept_release',{}))
        self.assertEqual(response['state'],'checking')
        self.ref=reference(self.vault,6)
        self.before_freeze()
        self.vault.freeze(1)
        self.result=restore(self.vault.path,{1:seed},self.ref,root/'isolated')
        self.folder=root/'isolated'/'00000006'
        self.args=dict(reviewer='quality',manager='chief',stopped=True,results=True,
                       times=[2300,2600,2750,3150,3450,3600],device='new',probe=self.probe)

    def before_freeze(self):
        pass

    def probe(self,device,epoch,end):
        client=Client(self.port,self.vault.authorize(device,'pm'),epoch)
        def register(folder):
            board=SharedWBS(folder,self.lab.config)
            try:
                board.request('Bearer '+self.lab.keys['pm'],dict(project='sample',action='assign',
                              item='probe',owner='dev',revision=0))
            finally:board.lifecycle.close()
        op=fixtures.operation('resume_probe',end)
        result=client.apply(op,register)
        self.assertEqual(result,client.apply(op,self.fail))
        _,files=self.vault.read(end+1)
        with closing(sqlite3.connect(':memory:')) as db:
            db.deserialize(files[backup.WBS])
            self.assertEqual(db.execute("SELECT count(*) FROM revisions WHERE item='probe'").fetchone()[0],1)
            for table,key in [('release_decisions','decisions'),('vm_reports','reports')]:
                self.assertEqual(db.execute('SELECT count(*) FROM '+table).fetchone()[0],self.result[key])
        return result['seq']

    def resume(self,**kw):
        self.runbook.resume(self.vault,self.folder,self.ref,self.result,**(self.args|kw))

    def test_01_full(self):
        self.prepare()
        self.assertEqual(self.result['decisions'],2)
        self.resume()
        self.assertEqual(self.runbook.evaluate(**self.metrics)['result'],'達成')

    def test_02_limits(self):
        for change in [dict(finish=3601),dict(saved_loss=1),dict(losses={'pm':0,'dev':901}),dict(duplicates=1)]:
            self.assertEqual(self.runbook.evaluate(**(self.metrics|change))['result'],'未達')

    def test_03_missing(self):
        self.prepare()
        for change in [dict(manager=None),dict(reviewer='chief')]:
            with self.assertRaises(Conflict):self.resume(**change)
        self.assertEqual(self.runbook.evaluate(**self.metrics)['result'],'保留')
        self.runbook.failures.clear()
        with self.assertRaises(Conflict):self.resume()
        self.assertEqual(self.runbook.evaluate(**self.metrics)['result'],'保留')
        self.assertEqual(self.runbook.evaluate(**(self.metrics|dict(saved_loss=1)))['result'],'未達')

    def test_04_plan(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'plan.jsonl'
            for kind in ['初回','変更後','四半期','再試験']:
                self.runbook.record(path,kind,self.runbook.evaluate(**self.metrics),
                    evidence='lab',correction='再照合',next_date='2027-03-18')
            self.assertEqual(len(path.read_text(encoding='utf8').splitlines()),4)

    def test_05_retry(self):
        self.prepare()
        self.resume()
        with self.assertRaises(Conflict):
            self.users['pm'].apply(fixtures.operation('late',7),self.fail)
        buyer=Client(self.port,self.vault.authorize('new','buyer'),2)
        result=buyer.apply(fixtures.operation('accept_release',5),self.fail)
        self.assertEqual(result['seq'],6)
        self.assertEqual(self.runbook.start,0)

    def test_06_handover(self):
        self.prepare()
        self.runbook.messages.clear()
        self.runbook.stop(180,'保管先停止・代行')
        for t in (300,1200,2100,3000):
            self.runbook.report(t,'deputy')
        with patch.object(self.vault,'transaction',side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):self.resume()
        self.assertFalse(self.runbook.steps)
        self.resume(times=[2300,2600,2750,3150,3450,3601])
        self.assertEqual(self.runbook.evaluate(**(self.metrics|dict(finish=3601)))['result'],'未達')

    def test_07_unknown(self):
        self.prepare()
        with patch('team_vm.run_hyperv') as vm:
            for flag in ('stopped','results'):
                with self.assertRaises(Conflict):self.resume(**{flag:False})
            with self.assertRaises(Conflict):
                self.users['pm'].apply(fixtures.operation('old',6),self.fail)
            self.resume()
            vm.assert_not_called()

    def test_refreeze(self):
        self.prepare()
        with self.assertRaises(Conflict):self.resume(probe=lambda *args:6)
        with self.vault.transaction() as (_,h):
            self.assertTrue(h['frozen'])
