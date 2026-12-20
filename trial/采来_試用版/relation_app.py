import json,os,re,sqlite3,hashlib,sys
from pathlib import Path
from contextlib import closing
import tkinter as tk
from tkinter import ttk,messagebox,filedialog,colorchooser
from openpyxl import Workbook,load_workbook
from zipfile import BadZipFile
ROOT=Path(__file__).resolve().parent
D=json.loads((ROOT/'design.json').read_text('utf8'))
T=D['tables']
names=[t['name'] for t in T]
prefix='wbs_'+hashlib.sha256(json.dumps([D['project'],[t['fields'] for t in T]],ensure_ascii=False).encode()).hexdigest()[:16]
def table(i):return prefix+'_t'+str(i)
def fields(i):return T[i]['fields']
def parent(kind):return names.index(kind[4:]) if kind.startswith('ref:') else None

class Store:
    def __init__(self,external=False):
        self.external=external
        if external:
            sys.path.insert(0,str(ROOT/'driver'))
            import psycopg
            host=os.environ['SAI_DB_HOST']
            self.db=psycopg.connect(host=host,port=int(os.environ['SAI_DB_PORT']),dbname=os.environ['SAI_DB_NAME'],user=os.environ['SAI_DB_USER'],password=os.environ['SAI_DB_PASSWORD'],connect_timeout=6,sslmode='disable' if host=='127.0.0.1' else 'verify-full',options='-c search_path=trial -c statement_timeout=8000',autocommit=True)
        else:
            self.db=sqlite3.connect(ROOT/'trial.sqlite3')
            self.db.execute('pragma foreign_keys=on')
        with self.tx():
            for i in range(len(T)):
                defs=['id '+('BIGSERIAL' if external else 'INTEGER')+' PRIMARY KEY']
                for j,k in enumerate(fields(i).values()):
                    col='c'+str(j)
                    typ='TEXT' if k=='text' else 'BIGINT'
                    if parent(k)!=None:typ+=' REFERENCES '+table(parent(k))+'(id)'
                    defs.append(col+' '+typ+' NOT NULL')
                from rule_runtime import compile_rules
                checks,sql=compile_rules(T[i],table(i),external)
                defs.extend(checks)
                self.query('CREATE TABLE IF NOT EXISTS '+table(i)+' ('+','.join(defs)+')')
                for statement in sql:self.query(statement)
            from procedure_runtime import install
            install(self)
    def tx(self):return self.db.transaction() if self.external else self.db
    def query(self,s,args=()):return self.db.execute(s.replace('?','%s') if self.external else s,args)
    def close(self):self.db.close()
    def rows(self,i):return self.query('SELECT * FROM '+table(i)+' ORDER BY id').fetchall()
    def write(self,i,values,key=None):
        data=[]
        for (f,k),v in zip(fields(i).items(),values,strict=True):
            if v in (None,'') and any(r[:3]==['calc','UPDATE' if key else 'INSERT',len(data)] for r in T[i].get('rules',[])):v=0
            s=str(v).strip() if v is not None else ''
            if not s or len(s)>160 or re.search(r'[\x00-\x1f]',s):raise ValueError(f+' を入力してください')
            if k!='text':
                if not re.fullmatch('[0-9]{1,15}',s) or (k!='integer' and int(s)<1):raise ValueError(f+' の数値が不正です')
                s=int(s)
            data.append(s)
        cols=['c'+str(j) for j in range(len(data))]
        if key is None:
            sql='INSERT INTO '+table(i)+' ('+','.join(cols)+') VALUES ('+','.join(['?']*len(data))+') RETURNING id'
            return self.query(sql,data).fetchone()[0]
        self.query('UPDATE '+table(i)+' SET '+','.join(c+'=?' for c in cols)+' WHERE id=?',data+[key])
    def export(self,path):
        b=Workbook()
        b.remove(b.active)
        for i,n in enumerate(names):
            sheet=b.create_sheet(n)
            sheet.append(['ID',*fields(i)])
            for r in self.rows(i):sheet.append(r)
            for row in sheet:
                for c in row:
                    if isinstance(c.value,str):c.data_type='s'
                    sheet.column_dimensions[c.column_letter].width=19
            sheet.freeze_panes='B2'
        with open(path,'xb') as f:b.save(f)
        b.close()
    def ingest(self,path):
        book=load_workbook(path,read_only=True,keep_links=False)
        mapping=[]
        try:
            with self.tx():
                for i,n in enumerate(names):
                    rows=book[n].values
                    if list(next(rows,[]))!=['ID',*fields(i)]:raise ValueError(n+' の見出しが不正です')
                    ids={}
                    for key,*r in rows:
                        if type(key)!=int or key<=0 or key in ids:raise ValueError('IDが不正または重複しています')
                        for j,k in enumerate(fields(i).values()):
                            if parent(k)!=None:r[j]=mapping[parent(k)][r[j]]
                        ids[key]=self.write(i,r)
                    mapping.append(ids)
        finally:book.close()

