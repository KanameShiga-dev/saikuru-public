from relation_app import *
from unittest.mock import patch
def runtime_cases(proc,index,db,args,before,snapshot,execute):
    from transitions import ExecutionLimit
    from unittest.mock import patch
    import itertools
    key=proc['steps'][-1][1]
    def operands(expr):
        if expr[0]=='arg':return {expr[1]}
        if expr[0]=='const':return set()
        return operands(expr[1])|operands(expr[2])
    ids=sorted(operands(proc['transition'][2])|{key})
    caught=set()
    for values in itertools.islice(itertools.product((1,2,0,3,6,7,50),repeat=len(ids)),150):
        sample=args.copy()
        for i,v in zip(ids,values):sample[i]=v
        with patch('trial_services.resolve',side_effect=StopIteration):
            try:execute(db,index,sample)
            except StopIteration:continue
            except ExecutionLimit as exc:caught.add(str(exc))
            except ValueError:continue
            else:raise AssertionError('preflight bypassed')
        assert snapshot()==before
        if len(caught)>=3:break
    return sorted(caught)

def check(external):
    evidence=[]
    with closing(Store(external)) as db:
        root=tk.Tk();root.withdraw()
        errors=[]
        root.report_callback_exception=lambda *args:errors.append(args)
        with patch.object(messagebox,'showerror',side_effect=AssertionError):
            views=screen(root,db)
            for i,v in enumerate(views):
                for w,k in zip(v['entries'],fields(i).values()):
                    if parent(k)!=None:w.current(0)
                    else:w.insert(0,'架空'+names[i] if k=='text' else '8')
                v['buttons']['登録'].invoke()
                assert len(db.rows(i))==1,errors
            v['buttons']['画面設計'].invoke()
            dialog=next(c for c in root.winfo_children() if isinstance(c,tk.Toplevel))
            cells=[c for c in dialog.winfo_children() if isinstance(c,ttk.Combobox)]
            if len(cells)>2:
                old=[w.current() for w in cells[:4]]
                for w,x in zip(cells,old[2:]+old[:2]):w.current(x)
            next(c for c in dialog.winfo_children() if isinstance(c,ttk.Button) and c.cget('text')=='配置を保存').invoke()
            assert (ROOT/'layout.json').exists() and not errors,errors
            v['buttons']['自由配置'].invoke()
            root.update()
            dialog=next(c for c in root.winfo_children() if isinstance(c,tk.Toplevel))
            canvas=next(c for c in dialog.winfo_children() if isinstance(c,tk.Canvas))
            box=canvas.winfo_children()[0]
            label=box.winfo_children()[1]
            before=box.winfo_x()
            label.event_generate('<ButtonPress-1>',x=2,y=4)
            label.event_generate('<B1-Motion>',x=9,y=4)
            root.update()
            assert box.winfo_x()==before+7
            next(c for c in dialog.winfo_children() if isinstance(c,ttk.Button) and c.cget('text')=='自由配置を保存').invoke()
            assert json.loads((ROOT/'layout.json').read_text())[-1]['pixels'][0][0]==before+7 and not errors,errors
            root.destroy()
            root=tk.Tk();root.withdraw()
            views=screen(root,db)
            root.update()
            assert int(views[-1]['entries'][0].master.place_info()['x'])==before+7
            root.destroy()
        import operator
        class Undo(Exception):pass
        ops={'*':operator.mul,'+':operator.add,'-':operator.sub}
        for i,t in enumerate(T):
            for r in t.get('rules',[]):
                key,*vals=db.rows(i)[0]
                if r[0]=='calc':
                    _,event,o,l,op,h=r
                    assert vals[o]==ops[op](vals[l],vals[h]) if event=='INSERT' else True
                    vals[o]=0
                    vals[l]=3
                    vals[h]=4
                    try:
                        with db.tx():
                            target=db.write(i,vals) if event=='INSERT' else key
                            if event=='UPDATE':db.write(i,vals,key)
                            actual=next(row[o+1] for row in db.rows(i) if row[0]==target)
                            assert actual==ops[op](vals[l],vals[h])
                            raise Undo
                    except Undo:pass
                else:
                    j,op,b=r[-3:]
                    cmp={'=':operator.eq,'!=':operator.ne,'<>':operator.ne,'>':operator.gt,'<':operator.lt,'>=':operator.ge,'<=':operator.le}[op]
                    bad=next((v for v in (b,b-1,b+1,0) if cmp(v,b)==(r[0]=='reject')))
                    try:
                        with db.tx():
                            if r[0]=='reject' and r[1]=='INSERT':
                                vals[j]=bad
                                db.query('INSERT INTO '+table(i)+' ('+','.join('c'+str(k) for k in range(len(vals)))+') VALUES ('+','.join('?' for _ in vals)+')',vals)
                            else:db.query('UPDATE '+table(i)+' SET c'+str(j)+'=? WHERE id=?',(bad,key))
                    except Exception as e:
                        if not isinstance(e,sqlite3.IntegrityError) and getattr(e,'sqlstate',None)!='23514':raise
                    else:raise AssertionError('validation rule missing')
        if D.get('widget'):
            from widget_runtime import value
            w=D['widget']
            assert value(db,w)==db.rows(w['table'])[0][w['field']+1]
        from procedure_runtime import execute
        for index,proc in enumerate(T[0].get('procedures',[])):
            nested=sum(s[0]=='for' for s in proc['steps'])>1 or any(s[0]=='recur' for s in proc['steps'])
            args=[1 if nested else 2]*len(proc['args'])
            for step in proc['steps']:
                if step[0]=='update':args[step[5]]=db.rows(step[1])[0][0]
                if step[0]=='insert':
                    for j,expr in step[2]:
                        ref=parent(list(fields(step[1]).values())[j])
                        if ref is not None:args[expr[0]]=db.rows(ref)[0][0]
            def snapshot():return [db.rows(j) for j in range(len(T))]
            before=snapshot()
            for step in proc['steps']:
                if step[0]!='update':continue
                bad=args.copy()
                bad[step[5]]=9999999
                try:execute(db,index,bad)
                except Exception as exc:
                    if not isinstance(exc,ValueError) and getattr(exc,'sqlstate',None)!='P0001':raise
                else:raise AssertionError('missing rollback')
                assert snapshot()==before
            def restore():
                for j in reversed(range(len(T))):
                    with db.tx():
                        db.query('DELETE FROM '+table(j)+' WHERE id<>?',(before[j][0][0],))
                        db.write(j,list(before[j][0][1:]),before[j][0][0])
                assert before==snapshot()
            dynamic=[r for r in proc['steps'] if r[0]=='dynamic']
            loops=[r for r in proc['steps'] if r[0]=='for']
            if nested:
                for step in proc['steps']:
                    if step[0] in ('for','recur'):args[step[1]]=2
                if len(dynamic)==1:
                    for col,binding in zip(dynamic[0][2][0][1],dynamic[0][3]):
                        ref=parent(list(fields(dynamic[0][2][0][0]).values())[col])
                        if ref!=None and binding[0]=='value':args[binding[1]]=before[ref][0][0]
                if 'transition' in proc:
                    blocked=runtime_cases(proc,index,db,args,before,snapshot,execute)
                    evidence.append(dict(procedure=proc['name'],blocked=blocked))
                import trial_services as ts
                from unittest.mock import Mock
                for key,_ in proc.get('services',[]):
                    for failure in (Mock(side_effect=OSError),Mock(return_value=None)):
                        with patch.dict(ts.REGISTRY,{key:(*ts.binding(proc,key)[:3],failure)}):
                            try:execute(db,index,args)
                            except ValueError:pass
                            else:raise AssertionError('connector failure')
                            assert failure.called and snapshot()==before
                execute(db,index,args)
                assert snapshot()!=before
                restore()
                for step in proc['steps']:
                    if step[0]=='recur' and 'transition' in proc:continue
                    if step[0] in ('for','recur'):
                        bad=args.copy();bad[step[1]]=10001
                        try:execute(db,index,bad)
                        except ValueError:pass
                        else:raise AssertionError('bound')
                        assert snapshot()==before
            elif len(dynamic)==1 and len(loops)==1:
                _,selector,plans,bindings=dynamic[0]
                count=loops[0][1]
                for branch,(dest,cols) in enumerate(plans):
                    sample=args.copy()
                    if selector:sample[selector[0]]=selector[1]+branch
                    for col,binding in zip(cols,bindings):
                        ref=parent(list(fields(dest).values())[col])
                        if ref!=None and binding[0]=='value' and binding[1]<len(args):
                            sample[binding[1]]=before[ref][0][0]
                    execute(db,index,sample)
                    assert len(db.rows(dest))==1+sample[count]
                    for other,_ in plans:
                        if other!=dest:assert db.rows(other)==before[other]
                    restore()
                for step in proc['steps']:
                    if step[0]!='update' or step[3]!='-' or step[6]!=[step[2],'>=',step[4]]:continue
                    bad=args.copy()
                    bad[count]=2
                    bad[step[4]]=before[step[1]][0][step[2]+1]//2+1
                    try:execute(db,index,bad)
                    except Exception as exc:
                        if not isinstance(exc,ValueError) and getattr(exc,'sqlstate',None)!='P0001':raise
                    else:raise AssertionError('second pass must fail')
                    assert snapshot()==before
            else:
                execute(db,index,args)
                assert snapshot()!=before
                restore()
        path=ROOT/('pg.xlsx' if external else '入力例.xlsx')
        db.export(path)
        db.ingest(path)
        for i in range(len(T)):
            assert len(db.rows(i))==2
            for j,k in enumerate(fields(i).values()):
                if parent(k)!=None:
                    assert db.rows(i)[1][j+1]==db.rows(parent(k))[1][0]
                    vals=list(db.rows(i)[0][1:])
                    vals[j]=999999
                    try:
                        with db.tx():db.write(i,vals)
                    except Exception as e:
                        if not isinstance(e,sqlite3.IntegrityError) and getattr(e,'sqlstate',None)!='23503':raise
                    else:raise AssertionError('FK missing')
    with closing(Store(external)) as db:
        assert all(len(db.rows(i))==2 for i in range(len(T)))
    path=ROOT/'検査記録.json'
    report=json.loads(path.read_text('utf8')) if path.exists() else {}
    report['PostgreSQL' if external else 'SQLite']=dict(preflight=evidence,passed=True)
    path.write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf8')
if __name__=='__main__':check('--pg' in sys.argv)
