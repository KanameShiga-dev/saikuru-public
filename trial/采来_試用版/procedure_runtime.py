"""Parameterized SQLite execution and PostgreSQL procedure emission."""
import operator
from transitions import COMPARE,compute,sql,condition,ExecutionLimit
from tkinter import ttk,messagebox
import tkinter as tk
OPS={'<':operator.lt,'<=':operator.le,'=':operator.eq,'<>':operator.ne,'>':operator.gt,'>=':operator.ge}
MATH={'+':operator.add,'-':operator.sub,'*':operator.mul}
def ident(i):
    if type(i)!=int or i<0:raise ValueError('index')
    return str(i)
def compile_steps(proc,table):
    def col(i):return 'c'+ident(i)
    def arg(i):return 'a'+ident(i)
    def op(s,allowed):
        if s not in allowed:raise ValueError('operator')
        return s
    for step in proc['steps']:
        if step[0]=='recur':yield 'recur',step[1]
        elif step[0]=='for':
            yield 'for',(step[1],step[2])
        elif step[0]=='end':yield 'end',None
        elif step[0]=='dynamic':
            from batch_sql import statements
            for q in statements(step,table):yield 'insert',q
        elif step[0]=='guard':
            _,i,s,b=step
            yield 'guard',arg(i)+' '+op(s,OPS)+' '+str(int(b))
        elif step[0]=='update':
            _,i,c,s,j,key,guard=step
            q=f'UPDATE {table(int(ident(i)))} SET {col(c)}={col(c)}{op(s,MATH)}{arg(j)} WHERE id={arg(key)}'
            if guard:q+=' AND '+col(guard[0])+op(guard[1],OPS)+arg(guard[2])
            yield 'update',q
        elif step[0]=='insert':
            _,i,pairs=step
            cols=','.join(col(j) for j,_ in pairs)
            vals=','.join(arg(l)+(op(s,MATH)+arg(r) if s else '') for _,(l,s,r) in pairs)
            yield 'insert',f'INSERT INTO {table(int(ident(i)))} ({cols}) VALUES ({vals})'
        else:raise ValueError('statement')

def install(db):
    from relation_app import table,prefix,T
    if not db.external:return
    for i,p in enumerate(T[0].get('procedures',[])):
        args=','.join('a'+str(j)+' bigint' for j in range(len(p['args'])))
        extra=['ext'+str(j) for j in range(len(p.get('services',[])))]
        args+= ''.join(','+x+' bigint' for x in extra)
        body=[]
        recur=next((s[1] for s in p['steps'] if s[0]=='recur'),None)
        if 'transition' in p:
            args+=', remaining integer DEFAULT 32'
            body.append("IF remaining<=0 OR remaining>32 THEN RAISE EXCEPTION 'depth limit'; END IF;")
        elif recur is not None:body.append(f"IF a{ident(recur)}>32 THEN RAISE EXCEPTION 'depth limit'; END IF;")
        for kind,q in compile_steps(p,table):
            guard="THEN RAISE EXCEPTION 'rejected' USING ERRCODE='P0001'; END IF;"
            if kind=='for':
                count,counter=map(ident,q)
                body.append(f"IF a{count}>10000 THEN RAISE EXCEPTION 'batch limit'; END IF; FOR a{counter} IN 1..a{count} LOOP")
            elif kind=='recur':
                passed=['a'+str(j)+('-1' if j==q else '') for j in range(len(p['args']))]+extra
                if 'transition' in p:
                    passed[q]=sql(p['transition'][2])
                    passed.append('remaining-1')
                body.append(f"IF {condition(p,q)} THEN CALL {prefix}_p{ident(p['steps'][-1][2] if len(p['steps'][-1])==3 else i)}("+','.join(passed)+"); END IF;")
            elif kind=='end':body.append('END LOOP;')
            elif kind=='guard':body.append('IF '+q+' '+guard)
            else:
                body.append(q+';')
                if kind=='update':body.append('IF NOT FOUND '+guard)
        db.query(f'CREATE OR REPLACE PROCEDURE {prefix}_p{i}({args}) LANGUAGE plpgsql AS $$ BEGIN '+ ' '.join(body)+' END; $$')

