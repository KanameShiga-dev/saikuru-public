from contextlib import closing, redirect_stdout
from io import StringIO
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
import secrets
from threading import Thread
from types import SimpleNamespace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import team_spec_registry as registry
import team_sandbox
from server import Handler


class RegistryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for mock in [patch.object(registry, 'DATABASE', self.root / 'specs.sqlite3'),
                     patch('sys.stdin.isatty', return_value=True)]:
            mock.start()
            self.addCleanup(mock.stop)
        self.plan = dict(spec='TEST@1', kind='app', required=['sum'],
                         cases=[dict(criterion='sum', inputs=[1, 2], expected=3)])

    def approve(self, plan):
        with patch('builtins.input', return_value=plan['spec']), redirect_stdout(StringIO()):
            registry.register(plan)

    def test_cli_and_history(self):
        module = self.root / 'sum.wasm'
        module.write_bytes(bytes.fromhex('0061736d01000000 01070160027f7f017f 03020100 '
                                        '0707010372756e0000 0a09010700200020016a0b'))
        source = self.root / 'plan.json'
        source.write_text(json.dumps(self.plan))
        with patch('builtins.input', return_value='TEST@1'), redirect_stdout(StringIO()):
            registry.main(['approve', str(source)])
            self.assertEqual(team_sandbox.review_main([str(module), str(source), '--approved']), 0)
        self.approve(dict(self.plan, spec='TEST@2'))
        with self.assertRaises(ValueError):
            registry.approved_review(module.read_bytes(), self.plan)
        page = self.root / 'report.html'
        registry.main(['history', 'TEST', '--html', str(page)])
        html = page.read_text(encoding='utf8')
        for label in ('TEST@2　現行版', '未評価', '<li>sum</li>', 'TEST@1　旧版', '実測値 3', '1 / 1 件達成'):
            self.assertIn(label, html)
        registry.approved_review(module.read_bytes(), dict(self.plan, spec='TEST@2'))
        updated = registry.review_page(registry.DATABASE, 'TEST')
        self.assertNotIn('未評価', updated)
        self.assertEqual(updated.count('1 / 1 件達成'), 2)

    def test_no_silent_approval(self):
        with patch('sys.stdin.isatty', return_value=False), redirect_stdout(StringIO()):
            with self.assertRaises(ValueError):
                registry.register(self.plan)
        self.assertEqual(registry.history('TEST'), [])
        with self.assertRaises(ValueError):
            self.approve(dict(self.plan, cases=[]))

    def test_review_page_from_board(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
            server.app = SimpleNamespace(port=server.server_port, cookie=secrets.token_hex(),
                                         spec_database=registry.DATABASE)
            worker = Thread(target=server.serve_forever)
            worker.start()
            try:
                with closing(HTTPConnection(*server.server_address, timeout=4)) as client:
                    client.request('GET', '/spec-reviews')
                    self.assertEqual(client.getresponse().status, 403)
                    client.request('GET', '/')
                    board = client.getresponse()
                    self.assertIn('/spec-reviews', board.read().decode())
                    cookie = board.getheader('Set-Cookie').split(';')[0]

                    def load(path):
                        client.request('GET', path, headers={'Cookie': cookie})
                        response = client.getresponse()
                        self.assertEqual(response.status, 200)
                        return response.read().decode()

                    self.assertIn('承認履歴はありません', load('/spec-reviews'))
                    self.assertFalse(registry.DATABASE.exists())
                    self.approve(self.plan)
                    self.approve(dict(self.plan, spec='NEXT@1'))
                    self.assertIn('NEXT@1　現行版', load('/spec-reviews'))
                    page = load('/spec-reviews?name=TEST')
                    self.assertIn('TEST@1　現行版', page)
                    self.assertNotIn('NEXT@1', page)
                    self.assertIn('article', load('/spec-reviews.css'))
            finally:
                server.shutdown()
                worker.join()

    def test_changed_case_or_duplicate_version(self):
        self.approve(self.plan)
        with self.assertRaises(ValueError):
            self.approve(self.plan)
        self.plan['cases'][0]['expected'] = 4
        with self.assertRaises(ValueError):
            registry.approved_review(b'', self.plan)

    def test_changed_during_check(self):
        self.approve(self.plan)
        def change(*args):
            self.approve(dict(self.plan, spec='TEST@2'))
            return {'status': 'met'}
        with patch.object(registry, 'review', side_effect=change):
            with self.assertRaisesRegex(ValueError, 'changed during'):
                registry.approved_review(b'', self.plan)
        self.assertTrue(all(row['report'] is None for row in registry.history('TEST')))
