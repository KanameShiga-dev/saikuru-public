"""Match approved numeric DB expressions by rebuilding them in a separate directory."""
import hashlib,json,os,re,subprocess,sys,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parent
KIT=ROOT.parent/'TrialNativeCompiler'
ZIG=KIT/'ziglang/zig.exe'
def digest(raw):return hashlib.sha256(raw).hexdigest()

def fingerprint(raw,section=False):
    sys.path.insert(0,str(ROOT/'PEReader'))
    import pefile
    pe=pefile.PE(data=raw,fast_load=True)
    try:
        if not pe.is_dll() or pe.FILE_HEADER.Machine!=0x8664 or pe.OPTIONAL_HEADER.AddressOfEntryPoint:raise ValueError('library type')
        if any(pe.OPTIONAL_HEADER.DATA_DIRECTORY[i].Size for i in (1,9,13,14)):raise ValueError('dependencies')
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_EXPORT']])
        code=[s for s in pe.sections if s.Characteristics&0x20000000]
        exports=pe.DIRECTORY_ENTRY_EXPORT.symbols
        if len(code)!=1 or len(exports)!=1 or exports[0].forwarder or exports[0].address!=code[0].VirtualAddress:raise ValueError('not a single leaf export')
        symbol=exports[0].name.decode('ascii')
        if not re.fullmatch('[A-Za-z][A-Za-z0-9_]{0,59}',symbol):raise ValueError('export name')
        return symbol,code[0].get_data() if section else digest(code[0].get_data())
    finally:pe.close()

def rebuild(tree,n,section=False):
    def render(t):
        if t[0]=='arg' and type(t[1])==int and 0<=t[1]<n:return 'arg'+str(t[1])
        if t[0]=='number' and type(t[1])==int and 0<=t[1]<=2147483647:return str(t[1])+'LL'
        if t[0] not in ('+','-','*'):raise ValueError('unsupported math')
        return '('+render(t[1])+t[0]+render(t[2])+')'
    params=','.join('long long arg'+str(i) for i in range(n))
    text='__declspec(dllexport) long long Rebuilt('+params+') {return '+render(tree)+';}'
    env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','TEMP','TMP','COMSPEC','PATH','LOCALAPPDATA','USERPROFILE')}
    env['ZIG_GLOBAL_CACHE_DIR']=str(KIT/'cache')
    with tempfile.TemporaryDirectory(dir=KIT) as work:
        location=Path(work)
        (location/'copy.c').write_text(text,encoding='ascii')
        for cmd in [('cc','-target','x86_64-windows-gnu','-O2','-fwrapv','-fno-stack-protector','-c','copy.c','-o','copy.obj'),('lld-link','/dll','/noentry','/nodefaultlib','/timestamp:0','/out:copy.dll','copy.obj')]:
            subprocess.run([str(ZIG),*cmd],cwd=work,timeout=30,check=True,capture_output=True,env=env,creationflags=subprocess.CREATE_NO_WINDOW)
        return fingerprint((location/'copy.dll').read_bytes(),section)[1]

def service(raw):
    env={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','WINDIR','TEMP','TMP','PATH')}
    p=subprocess.run(['node','--max-old-space-size=96',str(ROOT/'inspect_service.cjs')],input=raw,capture_output=True,timeout=12,check=True,env=env,creationflags=subprocess.CREATE_NO_WINDOW)
    return json.loads(p.stdout)
def analyze(dll,js,db):
    import catalog
    if dll.stat().st_size>32*1024**2 or js.stat().st_size>256*1024:raise ValueError('size')
    raw=dll.read_bytes();code=js.read_bytes()
    label,actual=fingerprint(raw)
    handlers=service(code)
    tables=catalog.read(db)
    candidates=[]
    for proc in tables[0].get('procedures',[]):
        for step in proc['steps']:
            if step[0]!='dynamic':continue
            for val in step[3]:
                if val[0]!='call':continue
                item=(len(val[1]),val[2])
                if item not in candidates:candidates.append(item)
    matches=[]
    for n,expr in candidates:
        if n not in (1,2) or 'abs' in repr(expr):continue
        if rebuild(expr,n)==actual:matches.append((n,expr))
    if len(matches)!=1:raise ValueError('not uniquely matched')
    n,formula=matches[0]
    record=dict(kind='DLL',name=label,arity=n,operation='source',formula=formula,offset=0,request=[],response=[])
    return dict(mode='native_js',db=db,methods=1,handlers=len(handlers),compiler='zig cc 0.14.1 x86_64-windows-gnu',code_sha256=actual,dll_sha256=digest(raw),source_sha256=digest(code),examples_used=0,contracts=[record,*handlers])

def create(dll,js,db):
    if not re.fullmatch('[0-9a-f]{20}',db):raise ValueError('DB identifier')
    p=subprocess.run([str(Path(sys.executable).with_name('python.exe')),'-I','-B',str(ROOT/'native_source.py'),str(dll.resolve()),str(js.resolve()),db],capture_output=True,timeout=90,creationflags=subprocess.CREATE_NO_WINDOW)
    if p.returncode:raise ValueError('一致する整数式を特定できないか、対象外の形式です。')
    raw=json.dumps(json.loads(p.stdout),sort_keys=True,ensure_ascii=False).encode()
    key=digest(raw)[:20]
    folder=ROOT/'Evidence';folder.mkdir(exist_ok=True)
    (folder/(key+'.json')).write_bytes(raw)
    return '【互換解析:'+key+'】'
def dialog(root):
    from tkinter import messagebox,filedialog,simpledialog
    value=simpledialog.askstring('ネイティブDLLとJavaScript','解析済みの【DB設計:…】を貼り付けてください。',parent=root)
    if not value:return
    db=re.fullmatch(r'【DB設計:([0-9a-f]{20})】',value.strip())
    if not db:return messagebox.showerror('解析中止','DB設計の識別子を確認してください。',parent=root)
    dll=filedialog.askopenfilename(parent=root,title='解析許可のあるx64整数計算DLL（実行なし）',filetypes=[('DLL','*.dll')])
    if not dll:return
    js=filedialog.askopenfilename(parent=root,title='許可されたJavaScriptの処理関数。式と項目名を保存します',filetypes=[('JavaScript','*.js *.mjs')])
    if not js:return
    try:token=create(Path(dll),Path(js),db[1])
    except (OSError,ValueError,subprocess.TimeoutExpired):
        messagebox.showerror('判定保留','DLL、DBの式、サービス実装、解析環境のいずれかが未確認です。',parent=root);return
    simpledialog.askstring('照合完了','両識別子を依頼に貼り付けてください。',initialvalue=value.strip()+token,parent=root)
if __name__=='__main__':
    sys.path.insert(0,str(ROOT))
    print(json.dumps(analyze(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3])))
