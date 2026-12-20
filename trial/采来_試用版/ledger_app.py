"""Local trial ledger. The generated design contains data only."""
from zipfile import BadZipFile
from openpyxl.utils.exceptions import InvalidFileException
import json,sqlite3,operator,re,sys
from pathlib import Path
from openpyxl import Workbook,load_workbook
from openpyxl.styles import Font,PatternFill
from contextlib import closing
import tkinter as tk
from tkinter import ttk,messagebox,filedialog
ROOT=Path(__file__).resolve().parent
D=json.loads((ROOT/'design.json').read_text('utf8'))
F=D['fields']
A=D['formula']
N=list(F)+([A[0]] if A else [])
G,S=D['group'],D['sums']
OPS={'*':operator.mul,'+':operator.add,'-':operator.sub}

def record(values):
    row={}
    for (key,kind),v in zip(F.items(),values,strict=True):
        s='' if v is None else str(v).strip()
        if not s or len(s)>180 or re.search(r'[\x00-\x1f]',s):raise ValueError(key+' を1～180文字で入力してください')
        if kind!='text':
            if not re.fullmatch('[0-9]{1,15}',s) or (kind=='positive' and int(s)==0):
                raise ValueError(key+' は15桁以内の'+('正の整数' if kind=='positive' else '0以上の整数')+'です')
            s=int(s)
        row[key]=s
    if A:
        name,left,op,right=A
        row[name]=OPS[op](row[left],row[right])
        if abs(row[name])>=10**15:raise ValueError('計算結果が15桁を超えました')
    return row

