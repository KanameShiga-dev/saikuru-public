"""Offline evidence. Binary metadata stays local; no sample records are saved."""
import json,hashlib,sys,re,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def inspect_file(path,symbol):
    sys.path.insert(0,str(ROOT/'PEReader'))
    import pefile
    p=Path(path)
    if p.suffix.lower()!='.dll' or p.stat().st_size>64*1024*1024:raise ValueError('DLL size or type')
    raw=p.read_bytes()
    pe=pefile.PE(data=raw,fast_load=True)
    try:
        if not pe.is_dll():raise ValueError('not a DLL')
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_EXPORT']])
        exports=pe.DIRECTORY_ENTRY_EXPORT.symbols
        if not any(e.name==symbol.encode('ascii') and not e.forwarder for e in exports):raise ValueError('symbol not found')
        return dict(sha256=hashlib.sha256(raw).hexdigest(),machine=hex(pe.FILE_HEADER.Machine),export_count=len(exports),symbol=symbol,loaded=False)
    finally:pe.close()

def leaves(value,path=()):
    if type(value)==int and abs(value)<10**15:yield path,value
    elif isinstance(value,dict) and value and len(path)<6:
        for k,v in value.items():
            if not re.fullmatch(r'[\w-]{1,40}',k) or re.search('pass|token|key|secret|auth|cookie',k,re.I):raise ValueError('private field')
            yield from leaves(v,path+(k,))
    else:raise ValueError('numeric JSON only')

def infer(rows,dll=False):
    if not isinstance(rows,list) or not 5<=len(rows)<=2000:raise ValueError('最低5例が必要です')
    n=len(rows[0]['args'])
    if n not in (1,2) or len(set(tuple(r['args']) for r in rows))!=len(rows):raise ValueError('異なる入力が必要です')
    for r in rows:
        if len(r['args'])!=n or any(type(x)!=int or abs(x)>=10**12 for x in r['args']):raise ValueError('引数は整数のみ')
        if set(r)!=({'args','result'} if dll else {'args','request','response'}):raise ValueError('sample shape')
    train=rows[:-2]
    if not dll:
        sent=[dict(leaves(r['request'])) for r in train]
        if any(x.keys()!=sent[0].keys() for x in sent) or len(sent[0])!=n:raise ValueError('不定の送信項目')
        paths=[]
        for i in range(n):
            matches=[k for k in sent[0] if all(x[k]==r['args'][i] for r,x in zip(train,sent))]
            if len(matches)!=1 or not matches[0] or matches[0] in paths:raise ValueError('引数と項目の対応が曖昧です')
            paths.append(matches[0])
        replies=[dict(leaves(r['response'])) for r in rows]
    else:
        paths=[]
        replies=[dict(leaves(r['result'])) for r in rows]
    if any(x.keys()!=replies[0].keys() for x in replies):raise ValueError('応答項目が一定ではありません')
    choices=[]
    a,b=['arg',0],['arg',1]
    ops=[('identity',a,lambda x:x),('absolute',['abs',a],abs)] if n==1 else [
        ('product',['*',a,b],lambda x,y:x*y),('sum',['+',a,b],lambda x,y:x+y),
        ('difference',['-',a,b],lambda x,y:x-y),('reverse',['-',b,a],lambda x,y:y-x)]
    for field in replies[0]:
        for label,tree,fn in ops:
            offsets={out[field]-fn(*r['args']) for r,out in zip(train,replies)}
            if len(offsets)!=1:continue
            delta=offsets.pop()
            if abs(delta)>2147483647:continue
            if delta:tree=['+' if delta>0 else '-',tree,['number',abs(delta)]]
            choices.append((field,tree,fn,delta,label))
    if len(choices)!=1:raise ValueError('入出力だけでは式を一意に推定できません')
    field,tree,fn,delta,label=choices[0]
    for r,out in zip(rows[-2:],replies[-2:]):
        if out[field]!=fn(*r['args'])+delta:raise ValueError('保留例で計算結果が不一致です')
        if not dll and dict(leaves(r['request']))!=dict(zip(paths,r['args'])):raise ValueError('保留例で通信項目が不一致です')
    return dict(kind='DLL' if dll else 'API',arity=n,formula=tree,operation=label,offset=delta,request=paths,response=field,training=len(train),holdout=2)

def create(dll,examples):
    if examples.stat().st_size>2000000:raise ValueError('試験例が大きすぎます')
    data=json.loads(examples.read_text('utf-8-sig'))
    symbol=data['symbol']
    if not re.fullmatch(r'[A-Za-z_]\w{0,79}',symbol):raise ValueError('symbol')
    proc=subprocess.run([str(Path(sys.executable).with_name('python.exe')),'-B','-I',str(Path(__file__).resolve()),str(dll.resolve()),symbol],capture_output=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode:raise ValueError('DLL形式または指定した公開関数を確認してください')
    report=dict(binary=json.loads(proc.stdout),contracts=[infer(data['dll'],True)]+[infer(rows) for rows in data['services']])
    raw=json.dumps(report,ensure_ascii=False,sort_keys=True).encode()
    key=hashlib.sha256(raw).hexdigest()[:20]
    directory=ROOT/'Evidence'
    directory.mkdir(exist_ok=True)
    (directory/(key+'.json')).write_bytes(raw)
    return '【互換解析:'+key+'】'

def read(key):
    raw=(ROOT/'Evidence'/(key+'.json')).read_bytes()
    if hashlib.sha256(raw).hexdigest()[:20]!=key:raise ValueError('analysis changed')
    return json.loads(raw)

def attach(evidence,procedures):
    matched={}
    for p in procedures:
        for tag,(kind,n,tree) in p.get('contracts',{}).items():
            records=[r for r in evidence['contracts'] if r['kind']==kind and r['arity']==n and r['formula']==tree]
            if len(records)!=1:raise ValueError('DB規則に一致する検証済みの入出力例がありません')
            matched[tag]=records[0]
            p.setdefault('observed',{})[tag]=records[0]
    if not matched or len(matched)!=len(evidence['contracts']):raise ValueError('未対応の入出力例があります')
    return evidence

def dialog(root):
    from tkinter import filedialog,simpledialog,messagebox
    dll=filedialog.askopenfilename(parent=root,title='解析が許可されたDLLを選択（実行なし）',filetypes=[('DLL','*.dll')])
    if not dll:return
    data=filedialog.askopenfilename(parent=root,title='架空の入出力例を選択（項目名は成果物に含まれます）',filetypes=[('JSON','*.json')])
    if not data:return
    try:token=create(Path(dll),Path(data))
    except (ValueError,TypeError,KeyError,AttributeError,IndexError,OSError,subprocess.TimeoutExpired) as e:
        messagebox.showerror('解析中止',str(e) if type(e)==ValueError else '形式・権限・例の内容を確認してください。',parent=root)
        return
    simpledialog.askstring('推定結果を保留例で照合済み','DB設計の識別子とともに承認前の依頼へ貼り付けてください。',initialvalue=token,parent=root)
if __name__=='__main__':print(json.dumps(inspect_file(sys.argv[1],sys.argv[2])))
