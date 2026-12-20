import json
import sqlite3
import secrets
import tempfile
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import team_factory_backup as backup
import test_factory_integration as integration


class BackupFixture(integration.IntegrationFixture):
    linked = True
    checks = integration.ScenarioTests.checks
    module = integration.AcceptanceTests.module
    register = integration.AcceptanceTests.register

    def execute(self, identifier, files, run=None):
        state, report = super().execute(identifier, files, run)
        report['artifacts'] = {c['file']: json.dumps(c['expected']) for c in self.checks}
        return state, report


class FactoryBackupTests(BackupFixture):
    def setUp(self):
        super().setUp()
        self.source = self.wbs.path.parent
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name)/'copies'
        self.specs = self.source/backup.SPECS
        registry = patch('team_spec_registry.DATABASE', self.specs)
        registry.start()
        self.addCleanup(registry.stop)
        self.register('orders@1')
        self.register('stock@1')
        self.integrate(0, checks=self.checks)
        self.names = ['submission/demo.py', 'evidence/report.txt', 'runtime/version.txt']
        for name in self.names:
            (self.source/name).parent.mkdir()
            (self.source/name).write_bytes(b'fixture')
        self.plan = backup.plan(self.source, self.names, 'lab', '1.0')

    def save(self, trigger='start'):
        return backup.backup(self.source, self.store, self.plan, trigger)

    def test_01_all_triggers_and_concurrent_updates(self):
        original = backup.copy_db
        def probe(src, dest):
            for path in (self.wbs.path, self.specs):
                with closing(sqlite3.connect(path,timeout=0)) as writer:
                    with self.assertRaisesRegex(sqlite3.OperationalError,'locked'):
                        writer.execute('BEGIN IMMEDIATE')
            original(src, dest)
        for i,trigger in enumerate(backup.TRIGGERS,1):
            with self.subTest(trigger=trigger), patch.object(backup,'copy_db',side_effect=probe):
                m = self.save(trigger)
                self.assertEqual(m['generation'], f'{i:08d}')
                self.assertEqual(m['trigger'],trigger)
                self.assertEqual(m['summary']['counts'][backup.SPECS]['approvals'],2)
                self.assertEqual(m['summary']['versions'][0]['active'],1)
                self.assertEqual(backup.verify(self.store/m['generation']),m)

    def test_pending_writer_and_wal(self):
        entered = threading.Event()
        connect = backup.connect

        def notify(path, mode):
            db = connect(path, mode)
            if mode == 'rw' and path == self.specs:
                entered.set()
            return db

        with closing(sqlite3.connect(self.specs)) as db, ThreadPoolExecutor(1) as pool:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('BEGIN IMMEDIATE')
            db.execute("UPDATE approvals SET created='fixture'")
            with patch.object(backup, 'connect', side_effect=notify):
                future = pool.submit(backup.plan, self.source, self.names, 'lab', '1.0')
                self.assertTrue(entered.wait(2))
                self.assertFalse(future.done())
                db.commit()
                self.plan = future.result(timeout=6)
            self.save()
        with closing(sqlite3.connect(self.store/'00000001'/backup.SPECS)) as db:
            self.assertEqual(db.execute("SELECT DISTINCT created FROM approvals").fetchall(), [('fixture',)])

    def test_02_interrupted_second_database(self):
        first = self.save()
        original = backup.copy_db
        def interrupt(src, dest):
            if src.name == backup.SPECS:
                raise InterruptedError('synthetic stop')
            original(src,dest)
        with patch.object(backup,'copy_db',side_effect=interrupt),self.assertRaises(InterruptedError):
            self.save()
        self.assertEqual(list(self.store.iterdir()),[self.store/'00000001'])
        self.assertEqual(backup.verify(self.store/'00000001'),first)
        self.assertEqual(self.save()['generation'],'00000002')

    def test_03_mixed_input_or_missing_submission(self):
        self.save()
        self.register('stock@2')
        with self.assertRaises(ValueError):
            self.save()
        self.plan = backup.plan(self.source,self.names,'lab','1.0')
        (self.source/self.names[0]).unlink()
        with self.assertRaises(ValueError):
            self.save()
        self.assertFalse((self.store/'00000002').exists())
        (self.store/'00000001'/backup.SPECS).write_bytes(self.specs.read_bytes())
        with self.assertRaises(ValueError):
            backup.verify(self.store/'00000001')

    def test_swapped_copy_before_publication(self):
        self.save()
        self.register('stock@2')
        self.plan = backup.plan(self.source, self.names, 'lab', '1.0')
        original = backup.copy_db

        def replace(source, dest):
            if source.name == backup.SPECS:
                source = self.store/'00000001'/backup.SPECS
            original(source, dest)

        with patch.object(backup, 'copy_db', side_effect=replace), self.assertRaisesRegex(ValueError, '複製元'):
            self.save()
        self.assertFalse((self.store/'00000002').exists())

    def test_cli_and_unlisted_files(self):
        cli = [sys.executable, '-B', '-X', 'utf8', backup.__file__]
        plan = self.store.parent/'plan.json'
        (self.source/'unlisted.txt').write_text('omit')
        for args in [('plan',self.source,'lab','v1',plan,*self.names),
                     ('backup',self.source,self.store,plan,'end'),
                     ('verify',self.store/'00000001')]:
            subprocess.run([*cli,*args],check=True,capture_output=True)
        manifest = backup.verify(self.store/'00000001')
        self.assertEqual(set(manifest['files']),set(self.names) | set(backup.DATABASES))
        self.assertEqual(manifest['version'],'v1')

    def test_busy_and_unlisted_path(self):
        with self.assertRaises(ValueError):
            backup.plan(self.source,['submission/../shared-wbs.sqlite3'],'lab','v1')
        with closing(sqlite3.connect(self.wbs.path)) as db, db:
            db.execute("UPDATE vm_bindings SET state='executing'")
        with self.assertRaisesRegex(ValueError,'実行中'):
            self.save()
        self.assertFalse(self.store.exists())

    def test_missing_active_version(self):
        self.save()
        with closing(sqlite3.connect(self.wbs.path)) as db, db:
            db.execute('UPDATE integration_events SET active=999')
        self.plan = backup.plan(self.source, self.names, 'lab', '1.0')
        with self.assertRaisesRegex(ValueError, '有効な統合版'):
            self.save()
        self.assertFalse((self.store/'00000002').exists())
        backup.verify(self.store/'00000001')

    def test_submission_omitted_before_plan(self):
        self.save()
        with self.assertRaisesRegex(ValueError, '必須提出物'):
            backup.plan(self.source, self.names[1:], 'lab', '1.0')
        with self.assertRaisesRegex(ValueError, '必須提出物'):
            backup.plan(self.source, [], 'lab', '1.0')
        (self.source/'submission/extra.txt').write_bytes(b'synthetic')
        with self.assertRaisesRegex(ValueError, '必須提出物'):
            self.save()
        self.assertFalse((self.store/'00000002').exists())

    def test_missing_review_before_first_decision(self):
        with closing(sqlite3.connect(self.specs)) as db, db:
            db.execute('DELETE FROM reviews')
        self.plan = backup.plan(self.source, self.names, 'lab', '1.0')
        with self.assertRaisesRegex(ValueError, '仕様'):
            self.save()

    def test_missing_activation_history(self):
        with closing(sqlite3.connect(self.wbs.path)) as db, db:
            db.execute('DELETE FROM integration_events')
        self.plan = backup.plan(self.source, self.names, 'lab', '1.0')
        with self.assertRaisesRegex(ValueError, '切替履歴'):
            self.save()

    def test_execution_report_identity(self):
        with closing(sqlite3.connect(self.wbs.path)) as db, db:
            db.execute("""UPDATE vm_reports SET report=json_set(report,'$.run_id','other')
                          WHERE run_id IN (SELECT run FROM integration_versions)""")
        self.plan = backup.plan(self.source, self.names, 'lab', '1.0')
        with self.assertRaisesRegex(ValueError, '実行証跡'):
            self.save()


