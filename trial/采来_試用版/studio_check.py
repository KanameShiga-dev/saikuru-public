from studio import *
from unittest.mock import patch
from contextlib import closing
with closing(Store()) as db:
    root=tk.Tk()
    root.geometry('1120x760+5000+5000')
    errors=[]
    root.report_callback_exception=lambda *args:errors.append(args)
    nav,mode,pages,render,persist,canvas,go=studio(root,db)
    def widgets(w):
        for child in w.winfo_children():
            yield child
            yield from widgets(child)
    def click(w,name):
        next(c for c in widgets(w) if c.winfo_class() in ('TButton','Button') and c.cget('text')==name).invoke()
    for i in range(len(T)):
        go(i)
        before=len(db.rows(i))
        for w in widgets(canvas):
            if w.winfo_class()=='TEntry':w.insert(0,'23')
            if w.winfo_class()=='TCombobox':w.current(0)
        click(canvas,'登録')
        assert len(db.rows(i))==before+1,errors
    with patch.object(simpledialog,'askstring',return_value='試験用空白ページ'):click(root,'空白ページ追加')
    assert not pages[-1]['cards']
    click(root,'部品追加')
    click(root,'適用')
    assert pages[-1]['cards']
    root.update()
    label=canvas.winfo_children()[0].winfo_children()[0]
    label.event_generate('<ButtonPress-1>',x=2,y=2)
    label.event_generate('<B1-Motion>',x=32,y=42)
    root.update()
    assert pages[-1]['cards'][0]['x']==55,errors
    persist()
    root.destroy()
    root=tk.Tk();root.withdraw()
    assert studio(root,db)[2]==pages
    root.destroy()
    assert not errors,errors
