"""Operator flow with the actual shared board and a simulated VM boundary."""
from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3
import tempfile
import threading
from unittest.mock import patch

import team_factory_backup as backup
from team_factory_board import open_board
from team_factory_vault import Conflict
import team_spec_registry as registry
import test_factory_backup as fixtures


class ProtectedVMTests(fixtures.BackupFixture):
    def setUp(self):
        super().setUp()
        self.wbs.lifecycle.close()
        source = self.wbs.path.parent
        with patch.object(registry,'DATABASE',source/backup.SPECS):
            self.register('orders@1')
            self.register('stock@1')
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        cfg = json.loads(self.config)
        cfg['projects'].pop('other')
        self.cfg = json.dumps(cfg)
        backup.backup(source,self.root/'seed',backup.plan(source,[],'lab','v1'),'start')
        self.board = open_board(self.root,self.cfg,self.root/'seed'/'00000001')
        self.addCleanup(lambda:self.board.close())
        mock = patch('team_vm.run_hyperv',return_value='stopped')
        self.hyperv = mock.start()
        self.addCleanup(mock.stop)
        self.worker.reset_mock()

    def send(self, actor, action, **args):
        if action in self.board.writes:
            args.setdefault('vault_previous', self.board.sequence)
            args.setdefault('vault_id',secrets.token_hex(16))
        return self.board.request('Bearer '+self.keys[actor],dict(project='sample',action=action,**args))

    def restart(self):
        self.board.close()
        self.board=open_board(self.root,self.cfg,'resume')

    def run_args(self,actor='pm'):
        item = next(r for r in self.send(actor,'list')['items'] if r['item']==actor)
        return dict(item=actor,revision=self.rev,id=item['sandbox']['id'],operation='run',
                    files={**self.base,actor+'.txt':'1'})

    def test_direct_vm_intent_before_run_and_replay(self):
        args = dict(self.run_args(),vault_id=secrets.token_hex(16),vault_previous=1)
        def execute(identifier,files,run=None):
            self.assertEqual(self.board.sequence,2)
            with closing(sqlite3.connect(self.board.view.path)) as db:
                self.assertEqual(db.execute('SELECT run,state FROM vault_runs').fetchone(),(run,'running'))
            return self.execute(identifier,files,run)
        self.worker.side_effect = execute
        value=self.send('pm','sandbox',**args)
        self.assertEqual(value['vault']['seq'],3)
        self.assertEqual(value['report']['exit_code'],0)
        self.restart()
        self.assertEqual(self.send('pm','sandbox',**args)['vault']['state'],'committed')
        self.worker.assert_called_once()

    def test_provision_and_destroy(self):
        self.send('pm','assign',item='new',revision=0,owner='dev')
        self.send('dev','submit',item='new',revision=1,proposal='sample')
        self.send('qa','approve',item='new',revision=2)
        self.send('dev','sandbox',item='new',revision=3,id='',operation='create')
        vm=next(r['sandbox']['id'] for r in self.send('dev','list')['items'] if r['item']=='new')
        self.hyperv.return_value='none'
        self.send('dev','sandbox',item='new',revision=3,id=vm,operation='destroy')
        self.restart()
        self.assertEqual(self.board.sequence,8)
        self.assertEqual(self.hyperv.call_count,2)

    def test_queue_control_and_completion(self):
        entered,release=threading.Event(),threading.Event()
        def execute(identifier,files,run=None):
            entered.set()
            release.wait(20)
            return self.execute(identifier,files,run)
        self.worker.side_effect=execute
        first=self.send('pm','schedule',**self.run_args(),after=[])['ticket']
        try:
            self.assertTrue(entered.wait(5))
            args=self.run_args('dev')
            second=self.send('dev','schedule',**args,after=[first])['ticket']
            self.send('dev','pause_schedule',ticket=second)
            self.send('dev','resume_schedule',ticket=second,files=args['files'])
            self.send('dev','cancel_schedule',ticket=second)
            self.assertEqual(self.send('dev','queue')['queue'][0]['state'],'cancelled')
        finally:
            release.set()
            for w in list(self.board.workers):
                w.join(10)
        self.restart()
        rows={r['ticket']:r for r in self.send('pm','queue')['queue']}
        self.assertEqual(rows[first]['state'],'success')
        self.assertEqual(rows[second]['state'],'cancelled')
        self.worker.assert_called_once()

    def test_integration_once_and_rollback(self):
        args=dict(parts=self.parts,base=self.base,item='pm',revision=self.rev,id=self.vm,
                  data=[{'qty':4,'name':'demo'}],expected='OK',checks=self.checks,seq=0)
        result=self.send('pm','integrate',**args)
        self.assertEqual(result['active'],1)
        self.worker.assert_called_once()
        args['seq']=1
        args['checks']=[]
        self.assertEqual(self.send('pm','integrate',**args)['active'],2)
        self.output='bad'
        args['seq']=2
        self.assertEqual(self.send('pm','integrate',**args)['active'],2)
        self.assertEqual(self.send('pm','rollback',seq=3)['active'],1)
        self.assertEqual(self.worker.call_count,3)
        self.restart()
        self.assertEqual(self.send('pm','list')['integration']['active'],1)

    def test_intent_not_confirmed_never_executes(self):
        client=self.board._client('pm')
        with patch.object(client,'_checkpoint',return_value=dict(state='checking')):
            self.assertEqual(self.send('pm','sandbox',**self.run_args())['vault']['state'],'checking')
        self.worker.assert_not_called()

    def test_result_missing_no_auto_rerun(self):
        client=self.board._client('pm')
        save=client._checkpoint
        def fail(ticket,*args):
            if ticket['request'].get('action')=='vm_result':
                client.send('abort',ticket)
                return dict(state='checking')
            return save(ticket,*args)
        op=secrets.token_hex(16)
        with patch.object(client,'_checkpoint',side_effect=fail):
            self.send('pm','sandbox',**self.run_args(),vault_id=op)
        self.assertTrue(self.board.stalled)
        self.restart()
        self.assertEqual(self.send('pm','vault_status',vault_id=op)['vault']['state'],'interrupted')
        self.worker.assert_called_once()

    def test_pending_result_restart_requires_confirmation(self):
        client = self.board._client('pm')
        checkpoint = client._checkpoint
        def drop(ticket,*args):
            if ticket['request'].get('action')=='vm_result':
                return dict(state='checking')
            return checkpoint(ticket,*args)
        with patch.object(client,'_checkpoint',side_effect=drop):
            self.send('pm','sandbox',**self.run_args())
        self.restart()
        view = self.send('pm','list')['vault']
        self.assertTrue(view['stalled'])
        with self.assertRaises(PermissionError):
            self.send('dev','vault_cancel',vault_id=view['pending'])
        self.send('pm','vault_cancel',vault_id=view['pending'])
        self.assertFalse(self.board.stalled)
        self.worker.assert_called_once()

    def test_scheduled_result_lost_goes_to_recovery(self):
        client=self.board._client('pm')
        save=client._checkpoint
        def fail(ticket,*args):
            if ticket['request'].get('action')=='vm_result':
                client.send('abort',ticket)
                return dict(state='checking')
            return save(ticket,*args)
        with patch.object(client,'_checkpoint',side_effect=fail):
            self.send('pm','schedule',**self.run_args(),after=[])
            for worker in list(self.board.workers):
                worker.join(10)
        self.restart()
        row=self.send('pm','queue')['queue'][0]
        self.assertTrue(row['can_recover'])
        self.assertEqual(row['state'],'recover')
        self.send('pm','sandbox',item='pm',revision=self.rev,id=self.vm,operation='status')
        directory = self.root/('Saikuru-WBS-'+self.vm)
        directory.mkdir()
        media = directory/'job.iso'
        media.write_bytes(b'synthetic')
        run = row['run_id']
        report = dict(run_id=run,timeout=False,exit_code=0,stdout='OK',stderr='',artifacts={})
        with patch('team_vm.assets.LAB',self.root), patch('team_vm.assets.recover',return_value=report):
            self.send('pm','recover_schedule',ticket=row['ticket'])
        self.assertFalse(media.exists())
        self.assertEqual(self.send('pm','queue')['queue'][0]['state'],'success')
        self.worker.assert_called_once()

    def test_agent_cancel_while_execution_lock_released(self):
        directory = self.root/('Saikuru-WBS-'+self.vm)
        directory.mkdir()
        def interrupt(identifier,files,agent_run):
            args=dict(item='pm',revision=self.rev,id=identifier,operation='cancel_agent')
            with self.assertRaises(PermissionError):
                self.board.request('Bearer '+self.keys['dev'],dict(project='sample',action='sandbox',**args))
            self.board.request('Bearer '+self.keys['pm'],dict(project='sample',action='sandbox',**args))
            self.assertTrue((directory/('cancel-'+agent_run)).is_file())
            return 'interrupted',None
        with patch('team_vm.assets.LAB',self.root), patch('team_vm.execute_job',side_effect=interrupt):
            result=self.send('pm','sandbox',item='pm',revision=self.rev,id=self.vm,operation='agent',quantity=1)
        self.assertTrue(result['report']['agent']['cancelled'])

    def test_concurrent_reservations_out_of_order(self):
        entered, release = threading.Event(),threading.Event()
        def concurrent(identifier,files,run=None):
            if identifier==self.vm:
                entered.set()
                release.wait(15)
            return self.execute(identifier,files,run)
        self.worker.side_effect=concurrent
        self.send('pm','schedule',**self.run_args(),after=[])
        try:
            self.assertTrue(entered.wait(3))
            self.send('dev','schedule',**self.run_args('dev'),after=[])
            import time
            for _ in range(100):
                rows=self.send('pm','queue')['queue']
                if rows[0]['state']=='success':
                    break
                time.sleep(.03)
            self.assertEqual([r['state'] for r in rows[:2]],['success','running'])
        finally:
            release.set()
            for worker in list(self.board.workers):
                worker.join(10)
        self.assertEqual(self.worker.call_count,2)
        self.assertTrue(all(r['state']=='success' for r in self.send('pm','queue')['queue']))

    def lose_replies(self,phase):
        client = self.board._client('pm')
        send = client.send
        def drop(action, body):
            if action == 'lookup':
                return dict(state='checking')
            result = send(action,body)
            if action == 'commit' and (body['request'].get('action') == 'vm_result') == (phase == 'result'):
                return dict(state='checking')
            return result
        return patch.object(client,'send',side_effect=drop)

    def test_intent_reply_and_query_loss_never_reports_running(self):
        op=secrets.token_hex(16)
        with self.lose_replies('intent'):
            self.send('pm','sandbox',**self.run_args(),vault_id=op)
        view=self.send('pm','vault_status',vault_id=op)['vault']
        self.assertEqual(view['state'],'not_started')
        self.assertFalse(self.board.stalled)
        self.assertEqual(self.send('pm','vault_status',vault_id=op)['vault']['state'],'not_started')
        self.assertEqual(self.run_args()['id'],self.vm)
        self.worker.assert_not_called()

    def test_result_reply_and_query_loss_reconciles_without_restart(self):
        op=secrets.token_hex(16)
        with self.lose_replies('result'):
            self.send('pm','sandbox',**self.run_args(),vault_id=op)
        self.assertTrue(self.board.stalled)
        self.assertEqual(self.send('pm','vault_status',vault_id=op)['vault']['state'],'committed')
        self.assertFalse(self.board.stalled)
        self.send('pm','assign',item='later',revision=0,owner='dev')
        self.worker.assert_called_once()

    def test_cancel_pre_dispatch_unblocks(self):
        op=secrets.token_hex(16)
        with patch.object(self.board._client('pm'),'_checkpoint',return_value={'state':'checking'}):
            self.send('pm','sandbox',**self.run_args(),vault_id=op)
        self.assertEqual(self.send('pm','vault_cancel',vault_id=op)['vault']['state'],'aborted')
        self.assertFalse(self.board.stalled)
        self.send('pm','assign',item='later',revision=0,owner='dev')
        self.worker.assert_not_called()

    def test_other_pending_reservation_does_not_lose_completed_result(self):
        entered,release = threading.Event(), threading.Event()
        def hold(identifier,files,run=None):
            entered.set()
            release.wait(15)
            return self.execute(identifier,files,run)
        self.worker.side_effect=hold
        op=secrets.token_hex(16)
        failures=[]
        with patch('threading.excepthook',side_effect=lambda info:failures.append(info.exc_type)):
            ticket=self.send('pm','schedule',**self.run_args(),after=[])['ticket']
            try:
                self.assertTrue(entered.wait(5))
                with patch.object(self.board._client('dev'),'_checkpoint',return_value={'state':'checking'}) as missed:
                    self.send('dev','schedule',**self.run_args('dev'),after=[],vault_id=op)
                late_ticket=missed.call_args.args[0]
            finally:
                release.set()
                for w in list(self.board.workers):
                    w.join(10)
        self.assertEqual(failures,[])
        client = self.board._client('dev')
        # A delayed upload cannot replace the newly committed guest result.
        with self.assertRaises(Conflict):
            client.send('base',late_ticket)
        self.assertEqual(self.send('dev','vault_status',vault_id=op)['vault']['state'],'pending')
        self.assertEqual(self.send('dev','vault_cancel',vault_id=op)['vault']['state'],'aborted')
        self.assertFalse(self.board.stalled)
        self.restart()
        finished=next(t for t in self.send('pm','queue')['queue'] if t['ticket']==ticket)
        self.assertEqual(finished['state'],'success')
        self.worker.assert_called_once()