class ReceiptBackupTests(BackupFixture):
    status = integration.AcceptanceTests.status
    fields = integration.AcceptanceTests.fields

    def test_registry_replaced_before_plan(self):
        self.keys.update(audit=secrets.token_urlsafe(32),
                         buyer=secrets.token_urlsafe(32))
        config = json.loads(self.config)
        config['projects']['sample'].update(members=list(self.keys), reviewer='audit', recipient='buyer')
        config['users'] = [dict(id=k,token=v) for k,v in self.keys.items()]
        self.wbs.lifecycle.close()
        self.wbs = integration.SharedWBS(self.wbs.path.parent, json.dumps(config))
        source = self.wbs.path.parent
        specs = source/backup.SPECS
        with tempfile.TemporaryDirectory() as temp, patch('team_spec_registry.DATABASE', specs):
            store = Path(temp)/'copies'
            old = Path(temp)/'old'
            self.register('orders@1')
            with closing(sqlite3.connect(specs)) as db, closing(sqlite3.connect(old)) as out:
                db.backup(out)
            self.register('stock@1')
            self.integrate(0, checks=self.checks)
            self.call('audit','review_release',**self.fields())
            self.call('buyer','accept_release',**self.fields('buyer'))
            self.assertEqual(self.status()['state'],'受領済み')

            def save():
                return backup.backup(source,store,backup.plan(source,[],'lab','v1'),'end')

            save()
            good = specs.read_bytes()
            specs.write_bytes(old.read_bytes())
            self.assertEqual(self.status()['state'],'保留')
            with self.assertRaisesRegex(ValueError, '仕様|受領'):
                save()
            specs.write_bytes(good)
            with closing(sqlite3.connect(specs)) as db, db:
                db.execute("""UPDATE reviews SET report=json_set(report,'$.extra','changed')""")
            self.assertNotEqual(self.status()['state'],'受領済み')
            with self.assertRaisesRegex(ValueError, '受領'):
                save()
            self.assertFalse((store/'00000002').exists())
            backup.verify(store/'00000001')
