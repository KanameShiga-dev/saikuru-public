from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import secrets
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest

from server import Handler
from team_shared_wbs import SharedWBS
import team_spec_registry as registry


class AccessTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.tokens = {name: secrets.token_urlsafe(32) for name in ['pm', 'a', 'b', 'qa', 'other']}
        policy = dict(manager='pm', approver='qa', members=['pm', 'a', 'b', 'qa'], specs=['SUM'])
        config = dict(users=[dict(id=k, token=v) for k, v in self.tokens.items()],
                      projects={'demo': policy, 'second': dict(manager='other', approver='other', members=['other'])})
        self.wbs = SharedWBS(folder.name, json.dumps(config))
        self.change('pm', 'assign', 0, owner='a')

    def change(self, user, action, revision, **fields):
        body = dict(project='demo', item='1.1', action=action, revision=revision, **fields)
        return self.wbs.request('Bearer ' + self.tokens[user], body)

    def test_separate_calendar_roles_and_serial(self):
        self.change('a','submit',1,proposal='demo')
        self.change('qa','approve',2)
        plan = dict(start='2026-12-14',end='2026-12-16',prior=[],serial=0)
        with self.assertRaises(PermissionError):
            self.change('a','calendar_plan',3,**plan)
        with self.assertRaises(ValueError):
            self.change('pm','calendar_plan',3,**dict(plan,prior=['1.1']))
        with self.assertRaises(ValueError):
            self.change('pm','calendar_plan',3,**dict(plan,end='2026-12-10'))
        self.change('pm','calendar_plan',3,**plan)
        with self.assertRaises(ValueError):
            self.change('pm','calendar_plan',3,**plan)
        done = dict(percent=100,actual='2026-12-14',finish='2026-12-15',serial=1,note='verified')
        with self.assertRaises(PermissionError):
            self.change('b','calendar_progress',3,**done)
        with self.assertRaises(ValueError):
            self.change('a','calendar_progress',3,**dict(done,note=''))
        self.change('a','calendar_progress',3,**done)
        row=self.change('qa','list',0)['items'][0]
        self.assertEqual((row['calendar']['percent'],row['calendar']['start'],row['state']),(100,plan['start'],'approved'))
        self.change('pm','assign',3,owner='b')
        self.assertIsNone(self.change('b','list',0)['items'][0]['calendar'])

    def test_calendar_cycle(self):
        def other(action,**detail):
            return self.wbs.request('Bearer '+self.tokens['pm'],
                                    dict(project='demo',item='1.2',action=action,**detail))
        other('assign',revision=0,owner='b')
        plan = dict(start='2026-12-14',end='2026-12-16',serial=0)
        self.change('pm','calendar_plan',1,prior=['1.2'],**plan)
        with self.assertRaisesRegex(ValueError,'循環'):
            other('calendar_plan',revision=1,prior=['1.1'],**plan)

    def test_reassignment_and_approval(self):
        self.change('a', 'submit', 1, proposal='draft')
        with self.assertRaises(PermissionError):
            self.change('b', 'cancel', 2)
        self.change('pm', 'assign', 2, owner='b')
        with self.assertRaises(ValueError):
            self.change('qa', 'approve', 2)
        with self.assertRaises(PermissionError):
            self.change('a', 'submit', 3, proposal='obsolete', actor='b')
        self.change('b', 'submit', 3, proposal='new')
        self.assertEqual(self.change('qa', 'approve', 4)['state'], 'approved')
        self.change('b', 'submit', 5, proposal='edited')
        self.assertEqual(self.change('pm', 'list', 0)['items'][0]['state'], 'submitted')

    def test_self_approval_and_outsiders(self):
        with self.assertRaises(PermissionError):
            self.change('pm', 'assign', 1, owner='other')
        self.change('pm', 'assign', 1, owner='qa')
        self.change('qa', 'submit', 2, proposal='own')
        with self.assertRaises(PermissionError):
            self.change('qa', 'approve', 3)
        with self.assertRaises(PermissionError):
            self.change('other', 'list', 0)

    def test_guest_boundary(self):
        calls = []
        def probe():
            calls.append('checked')
            return True
        self.change('a', 'submit', 1, proposal='local only')
        self.wbs.sandbox_checks['demo', '1.1', 3, 'a'] = probe
        with self.assertRaises(PermissionError):
            self.change('a', 'sandbox_check', 2)
        self.change('qa', 'approve', 2)
        for actor in ['b', 'pm', 'qa', 'other']:
            self.assertFalse(actor != 'other' and self.change(actor, 'list', 0)['items'][0]['can_check'])
            with self.assertRaises(PermissionError):
                self.change(actor, 'sandbox_check', 3)
        for field in ['url', 'env', 'token', 'file', 'prompt', 'actor']:
            with self.assertRaises(ValueError):
                self.change('a', 'sandbox_check', 3, **{field:'synthetic'})
        self.assertEqual(calls, [])
        self.assertTrue(self.change('a', 'list', 0)['items'][0]['can_check'])
        self.assertTrue(self.change('a', 'sandbox_check', 3)['available'])
        self.change('pm', 'assign', 3, owner='b')
        with self.assertRaises(PermissionError):
            self.change('a', 'sandbox_check', 3)
        self.assertEqual(calls, ['checked'])

    @patch('team_vm.run_hyperv')
    def test_vm_permissions_lifecycle_and_retry(self, run):
        def operate(operation, identifier='', actor='a'):
            return self.change(actor, 'sandbox', 3, operation=operation, id=identifier)
        with self.assertRaises(PermissionError):
            operate('create')
        self.change('a', 'submit', 1, proposal='demo')
        self.change('qa', 'approve', 2)
        with self.assertRaises(PermissionError):
            operate('create', actor='b')
        run.assert_not_called()
        run.return_value = 'cancelled'
        with self.assertRaises(ValueError):
            operate('create')
        run.return_value = 'stopped'
        operate('create')
        identifier = self.change('a', 'list', 0)['items'][0]['sandbox']['id']
        with self.assertRaises(PermissionError):
            operate('create')
        with self.assertRaises(ValueError):
            operate('start', 'forged')
        with self.assertRaises(PermissionError):
            operate('start', identifier, 'pm')
        with self.assertRaises(ValueError):
            self.change('pm', 'assign', 3, owner='b')
        run.return_value = 'running'
        operate('start', identifier)
        with self.assertRaises(PermissionError):
            operate('destroy', identifier)
        run.return_value = 'stopped'
        operate('stop', identifier, 'pm')
        run.return_value = 'error'
        operate('destroy', identifier)
        run.return_value = 'partial'
        operate('status', identifier)
        run.return_value = 'none'
        operate('destroy', identifier)
        self.change('pm', 'assign', 3, owner='b')

    def test_concurrent_updates(self):
        with ThreadPoolExecutor(2) as pool:
            writes = [pool.submit(self.change, 'a', 'submit', 1, proposal=text) for text in ('one', 'two')]
        self.assertCountEqual([type(f.exception()) for f in writes], [type(None), ValueError])
        self.assertEqual(self.change('a', 'list', 0)['items'][0]['revision'], 2)

    @patch('team_vm.run_hyperv')
    @patch('team_vm.execute_job')
    def test_run_and_owner_only_recovery(self, execute, hyperv):
        self.change('a', 'submit', 1, proposal='sample')
        self.change('qa', 'approve', 2)
        hyperv.return_value = 'stopped'
        self.change('a', 'sandbox', 3, operation='create', id='')
        def sandbox(actor):
            return self.change(actor, 'list', 0)['items'][0]['sandbox']
        key = sandbox('a')['id']
        files = {'main.py': 'print(42)'}
        for user in ('b','qa','pm'):
            with self.assertRaises(PermissionError):
                self.change(user, 'sandbox', 3, operation='run', id=key, files=files)
        with self.assertRaises(ValueError):
            self.change('a', 'sandbox', 3, operation='run', id=key, files={'main.py':'', '../note.txt':'x'})
        execute.assert_not_called()
        report = dict(run_id='example',exit_code=7,stdout='',stderr='failed',timeout=False,
                      artifacts={'result.txt':'42'})
        execute.return_value = ('stopped',report)
        result = self.change('a', 'sandbox', 3, operation='run', id=key, files=files)
        self.assertEqual(result['report'], report)
        self.assertNotIn('report', sandbox('pm'))
        self.assertIsNone(sandbox('b'))
        hyperv.return_value = 'none'
        self.change('a','sandbox',3,operation='destroy',id=key)
        self.assertEqual(sandbox('a')['report'], report)
        self.change('pm', 'assign', 3, owner='b')
        self.assertIsNone(sandbox('b'))

    def test_nested_rows_and_shared_criteria(self):
        def child(action, revision, **fields):
            return self.wbs.request('Bearer ' + self.tokens['pm'], dict(
                project='demo', item='child', action=action, revision=revision, **fields))

        with self.assertRaises(ValueError):
            child('assign', 0, parent='missing', owner='b')
        child('assign', 0, parent='1.1', owner='b')
        child('link', 1, specs=['SUM@1'])
        self.change('pm', 'link', 1, specs=['SUM@1'])
        self.assertEqual(self.change('a', 'list', 0)['items'][1]['parent'], '1.1')
        plan = dict(spec='SUM@1', kind='app', required=['a', 'b'], cases=[
            dict(criterion='a', inputs=[1, 2], expected=3),
            dict(criterion='b', inputs=[2, 2], expected=5)])
        module = bytes.fromhex('0061736d01000000 01070160027f7f017f 03020100 0707010372756e0000 0a09010700200020016a0b')
        with patch.object(registry, 'DATABASE', self.wbs.path.with_name('sandbox-specs.sqlite3')), \
                patch('sys.stdin.isatty', return_value=True), patch('builtins.print'), \
                patch('builtins.input', side_effect=['SUM@1', 'SUM@2']):
            registry.register(plan)
            registry.approved_review(module, plan)
            progress = self.change('a', 'list', 0)['progress']
            self.assertEqual((progress['met'], progress['required'], progress['stale']), (1, 2, 0))
            registry.register(dict(plan, spec='SUM@2'))
            progress = self.change('a', 'list', 0)['progress']
            self.assertEqual((progress['met'], progress['required'], progress['stale']), (0, 0, 1))

    def test_extra_requests_and_revision_change(self):
        self.change('a', 'submit', 1, proposal='main')
        self.change('a', 'add', 2, proposal='extra')
        self.change('qa', 'approve_extra', 3, request_id=3)
        self.change('qa', 'approve', 4)
        progress = self.change('a', 'list', 0)['progress']
        self.assertEqual((progress['approved'], progress['total']), (2, 2))
        with self.assertRaises(PermissionError):
            self.change('b', 'link', 5, specs=['SUM@1'])
        with self.assertRaises(ValueError):
            self.change('pm', 'link', 5, specs=['OTHER@1'])
        self.change('pm', 'link', 5, specs=['SUM@1'])
        self.assertEqual(self.change('a', 'list', 0)['progress']['approved'], 0)
        self.change('a', 'cancel_extra', 6, request_id=3)
        self.assertEqual(self.change('a', 'list', 0)['progress']['total'], 1)
        self.change('pm', 'assign', 7, owner='qa')
        self.change('qa', 'add', 8, proposal='own')
        with self.assertRaises(PermissionError):
            self.change('qa', 'approve_extra', 9, request_id=9)

    def test_http_authentication(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            server.app = SimpleNamespace(port=server.server_port, cookie=secrets.token_hex(), shared_wbs=self.wbs)
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                with closing(HTTPConnection(*server.server_address, timeout=5)) as client:
                    client.request('GET', '/shared-wbs')
                    page = client.getresponse()
                    self.assertIn('shared-wbs.js', page.read().decode())
                    cookie = page.getheader('Set-Cookie').split(';')[0]
                    headers = {'Cookie': cookie, 'X-Agent-Team-UI': '1', 'Content-Type': 'application/json'}
                    for user, status in [(None, 403), ('other', 403), ('a', 200)]:
                        if user:
                            headers['Authorization'] = 'Bearer ' + self.tokens[user]
                        client.request('POST', '/api/shared-wbs', json.dumps(dict(action='list', project='demo')), headers)
                        response = client.getresponse()
                        self.assertEqual(response.status, status)
                        if status == 200:
                            self.assertEqual(json.loads(response.read())['user'], user)
            finally:
                server.shutdown()
                worker.join()

    def test_templates_and_reapproval(self):
        def operate(action, user='pm', **fields):
            return self.wbs.request('Bearer ' + self.tokens[user], dict(
                project='demo', action=action, **fields))

        with self.assertRaises(PermissionError):
            operate('template', 'a', template='agile', prefix='S', owner='a')
        for method, count in [('waterfall', 5), ('agile', 4), ('hybrid', 5)]:
            created = operate('template', template=method, prefix=method, owner='a')
            self.assertEqual(created['created'], count)
            for i in range(1, count+1):
                operate('submit', 'a', item=f'{method}.{i}', revision=1, proposal='draft')
            with self.assertRaisesRegex(ValueError, '先に'):
                operate('approve', 'qa', item=f'{method}.2', revision=2)
            for i in range(1, count+1):
                operate('approve', 'qa', item=f'{method}.{i}', revision=2)
            operate('submit', 'a', item=f'{method}.1', revision=3, proposal='changed')
            stages = [row for row in operate('list')['items'] if row['item'].startswith(method + '.')]
            self.assertEqual([row['state'] for row in stages], ['submitted'] * count)
        operate('assign', item='X.3', revision=0, owner='a')
        with self.assertRaises(ValueError):
            operate('template', template='agile', prefix='X', owner='a')
        self.assertNotIn('X.1', [row['item'] for row in operate('list')['items']])
