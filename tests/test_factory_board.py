"""Ordinary shared WBS HTTP routes, using only isolated synthetic fixtures."""
from contextlib import closing
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import tempfile
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from server import Handler
import team_factory_backup as backup
from team_factory_board import open_board
from team_factory_vault import Conflict
from team_shared_wbs import SharedWBS
import team_spec_registry as registry
import test_factory_integration as fixture
import test_factory_backup as backup_tests


class BoardTests(unittest.TestCase):
    module = fixture.AcceptanceTests.module
    register = fixture.AcceptanceTests.register

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.users = {user:secrets.token_urlsafe(32) for user in ('pm','dev','qa')}
        self.config = json.dumps(dict(users=[dict(id=k,token=v) for k,v in self.users.items()],
            projects={'sample':dict(manager='pm',approver='qa',members=list(self.users),specs=['orders'])}))
        source = self.root/'source'
        source.mkdir()
        board = SharedWBS(source,self.config)
        board.lifecycle.close()
        with patch.object(registry,'DATABASE',source/backup.SPECS):
            self.register('orders@1')
        backup.backup(source,self.root/'seed',backup.plan(source,[],'lab','v1'),'start')
        self.seed = self.root/'seed'/'00000001'
        self.board = open_board(self.root,self.config,self.seed)
        self.addCleanup(lambda:self.board.close())

    def call(self, who, action, **args):
        return self.board.request('Bearer '+self.users[who],dict(project='sample',action=action,**args))

    def update(self, who, action, seq, **args):
        return self.call(who,action,vault_id=secrets.token_hex(16),vault_previous=seq,**args)

    def test_http_assignment_review_calendar_and_restart(self):
        with ThreadingHTTPServer(('127.0.0.1',0), Handler) as server:
            server.app = SimpleNamespace(port=server.server_port,cookie=secrets.token_hex(),shared_wbs=self.board)
            worker = Thread(target=server.serve_forever,args=(0.05,))
            worker.start()
            try:
                with closing(HTTPConnection(*server.server_address,timeout=10)) as http:
                    http.request('GET','/shared-wbs')
                    page = http.getresponse()
                    cookie = page.getheader('Set-Cookie').split(';')[0]
                    self.assertIn('vault-check',page.read().decode())
                    http.request('GET','/spec-reviews',headers={'Cookie':cookie})
                    self.assertIn('orders@1',http.getresponse().read().decode())
                    def send(user,action,seq=None,**data):
                        if seq:
                            data.update(vault_previous=seq,vault_id=secrets.token_hex(16))
                        headers={'Content-Type':'application/json','Cookie':cookie,'X-Agent-Team-UI':'1',
                                 'Authorization':'Bearer '+self.users[user]}
                        http.request('POST','/api/shared-wbs',json.dumps(dict(project='sample',action=action,**data)),headers)
                        reply=http.getresponse()
                        value=json.loads(reply.read())
                        self.assertEqual(reply.status,200,value.get('error'))
                        if seq:
                            self.assertEqual(value['vault']['seq'],seq+1)
                        return value
                    self.assertEqual(send('pm','list')['vault']['sequence'],1)
                    send('pm','assign',1,item='x',revision=0,owner='dev')
                    send('dev','submit',2,item='x',revision=1,proposal='synthetic')
                    send('pm','link',3,item='x',revision=2,specs=['orders@1'])
                    send('qa','approve',4,item='x',revision=3)
                    send('pm','calendar_plan',5,item='x',revision=4,serial=0,start='2026-12-17',end='2026-12-18',prior=[])
                    send('dev','calendar_progress',6,item='x',revision=4,serial=1,percent=20,actual='2026-12-17',note='demo')
                    self.assertEqual(send('qa','list')['items'][0]['calendar']['percent'],20)
            finally:
                server.shutdown()
                worker.join()
        self.board.close()
        backup.verify(self.seed)
        self.seed.rename(self.root/'offline')
        self.board = open_board(self.root,self.config,'resume')
        self.assertEqual(self.call('qa','list')['vault']['sequence'],7)
        self.assertEqual(self.call('pm','list')['items'][0]['state'],'approved')
        with self.assertRaises(ValueError):
            open_board(self.root,self.config)

    def test_lost_reply_and_replay(self):
        client = self.board._client('pm')
        send = client.send
        key = secrets.token_hex(16)
        args = dict(vault_id=key,vault_previous=1,revision=0,item='x',owner='dev')
        def lose(action,body):
            value = send(action,body)
            return dict(state='checking') if action=='commit' else value
        with patch.object(client,'send',side_effect=lose):
            self.assertEqual(self.call('pm','assign',**args)['vault']['state'],'checking')
        with self.assertRaises(PermissionError):
            self.call('dev','vault_status',vault_id=key)
        self.assertEqual(self.call('pm','vault_status',vault_id=key)['vault']['seq'],2)
        self.assertEqual(self.call('pm','assign',**args)['vault']['seq'],2)
        with self.assertRaises(Conflict):
            self.call('pm','assign',**dict(args,item='y'))
        self.assertEqual(len(self.call('dev','list')['items']),1)

    def test_pending_does_not_leak_and_can_cancel(self):
        client = self.board._client('pm')
        key = secrets.token_hex(16)
        with patch.object(client,'_checkpoint',return_value=dict(state='checking')):
            self.call('pm','assign',vault_id=key,vault_previous=1,revision=0,item='x',owner='dev')
        self.board.close()
        self.board = open_board(self.root,self.config,'resume')
        self.assertEqual(self.call('pm','list')['vault']['pending'],key)
        self.assertEqual(self.call('qa','list')['items'],[])
        with self.assertRaises(PermissionError):
            self.call('qa','vault_cancel',vault_id=key)
        self.assertEqual(self.call('pm','vault_cancel',vault_id=key)['vault']['state'],'aborted')
        self.assertEqual(self.update('pm','assign',1,item='x',owner='dev',revision=0)['vault']['seq'],2)

    def test_rejection_releases_reservation_and_stale_update_fails(self):
        with self.assertRaises(PermissionError):
            self.update('dev','assign',1,item='x',owner='dev',revision=0)
        with self.assertRaises(ValueError):
            self.call('pm','assign',item='x',owner='dev',revision=0)
        with self.assertRaises(ValueError):
            self.update('pm','schedule',1)
        self.update('pm','assign',1,item='x',owner='dev',revision=0)
        with self.assertRaises(Conflict):
            self.update('pm','assign',1,item='y',owner='dev',revision=0)
        self.assertEqual(self.call('pm','list')['vault']['sequence'],2)

    def test_normal_mode_is_unchanged(self):
        plain = open_board(self.root/'source',self.config)
        try:
            auth = 'Bearer '+self.users['pm']
            plain.request(auth,dict(action='assign',project='sample',item='plain',owner='dev',revision=0))
            state = plain.request(auth,dict(action='list',project='sample'))
            self.assertNotIn('vault',state)
            self.assertEqual(state['items'][0]['item'],'plain')
            self.assertEqual(self.call('pm','list')['items'],[])
        finally:
            plain.lifecycle.close()

    def test_unreachable_store_never_writes_to_view(self):
        self.board.service.close()
        result = self.update('pm','assign',1,item='x',owner='dev',revision=0)
        self.assertEqual(result['vault']['state'],'checking')
        self.assertEqual(self.call('pm','list')['items'],[])
        self.assertEqual(self.board.sequence,1)


