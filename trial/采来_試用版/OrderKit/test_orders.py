from pathlib import Path
from tempfile import TemporaryDirectory
import unittest,csv
from openpyxl import load_workbook
from orders import generate

class TestOrders(unittest.TestCase):
    def setUp(self):
        t=TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.f=Path(t.name)/'demo.csv'

    def read(self,text,encoding='utf-8'):
        self.f.write_text(text,encoding=encoding)
        path,_,count=generate(self.f)
        b=load_workbook(path)
        self.addCleanup(b.close)
        return list(b['商品別集計'].values)[3:],list(b['警告'].values)[3:],count

    def test_normal(self):
        r,w,n=self.read(Path('受注例.csv').read_text(encoding='utf-8-sig'),'utf-8-sig')
        self.assertEqual(dict((k,(q,y)) for k,q,y in r),{'ノート':(3,480),'ボールペン':(5,500),'付箋':(4,320),'合計':(12,1300)})
        self.assertEqual((w,n),([],0))

    def test_empty(self):
        for text in ['', '商品名,数量,単価\n']:
            self.assertEqual(self.read(text),([('合計',0,0)],[],0))

    def test_bad_rows(self):
        r,w,n=self.read(Path('警告例.csv').read_text(encoding='utf-8-sig'))
        self.assertEqual(r,[('ノート',3,480),('合計',3,480)])
        self.assertEqual([v[0] for v in w],[3,4,5])
        self.assertEqual(n,3)

    def test_legacy(self):
        r,_,_=self.read('単価,商品名,数量\n500,"赤,青",2','cp932')
        self.assertEqual(r[0],('赤,青',2,1000))

    def test_invalid_values(self):
        r,w,n=self.read('商品名,数量,単価\nA,1.2,3\nA,0,3\nB,1,-4\nC,2\nD,1,0')
        self.assertEqual((n,r[-1]),(4,('合計',1,0)))

    def test_formula_as_text(self):
        self.assertEqual(self.read('商品名,数量,単価\n=1+2,2,3')[0][0],('=1+2',2,6))
        b=load_workbook(next(self.f.parent.glob('*.xlsx')))
        self.assertEqual(b.active['A4'].data_type,'s')
        b.close()

    def test_reject(self):
        for text in ['商品名,単価\nA,3','数量,数量,商品名,単価','商品名,数量,単価\nA,999999999999999,2']:
            with self.assertRaises(ValueError): self.read(text)
        with self.assertRaises(csv.Error):self.read('商品名,数量,単価\n"broken')
        self.assertFalse(list(self.f.parent.glob('*.xlsx')))

    def test_preserve(self):
        self.f.write_bytes(b'')
        one=generate(self.f)[0]
        before=one.read_bytes()
        two=generate(self.f)[0]
        self.assertNotEqual(one,two)
        self.assertEqual(one.read_bytes(),before)

if __name__=='__main__':unittest.main()
