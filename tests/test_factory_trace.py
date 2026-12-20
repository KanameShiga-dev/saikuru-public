from ael_wbs.trace import *
import unittest,shutil

class TraceTest(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.records={}
        for key in RULES:
            files=snapshot(ROOT,key)
            for name in files:
                target=self.root/name
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(ROOT/name,target)
            self.records[key]=dict(snapshot=files,syntax='passed',cases=dict.fromkeys(RULES[key][3],'passed'),
                ael=dict(spec=key,version='ael 0.2.0',status='passed',runs=EXPECTED,hashes=hashes(sources(ROOT,key),key)))
    def test_scoped_changes(self):
        for file,affected in [('team_vm_queue.py',{'QUEUE@1'}),('ael_wbs/receipt.k',{'RECEIPT@1'}),
                             ('tests/test_factory_access.py',{SPEC}),('team_vm_assets.py',set(RULES)),
                             ('team_factory_vm.py',set(RULES)),('team_factory_vault.py',set(RULES))]:
            target=self.root/file
            source=target.read_bytes()
            target.write_bytes(source+b'\n# changed')
            for key,row in self.records.items():
                self.assertEqual(compare(key,row,self.root),('stale',[file]) if key in affected else ('passed',[]))
            target.write_bytes(source)
    def test_shared_entry_invalidates_all_reviews(self):
        name='team_shared_wbs.py'
        path=self.root/REPORT
        path.write_text(json.dumps(self.records))
        with (self.root/name).open('ab') as file:
            file.write(b'\n# changed')
        articles=panel(path,self.root).split('<article>')[1:]
        self.assertEqual(len(articles),len(RULES))
        for (key,row),article in zip(self.records.items(),articles):
            with self.subTest(spec=key):
                self.assertEqual(compare(key,row,self.root),('stale',[name]))
                self.assertIn(key,article)
                self.assertIn(LABELS['stale'],article)
                self.assertIn('再検査対象　'+name,article)

    def test_no_false_pass(self):
        key='QUEUE@1'
        r=self.records[key]
        for entry in [None,{},dict(r,ael=None),dict(r,cases={}),dict(r,ael=self.records[SPEC]['ael'])]:
            self.assertEqual(compare(key,entry,self.root)[0],'inconclusive')
        r['cases']['test_failure_blocks_following']='failed'
        self.assertEqual(compare(key,r,self.root)[0],'failed')
        self.assertEqual(compare(key,dict(r,ael=None),self.root)[0],'failed')
    def test_trace_display(self):
        path=self.root/REPORT
        path.write_text('[]')
        self.assertEqual(panel(path,self.root).count('判定保留'),3)
        self.records[SPEC]['utc']='<script>'
        path.write_text(json.dumps(self.records))
        page=panel(path,self.root)
        self.assertNotIn('<script>',page)
        for key,(_,_,cls,tests) in RULES.items():
            self.assertIn(key,page)
            for name in tests:self.assertIn(case_path(cls,name),page)
