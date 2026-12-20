"""Synthetic release tests. Guest execution is replaced at the VM boundary."""
from contextlib import closing
import json
import secrets
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid

from team_shared_wbs import SharedWBS
from team_vm_queue import fingerprint


class IntegrationFixture(unittest.TestCase):
    linked = False

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.keys = {k:secrets.token_urlsafe(32) for k in ('pm','dev','qa')}
        policy = dict(manager='pm',approver='qa',members=list(self.keys),specs=['orders','stock'])
        self.rev = 4 if self.linked else 3
        self.config = json.dumps(dict(users=[dict(id=k,token=t) for k,t in self.keys.items()],
                                      projects={'sample':policy,'other':policy}))
        self.wbs = SharedWBS(folder.name,self.config)
        self.base = {'main.py':'print(1)','a.txt':'0','b.txt':'0'}
        self.parts = []
        self.output = 'OK'
        worker = patch('team_vm.execute_job',side_effect=self.execute)
        self.worker = worker.start()
        self.addCleanup(worker.stop)
        with patch('team_vm.run_hyperv',return_value='stopped'):
            for owner,name in [('pm','a.txt'),('dev','b.txt')]:
                self.call('pm','assign',item=owner,revision=0,owner=owner)
                self.call(owner,'submit',item=owner,revision=1,proposal='test')
                if self.linked:
                    self.call('pm','link',item=owner,revision=2,specs=['orders@1' if owner=='pm' else 'stock@1'])
                self.call('qa','approve',item=owner,revision=self.rev-1)
                self.call(owner,'sandbox',operation='create',item=owner,revision=self.rev,id='')
                vm = next(r['sandbox']['id'] for r in self.call(owner,'list')['items'] if r['item']==owner)
                if owner=='pm':
                    self.vm = vm
                files = dict(self.base,**{name:'1'})
                ticket = self.call(owner,'schedule',item=owner,id=vm,revision=self.rev,operation='run',
                                   base=self.base,files=files,after=[])['ticket']
                self.parts.append(dict(ticket=ticket,files=files))
        for _ in range(100):
            if all(r['state']=='success' for r in self.call('pm','queue')['queue']):
                break
            time.sleep(.02)
        else:
            self.fail('reservations did not finish')

    def execute(self, identifier, files, run=None):
        return 'stopped',dict(run_id=run or uuid.uuid4().hex,exit_code=0,timeout=False,
                              input_sha256=fingerprint(files),stdout=self.output+'\n',stderr='',artifacts={})

    def call(self,user,action,**data):
        data.setdefault('project','sample')
        return self.wbs.request('Bearer '+self.keys[user],dict(action=action,**data))

    def integrate(self,seq,**changes):
        args = dict(seq=seq,parts=self.parts,base=self.base,item='pm',revision=self.rev,id=self.vm,
                    data=[{'qty':4,'name':'demo'}],expected='OK')
        args.update(changes)
        return self.call('pm','integrate',**args)

    def files(self,seq):
        return self.call('pm','release_files',seq=seq)['files']


class IntegrationTests(IntegrationFixture):
    def test_migration_failure_restart_and_rollback(self):
        self.integrate(0,parts=self.parts[:1])
        initial = self.files(1)
        self.assertEqual(initial['b.txt'],'0')
        self.assertEqual(self.integrate(1,rename={'qty':'count'})['active'],2)
        merged = self.files(2)
        self.assertEqual((merged['a.txt'],merged['b.txt']),('1','1'))
        self.assertEqual(json.loads(merged['state.json']),[{'count':4,'name':'demo'}])
        self.output = 'unexpected'
        self.assertEqual(self.integrate(2,rename={'count':'new'})['active'],2)
        self.assertEqual(self.files(3),merged)
        self.wbs.lifecycle.close()
        self.wbs = SharedWBS(self.wbs.path.parent,self.config)
        self.assertEqual(self.call('pm','rollback',seq=3)['active'],1)
        self.assertEqual(self.files(4),initial)
        with self.assertRaises(ValueError):
            self.call('pm','rollback',seq=3)

    def test_reject_overwrite_wrong_version_permissions(self):
        with self.assertRaises(PermissionError):
            self.call('dev','integrate',seq=0)
        with self.assertRaises(PermissionError):
            self.call('dev','release_files',seq=0)
        self.assertIsNone(self.call('dev','list')['integration'])
        with self.assertRaises(ValueError):
            self.integrate(0,project='other')
        with self.assertRaises(ValueError):
            self.integrate(0,rename={'qty':'name'})
        with self.assertRaises(ValueError):
            self.integrate(0,parts=[dict(self.parts[0],files=self.base)])
        self.assertEqual(self.worker.call_count,2)

    def test_bad_snapshot(self):
        self.integrate(0,parts=self.parts[:1])
        with closing(sqlite3.connect(self.wbs.path)) as db,db:
            db.execute("UPDATE integration_versions SET bundle='{}' WHERE version=1")
        with self.assertRaisesRegex(ValueError,'整合性'):
            self.integrate(1)
        with self.assertRaises(ValueError):
            self.files(1)

    def test_conflicting_changes_do_not_run(self):
        vm = next(r['sandbox']['id'] for r in self.call('dev','list')['items'] if r['item']=='dev')
        files = dict(self.base,**{'a.txt':'2'})
        ticket = self.call('dev','schedule',item='dev',id=vm,revision=self.rev,operation='run',
                           base=self.base,files=files,after=[])['ticket']
        for _ in range(100):
            if self.call('dev','queue')['queue'][0]['state']=='success':
                break
            time.sleep(.02)
        with self.assertRaisesRegex(ValueError,'異なる変更'):
            self.integrate(0,parts=[self.parts[0],dict(ticket=ticket,files=files)])
        self.assertEqual(self.worker.call_count,3)

    def test_timeout_exit_code_and_wrong_input(self):
        self.integrate(0)
        for seq,change in enumerate([dict(timeout=True),dict(exit_code=1),dict(input_sha256='wrong')],1):
            def failed(identifier,files,run=None):
                state,report = self.execute(identifier,files,run)
                report.update(change)
                return state,report
            with patch('team_vm.execute_job',side_effect=failed):
                self.assertEqual(self.integrate(seq)['active'],1)

