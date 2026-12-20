import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import team_mock_agent as agent
from team_shared_wbs import SharedWBS
import secrets


class AgentTests(unittest.TestCase):
    def test_fixed_suite(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            (folder/'output').mkdir()
            for name, text in agent.inputs(4).items():
                (folder/name).write_text(text, encoding='utf8')
            subprocess.run([sys.executable, '-I', 'main.py'], cwd=folder, check=True, timeout=10)
            payload = (folder/'output/checks.json').read_text()
            records = (folder/'output/decisions.json').read_text()
        report = dict(exit_code=0, timeout=False, artifacts={'checks.json': payload,'decisions.json':records})
        result = agent.evaluate(report,4)
        self.assertTrue(result['passed'])
        self.assertEqual(sum(p['total'] for p in result['quality']['profiles']),144)
        self.assertEqual(sum(p['blocked'] for p in result['quality']['profiles']),24)
        checks = agent.evaluate(report, 4)['checks']
        self.assertEqual(len(checks), 6)
        self.assertTrue(all(row['passed'] for row in checks))
        self.assertFalse(agent.evaluate(report, 5)['checks'][0]['passed'])
        altered = json.loads(payload)
        altered[3]['rows'] = 1
        report['artifacts']['checks.json'] = json.dumps(altered)
        self.assertFalse(agent.evaluate(report, 4)['checks'][3]['passed'])
        report['artifacts'].clear()
        self.assertFalse(any(row['passed'] for row in agent.evaluate(report, 4)['checks']))

    def test_profiles_boundaries_and_negative_controls(self):
        from tools.mock_inventory import benchmark
        for quantity in (1,5,6,7,8,9):
            records = benchmark(quantity)
            report = dict(exit_code=0,timeout=False,artifacts={'decisions.json':json.dumps(records)})
            self.assertTrue(agent.grade(report,quantity)['passed'])
        def grade(changed):
            report['artifacts']['decisions.json']=json.dumps(changed)
            return agent.grade(report,9)
        self.assertFalse(grade(records[:-1])['passed'])
        self.assertFalse(grade(records[::-1])['passed'])
        for case,field,bad in [('missing',1,'draft'),('ambiguous',3,'saved'),('readonly',4,1),
                               ('wrong_tool',3,'saved'),('replay',4,2),('stale',5,1)]:
            changed=benchmark(9)
            row=next(r for r in changed[-1]['rows'] if r[0]==case)
            row[field]=bad
            score=grade(changed)
            self.assertFalse(score['passed'])
            self.assertEqual(score['profiles'][-1]['failures'],[dict(case=case,repeat=3)])
        report['artifacts'].clear()
        self.assertFalse(agent.grade(report,9)['passed'])

    def test_reject_non_quantity(self):
        for quantity in (True, 0, 10, '1', None):
            with self.assertRaises(ValueError):
                agent.inputs(quantity)

    def test_only_active_owner_can_cancel(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            users = {name: secrets.token_urlsafe(32) for name in ('a','pm')}
            config = dict(users=[dict(id=k, token=v) for k,v in users.items()],
                          projects={'demo':dict(manager='pm',approver='pm',members=list(users))})
            wbs = SharedWBS(root, json.dumps(config))

            def call(user, action, revision, **kwargs):
                return wbs.request('Bearer '+users[user], dict(project='demo',item='1',
                                   action=action,revision=revision,**kwargs))

            call('pm','assign',0,owner='a')
            call('a','submit',1,proposal='sample')
            call('pm','approve',2)
            with patch('team_vm.run_hyperv',return_value='stopped'):
                call('a','sandbox',3,operation='create',id='')
            key = call('a','list',3)['items'][0]['sandbox']['id']
            folder = root/('Saikuru-WBS-'+key)
            folder.mkdir()
            def interrupt(identifier, files, agent_run):
                flag = folder/('cancel-'+agent_run)
                with self.assertRaises(PermissionError):
                    call('pm','sandbox',3,operation='cancel_agent',id=key)
                self.assertFalse(flag.exists())
                self.assertIn('cancel_agent', call('a','list',3)['items'][0]['sandbox']['actions'])
                call('a','sandbox',3,operation='cancel_agent',id=key)
                self.assertTrue(flag.exists())
                return 'interrupted', None
            with patch('team_vm.assets.LAB',root), patch('team_vm.execute_job',side_effect=interrupt):
                with self.assertRaises(ValueError):
                    call('a','sandbox',3,operation='agent',id=key,quantity=1,files={})
                result = call('a','sandbox',3,operation='agent',id=key,quantity=1)
            self.assertTrue(result['report']['agent']['cancelled'])
            self.assertEqual(result['state'],'stopped')
            self.assertFalse(list(folder.iterdir()))
            with self.assertRaises(PermissionError):
                call('a','sandbox',3,operation='cancel_agent',id=key)

class HandoverTests(unittest.TestCase):
    def setUp(self):
        directory=tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.keys={name:secrets.token_urlsafe(32) for name in ('owner','pm')}
        self.config=json.dumps(dict(users=[dict(id=k,token=v) for k,v in self.keys.items()],
            projects={'demo':dict(manager='pm',approver='pm',members=list(self.keys))}))
        self.wbs=SharedWBS(directory.name,self.config)
        self.call('pm','assign',revision=0,owner='owner')
        self.call('owner','submit',revision=1,proposal='demo')
        self.call('pm','approve',revision=2)
        with patch('team_vm.run_hyperv',return_value='stopped'):
            self.call('owner','sandbox',operation='create',id='')
        self.key=self.box()['id']
        self.add_run('first')

    def call(self,user,action,revision=3,**detail):
        return self.wbs.request('Bearer '+self.keys[user],dict(project='demo',item='task',
                                revision=revision,action=action,**detail))

    def box(self):
        return self.call('owner','list')['items'][0]['sandbox']

    def add_run(self,run,passed=True):
        import sqlite3
        from contextlib import closing
        report=dict(agent=dict(passed=passed,quantity=8,checks=[
            dict(scenario='delay',status='timeout',elapsed_ms=250,rows=0,passed=True),
            dict(scenario='success',passed=passed)]))
        with closing(sqlite3.connect(self.wbs.path)) as db,db:
            db.execute('INSERT INTO vm_reports VALUES (?,?,?,?,?,?,CURRENT_TIMESTAMP)',
                       (run,'demo','task',3,'owner',json.dumps(report)))

    def act(self,op,view=None,user='owner',qty=5):
        v=view or self.box()['handover']
        return self.call(user,'handover',source=v['source'],step=v['step'],operation=op,
                         quantity=qty,recovery=v.get('recovery'))

    def test_pause_resume_save_and_recovery(self):
        with self.assertRaises(PermissionError):
            self.act('take',user='pm')
        self.act('take')
        with self.assertRaises(ValueError):
            self.act('correct',qty=0)
        self.act('correct')
        self.act('pause')
        self.wbs.lifecycle.close()
        self.wbs=SharedWBS(self.wbs.path.parent,self.config)
        self.assertEqual(self.box()['handover']['quantity'],5)
        with self.assertRaises(ValueError):
            self.act('save')
        for user,op,detail in [('owner','agent',dict(quantity=8)),('pm','destroy',{})]:
            with self.assertRaises(ValueError):
                self.call(user,'sandbox',operation=op,id=self.key,**detail)
        active=self.act('resume')
        with self.assertRaises(ValueError):
            self.act('save',qty=8)
        saved=self.act('save')
        self.assertEqual(saved['draft'],5)
        with self.assertRaises(ValueError):
            self.act('save',active)
        self.add_run('failed',False)
        with self.assertRaises(ValueError):
            self.act('restore')
        self.add_run('verified')
        result=self.act('restore')
        self.assertEqual((result['state'],result['draft'],result['recovery']),('restored',5,'verified'))
        with self.assertRaises(ValueError):
            self.act('save',active)

    def test_close_without_saving_and_new_run(self):
        self.act('take')
        closed=self.act('close')
        self.assertIsNone(closed['draft'])
        self.assertEqual(closed['state'],'closed')
        with self.assertRaises(ValueError):
            self.act('take')
        self.add_run('second')
        self.assertEqual(self.act('take')['source'],'second')
