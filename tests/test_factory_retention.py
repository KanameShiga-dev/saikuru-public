"""SDD-14.4@1. The approved remote root is simulated by a temporary directory."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch

import team_factory_backup as backup
import team_factory_retention as retention
import test_factory_backup as fixtures


class RetentionTests(unittest.TestCase):
    def setUp(self):
        self.lab=fixtures.FactoryBackupTests()
        self.addCleanup(self.lab.doCleanups)
        self.lab.setUp()
        self.store=self.lab.store
        self.policy=dict(manager='manager',operators=['operator'],store='lab01',environment='lab',
                         share=str(self.store),approved=True,approval='A1',independence='I1',
                         encryption='E1',access='P1')
        self.user=self.enterContext(patch.object(retention,'account',return_value='operator'))
        self.start=datetime(2026,1,1,tzinfo=timezone.utc)
        self.clock=self.enterContext(patch.object(backup,'now'))
        self.day(0)
        self.lab.save()

    def day(self,n):
        self.clock.return_value=(self.start+timedelta(days=n)).isoformat()

    def run_lab(self,action='list',generation='00000001',**kwargs):
        with patch.object(retention,'approved_root',return_value=self.store):
            return retention.run(self.policy,action,generation,**kwargs)['records']

    def test_01_due_and_decisions(self):
        self.run_lab('recovery')
        record=self.store/'drills'/'00000001.json'
        record.parent.mkdir()
        record.write_bytes(b'{}')
        self.run_lab('drill',confirmed=self.start.isoformat())
        for day,expected in [(29,[False,False]),(30,[True,False]),(89,[True,False]),(90,[True,True])]:
            self.day(day)
            self.assertEqual([r['due_now'] for r in self.run_lab()],expected)
        self.user.return_value='manager'
        for status in ['処理待ち','保全継続']:
            self.run_lab('decide',decision=('recovery',status),reason='synthetic')
        self.assertEqual([v['decision'] for v in self.run_lab()[0]['history']],['処理待ち','保全継続'])
        self.assertEqual(record.read_bytes(),b'{}')
        backup.verify(self.store/'00000001')

    def test_02_reject(self):
        for path in (str(self.store),r'\\localhost\lab',r'\\127.0.0.1\lab'):
            with self.assertRaises(ValueError):
                retention.run(dict(self.policy,share=path),'list')
        for key in ('approved','approval','access','independence','encryption'):
            with self.assertRaises(ValueError):
                retention.run(dict(self.policy,**{key:None}),'list')
        with self.assertRaises(PermissionError):
            self.run_lab('decide',decision=('recovery','処理待ち'),reason='test')
        self.user.return_value='outsider'
        with self.assertRaises(PermissionError):
            self.run_lab()
        self.assertFalse((self.store/'retention.sqlite3').exists())

    def test_03_shared_submission(self):
        self.run_lab('recovery')
        self.day(1)
        second=self.lab.save()
        self.run_lab('recovery','00000002')
        self.day(30)
        old,new=self.run_lab()
        self.assertTrue(old['due_now'])
        self.assertFalse(new['due_now'])
        self.assertIn(new['id'],old['related'])
        self.user.return_value='manager'
        self.run_lab('decide',decision=('recovery','処理待ち'),reason='shared')
        restored=self.store.parent/'isolated'/'00000002'
        shutil.copytree(self.store/'00000002',restored)
        self.assertEqual(backup.verify(restored),second)
        self.assertEqual((restored/'submission/demo.py').read_bytes(),b'fixture')
        backup.verify(self.store/'00000001')