class ScenarioTests(IntegrationFixture):
    linked = True
    checks = [dict(file='orders.json',key='id',expected=[{'id':'A','qty':2}]),
              dict(file='stock.json',key='id',expected=[{'id':'A','remaining':8}])]

    def execute(self,identifier,files,run=None):
        state,report = super().execute(identifier,files,run)
        report['artifacts'] = {c['file']:json.dumps(c['expected']) for c in self.checks}
        report['artifacts'].update(getattr(self,'override',{}))
        return state,report

    def test_duplicate_blocks_release_after_restart(self):
        with self.assertRaises(ValueError):
            self.integrate(0)
        first = self.integrate(0,checks=self.checks)
        self.assertEqual(first['active'],1)
        initial = self.files(1)
        self.wbs.lifecycle.close()
        self.wbs = SharedWBS(self.wbs.path.parent,self.config)
        self.override = {'orders.json':json.dumps(self.checks[0]['expected']*2)}
        head = self.integrate(1,rename={'qty':'new'})
        evidence = head['history'][0]['scenario']
        self.assertEqual(evidence['specs'],['orders@1','stock@1'])
        self.assertEqual(evidence['results'][0]['reason'],'二重登録')
        self.assertTrue(evidence['results'][1]['passed'])
        self.assertEqual(self.files(2),initial)
        with self.assertRaises(ValueError):
            self.integrate(2,checks=self.checks)

    def test_missing_wrong_malformed_and_repaired(self):
        for seq,stock in enumerate(['[]','not json','[{"id":"A","remaining":7}]','[{"id":"B"}]']):
            self.override = {'stock.json':stock}
            head = self.integrate(seq,checks=self.checks)
            self.assertEqual(head['active'],0)
        self.override = {}
        self.assertEqual(self.integrate(4,checks=self.checks)['active'],5)

    def test_reject_bad_expectations_before_vm(self):
        for check in [dict(file='../a.json',key='id',expected=[]),
                      dict(file='a.json',key='id',expected=[{'id':1},{'id':1}])]:
            with self.assertRaises(ValueError):
                self.integrate(0,checks=[check])
        self.assertEqual(self.worker.call_count,2)

    def test_independent_rows_and_absent_artifacts(self):
        from team_scenarios import evaluate
        rows = [{'id':1,'qty':2},{'id':2,'qty':1}]
        plan = dict(specs=['orders@1','stock@1'],checks=[dict(file='a.json',key='id',expected=rows)])
        def result(data):
            return evaluate(plan,data)['results'][0]
        self.assertTrue(result({'a.json':json.dumps(rows[::-1])})['passed'])
        self.assertFalse(result({})['passed'])
        self.assertFalse(result({'a.json':'[{"id":true,"qty":2},{"id":2,"qty":1}]'})['passed'])
        self.assertFalse(result({'a.json':json.dumps(rows+[{'id':3}])})['passed'])
        self.assertFalse(result({'a.json':json.dumps(rows[1:])})['passed'])

