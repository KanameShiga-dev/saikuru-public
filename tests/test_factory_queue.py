from concurrent.futures import ThreadPoolExecutor
import base64
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from team_vm import Lifecycle
import json
import secrets
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import uuid

from team_shared_wbs import SharedWBS


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tokens = {name: secrets.token_urlsafe(32) for name in 'abcdef'}
        project = dict(manager='a', approver='b', members=list(self.tokens))
        self.wbs = SharedWBS(folder.name, json.dumps(dict(
            users=[dict(id=k,token=v) for k,v in self.tokens.items()],
            projects={'one':project,'two':project})))
        self.started = {user: threading.Event() for user in 'acdef'}
        self.release = {user: threading.Event() for user in self.started}
        self.owners = {}
        self.failed = set()
        with patch('team_vm.run_hyperv', return_value='stopped'):
            for who in self.started:
                self.api('a','assign',item=who,owner=who,revision=0)
                self.api(who,'submit',item=who,revision=1,proposal='test')
                self.api('b','approve',item=who,revision=2)
                self.api(who,'sandbox',item=who,revision=3,operation='create',id='')
            for row in self.api('a','list')['items']:
                self.owners[row['sandbox']['id']] = row['owner']
        self.worker = patch('team_vm.execute_job',side_effect=self.run_fixture)
        self.worker.start()

    def tearDown(self):
        self.wbs.lifecycle.close()
        for release in self.release.values():
            release.set()
        self.wait_until(lambda: self.api('a','queue')['slots']['used']==0)
        self.worker.stop()

    def api(self, actor, action, **kwargs):
        kwargs.setdefault('project','one')
        return self.wbs.request('Bearer '+self.tokens[actor],dict(action=action,**kwargs))

    def run_fixture(self, identifier, files, run=None):
        user = self.owners[identifier]
        self.started[user].set()
        if not self.release[user].wait(10):
            raise ValueError('test fixture timed out')
        return 'stopped', dict(run_id=run or uuid.uuid4().hex,exit_code=int(user in self.failed),
                               timeout=False,stdout='',stderr='',artifacts={})

    def submit(self, who, *after):
        key = next(key for key, user in self.owners.items() if user == who)
        return self.api(who,'schedule',item=who,revision=3,id=key,operation='run',
                        files={'main.py':'print(1)'},after=list(after))['ticket']

    def states(self):
        return {r['ticket']: r['state'] for r in self.api('b','queue')['queue']}

    def wait_until(self, condition):
        deadline = time.monotonic()+5
        while not condition():
            if time.monotonic()>deadline:
                self.fail('scheduler did not settle')
            time.sleep(.02)

    def test_five_simultaneous_requests(self):
        gate = threading.Barrier(5, timeout=3)

        def request(actor):
            gate.wait()
            return self.submit(actor)

        with ThreadPoolExecutor(5) as pool:
            tickets = dict(zip(pool.map(request, self.started), self.started))
        first, second, third, fourth, last = sorted(tickets)
        self.assertEqual(self.states(), {first:'running', second:'running',
                                         third:'ready', fourth:'ready', last:'ready'})
        self.api(tickets[last], 'cancel_schedule', ticket=last)
        self.release[tickets[first]].set()
        self.assertTrue(self.started[tickets[third]].wait(2))
        self.assertFalse(self.started[tickets[fourth]].is_set())
        for event in self.release.values():
            event.set()
        self.wait_until(lambda: list(self.states().values()).count('success') == 4)
        self.assertEqual(self.states()[last], 'cancelled')
        self.assertFalse(self.started[tickets[last]].is_set())

    def test_parallel_waits_and_dependencies(self):
        with ThreadPoolExecutor(2) as pool:
            a,c = pool.map(self.submit,'ac')
        self.assertTrue(self.started['a'].wait(2) and self.started['c'].wait(2))
        d = self.submit('d',a,c)
        e = self.submit('e')
        self.assertEqual(self.states(), {a:'running',c:'running',d:'waiting',e:'ready'})
        self.assertEqual(self.api('b','queue')['slots']['used'],2)
        self.assertEqual(self.api('a','queue',project='two')['queue'],[])
        self.release['a'].set()
        self.assertTrue(self.started['e'].wait(2))
        self.assertFalse(self.started['d'].is_set())
        self.release['c'].set()
        self.assertTrue(self.started['d'].wait(2))
        self.release['e'].set()
        self.release['d'].set()
        self.wait_until(lambda: set(self.states().values()) == {'success'})

    def test_owner_cancel_duplicate_and_cascade(self):
        a = self.submit('a')
        c = self.submit('c',a)
        d = self.submit('d',c)
        with self.assertRaises(PermissionError):
            self.submit('c')
        with self.assertRaises(PermissionError):
            self.api('a','cancel_schedule',ticket=c)
        with self.assertRaises(ValueError):
            self.submit('e',1000)
        self.api('c','cancel_schedule',ticket=c)
        self.assertEqual(self.states(), {a:'running',c:'cancelled',d:'cancelled'})
        self.assertFalse(self.started['d'].is_set())
        self.assertFalse(self.wbs.lifecycle.pending)

    def test_failure_blocks_following(self):
        self.failed.add('a')
        a = self.submit('a')
        c = self.submit('c',a)
        self.release['a'].set()
        self.wait_until(lambda: self.states()=={a:'failed',c:'cancelled'})
        self.assertFalse(self.started['c'].is_set())
        self.assertTrue(self.submit('c') > c)

    def test_pause_resume_and_changed_input(self):
        first = self.submit('a')
        ticket = self.submit('c',first)
        with self.assertRaises(PermissionError):
            self.api('a','pause_schedule',ticket=ticket)
        self.api('c','pause_schedule',ticket=ticket)
        self.release['a'].set()
        self.wait_until(lambda: self.states()[first]=='success')
        self.assertEqual(self.states()[ticket],'paused')
        with self.assertRaises(ValueError):
            self.api('c','resume_schedule',ticket=ticket,files={'main.py':'print(2)'})
        self.assertFalse(self.started['c'].is_set())
        self.api('c','resume_schedule',ticket=ticket,files={'main.py':'print(1)'})
        with self.assertRaises(PermissionError):
            self.api('c','resume_schedule',ticket=ticket,files={'main.py':'print(1)'})
        self.assertTrue(self.started['c'].wait(2))

    def test_restart_recover_once_and_continue(self):
        first = self.submit('a')
        self.assertTrue(self.started['a'].wait(2))
        child = self.submit('c',first)
        self.wbs.lifecycle.close()
        self.wbs.lifecycle = Lifecycle(self.wbs.path)
        self.assertEqual(self.states(),{first:'recover',child:'paused'})
        self.api('c','resume_schedule',ticket=child,files={'main.py':'print(1)'})
        self.assertEqual(self.states()[child],'waiting')
        self.submit('d')
        self.assertTrue(self.started['d'].wait(2))
        self.release['d'].set()
        identifier = next(k for k,v in self.owners.items() if v=='a')
        with self.assertRaises(PermissionError):
            self.api('a','recover_schedule',ticket=first)
        with patch('team_vm.run_hyperv',return_value='stopped'):
            self.api('a','sandbox',operation='status',id=identifier,item='a',revision=3)
        with self.assertRaises(PermissionError):
            self.submit('a')
        with self.assertRaises(PermissionError):
            self.api('c','recover_schedule',ticket=first)
        run = next(r['run_id'] for r in self.api('a','queue')['queue'] if r['ticket']==first)
        root = Path(self.wbs.path).parent.resolve()
        folder = root / ('Saikuru-WBS-'+identifier)
        folder.mkdir()
        disk = folder/'guest.vhdx'
        with patch('team_vm.assets.LAB',root):
            disk.write_bytes(b'unrelated')
            with self.assertRaises(ValueError):
                self.api('a','recover_schedule',ticket=first)
            self.assertFalse(self.started['c'].is_set())
            data = json.dumps(dict(exit_code=0,timeout=False,stdout='ok',stderr='',artifacts={})).encode()
            digest = hashlib.sha256(data).hexdigest()
            disk.write_bytes(f'SKOUT|{run}|{digest}|0|1|'.encode()+base64.b64encode(data)+b'|END')
            def recover(_):
                try:
                    self.api('a','recover_schedule',ticket=first)
                    return True
                except PermissionError:
                    return False
            with ThreadPoolExecutor(2) as pool:
                self.assertEqual(sum(pool.map(recover,range(2))),1)
        self.assertTrue(self.started['c'].wait(2))
        self.release['a'].set()
        self.release['c'].set()
        self.wait_until(lambda: set(self.states().values())=={'success'})
        with closing(sqlite3.connect(self.wbs.path)) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM vm_reports WHERE run_id=?',(run,)).fetchone()[0],1)
        self.wbs.lifecycle = Lifecycle(self.wbs.path)
        self.assertEqual(self.states()[first],'success')

    def test_retransmission_after_completion_and_restart(self):
        key = next(k for k,v in self.owners.items() if v=='a')
        body = dict(item='a',revision=3,id=key,operation='run',files={'main.py':'print(1)'},
                    request_id=uuid.uuid4().hex,after=[])
        first = self.api('a','schedule',**body)
        self.assertEqual(self.api('a','schedule',**body),first)
        self.release['a'].set()
        self.wait_until(lambda: self.states()[first['ticket']]=='success')
        self.wbs.lifecycle.close()
        self.wbs.lifecycle = Lifecycle(self.wbs.path)
        self.assertEqual(self.api('a','schedule',**body),first)
        body['files'] = {'main.py':'print(2)'}
        with self.assertRaises(ValueError):
            self.api('a','schedule',**body)
        self.assertEqual(len(self.states()),1)

    def change(self, who, files, **extra):
        key = next(k for k,v in self.owners.items() if v==who)
        return self.api(who,'schedule',item=who,revision=3,id=key,operation='run',
                        files=files,after=[],**extra)['ticket']

    def test_three_conflicts_only_block_related_jobs(self):
        base = {'main.py':'print(1)', 'shared.txt':'old'}
        first = self.change('a',dict(base, **{'shared.txt':'alpha',
            'orders.py':"@app.get('/orders/{id}')\ndef read(): return 'UPDATE Stock SET qty=1'"}),base=base)
        file_job = self.change('c',dict(base, **{'shared.txt':'beta'}),base=base)
        api_job = self.change('d',dict(base, **{'route.py':"@router.post('/orders/{number}/')\ndef edit(): pass"}),base=base)
        db_job = self.change('e',dict(base, **{'db.py':"sql='INSERT INTO stock VALUES (1)'"}),base=base)
        independent = self.change('f',dict(base, **{'other.txt':'own'}),base=base)
        self.assertTrue(self.started['f'].wait(2))
        self.assertEqual(self.states(),{first:'running',file_job:'conflict',api_job:'conflict',
                                        db_job:'conflict',independent:'running'})
        rows = {r['ticket']:r for r in self.api('b','queue')['queue']}
        for ticket,target in [(file_job,'ファイル shared.txt'),(api_job,'API /orders/{}'),(db_job,'DB stock')]:
            self.assertEqual(rows[ticket]['conflicts'],[f'#{first} {target}'])
        self.assertEqual(rows[independent]['changes'],['ファイル other.txt'])
        self.assertNotIn('alpha',json.dumps(rows))
        self.api('d','pause_schedule',ticket=api_job)
        self.api('e','cancel_schedule',ticket=db_job)
        self.release['a'].set()
        self.assertTrue(self.started['c'].wait(2))
        self.assertFalse(self.started['e'].is_set())
        self.assertEqual(self.states()[api_job],'paused')
        self.assertTrue(next(r for r in self.api('b','queue')['queue'] if r['ticket']==file_job)['conflicts'])

    def test_manual_claim_and_snapshot(self):
        files = {'main.py':'print(1)'}
        self.change('a',files,apis=['/stock/{sku}'],tables=['Inventory'])
        second = self.change('c',files,apis=['/stock/:id'],tables=['inventory'])
        files['main.py']='print(2)'
        self.assertEqual(self.states()[second],'conflict')
        self.assertEqual(self.wbs.lifecycle.pending[second][2]['main.py'],'print(1)')
        with self.assertRaises(ValueError):
            self.change('d',files,tables=['a; b'])
        with self.assertRaises(ValueError):
            self.change('d',files,base={'../main.py':''})
        self.release['a'].set()
        self.assertTrue(self.started['c'].wait(2))

    def test_same_base_completed_change_is_visible_for_review(self):
        base = {'main.py':'print(0)'}
        first = self.change('a',{'main.py':'print(1)'},base=base)
        self.release['a'].set()
        self.wait_until(lambda: self.states()[first]=='success')
        second = self.change('c',{'main.py':'print(2)'},base=base)
        row = self.api('b','queue')['queue'][0]
        self.assertEqual(row['ticket'],second)
        self.assertEqual(row['state'],'running')
        self.assertEqual(row['conflicts'],[f'#{first} ファイル main.py'])
