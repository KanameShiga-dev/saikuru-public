import os
import sqlite3
from contextlib import closing
from unittest.mock import patch
import test_factory_board as base
import team_factory_drafts as drafts
from team_factory_board import open_board
from team_factory_vault import Conflict


class DraftTests(base.unittest.TestCase):
    register = base.BoardTests.register
    module = base.BoardTests.module
    call = base.BoardTests.call
    update = base.BoardTests.update
    def setUp(self):
        base.BoardTests.setUp(self)
        self.update('pm','assign',1,item='x',revision=0,owner='dev')
        self.stores={name:self.root/(name+'.db') for name in ('primary','alternate')}
        for path in self.stores.values():
            drafts.provision(path)
        self.board.drafts=self.stores

    def save(self,text='demo',**kw):
        return self.call('dev','draft_save',item='x',version=1,
                         values=dict(proposal=text,extra='',editor='example'),**kw)

    def test_reopen_and_version(self):
        saved=self.save()
        self.update('dev','submit',2,item='x',revision=1,proposal='confirmed')
        self.board.close()
        self.board=open_board(self.root,self.config,'resume')
        self.board.drafts=self.stores
        self.assertEqual(self.call('dev','draft_list',item='x')['rows'],[saved])
        with self.assertRaises(PermissionError):
            self.call('pm','draft_list',item='x')
        with self.assertRaises(Conflict):
            self.save()
        self.assertEqual(self.call('dev','list')['items'][0]['proposal'],'confirmed')

    def test_manual_and_corruption(self):
        self.stores['primary'].rename(self.root/'offline')
        with self.assertRaises(ValueError):
            self.save()
        self.assertFalse(self.stores['primary'].exists())
        self.save(store='alternate')
        with closing(sqlite3.connect(self.stores['alternate'])) as db,db:
            db.execute("UPDATE drafts SET content='{}'")
        with self.assertRaises(Conflict):
            self.call('dev','draft_list',item='x',store='alternate')
        with patch.dict(os.environ,{'SAIKURU_DRAFT_PRIMARY':str(self.stores['primary'])}):
            with self.assertRaises(ValueError):
                drafts.configured()

    def test_owner_epoch_and_same_version(self):
        first=self.save()
        with self.assertRaises(Conflict):
            self.save('old')
        self.save('next',previous=first['digest'])
        self.assertEqual(self.board.sequence,2)
        self.assertEqual(self.call('dev','list')['items'][0]['state'],'assigned')
        self.board.vault.freeze(self.board.epoch)
        with self.assertRaises(Conflict):
            self.save(store='alternate')
