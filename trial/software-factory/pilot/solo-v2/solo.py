from pathlib import Path
import json,sys,zipfile,subprocess,hashlib,datetime
ROOT=Path(__file__).resolve().parent
RUN=ROOT.parents[2]/'采来_試用版'/'run_json.py'
TASKS=[('従来','商品','販売済','売上'),('采来','得意先','確定済','受注'),('采来','倉庫','入庫済','在庫'),('従来','地区','出荷済','出荷')]
def stamp():return datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
def inputs(i,rows):
    _,key,state,_=TASKS[i]
    return [{key:g,'状態':state if ok else '保留','数量':q,'単価':p} for g,ok,q,p in rows]
def expected(i,count,total,groups):
    return {'件数':count,'総額':total,'実績':[{TASKS[i][1]:g,'数量':q,'金額':a} for g,q,a in groups]}
def prompt(i):
    mode,k,v,t=TASKS[i]
    samples=[([],0,0,[]),([('M',0,2,3)],1,6,[]),([('P',1,3,4),('N',1,2,4),('P',1,1,5),('M',0,2,3)],4,31,[('N',2,8),('P',4,17)])]
    cases=[dict(input=inputs(i,rows),expected=expected(i,n,a,g)) for rows,n,a,g in samples]
    return f"""【作業名】{k}別{t}集計
JavaScript の function solve(input) で明細配列1組を受け取り、JSONオブジェクトを返す。入力は{k}（英大文字1字）、状態（{v}または保留）、数量と単価（非負整数）。例の値の固定は禁止。
S1 件数と総額は保留を含む全行。総額は数量×単価の合計。
S2 実績は状態が「{v}」の行のみ。{k}別に数量と金額（数量×単価）を合算する。
S3 実績の各要素は「{k}」「数量」「金額」のみ。{k}昇順。該当なしや入力なしなら実績は空配列。出力は件数・総額・実績のみ。
【テストJSON】"""+json.dumps(cases,ensure_ascii=False,separators=(',',':'))
def hidden(i):
    x,y,z='ABCDEFHIJKLR'[3*i:3*i+3]
    p=i+7
    return [(inputs(i,[(z,1,2,p),(x,0,3,11),(y,1,4,5),(z,1,1,13),(y,0,1,2)]),expected(i,5,2*p+68,[(y,4,20),(z,3,2*p+13)])),
            (inputs(i,[(x,0,2,p)]),expected(i,1,2*p,[])),
            (inputs(i,[(x,1,1,0),(x,1,2,p)]),expected(i,2,2*p,[(x,3,2*p)])),
            ([],expected(i,0,0,[]))]
def score(i,code,public=False):
    pairs=hidden(i) if not public else [(c['input'],c['expected']) for c in json.loads(prompt(i).split('【テストJSON】')[1])]
    proc=subprocess.run([sys.executable,'-I','-B','-X','utf8',str(RUN),'--worker'],input=json.dumps([code,[r for r,e in pairs]]),encoding='utf8',capture_output=True,timeout=10,creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode:return ['実行失敗']
    fail=set()
    key=TASKS[i][1]
    for row,(_,e) in zip(json.loads(proc.stdout),pairs,strict=True):
        if type(row)!=dict:fail.update(['S1','S2','S3']);continue
        if any(type(row.get(k))!=int or row[k]!=e[k] for k in ['件数','総額']):fail.add('S1')
        a=row.get('実績')
        if type(a)!=list or not all(type(g)==dict and type(g.get(key))==str and type(g.get('数量'))==int and type(g.get('金額'))==int for g in a):
            fail.update(['S2','S3']);continue
        if sorted([(g[key],g['数量'],g['金額']) for g in a])!=[(g[key],g['数量'],g['金額']) for g in e['実績']]:fail.add('S2')
        if set(row)!=set(e) or any(set(g)!={key,'数量','金額'} for g in a) or a!=sorted(a,key=lambda g:g[key]):fail.add('S3')
    return sorted(fail)
def load_code(path):
    if path.suffix.lower()=='.zip':
        with zipfile.ZipFile(path) as z:
            with z.open('program.js') as f:data=f.read(65537)
    else:
        with path.open('rb') as f:data=f.read(65537)
    if len(data)>65536:raise ValueError('64 KiBを超えています')
    return data.decode('utf-8-sig')
VERSION='2.1'
PROOF='PC-b9aa8033e7'
EVIDENCE=ROOT.parent/'local-recovery-1220'
def recovery(folder=EVIDENCE,trial=RUN.parent):
    def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()
    try:
        index=folder/'SHA256.txt'
        if digest(index)!='0f08805ee0951dd09a75634153315407158e8aede5701425bc453cbeaab115e3':return False
        for line in index.read_text('utf8').splitlines():
            h,name=line.split('  ',1)
            if digest(folder/name)!=h:return False
        r=json.loads((folder/'b9aa8033e7.json').read_text('utf8'))
        tests=json.loads((folder/'supplement.json').read_text('utf8'))
        return ('PC-'+r['run']==PROOF and 0<r['seconds']<=3600 and 0<=r['draft_age']<=900
            and r['lost']==r['duplicates']==0 and r['progress']==[30,30,40]
            and all(t['rc']==0 and t['count']==len(t['tests']) for t in tests.values())
            and sum(t['count'] for t in tests.values())==20
            and all(digest(trial/k)==h for k,h in r['versions'].items()))
    except OSError:
        return False

def verdict(rows,settings):
    if settings['事故']=='あり':return '中止・責任者へ報告'
    if settings.get('復旧')!=PROOF or not recovery():return '保留　PC内復旧の証跡または試用版を確認'
    if settings['同条件']!='はい' or not settings['条件メモ'].strip() or settings['事故']!='なし':return '保留　前提条件を確認'
    totals=[0,0];bugs=[0,0];bad=[]
    for i,r in enumerate(rows):
        trial=int(i in (1,2))
        if any(not r[k].strip() for k in fields) or not r['受領'] or not r['初回']:return '保留　記録不足'
        nums=[int(r[k]) for k in fields[:9]]
        if min(nums)<0 or nums[8]>nums[7] or sum(nums[:5])==0:return '保留　数値を確認'
        sec=sum(nums[:5]);totals[trial]+=sec;bugs[trial]+=nums[7]
        if trial and (sec>2400 or nums[8] or r['完遂']!='はい' or r['受領']['public']):bad.append(str(i+1)+'回目')
        if (r['受領']['fail'] or r['受領']['public']) and not nums[7]:return '保留　受領時欠陥を記録'
        if set(r['受領']['fail']+r['受領']['public']) & {'S1','S2','実行失敗'} and not nums[8]:return '保留　重大区分を確認'
        last=r['修正'] or r['受領']
        if last['fail'] or last['public'] or r['確認']!='はい':bad.append(str(i+1)+'回目の品質')
    if totals[1]>totals[0]:bad.append('工数')
    if bugs[1]>bugs[0]:bad.append('欠陥数')
    return ('不合格　'+'・'.join(bad) if bad else '個人試用合格案')+f'　従来 {totals[0]}秒 / {bugs[0]}件　采来 {totals[1]}秒 / {bugs[1]}件'
fields=['依頼整理','実装','レビュー','修正再試験','受領作業','待ち','受領後是正','受領時欠陥','うち重大','完遂','確認','所見']
stages=['初回','受領','修正']
def empty():return [{**dict.fromkeys(fields,''),**dict.fromkeys(stages,None)} for _ in TASKS]
