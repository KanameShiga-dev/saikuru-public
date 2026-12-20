import tkinter as tk
from tkinter import ttk,messagebox,filedialog
import time,os
from solo import *
import re

def find_zip(folder,index,since):
    digest=hashlib.sha256(prompt(index).strip().encode()).hexdigest()
    for file in sorted(folder.glob('result-*.json'),key=lambda p:p.stat().st_mtime,reverse=True):
        try:
            r=json.loads(file.read_text('utf8'))
            if r['state']!='done' or r['proposal_sha']!=digest or r['finished']<since:continue
            if not re.fullmatch(r'WBS-[0-9a-f]{12}[.]zip',r['file']):continue
            archive=folder/r['file']
            if hashlib.sha256(archive.read_bytes()).hexdigest()==r['sha256']:
                return archive,r
        except (OSError,KeyError,ValueError,TypeError):
            continue

def app(base,delivery=None):
    if delivery is None:delivery=RUN.parent/'Delivery'

    w=tk.Tk()
    w.title('采来　｜　個人比較 2.1　・　自動記録　・　架空データ専用')
    w.geometry('920x690')
    widgets={}
    guide=tk.StringVar()
    banner=tk.Frame(w,bg='#10474b',padx=12,pady=9)
    banner.pack(fill='x')
    jump=ttk.Button(banner,text='該当欄へ',command=lambda:locate())
    jump.pack(side='right')
    tip=tk.Label(banner,textvariable=guide,anchor='w',justify='left',bg='#10474b',fg='white',font=('Yu Gothic UI',11,'bold'),wraplength=750)
    tip.pack(fill='x',expand=True)
    banner.bind('<Configure>',lambda e:tip.configure(wraplength=max(160,e.width-160)))
    area=tk.Canvas(w,highlightthickness=0)
    scroll=ttk.Scrollbar(w,command=area.yview)
    scroll.pack(side='right',fill='y')
    area.configure(yscrollcommand=scroll.set);area.pack(fill='both',expand=True)
    f=ttk.Frame(area,padding=14)
    horizontal=ttk.Scrollbar(w,orient='horizontal',command=area.xview)
    horizontal.pack(side='bottom',fill='x',before=area)
    area.configure(xscrollcommand=horizontal.set)
    area.create_window((0,0),window=f,anchor='nw')
    f.bind('<Configure>',lambda e:area.configure(scrollregion=area.bbox('all')))
    w.bind_all('<MouseWheel>',lambda e:area.yview_scroll(-int(e.delta/120),'units'))
    history=base/'記録'
    old=sorted(history.glob('*.json'))
    data=json.loads(old[-1].read_text('utf8')) if old else dict(rows=empty(),settings=dict.fromkeys(['復旧','同条件','事故','条件メモ'],''),index=0)
    rows=data['rows'];settings=data['settings']
    idx=data['index']
    def line():
        g=ttk.Frame(f);g.pack(anchor='w',pady=4);return g
    def label(g,s):ttk.Label(g,text=s).pack(side='left',padx=4)
    def button(g,s,fn):
        widgets[s]=ttk.Button(g,text=s,command=fn)
        widgets[s].pack(side='left',padx=3)
    def entry(g,k,vs,choices=None,width=8):
        label(g,k);v=vs[k]=tk.StringVar()
        x=ttk.Combobox(g,textvariable=v,values=choices,state='readonly',width=width) if choices else ttk.Entry(g,textvariable=v,width=width)
        widgets[k]=x
        x.pack(side='left',padx=2)
    data['基準版']=VERSION
    settings['復旧']=PROOF if recovery() else '未照合'
    data['環境']='このPC・架空データ限定'
    head=line()
    ttk.Label(head,text='采来    個人比較  2.1',foreground='#00665f',font=('Yu Gothic UI',16,'bold')).pack(side='left')
    button(head,'手順・判定基準',lambda:os.startfile(ROOT/'開始ガイド.html'))
    label(head,'実名・実データ禁止　｜　秒単位で記録')
    sv={};rv={}
    g=line()
    status=tk.StringVar()
    def refresh():
        ok=recovery()
        settings['復旧']=PROOF if ok else '未照合'
        status.set('PC内復旧　照合済み・'+PROOF if ok else '復旧証跡を再確認してください')
        return ok
    refresh()
    ttk.Label(g,textvariable=status,foreground='#00665f').pack(side='left',padx=4)
    for k,c in [('同条件',['はい','いいえ']),('事故',['なし','あり'])]:entry(g,k,sv,c)
    g=line();entry(g,'条件メモ',sv,width=48);label(g,'使用ツール・AI・各回の時間枠')
    defaults={'同条件':'はい','事故':'なし','条件メモ':'ChatGPT、テキストエディター、各回60分'}
    confirmed=tk.BooleanVar(value=bool(data.get('条件確認済み')) and all(settings.values()))
    for k,v in sv.items():v.set(settings[k] or defaults[k])
    widgets['確認欄']=ttk.Checkbutton(line(),text='上の3項目を確認しました（候補が実際と違う場合は修正）',variable=confirmed)
    widgets['確認欄'].pack(side='left')
    tabs=line()
    title=tk.StringVar()
    ttk.Label(line(),textvariable=title,foreground='#00665f',font=('Yu Gothic UI',12,'bold')).pack()
    text=tk.Text(f,width=96,height=6,wrap='char',font=('Yu Gothic UI',10))
    text.pack(anchor='w')
    info=tk.StringVar();result=tk.StringVar()
    pending=None
    def schedule_save(*_):
        nonlocal pending
        if pending:w.after_cancel(pending)
        pending=w.after(950,save)
    def save():
        nonlocal pending
        if pending:w.after_cancel(pending)
        pending=None
        refresh()
        data['条件確認済み']=confirmed.get()
        settings.update({k:v.get() for k,v in sv.items()})
        if rows[idx]['受領'] and rows[idx]['受領'].get('欠陥固定'):
            for k in fields[7:9]:
                frozen=rows[idx]['受領']['欠陥固定'][k]
                if rv[k].get()!=frozen:rv[k].set(frozen)
        rows[idx].update({k:v.get().strip() for k,v in rv.items()})
        data['index']=idx
        try:msg=verdict(rows,settings) if confirmed.get() or settings['事故']=='あり' else '保留　開始条件の確認待ち'
        except ValueError:msg='保留　時間・件数は整数で入力'
        result.set(msg)
        history.mkdir(exist_ok=True)
        data['判定案']=msg;data['時刻']=stamp()
        dst=history/(data['時刻']+'.json')
        tmp=dst.with_suffix('.tmp');tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),'utf8');tmp.replace(dst)
        import csv
        with (history/'最新集計.tmp').open('w',encoding='utf-8-sig',newline='') as file:
            write=csv.writer(file,delimiter='\t').writerow
            write(['回','方式',*fields[:11],'受領時の不一致','最終不一致','AI秒','提出ファイルSHA256'])
            for i,r in enumerate(rows):
                def summary(a):
                    return '未登録' if not a else ','.join(sorted(set(a['public']+a['fail']))) or '一致'
                write([i+1,TASKS[i][0],*[r[k] if r[k].isdecimal() or r[k] in ('はい','いいえ','') else '要確認' for k in fields[:11]],summary(r['受領']),summary(r['修正'] or r['受領']),r.get('AI秒',''),(r['受領'] or {}).get('sha256','')])
            write(['判定案',msg]);write(['個人評価版',VERSION,'PC内模擬復旧',settings['復旧'],'部内導入は対象外'])
        try:(history/'最新集計.tmp').replace(history/'最新集計.tsv')
        except PermissionError:
            info.set('記録保存済み。集計表を閉じて「記録を保存・判定」で表を更新してください。')
            return
        info.set('自動保存済み　'+dst.name)
    revealed=set()
    def show():
        title.set(f'第{idx+1}回　{TASKS[idx][0]}　／　solo0{idx+1}　　'+('依頼文を共通WBSへ' if idx in (1,2) else '普段の手順で program.js を作成'))
        text.configure(state='normal');text.delete('1.0','end');text.insert('1.0',prompt(idx) if idx in revealed or rows[idx]['初回'] else '準備を済ませ、依頼整理の計測を開始してから「課題を表示」を押してください。');text.configure(state='disabled')
        for k,v in rv.items():v.set(rows[idx][k])
        details=[]
        for stage in stages:
            r=rows[idx][stage]
            details.append(stage+' '+('未登録' if not r else '例'+('×' if r['public'] else '○')+'／'+('・'.join(r['fail']) or '全一致')))
        if 'AI秒' in rows[idx]:details.append(f"AI処理 {rows[idx]['AI秒']}秒（待ちとは別）")
        grades.set('　　'.join(details))
    def change(i):
        nonlocal idx
        if started[0]!=None:return messagebox.showwarning('計測中','先に計測を終了してください')
        if i>idx and any(not r['受領'] for r in rows[:i]):return messagebox.showwarning('順番','前の回の受領版を登録してください')
        save();idx=i;show();target.current(0);save()
    for i,t in enumerate(TASKS):button(tabs,f'{i+1}　{t[0]}',lambda i=i:change(i))
    def prerequisite():
        if sv['事故'].get()=='あり':return '事故','中止　事故の状況を責任者へ報告してください。'
        if settings['復旧']!=PROOF:return '手順・判定基準','復旧証跡を照合できません。試用版と証跡を確認してください。'
        if sv['同条件'].get()!='はい':return '同条件','両方式で同じPC・ツール・時間枠を用意できた場合のみ「はい」。'
        if sv['事故'].get()!='なし':return '事故','漏えい・消失・権限逸脱がなければ「なし」。'
        if not sv['条件メモ'].get().strip():return '条件メモ','使用ツールと各回の時間枠を記入。例　ChatGPT、テキストエディター、各回60分'
        if not confirmed.get():return '確認欄','上の3項目が実際と合っていれば「上の3項目を確認しました」にチェック。'
    def ready():
        refresh();update()
        if prerequisite():
            locate()
            return False
        return True
    def reveal():
        if not ready():return False
        if idx not in revealed and not rows[idx]['初回'] and not rv['依頼整理'].get().strip('0 ') and (started[0] is None or target.get()!='依頼整理'):
            messagebox.showinfo('計測前','依頼整理の「計測開始」を押してください。')
            return False
        rows[idx].setdefault('表示時刻',time.time())
        revealed.add(idx);update();text.configure(state='normal');text.delete('1.0','end');text.insert('1.0',prompt(idx));text.configure(state='disabled')
        return True
    button(tabs,'課題を表示',reveal)
    def copy():
        if not reveal():return
        if started[0] is not None and target.get()=='依頼整理':
            timer()
            target.set('実装')
        w.clipboard_clear();w.clipboard_append(prompt(idx));info.set('依頼文をコピーしました')
    button(tabs,'依頼文をコピー',copy)
    button(tabs,'記録を保存・判定',save)
    def grade(stage,reuse=False):
        if not ready():return
        row=rows[idx]
        if stage=='修正':
            counts=[rv[k].get() for k in fields[7:9]]
            if not all(x.isdecimal() for x in counts) or not 0<int(counts[0]) or int(counts[1])>int(counts[0]) or (set(row['受領']['fail']+row['受領']['public']) & {'S1','S2','実行失敗'} and not int(counts[1])):
                return messagebox.showwarning('欠陥数','修正前に受領時の欠陥数と重大件数を記入してください')
        if stage!='初回' and not row['初回'] or stage=='修正' and not row['受領']:return messagebox.showwarning('登録順','初回 → 受領 → 必要時のみ修正の順です')
        if stage!='修正' and row[stage]:return messagebox.showwarning('記録固定','登録済みの版は変更できません')
        match=None
        if reuse:
            if not row['初回'] or row['初回']['public']:return messagebox.showwarning('初回版','例に合格した初回版が必要です。')
            path=history/row['初回']['folder']/'program.js'
            if not messagebox.askyesno('受領の確認',f'第{idx+1}回の初回版を変更せず受領して採点しますか？'):return
        else:
            path=None
            if stage=='初回' and idx in (1,2) and row.get('表示時刻'):
                found=find_zip(delivery,idx,row['表示時刻'])
                if found:
                    archive,receipt=found
                    if messagebox.askyesno('依頼文が一致する成果物',f"{receipt['item']} 第{receipt['revision']}版　{archive.name} を登録しますか？"):
                        path,match=archive,receipt
            if not path:
                path=filedialog.askopenfilename(filetypes=[('提出物','*.js *.zip')])
                if not path or not messagebox.askyesno('提出版を確認',f'第{idx+1}回の{stage}版として登録しますか？\n'+Path(path).name):return
        try:
            code=load_code(Path(path))
            if reuse and hashlib.sha256(code.encode()).hexdigest()!=row['初回']['sha256']:
                return messagebox.showerror('内容不一致','初回登録後にファイルが変わっています。')
            public=score(idx,code,True)
            failed=score(idx,code) if stage!='初回' else ['受領後採点']
        except (OSError,KeyError,ValueError,zipfile.BadZipFile,RuntimeError,subprocess.TimeoutExpired) as e:
            return messagebox.showerror('登録できません',type(e).__name__+'　提出形式・実行環境を確認してください')
        folder=history/f'{idx+1}-{stage}-{stamp()}';folder.mkdir(parents=True)
        p=folder/'program.js';p.write_bytes(code.encode())
        if stage=='修正':row['受領']['欠陥固定']={k:rv[k].get() for k in fields[7:9]}
        row[stage]=dict(folder=folder.name,sha256=hashlib.sha256(p.read_bytes()).hexdigest(),public=public,fail=failed)
        if match:
            row['AI秒']=match['seconds']
            row['成果物']=match['file']
        if stage=='初回' and not match and row.get('成果物') and Path(path).name!=row['成果物']:
            row.pop('AI秒',None);row.pop('成果物',None)
        if stage=='受領' and not rv['所見'].get().strip():
            rv['所見'].set('自動採点　'+('例3件・独立4組一致' if not public and not failed else '要確認 '+','.join(public+failed)))
        if started[0] is not None and target.get()=={'初回':'レビュー','受領':'受領作業','修正':'受領後是正'}[stage]:
            timer()
        save();show()
        if stage=='初回' and started[0] is None:target.set('修正再試験' if public else '受領作業')
    g=line()
    for s in stages:button(g,s+'版を登録',lambda s=s:grade(s))
    button(g,'初回版のまま受領',lambda:grade('受領',True))
    def confirm_empty():
        if not rows[idx]['受領']:return messagebox.showinfo('受領前','受領版の登録後に確認できます。')
        if started[0]!=None:return messagebox.showinfo('計測中','計測を止めてから確認してください。')
        missing=[k for k in fields[3:9] if k!='受領作業' and not rv[k].get().strip()]
        if not missing:return messagebox.showinfo('確認済み','対象の空欄はありません。')
        if rows[idx]['受領']['public'] or rows[idx]['受領']['fail']:missing=[k for k in missing if k not in fields[7:9]]
        if missing and messagebox.askyesno('該当なしの確認','次のすべてが実際に0の場合のみ「はい」を選択してください。未測定は空欄のままです。\n'+'、'.join(missing)):
            for k in missing:rv[k].set('0')
            save()
    button(g,'該当なしを確認',confirm_empty)
    grades=tk.StringVar();ttk.Label(line(),textvariable=grades).pack()
    started=[None];clock=tk.StringVar(value='0 秒')
    wait_since=0
    g=line()
    target=ttk.Combobox(g,values=fields[:7],state='readonly',width=12);target.current(0);target.pack(side='left')
    def tick(token):
        if started[0]==token:
            if target.get()=='待ち' and idx in (1,2) and rows[idx].get('表示時刻'):
                found=find_zip(delivery,idx,wait_since)
                if found:
                    archive,r=found
                    rows[idx].update(AI秒=r['seconds'],成果物=archive.name)
                    timer()
                    target.set('レビュー')
                    info.set('ZIP作成を検出し待ちを停止　'+archive.name+'　レビューの計測を開始してください')
                    return
            clock.set(str(int(time.monotonic()-started[0]))+' 秒');w.after(500,tick,token)
    def timer():
        nonlocal wait_since
        k=target.get()
        if started[0]==None:
            if not ready():return
            if rv[k].get() and not rv[k].get().isascii() or rv[k].get() and not rv[k].get().isdigit():return messagebox.showwarning('時間','整数で入力してください')
            wait_since=time.time()
            started[0]=time.monotonic();target.configure(state='disabled');action.set('停止して加算');tick(started[0])
        else:
            if not (rv[k].get() or '0').isdecimal():return messagebox.showwarning('時間','整数で入力してください')
            rv[k].set(str(int(rv[k].get() or 0)+max(1,round(time.monotonic()-started[0]))))
            started[0]=None;target.configure(state='readonly');action.set('計測開始');clock.set('0 秒');save()
    action=tk.StringVar(value='計測開始')
    widgets['計測']=ttk.Button(g,textvariable=action,command=timer)
    widgets['計測'].pack(side='left')
    widgets['工程']=target
    ttk.Label(g,textvariable=clock,width=10).pack(side='left');label(g,'停止ごとに加算・保存。手入力も可。作業なしは 0')
    for group in (fields[:5],fields[5:9]):
        g=line()
        for k in group:entry(g,k,rv)
    g=line()
    for k in fields[9:11]:entry(g,k,rv,['はい','いいえ'])
    label(g,'完遂＝単独で受渡し成功　確認＝固定値なし・未解消なし')
    entry(line(),'所見',rv,width=86)
    ttk.Label(line(),textvariable=result,foreground='#91381e',wraplength=840).pack()
    ttk.Label(line(),textvariable=info).pack()
    def step():
        issue=prerequisite()
        if issue:return issue
        r=rows[idx]
        if started[0] is not None:
            if target.get()=='依頼整理' and idx not in revealed:return '課題を表示','「課題を表示」を押し、依頼内容を読んでください。'
            if target.get()=='待ち' and idx in (1,2):return '計測','一致するZIPの作成で待ちを自動停止。失敗・中断時は「停止して加算」。'
            if target.get()=='レビュー' and not r['初回'] and r.get('成果物'):return '初回版を登録','「初回版を登録」で提案されたZIPを確認してください。'
            return '計測',target.get()+'を計測中。'+('依頼文をコピーしたら' if target.get()=='依頼整理' else '工程が終わったら')+'「停止して加算」。'
        if not r['初回']:
            if not rv['依頼整理'].get().strip('0 '):
                if target.get()!='依頼整理':return '工程','工程を「依頼整理」に変更してください。'
                return '計測','「計測開始」→「課題を表示」。説明を読む時間は計測に含めません。'
            if idx not in revealed:return '課題を表示','「課題を表示」で依頼を再表示できます。'
            if r.get('成果物'):return '初回版を登録','レビューを計測し「初回版を登録」でZIPを確認してください。'
            if not rv['実装'].get():return '工程','工程を「実装」にして計測開始。'+('共通WBSで開発します。' if idx in (1,2) else '従来の方法で program.js を作成します。')
            return '初回版を登録','初めて提出する'+('ZIP' if idx in (1,2) else 'program.js')+'を「初回版を登録」で選択。'
        if not r['受領']:
            if r['初回']['public']:return '受領版を登録','初回の例に不一致があります。修正してから受領してください。'
            return '初回版のまま受領','受領作業の計測を開始。変更なしなら「初回版のまま受領」、変更したら「受領版を登録」。'
        for k in fields[:9]:
            if not rv[k].get().isdecimal():return k,k+'を'+('秒' if k in fields[:7] else '件数')+'で入力。該当なしは 0。'
        if not rv['完遂'].get():return '完遂','単独で受け渡しまで成功した場合は「はい」。'
        if not rv['確認'].get():return '確認','固定値の埋め込みや未解消の問題がないことを確認して選択。'
        if not rv['所見'].get().strip():return '所見','作業番号・版・気づいた点を記入。問題がなければ「なし」。'
        return '記録を保存・判定','「記録を保存・判定」で結果を確認。未解消の問題は修正版を登録してください。'
    def update(*args):
        key,msg=step()
        guide.set(f'第{idx+1}回　次の操作　｜　'+msg)
        jump.configure(text='確認欄へ' if key=='確認欄' else '該当欄へ')
    def locate():
        x=widgets[step()[0]]
        w.update_idletasks()
        area.yview_moveto(max(0,x.winfo_rooty()-f.winfo_rooty()-135)/max(1,f.winfo_height()))
        area.xview_moveto(max(0,x.winfo_rootx()-f.winfo_rootx()-300)/max(1,f.winfo_width()))
        x.focus_set()
    def confirm_change(*args):
        update()
        result.set('条件確認済み　計測前に工程を確認してください' if not prerequisite() else prerequisite()[1])
    confirmed.trace_add('write',confirm_change)
    def changed(*args):
        confirmed.set(False)
        result.set('開始条件を確認してください')
    for v in sv.values():v.trace_add('write',changed)
    for v in [action,grades,*rv.values()]:v.trace_add('write',update)
    target.bind('<<ComboboxSelected>>',update)
    def close():
        if started[0]!=None:return messagebox.showwarning('計測中','先に計測を終了してください')
        save();w.destroy()
    w.protocol('WM_DELETE_WINDOW',close);show()
    try:result.set(verdict(rows,settings) if old else '未測定　個人試用のみ。部内導入の判定対象外')
    except ValueError:result.set('保留　時間・件数は整数で入力')
    update()
    if not confirmed.get():result.set('開始条件の確認待ち')
    for v in [confirmed,*sv.values(),*rv.values()]:v.trace_add('write',schedule_save)
    return w
if __name__=='__main__':
    base=ROOT/'追加試行'/stamp() if '--new' in sys.argv else ROOT
    if base!=ROOT:
        base.mkdir(parents=True)
        (base/'再開.cmd').write_text('@echo off\ncd /d "%~dp0"\npython -B -X utf8 ..\\..\\record.py --resume\n',encoding='ascii')
    if '--resume' in sys.argv:base=Path.cwd()
    app(base).mainloop()