def execute(db,index,args):
    from relation_app import table,prefix,T
    import re
    proc=T[0]['procedures'][index]
    if len(args)!=len(proc['args']) or any(type(v)!=int or abs(v)>=10**15 for v in args):raise ValueError('整数を指定してください')
    import trial_services
    procs=T[0]['procedures']
    plans={}
    budget=0
    seen=set()
    def expand(which,bound,start=0,end=None):
        nonlocal budget
        if start==0:
            state=(which,tuple(bound))
            if state in seen:raise ExecutionLimit('同じ手続きと引数に戻ったため、循環を検出して中止しました。')
            if len(seen)>=32:raise ExecutionLimit('再帰が32段を超えるため中止しました。')
            seen.add(state)
        if which not in plans:
            steps=list(compile_steps(procs[which],table))
            closing={};stack=[]
            for pos,(kind,q) in enumerate(steps):
                if kind=='for':stack.append(pos)
                elif kind=='end':closing[stack.pop()]=pos
                elif kind=='recur' and 'transition' not in procs[which] and bound[q]>32:raise ValueError('recursion depth')
            plans[which]=steps,closing
        steps,closing=plans[which]
        pc=start
        while pc<(len(steps) if end is None else end):
            kind,q=steps[pc]
            if kind=='for':
                count=bound[q[0]]
                if count>10000 or count<-(2**31):raise ValueError('loop bound')
                budget+=max(0,count)
                if budget>10000:raise ValueError('combined loop limit')
                for j in range(1,count+1):
                    yield from expand(which,bound+[j],pc+1,closing[pc])
                pc=closing[pc]
            elif kind=='recur':
                op,limit,expr=procs[which].get('transition',['>',1,None])
                if COMPARE[op](bound[q],limit):
                    child=bound.copy()
                    child[q]=compute(expr,bound) if expr else bound[q]-1
                    edge=procs[which]['steps'][-1]
                    yield from expand(edge[2] if len(edge)==3 else which,child)
            else:yield kind,q,bound
            pc+=1
    for _ in expand(index,args):pass
    extra=trial_services.resolve(proc,args)
    with db.tx():
        if db.external:
            values=args+extra
            db.query(f'CALL {prefix}_p{index}('+','.join('CAST(? AS bigint)' for _ in values)+')',values)
            return
        budget=0
        seen.clear()
        for kind,q,bound in expand(index,args):
            q=re.sub(r'\ba(\d+)\b',lambda m:'?'+str(int(m[1])+1),q)
            q=re.sub(r'\bext(\d+)\b',lambda m:'?'+str(len(bound)+int(m[1])+1),q)
            values=(bound+extra)[:max(map(int,re.findall(r'\?(\d+)',q)))]
            if kind=='guard':
                if db.query('SELECT '+q,values).fetchone()[0]:raise ValueError('入力条件')
            else:
                result=db.query(q,values)
                if kind=='update' and result.rowcount!=1:raise ValueError('更新条件')
def panel(root,db,refresh):
    from relation_app import T
    win=tk.Toplevel(root);win.title('業務処理')
    tabs=ttk.Notebook(win);tabs.pack(padx=12,pady=12)
    def page(i,p):
        f=ttk.Frame(tabs,padding=12);tabs.add(f,text=p['name'])
        entries=[]
        for key in p['args']:
            ttk.Label(f,text=key).pack(anchor='w')
            e=ttk.Entry(f,width=30);e.pack();entries.append(e)
        def run():
            import sqlite3
            try:execute(db,i,[int(e.get()) for e in entries])
            except ExecutionLimit as exc:
                return messagebox.showwarning('事前検査で中止',str(exc),parent=win)
            except Exception as exc:
                if not isinstance(exc,(ValueError,sqlite3.Error)) and not type(exc).__module__.startswith('psycopg'):raise
                return messagebox.showerror('処理中止','入力値・参照先・業務条件または接続を確認してください。',parent=win)
            refresh();win.destroy()
        ttk.Button(f,text='実行',command=run).pack(pady=10)
    for i,p in enumerate(T[0]['procedures']):page(i,p)
