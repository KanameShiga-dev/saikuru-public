from ledger_app import *
from tempfile import TemporaryDirectory
from unittest.mock import patch
def check():
    values=['架空商品A' if kind=='text' else i+2 for i,kind in enumerate(F.values())]
    row=record(values)
    if A:
        k,l,op,r=A
        assert row[k]=={'*':row[l]*row[r],'+':row[l]+row[r],'-':row[l]-row[r]}[op]
    with TemporaryDirectory(dir=ROOT) as name:
        d=Path(name)
        export(d/'sample.xlsx',[row,row],True)
        with closing(connect(d/'test.db')) as db:
            assert ingest(db,d/'sample.xlsx')==2
            b=Workbook()
            b.active.append(list(F))
            b.active.append(values)
            b.active.append([None,*values[1:]] if len(F)>1 else ['X'*190])
            b.save(d/'bad.xlsx')
            try:ingest(db,d/'bad.xlsx')
            except ValueError:pass
            else:raise AssertionError('rollback')
            assert len(list(read(db)))==2
        with closing(connect(d/'test.db')) as db:
            assert list(read(db))==[(1,row),(2,row)]
            root=tk.Tk()
            root.withdraw()
            e,buttons,tree,q,refresh=screen(root,db)
            errors=[]
            root.report_callback_exception=lambda *args:errors.append(args)
            with patch.object(messagebox,'showerror',side_effect=AssertionError):
                for entry,v in zip(e,values):entry.insert(0,v)
                buttons['登録'].invoke()
                assert len(tree.get_children())==3
                tree.selection_set('3')
                root.update()
                e[0].delete(0,'end')
                e[0].insert(0,'17')
                buttons['更新'].invoke()
                edited=record([17,*values[1:]])
                assert list(read(db))[-1]==(3,edited)
                q.insert(0,'not-present')
                refresh()
                assert not tree.get_children()
                q.delete(0,'end')
                with patch.object(filedialog,'askopenfilename',return_value=d/'sample.xlsx'):buttons['Excel取込'].invoke()
                with patch.object(filedialog,'asksaveasfilename',return_value=d/'out.xlsx'):buttons['全件出力'].invoke()
            root.destroy()
            assert not errors,errors
            b=load_workbook(d/'out.xlsx')
            assert b.active.max_row==6 and list(b.active.values)[1]==tuple(row.values())
            if G:
                data=list(b['集計'].values)[1:]
                assert [sum(v[i+1] for v in data) for i in range(len(S))]==[4*row[k]+edited[k] for k in S]
            b.close()
            try:export(d/'out.xlsx',[])
            except FileExistsError:pass
            else:raise AssertionError('overwrite')
        if '--build' in sys.argv:export(ROOT/'入力例.xlsx',[row],True)
if __name__=='__main__':check();print('OK')
