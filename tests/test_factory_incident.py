"""14.6 simulated incidents with the protected WBS and disposable ledgers."""
import os
import secrets
import unittest
from unittest.mock import patch
import test_factory_vm_board as fixture
from team_factory_vault import Conflict


class IncidentTests(unittest.TestCase):
    def setUp(self):
        self.lab = fixture.ProtectedVMTests()
        self.addCleanup(self.lab.doCleanups)
        with patch.dict(os.environ,{'SAIKURU_INCIDENT_DRILL':'1'}):
            self.lab.setUp()
        self.send = self.lab.send

    def event(self,action,second=0,actor='pm',**args):
        with patch('team_factory_incident.time.time_ns',return_value=(1800000000+second)*10**9):
            return self.send(actor,'incident_'+action,detail='synthetic',**args)

    def test_deadlines(self):
        self.assertEqual(self.event('start',source='受付異常')['first'],'保留')
        first=self.event('report',300)
        self.assertEqual((first['first'],first['follow']),('達成',['保留']))
        self.assertEqual(self.event('report',1200)['follow'],['達成'])
        self.assertEqual(self.event('report',2101)['follow'],['達成','未達'])

    def test_late(self):
        self.event('start',source='保全失敗')
        self.assertEqual(self.event('status',301)['first'],'保留')
        self.assertEqual(self.event('report',301)['first'],'未達')

    def test_handover(self):
        args=self.lab.run_args()
        seq=self.lab.board.sequence
        with self.assertRaises(PermissionError):
            self.event('start',actor='dev',source='手動申告')
        self.event('start',actor='qa',source='手動申告')
        self.assertEqual(self.event('take',1,'qa')['owner'],'qa')
        self.event('report',2,'qa')
        self.event('note',3,'qa')
        for action in ['assign','submit','approve','accept_release','schedule','sandbox','draft_save','vault_cancel']:
            with self.assertRaises(Conflict):
                self.send('pm',action,**args)
        self.lab.worker.assert_not_called()
        self.lab.hyperv.assert_not_called()
        self.lab.restart()
        self.assertTrue(self.send('pm','list')['drill']['active'])
        self.assertEqual(self.lab.board.sequence,seq)
        self.assertEqual(len(self.event('status',4)['events']),4)

    def test_match(self):
        op=secrets.token_hex(16)
        self.send('pm','assign',item='new',revision=0,owner='dev',vault_id=op)
        self.event('start',source='手動申告')
        self.assertEqual(self.event('check',1,operation=op)['events'][-1]['outcome'],'確定済み')
        self.assertEqual(len(self.event('check',2,operation=op)['events']),2)
        new=self.event('check',3,operation=secrets.token_hex(16))
        self.assertEqual(new['events'][-1]['outcome'],'要確認')
        self.assertEqual(self.lab.board.sequence,2)

    def test_detect(self):
        root=self.lab.root
        self.lab.board.drafts={'primary':root/'offline.db'}
        with self.assertRaises(Conflict):
            self.send('dev','draft_list',item='dev')
        self.assertIn('保全失敗',self.event('status')['events'][0]['detail'])

    def test_unknown_save(self):
        with patch.object(self.lab.board._client('pm'),'apply',return_value=dict(state='checking')):
            self.send('pm','assign',item='new',revision=0,owner='dev')
        self.assertIn('受付異常',self.event('status')['events'][0]['detail'])
