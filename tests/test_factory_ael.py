from pathlib import Path
import tempfile,unittest,shutil,json
from ael_wbs.check import FILES,SPEC,sources,hashes
from ael_wbs.review import ROOT,EXPECTED,local_hashes,assess,boundary,panel,EVIDENCE
from team_spec_registry import review_page

class DesignReview(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.ael=dict(spec=SPEC,version='ael 0.2.0',hashes=hashes(sources(ROOT)),status='passed',runs=EXPECTED)
        self.record=dict(ael=self.ael,behavior='passed',tests=2,local=local_hashes(ROOT))

    def test_direct_and_indirect(self):
        for code in ['import team_vm_assets as a','from team_vm_assets import recover','from . import team_vm_assets']:
            self.assertEqual(boundary(code),'failed')
        for code in ['import importlib','__import__("team_vm_assets")','def invalid']:
            self.assertEqual(boundary(code),'inconclusive')
        self.assertEqual(boundary('# import team_vm_assets'),'passed')

    def test_no_auto_pass(self):
        self.assertEqual(assess(self.record),'passed')
        for key,value,want in [('behavior','failed','failed'),('behavior','inconclusive','inconclusive'),('tests',0,'inconclusive')]:
            self.assertEqual(assess(dict(self.record,**{key:value})),want)
        self.ael['runs']=EXPECTED[:-1]
        self.assertEqual(assess(self.record),'inconclusive')
        self.ael['status']='failed'
        self.assertEqual(assess(self.record),'failed')

    def test_stale(self):
        for n in [*FILES,*self.record['local']]:
            dst=self.root/n
            dst.parent.mkdir(exist_ok=True)
            shutil.copyfile(ROOT/n,dst)
        self.assertEqual(assess(self.record,self.root),'passed')
        for name in [*FILES,*self.record['local']]:
            f=self.root/name
            original=f.read_bytes()
            f.write_bytes(original+b'\n# change')
            self.assertEqual(assess(self.record,self.root),'stale')
            f.write_bytes(original)

    def test_html(self):
        path=self.root/EVIDENCE
        self.assertEqual(panel(path),'')
        path.write_text('{')
        self.assertIn('判定保留',panel(path))
        self.record['utc']='<script>'
        path.write_text(json.dumps(self.record))
        page=review_page(self.root/'sandbox-specs.sqlite3','')
        self.assertIn('WBS-VM@1',page)
        self.assertNotIn('<script>',page)
        self.assertIn('合格',page)
        self.ael['hashes']={}
        path.write_text(json.dumps(self.record))
        self.assertIn('失効',panel(path))