class ReviewBoardTests(backup_tests.BackupFixture):
    def test_decisions_preserve_review_role_and_receipt(self):
        self.keys.update(audit=secrets.token_urlsafe(32), buyer=secrets.token_urlsafe(32))
        config = json.loads(self.config)
        config['projects'].pop('other')
        config['projects']['sample'].update(members=list(self.keys),reviewer='audit',recipient='buyer')
        config['users'] = [dict(id=k,token=v) for k,v in self.keys.items()]
        self.wbs.lifecycle.close()
        source = self.wbs.path.parent
        self.wbs = SharedWBS(source,json.dumps(config))
        with patch.object(registry,'DATABASE',source/backup.SPECS):
            self.register('orders@1')
            self.register('stock@1')
        self.integrate(0,checks=self.checks)
        self.wbs.lifecycle.close()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            backup.backup(source,root/'seed',backup.plan(source,[],'lab','v1'),'start')
            with closing(open_board(root,json.dumps(config),root/'seed'/'00000001')) as board:
                def call(who,action,**details):
                    return board.request('Bearer '+self.keys[who],dict(project='sample',action=action,**details))
                def decide(who,action,seq):
                    view = call(who,'list')['acceptance']
                    return call(who,action,version=view['version'],evidence=view['evidence'],latest=view['latest'],
                                confirmed=[s['spec'] for s in view['specs']],note='demo',
                                vault_previous=seq,vault_id=secrets.token_hex(16))
                with self.assertRaises(PermissionError):
                    decide('pm','review_release',1)
                self.assertEqual(decide('audit','review_release',1)['vault']['seq'],2)
                self.assertEqual(decide('buyer','accept_release',2)['vault']['seq'],3)
            with closing(open_board(root,json.dumps(config),'resume')) as board:
                self.assertEqual(call('buyer','list')['acceptance']['state'],'受領済み')