def connect(path):
    db=sqlite3.connect(path)
    db.execute('CREATE TABLE IF NOT EXISTS records(id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
    return db

def save(db,row,key=None):
    data=json.dumps(row,ensure_ascii=False)
    with db:
        if key:db.execute('UPDATE records SET payload=? WHERE id=?',(data,key))
        else:db.execute('INSERT INTO records(payload) VALUES(?)',(data,))

def read(db,query=''):
    for key,payload in db.execute('SELECT id,payload FROM records ORDER BY id'):
        row=json.loads(payload)
        if any(query.casefold() in str(v).casefold() for v in row.values()):yield key,row

def ingest(db,path):
    book=load_workbook(path,read_only=True,data_only=False,keep_links=False)
    try:
        rows=book.worksheets[0].values
        header=list(next(rows,()))
        if header not in (list(F),N):raise ValueError('先頭シートの見出しを入力例に合わせてください')
        count=0
        with db:
            for i,r in enumerate(rows,2):
                if all(v is None for v in r):continue
                try:row=record(r[:len(F)])
                except ValueError as e:raise ValueError(f'{i}行目　{e}') from e
                db.execute('INSERT INTO records(payload) VALUES(?)',(json.dumps(row,ensure_ascii=False),))
                count+=1
        return count
    finally:book.close()

def export(path,rows,sample=False):
    b=Workbook()
    w=b.active
    w.title='明細'
    w.append(list(F) if sample else N)
    totals={}
    for row in rows:
        w.append([row[k] for k in (F if sample else N)])
        if G and not sample:
            group=totals.setdefault(row[G],[0]*len(S))
            for i,k in enumerate(S):
                group[i]+=row[k]
                if abs(group[i])>=10**15:raise ValueError('合計が15桁を超えました')
    if G and not sample:
        t=b.create_sheet('集計')
        t.append([G,*S])
        for k,v in totals.items():t.append([k,*v])
    for sheet in b:
        sheet.freeze_panes='A2'
        sheet.auto_filter.ref=sheet.dimensions
        for cells in sheet.rows:
            for c in cells:
                if isinstance(c.value,str):c.data_type='s'
                if c.row==1:
                    c.font=Font(color='FFFFFF',bold=True)
                    c.fill=PatternFill('solid',fgColor='115E59')
                    sheet.column_dimensions[c.column_letter].width=21
    with open(path,'xb') as stream:b.save(stream)
    b.close()

def screen(root,db):
    root.title(D['title']+' ｜ 采来 試用')
    root.geometry('940x575')
    tk.Label(root,text='  '+D['title']+'    ｜    架空データ専用',anchor='w',bg='#10454a',fg='white',font=('Yu Gothic UI',16,'bold'),pady=15).pack(fill='x')
    box=ttk.Frame(root,padding=15)
    box.pack(fill='both',expand=True)
    form=ttk.Frame(box)
    form.pack(fill='x')
    entries=[]
    for i,k in enumerate(F):
        r,c=divmod(i,3)
        ttk.Label(form,text=k).grid(row=r,column=c*2,padx=6,pady=6)
        e=ttk.Entry(form,width=22)
        e.grid(row=r,column=c*2+1)
        entries.append(e)
    bar=ttk.Frame(box)
    bar.pack(fill='x',pady=12)
    q=ttk.Entry(bar,width=17)
    tree=ttk.Treeview(box,columns=list(range(len(N))),show='headings')
    for i,k in enumerate(N):
        tree.heading(i,text=k)
        tree.column(i,width=95,minwidth=40)
    scroll=ttk.Scrollbar(box,command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    status=tk.StringVar()
    ttk.Label(box,textvariable=status).pack(side='bottom',pady=8)
    scroll.pack(side='right',fill='y')
    tree.pack(fill='both',expand=True)
    def refresh(*args):
        tree.delete(*tree.get_children())
        for key,row in read(db,q.get()):tree.insert('','end',iid=str(key),values=[row[k] for k in N])
        status.set(f'{len(tree.get_children())} 件表示　｜　編集は行を選択して「更新」。取込は追加、出力は全件です。')
    def select(event):
        if tree.selection():
            row=json.loads(db.execute('SELECT payload FROM records WHERE id=?',tree.selection()[:1]).fetchone()[0])
            for e,k in zip(entries,F):e.delete(0,'end');e.insert(0,row[k])
    def act(label):
        try:
            if label=='Excel取込':
                path=filedialog.askopenfilename(initialdir=ROOT,filetypes=[('Excel','*.xlsx')])
                if not path:return
                count=ingest(db,path)
                refresh()
                status.set(f'{count}件追加しました')
            elif label=='全件出力':
                path=filedialog.asksaveasfilename(initialdir=ROOT,defaultextension='.xlsx',filetypes=[('Excel','*.xlsx')],confirmoverwrite=False)
                if path:
                    export(path,(r for _,r in read(db)))
                    status.set('保存しました　'+Path(path).name)
            else:
                if label=='更新' and not tree.selection():raise ValueError('更新する行を選択してください')
                save(db,record([e.get() for e in entries]),tree.selection()[0] if label=='更新' else None)
                for e in entries:e.delete(0,'end')
                refresh()
        except (BadZipFile,InvalidFileException,KeyError):messagebox.showerror('取込できません','入力例と同じ形式の有効なxlsxを指定してください')
        except FileExistsError:messagebox.showerror('保存できません','別のファイル名を指定してください')
        except (ValueError,OSError,sqlite3.Error) as exc:messagebox.showerror('処理できません',str(exc))
    buttons={}
    for label in ('登録','更新','Excel取込','全件出力'):
        buttons[label]=ttk.Button(bar,text=label,command=lambda l=label:act(l))
        buttons[label].pack(side='left',padx=4)
    ttk.Label(bar,text='　検索 ').pack(side='left')
    q.pack(side='left')
    q.bind('<KeyRelease>',refresh)
    tree.bind('<<TreeviewSelect>>',select)
    refresh()
    return entries,buttons,tree,q,refresh

if __name__=='__main__':
    with closing(connect(ROOT/'trial.sqlite3')) as db:
        root=tk.Tk()
        screen(root,db)
        root.mainloop()
