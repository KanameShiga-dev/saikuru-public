import json
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

import team_factory_restore as restore
import team_factory_backup as backup
from team_factory_vault import Conflict,checksum,encode
import test_factory_vault as fixture


class RestoreTests(unittest.TestCase):
    def setUp(self):
        c=self.lab=fixture.VaultTests()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.base={1:c.seed}
        self.out=c.root/'isolation'

    def freeze(self,n):
        self.ref=restore.reference(self.lab.vault,n)
        self.assertEqual(self.lab.vault.freeze(1),n)

    def recover(self):
        return restore.restore(self.lab.vault.path,self.base,self.ref,self.out)

    def update(self):
        c=self.lab
        c.client.apply(fixture.operation('submit',1),c.change('dev','submit',revision=1,proposal='demo'))
        c.client.apply(fixture.operation('approve',2),c.change('qa','approve',revision=2))
        self.freeze(3)

    def test_01_original(self):
        self.update()
        files=[self.lab.vault.path]+[f for f in self.lab.seed.rglob('*') if f.is_file()]
        before=[backup.digest(f) for f in files]
        report=self.recover()
        self.assertEqual((report['end'],report['approved']),(3,1))
        self.assertEqual([backup.digest(f) for f in files],before)

    def test_02_changed_and_missing(self):
        self.update()
        self.recover()
        folder=self.out/self.ref['generation']
        with closing(sqlite3.connect(folder/backup.WBS)) as db,db:
            db.execute("UPDATE revisions SET proposal='other' WHERE state='approved'")
        with self.assertRaises(ValueError):restore.audit(folder,self.ref)
        self.out=self.lab.root/'second'
        self.recover()
        folder=self.out/self.ref['generation']
        (folder/'submission/first.txt').unlink()
        with self.assertRaises(ValueError):restore.audit(folder,self.ref)

    def test_03_running(self):
        def busy(folder):
            with closing(sqlite3.connect(folder/backup.WBS)) as db,db:
                db.execute("INSERT INTO vm_queue(project,item,revision,actor,vm,operation,dependencies,state,reason,run_id) VALUES('sample','demo',1,'dev','lab','run','[]','running','','trial')")
        self.lab.client.apply(fixture.operation('busy',1),busy,private_vm=True)
        self.freeze(2)
        with patch('team_vm.run_hyperv') as vm:
            self.assertEqual(self.recover()['unresolved'],1)
            with self.assertRaises(Conflict):self.recover()
            vm.assert_not_called()

    def test_04_offline(self):
        self.freeze(1)
        with self.assertRaises(Conflict):
            self.lab.client.apply(fixture.operation('late',1),self.fail)
        self.lab.vault.path.rename(self.lab.root/'offline')
        with self.assertRaises(sqlite3.Error):self.recover()
        self.assertFalse(self.out.exists())

    def changes(self):
        for n,(action,fn) in enumerate([
            ('add',lambda f:(f/'submission/b.txt').write_text('new')),
            ('replace',lambda f:(f/'submission/first.txt').write_text('changed')),
            ('remove',lambda f:(f/'submission/b.txt').unlink())],1):
            self.lab.client.apply(fixture.operation(action,n),fn)
        self.freeze(4)

    def test_05_delta(self):
        self.changes()
        self.assertEqual(self.recover()['deltas'],3)
        folder=self.out/'00000004'/'submission'
        self.assertEqual((folder/'first.txt').read_text(),'changed')
        self.assertFalse((folder/'b.txt').exists())

    def test_latest_eligible(self):
        self.changes()
        original=self.lab.seed
        # Register a real quiescent operator backup of the second generation.
        manifest,files=self.lab.vault.read(2)
        from team_factory_vault import materialize
        folder=self.lab.root/'00000002'
        materialize(folder,manifest,files)
        (folder/backup.MANIFEST).unlink()
        names=[name for name in files if name not in backup.DATABASES]
        backup.backup(folder,self.lab.root/'checkpoint',backup.plan(folder,names,'lab','v1'),'end')
        self.base[2]=self.lab.root/'checkpoint'/'00000001'
        self.base[5]=original
        self.assertEqual(self.recover()['base'],2)

    def test_05_zero(self):
        self.freeze(1)
        self.assertEqual(self.recover()['deltas'],0)
        self.out=self.lab.root/'bad'
        self.ref['files'].pop('submission/first.txt')
        with self.assertRaises(Conflict):self.recover()

    def test_06_bad_delta(self):
        self.changes()
        with closing(sqlite3.connect(self.lab.vault.path)) as db:
            db.row_factory=sqlite3.Row
            for indices,num in [([2,4],3),([2,2,3,4],3),([3,2,4],2),([2,3],4)]:
                with self.assertRaisesRegex(Conflict,'第%d世代'%num):
                    restore.replay(db,self.base,self.ref,self.out,indices)
            m,d=db.execute('SELECT manifest,delta FROM generations WHERE seq=3').fetchone()
            for i in (0,1):
                delta=json.loads(d)
                delta['submission/first.txt'][i]='0'*64
                data=encode(delta)
                db.execute('UPDATE generations SET delta=?,digest=? WHERE seq=3',(data,checksum(m+data)))
                with self.assertRaisesRegex(Conflict,'第3世代'):
                    restore.replay(db,self.base,self.ref,self.out)
                db.rollback()
            db.execute('DELETE FROM generations WHERE seq=2')
            with self.assertRaisesRegex(Conflict,'第2世代'):
                restore.replay(db,self.base,self.ref,self.out)
        self.assertFalse(self.out.exists())

    def test_07_extra(self):
        self.update()
        self.recover()
        folder=self.out/self.ref['generation']
        (folder/'extra.txt').write_text('unexpected')
        with self.assertRaises(ValueError):restore.audit(folder,self.ref)
        backup.verify(self.lab.seed)