class AcceptanceTests(IntegrationFixture):
    linked = True
    module = bytes.fromhex('0061736d01000000 01070160027f7f017f 03020100 0707010372756e0000 0a09010700200020016a0b')
    checks = ScenarioTests.checks

    def execute(self,identifier,files,run=None):
        state,report = super().execute(identifier,files,run)
        report['artifacts'] = {r['file']:json.dumps(r['expected']) for r in self.checks}
        return state,report

    def setUp(self):
        import team_spec_registry as registry
        super().setUp()
        self.keys.update({name:secrets.token_urlsafe(32) for name in ['audit','buyer']})
        config = json.loads(self.config)
        config['users'] = [dict(id=k,token=v) for k,v in self.keys.items()]
        config['projects']['sample'].update(members=list(self.keys),reviewer='audit',recipient='buyer')
        self.config = json.dumps(config)
        self.wbs.lifecycle.close()
        self.wbs = SharedWBS(self.wbs.path.parent,self.config)
        location = patch.object(registry,'DATABASE',self.wbs.path.with_name('sandbox-specs.sqlite3'))
        location.start()
        self.addCleanup(location.stop)
        self.integrate(0,checks=self.checks)

    def register(self,spec,expected=3):
        import team_spec_registry as registry
        plan = dict(spec=spec,kind='app',required=['total'],cases=[dict(criterion='total',inputs=[1,2],expected=expected)])
        with patch('sys.stdin.isatty',return_value=True),patch('builtins.print'),patch('builtins.input',return_value=spec):
            registry.register(plan)
        registry.approved_review(self.module,plan)
        return plan

    def ready(self):
        self.register('orders@1')
        self.register('stock@1')

    def status(self,user='audit'):
        return self.call(user,'list')['acceptance']

    def fields(self,user='audit'):
        v=self.status(user)
        return dict(note='checked',confirmed=[s['spec'] for s in v['specs']],
                    version=v['version'],latest=v['latest'],evidence=v['evidence'])

    def test_hold_when_missing_failed_or_old(self):
        self.assertEqual(self.status()['state'],'保留')
        self.register('orders@1')
        self.register('stock@1',expected=4)
        self.assertFalse(self.status()['can_review'])
        with self.assertRaises(PermissionError):
            self.call('audit','review_release',**self.fields())
        self.register('stock@2')
        self.assertIn('stock@1',str(self.status()['problems']))

    def test_two_people_and_atomic_receipt(self):
        from concurrent.futures import ThreadPoolExecutor
        self.ready()
        fields = self.fields()
        self.assertTrue(self.status()['can_review'])
        for who,action in [('pm','review_release'),('dev','review_release'),('buyer','accept_release')]:
            with self.assertRaises(PermissionError):
                self.call(who,action,**fields)
        with self.assertRaises(PermissionError):
            self.call('audit','review_release',project='other',**fields)
        with self.assertRaises(ValueError):
            self.call('audit','review_release',**dict(fields,confirmed=['orders@1']))
        self.call('audit','return_release',**fields)
        self.assertEqual(self.status()['state'],'保留')
        self.call('audit','review_release',**self.fields())
        self.assertEqual(self.status()['state'],'受領待ち')
        receipt = self.fields('buyer')
        def accept(_):
            try:
                self.call('buyer','accept_release',**receipt)
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(accept,range(2))),1)
        self.wbs.lifecycle.close()
        self.wbs = SharedWBS(self.wbs.path.parent,self.config)
        self.assertEqual(self.status()['state'],'受領済み')
        self.assertNotIn('note',self.status('dev')['history'][0])
        self.integrate(1)
        view=self.status()
        self.assertEqual(view['state'],'独立レビュー待ち')
        self.assertFalse(view['history'][0]['current'])
        self.call('pm','rollback',seq=2)
        self.assertEqual(self.status()['state'],'独立レビュー待ち')

    def test_evidence_changed_during_review(self):
        self.ready()
        self.call('audit','review_release',**self.fields())
        receipt=self.fields('buyer')
        self.register('stock@2')
        with self.assertRaises(ValueError):
            self.call('buyer','accept_release',**receipt)
        self.assertEqual(self.status()['state'],'保留')

    def test_role_conflict_or_modified_release(self):
        self.ready()
        policy=self.wbs.projects['sample']
        for role in ['dev','buyer','pm']:
            policy['reviewer']=role
            self.assertEqual(self.status()['state'],'保留')
        policy['reviewer']='audit'
        with closing(sqlite3.connect(self.wbs.path)) as db,db:
            db.execute("UPDATE integration_versions SET bundle='{}'")
        self.assertEqual(self.status()['state'],'保留')

    def test_missing_case_and_missing_run_hold(self):
        self.ready()
        with closing(sqlite3.connect(self.wbs.path.with_name('sandbox-specs.sqlite3'))) as db,db:
            report = json.loads(db.execute('SELECT report FROM reviews WHERE id=1').fetchone()[0])
            report['criteria'][0]['results']=[]
            db.execute('UPDATE reviews SET report=? WHERE id=1',(json.dumps(report),))
        self.assertFalse(self.status()['can_review'])
        with closing(sqlite3.connect(self.wbs.path)) as db,db:
            db.execute('DELETE FROM vm_reports WHERE run_id IN (SELECT run FROM integration_versions)')
        self.assertIn('実行証跡',str(self.status()['problems']))

    def test_rejected_candidate_preserves_review(self):
        self.ready()
        self.call('audit','review_release',**self.fields())
        self.output = 'failed'
        self.integrate(1)
        self.assertTrue(self.status('buyer')['can_accept'])
