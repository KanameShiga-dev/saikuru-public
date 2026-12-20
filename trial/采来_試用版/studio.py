"""Editable multi-page desktop views bound to the generated data store."""
from relation_app import ROOT,D,T,names,fields,parent,Store
import tkinter as tk
from tkinter import ttk,simpledialog,messagebox,colorchooser
import json
from copy import deepcopy
FILE=ROOT/'pages.json'
def defaults():
    pages=[]
    for i,t in enumerate(T):
        cols=t['columns']
        cards=[]
        def add(kind,label,x,y,w,h,field=-1):
            cards.append(dict(kind=kind,text=label,x=x,y=y,w=w,h=h,table=i,field=field,color=D['color']))
        add('見出し',names[i],15,10,700,44)
        add('件数','件数',750,10,170,44)
        for j,k in enumerate(fields(i)):
            add('入力',k,15+j%cols*(920//cols),65+j//cols*43,910//cols,40,j)
        y=75+((len(fields(i))+cols-1)//cols)*43
        add('登録','登録',15,y,130,36)
        add('更新','更新',155,y,130,36)
        add('検索','検索',310,y,320,36)
        add('一覧','一覧',15,y+48,910,215)
        if D.get('style')=='list':
            cards[-1]['y']=60
            for c in cards[2:-1]:c['y']+=225
        if D.get('drawing',{}).get('table')==i:
            add('描画部品',D['drawing']['title'],945,60,400,160)
        if D.get('widget',{}).get('table')==i:
            add('独自部品',D['widget']['title'],945,60,385,120)
        pages.append(dict(name=names[i],cards=cards))
    return pages

def studio(root,db):
    root.title(D['title']+' ｜ 業務画面')
    root.geometry('1120x760')
    pages=json.loads(FILE.read_text('utf8')) if FILE.exists() else defaults()
    bar=ttk.Frame(root,padding=6);bar.pack(fill='x')
    nav=ttk.Combobox(bar,state='readonly',width=16)
    nav.pack(side='left')
    mode=tk.BooleanVar()
    holder=ttk.Frame(root);holder.pack(fill='both',expand=True)
    canvas=tk.Canvas(holder,bg='#edf3f6',scrollregion=(0,0,1900,1500))
    for side,orient,view,conf in [('right','vertical',canvas.yview,'yscrollcommand'),('bottom','horizontal',canvas.xview,'xscrollcommand')]:
        sc=ttk.Scrollbar(holder,orient=orient,command=view)
        sc.pack(side=side,fill='y' if side=='right' else 'x')
        canvas.configure(**{conf:sc.set})
    canvas.pack(fill='both',expand=True)
    status=tk.StringVar()
    ttk.Label(root,textvariable=status).pack(fill='x')
    def navigate(index):
        nav.configure(values=[p['name'] for p in pages]);nav.current(index);render()
    def page():return pages[nav.current()]
    def persist():
        temp=FILE.with_suffix('.tmp')
        temp.write_text(json.dumps(pages,ensure_ascii=False,indent=2),'utf8')
        temp.replace(FILE)
        status.set('画面を保存しました')
    def newpage():
        name=simpledialog.askstring('新しいページ','ページ名')
        if name and name not in nav['values']:
            pages.append(dict(name=name,cards=[]));mode.set(True);navigate(len(pages)-1)
    def props(card=None):
        win=tk.Toplevel(root);win.title('部品設定');win.grab_set()
        item=deepcopy(card) if card else dict(kind='見出し',table=0,field=0,text='',color=D['color'],x=25,y=60,w=270,h=48)
        def pick(title,values,index):
            ttk.Label(win,text=title).pack()
            w=ttk.Combobox(win,values=values,state='readonly',width=32)
            w.current(index);w.pack(padx=15);return w
        kinds=['見出し','説明','入力','登録','更新','一覧','検索','件数','移動']
        if 'drawing' in D:kinds.append('描画部品')
        if 'widget' in D:kinds.append('独自部品')
        kind=pick('部品',kinds,kinds.index(item['kind']))
        table=pick('データ元',names,item['table'])
        field=pick('入力項目',list(fields(item['table'])),max(0,item['field']))
        def change(*_):
            field.configure(values=list(fields(table.current())));field.current(0)
        table.bind('<<ComboboxSelected>>',change)
        dest=pick('移動先',nav['values'],item.get('target',0))
        ttk.Label(win,text='表示名・説明文').pack()
        text=ttk.Entry(win,width=35);text.insert(0,item['text']);text.pack()
        def apply():
            item.update(kind=kind.get(),table=table.current(),field=field.current(),text=text.get() or kind.get(),target=dest.current())
            if card is None:page()['cards'].append(item)
            else:card.update(item)
            win.destroy();render()
        def remove():
            page()['cards'].remove(card);win.destroy();render()
        ttk.Button(win,text='色を選ぶ',command=lambda:item.update(color=colorchooser.askcolor(parent=win)[1] or item['color'])).pack()
        ttk.Button(win,text='適用',command=apply).pack(pady=6)
        if card is not None:ttk.Button(win,text='部品を削除',command=remove).pack()
    def render(*_):
        for w in canvas.winfo_children():w.destroy()
        canvas.delete('all')
        status.set('ドラッグで移動、右下でサイズ変更、ダブルクリックで設定。変更後に画面保存を押してください。' if mode.get() else '一覧から選択して更新できます。')
        inputs={};trees=[];queries={};selected={}
        def select(tree,i):
            if not tree.selection():return
            key=int(tree.selection()[0]);selected[i]=key
            r=next(r for r in db.rows(i) if r[0]==key)
            for j,k in enumerate(fields(i).values()):
                if (i,j) not in inputs:continue
                entry=inputs[i,j]
                if parent(k)!=None:entry.current([v[0] for v in db.rows(parent(k))].index(r[j+1]))
                else:entry.delete(0,'end');entry.insert(0,r[j+1])
        def fill():
            for tree,i in trees:
                tree.delete(*tree.get_children())
                q=queries[i].get().casefold() if i in queries else ''
                refs={j:{r[0]:str(r[0])+' ｜ '+str(r[1]) for r in db.rows(parent(k))} for j,k in enumerate(fields(i).values()) if parent(k)!=None}
                for key,*row in db.rows(i):
                    for j,opts in refs.items():row[j]=opts[row[j]]
                    if q in str(row).casefold():tree.insert('','end',iid=str(key),values=[key,*row])
        def save(i,update):
            if update and i not in selected:return messagebox.showwarning('更新','一覧の行を選んでください')
            vals=[]
            for j,k in enumerate(fields(i).values()):
                if (i,j) not in inputs:return messagebox.showwarning('項目不足','この表の全入力項目を配置してください')
                v=inputs[i,j].get()
                vals.append(v.split(' ｜ ')[0] if parent(k)!=None else v)
            try:
                with db.tx():db.write(i,vals,selected[i] if update else None)
            except ValueError as e:return messagebox.showerror('入力確認',str(e))
            except Exception as e:
                if not hasattr(e,'sqlite_errorcode') and not getattr(e,'sqlstate',None):raise
                return messagebox.showerror('登録中止','入力値、業務規則、参照先を確認してください。')
            render();status.set('保存しました')
        def draw(c):
            i,k,j=c['table'],c['kind'],c['field']
            frame=tk.Frame(canvas,bg='white')
            obj=canvas.create_window(c['x'],c['y'],width=c['w'],height=c['h'],window=frame,anchor='nw')
            if mode.get():
                label=tk.Label(frame,text=c['text']+'  / '+k,bg=c['color'],fg='white',cursor='fleur')
                label.pack(fill='both',expand=True)
                grip=tk.Label(frame,text='◢',cursor='size_nw_se')
                grip.place(relx=1,rely=1,anchor='se')
                def start(e):frame.drag=e.x_root,e.y_root,c.copy()
                def move(e):
                    x,y,old=frame.drag
                    if e.widget==grip:
                        c.update(w=max(65,min(1900-c['x'],old['w']+e.x_root-x)),h=max(26,min(region-c['y'],old['h']+e.y_root-y)))
                        canvas.itemconfigure(obj,width=c['w'],height=c['h'])
                    else:
                        c.update(x=max(0,min(1900-c['w'],old['x']+e.x_root-x)),y=max(0,min(region-c['h'],old['y']+e.y_root-y)))
                        canvas.coords(obj,c['x'],c['y'])
                for w in (label,grip):
                    w.bind('<ButtonPress-1>',start);w.bind('<B1-Motion>',move)
                label.bind('<Double-Button-1>',lambda e:props(c))
            elif k=='描画部品':
                from drawing import draw as custom
                custom(frame,db,D['drawing'])
            elif k=='独自部品':
                from widget_runtime import draw as draw_widget
                draw_widget(frame,db,D['widget'])
            elif k in ('入力','検索'):
                ttk.Label(frame,text=c['text']).pack(side='left',padx=5)
                if k=='検索':
                    w=queries[i]=ttk.Entry(frame);w.bind('<KeyRelease>',lambda e:fill())
                else:
                    ref=parent(list(fields(i).values())[j])
                    w=inputs[i,j]=ttk.Entry(frame) if ref is None else ttk.Combobox(frame,state='readonly',values=[str(r[0])+' ｜ '+str(r[1]) for r in db.rows(ref)])
                w.pack(side='left',fill='x',expand=True)
            elif k=='一覧':
                tree=ttk.Treeview(frame,columns=list(range(len(fields(i))+1)),show='headings',selectmode='browse')
                for n,title in enumerate(['ID',*fields(i)]):
                    tree.heading(n,text=title);tree.column(n,width=80)
                tree.pack(fill='both',expand=True);trees.append((tree,i))
                tree.bind('<<TreeviewSelect>>',lambda e:select(tree,i))
            elif k in ('登録','更新','移動'):
                tk.Button(frame,text=c['text'],bg=c['color'],fg='white',command=lambda:navigate(c['target']) if k=='移動' else save(i,k=='更新')).pack(fill='both',expand=True)
            else:
                text=c['text']+('  '+str(len(db.rows(i))) if k=='件数' else '')
                tk.Label(frame,text=text,bg=c['color'],fg='white',wraplength=c['w'],font=('Yu Gothic UI',14 if k=='見出し' else 10)).pack(fill='both',expand=True)
        region=max([1500]+[c['y']+c['h']+100 for c in page()['cards']])
        canvas.configure(scrollregion=(0,0,1900,region))
        for c in page()['cards']:draw(c)
        fill()
    nav.bind('<<ComboboxSelected>>',render)
    ttk.Checkbutton(bar,text='設計モード',variable=mode,command=render).pack(side='left')
    for name,fn in [('空白ページ追加',newpage),('部品追加',props),('画面保存',persist)]:
        ttk.Button(bar,text=name,command=fn).pack(side='left',padx=4)
    if T[0].get('procedures'):
        from procedure_runtime import panel
        ttk.Button(bar,text='業務処理',command=lambda:panel(root,db,render)).pack(side='left')
    navigate(0)
    return nav,mode,pages,render,persist,canvas,navigate

def launch():
    root=tk.Tk()
    external=messagebox.askyesnocancel('保存先','はい  PostgreSQL（試験専用）\nいいえ  このフォルダーのSQLite',parent=root)
    if external is None:root.destroy();return
    try:db=Store(external)
    except Exception as exc:
        messagebox.showerror('接続中止','設定を確認してください。'+type(exc).__name__)
        root.destroy();return
    try:
        studio(root,db)
        root.mainloop()
    finally:db.close()