def default_layout():
    return [dict(color=D['color'],positions=[list(divmod(j,t['columns'])) for j in range(len(t['fields']))]) for t in T]

def screen(root,db):
    path=ROOT/'layout.json'
    layout=json.loads(path.read_text('utf8')) if path.exists() else default_layout()
    root.title(D['title']+' ｜ '+('PostgreSQL' if db.external else 'SQLite')+' ｜ 試用')
    root.geometry('1040x650')
    top=tk.Frame(root,bg='#173641',pady=10)
    top.pack(fill='x')
    tk.Label(top,text='  '+D['title'],bg='#173641',fg='white',font=('Yu Gothic UI',16,'bold')).pack(side='left')
    tabs=ttk.Notebook(root)
    chooser=ttk.Combobox(top,state='readonly',values=names,width=18)
    chooser.current(0)
    chooser.pack(side='left',padx=10)
    chooser.bind('<<ComboboxSelected>>',lambda e:tabs.select(chooser.current()))
    tabs.bind('<<NotebookTabChanged>>',lambda e:chooser.current(tabs.index('current')))
    tabs.pack(fill='both',expand=True,padx=12,pady=10)
    views=[]
    def display(r):return str(r[0])+' ｜ '+str(r[1])
    def refresh(*_):
        for i,v in enumerate(views):
            refs={}
            for j,k in enumerate(fields(i).values()):
                if parent(k)!=None:
                    refs[j]={r[0]:display(r) for r in db.rows(parent(k))}
                    v['entries'][j]['values']=list(refs[j].values())
            tree=v['tree']
            tree.delete(*tree.get_children())
            for key,*r in db.rows(i):
                for j,options in refs.items():r[j]=options[r[j]]
                if v['search'].get().casefold() in str(r).casefold():tree.insert('','end',iid=str(key),values=[key,*r])
    def safe(fn):
        try:fn()
        except (ValueError,KeyError,IndexError,OSError,BadZipFile,sqlite3.Error) as e:
            messagebox.showerror('処理中止',str(e) if type(e)==ValueError else '入力・参照先・ファイル名を確認してください。既存ファイルへの上書きはできません。')
        except Exception as e:
            if not type(e).__module__.startswith('psycopg'):raise
            messagebox.showerror('DBエラー','参照先または接続を確認してください。')
    def page(i,n):
        pane=ttk.Frame(tabs,padding=12)
        tabs.add(pane,text='  '+n+'  ')
        heading=tk.Label(pane,text=n,anchor='w',fg='white',padx=10,pady=7,font=('Yu Gothic UI',13,'bold'))
        heading.pack(fill='x')
        frame=ttk.Frame(pane)
        frame.pack(fill='x',pady=6)
        surface=tk.Canvas(frame,height=min(225,40*((len(fields(i))+T[i]['columns']-1)//T[i]['columns'])),highlightthickness=0)
        vs=ttk.Scrollbar(frame,command=surface.yview)
        vs.pack(side='right',fill='y')
        surface.configure(yscrollcommand=vs.set)
        surface.pack(fill='x',expand=True)
        form=ttk.Frame(surface)
        win=surface.create_window(0,0,window=form,anchor='nw')
        surface.bind('<Configure>',lambda e:surface.itemconfigure(win,width=e.width))
        form.bind('<Configure>',lambda e:surface.configure(scrollregion=surface.bbox('all')))
        cells=[];entries=[]
        for f,k in fields(i).items():
            cell=ttk.Frame(form)
            cells.append(cell)
            ttk.Label(cell,text=f).pack(side='left',padx=5)
            w=ttk.Combobox(cell,state='readonly') if parent(k)!=None else ttk.Entry(cell)
            w.pack(side='left',fill='x',expand=True)
            entries.append(w)
        def arrange():
            for cell in cells:
                cell.grid_forget()
                cell.place_forget()
            if 'pixels' in layout[i]:
                form.configure(height=max(y+45 for x,y,w in layout[i]['pixels']))
                heading.config(bg=layout[i]['color'])
                for cell,(x,y,width) in zip(cells,layout[i]['pixels']):
                    cell.place(x=x,y=y,width=width,height=36)
                return
            heading.config(bg=layout[i]['color'])
            for cell,(y,x) in zip(cells,layout[i]['positions']):
                form.columnconfigure(x,weight=1)
                cell.grid(row=y,column=x,padx=4,pady=3,sticky='ew')
        arrange()
        bar=ttk.Frame(pane)
        bar.pack(fill='x',pady=6)
        search=ttk.Entry(bar)
        tree=ttk.Treeview(pane,columns=list(range(len(entries)+1)),show='headings',selectmode='browse')
        for j,h in enumerate(['ID',*fields(i)]):
            tree.heading(j,text=h)
            tree.column(j,width=60 if not j else 120)
        scroll=ttk.Scrollbar(pane,command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y')
        hs=ttk.Scrollbar(pane,orient='horizontal',command=tree.xview)
        hs.pack(side='bottom',fill='x')
        tree.configure(xscrollcommand=hs.set)
        tree.pack(fill='both',expand=True)
        def edit(*_):
            if tree.selection():
                for w,x in zip(entries,tree.item(tree.selection()[0],'values')[1:]):
                    if isinstance(w,ttk.Combobox):w.set(x)
                    else:w.delete(0,'end');w.insert(0,x)
        def save(update):
            if update and not tree.selection():raise ValueError('更新する行を選んでください')
            vals=[w.get().split(' ｜ ')[0] if isinstance(w,ttk.Combobox) else w.get() for w in entries]
            with db.tx():db.write(i,vals,int(tree.selection()[0]) if update else None)
            refresh()
        def design():
            dialog=tk.Toplevel(root)
            dialog.title('画面設計 ｜ '+n)
            coords=[]
            color=tk.StringVar(value=layout[i]['color'])
            ttk.Label(dialog,text='項目ごとに行と列（1～3）を指定').grid(row=0,columnspan=3,padx=12,pady=10)
            for j,(f,(r,c)) in enumerate(zip(fields(i),layout[i]['positions']),1):
                ttk.Label(dialog,text=f).grid(row=j,column=0)
                pair=[]
                for x,(value,limit) in enumerate(((r,max(len(entries),r+1)),(c,3)),1):
                    w=ttk.Combobox(dialog,values=list(range(1,limit+1)),width=6,state='readonly')
                    w.current(value);w.grid(row=j,column=x,pady=3)
                    pair.append(w)
                coords.append(pair)
            def apply():
                pos=[[w.current() for w in pair] for pair in coords]
                if len(set(map(tuple,pos)))!=len(pos):raise ValueError('配置が重複しています')
                layout[i]=dict(positions=pos,color=color.get())
                path.write_text(json.dumps(layout),'utf8')
                arrange();dialog.destroy()
            ttk.Button(dialog,text='見出し色',command=lambda:color.set(colorchooser.askcolor(parent=dialog)[1] or color.get())).grid(row=len(entries)+1,column=0)
            ttk.Button(dialog,text='配置を保存',command=lambda:safe(apply)).grid(row=len(entries)+1,column=1,columnspan=2,pady=10)
        def free():
            dialog=tk.Toplevel(root)
            dialog.title('自由配置 ｜ '+n)
            ttk.Label(dialog,text='項目をドラッグで移動　｜　右端の ↔ をドラッグで幅を変更　｜　行列に戻すときは「画面設計」で保存').pack(pady=10)
            area=tk.Canvas(dialog,width=960,height=max(300,len(entries)*36+20),bg='#f0f6f6',highlightthickness=0)
            area.pack(padx=8)
            boxes=[]
            initial=layout[i].get('pixels',[[c*314,r*36,295] for r,c in layout[i]['positions']])
            def movable(label,pos):
                x,y,width=pos
                box=tk.Frame(area,bg='#105568')
                box.place(x=x,y=y,width=width,height=30)
                boxes.append(box)
                handle=tk.Label(box,text='↔',cursor='size_we',bg='#cce9e4',width=3)
                handle.pack(side='right',fill='y')
                name=tk.Label(box,text=label,cursor='fleur',anchor='w',fg='white',bg='#105568',padx=8)
                name.pack(fill='both',expand=True)
                def start(e):box.drag=(e.x_root,e.y_root,box.winfo_x(),box.winfo_y(),box.winfo_width())
                def drag(e):
                    ox,oy,bx,by,bw=box.drag
                    if e.widget==handle:box.place_configure(width=max(130,min(960-bx,bw+e.x_root-ox)))
                    else:box.place_configure(x=max(0,min(960-bw,bx+e.x_root-ox)),y=max(0,min(max(260,len(entries)*36),by+e.y_root-oy)))
                for widget in (name,handle):
                    widget.bind('<ButtonPress-1>',start)
                    widget.bind('<B1-Motion>',drag)
            for label,pos in zip(fields(i),initial):movable(label,pos)
            def persist():
                pixels=[[b.winfo_x(),b.winfo_y(),b.winfo_width()] for b in boxes]
                for a,(x,y,w) in enumerate(pixels):
                    for u,v,h in pixels[:a]:
                        if abs(v-y)<36 and x<u+h and u<x+w:raise ValueError('項目が重なっています')
                layout[i]['pixels']=pixels
                path.write_text(json.dumps(layout),'utf8')
                arrange()
                dialog.destroy()
            ttk.Button(dialog,text='自由配置を保存',command=lambda:safe(persist)).pack(pady=10)
        buttons={}
        for label,fn in [('登録',lambda:save(False)),('更新',lambda:save(True)),('画面設計',design),('自由配置',free)]:
            buttons[label]=ttk.Button(bar,text=label,command=lambda fn=fn:safe(fn))
            buttons[label].pack(side='left',padx=4)
        ttk.Label(bar,text='　検索 ').pack(side='left')
        search.pack(side='left')
        search.bind('<KeyRelease>',refresh)
        tree.bind('<<TreeviewSelect>>',edit)
        views.append(dict(entries=entries,tree=tree,buttons=buttons,search=search))
    for i,n in enumerate(names):page(i,n)
    def excel(imp):
        file=(filedialog.askopenfilename if imp else filedialog.asksaveasfilename)(initialdir=ROOT,defaultextension='.xlsx',filetypes=[('Excel','*.xlsx')])
        if file:
            if imp:db.ingest(file);refresh()
            else:db.export(file)
    for label,imp in [('全表出力',False),('Excel追加取込',True)]:
        ttk.Button(top,text=label,command=lambda imp=imp:safe(lambda:excel(imp))).pack(side='right',padx=8)
    refresh()
    return views

def main(external):
    root=tk.Tk()
    root.withdraw()
    try:db=Store(external)
    except Exception as exc:
        messagebox.showerror('接続中止','接続設定・権限を確認してください。別のDBには切り替えません。 '+type(exc).__name__)
        root.destroy();return
    with closing(db):
        screen(root,db)
        root.deiconify()
        root.mainloop()
