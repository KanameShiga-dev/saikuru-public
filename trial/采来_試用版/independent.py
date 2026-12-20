"""Independent x64 leaf matching plus a small, non-executing C# handler reader."""
from pathlib import Path
import ast,hashlib,json,re,subprocess,sys,tempfile,os
ROOT=Path(__file__).resolve().parent

def csharp(raw):
    from source_analysis import identifier
    text=raw.decode('utf-8-sig')
    outer=re.fullmatch(r'\s*using\s+System\.Collections\.Generic\s*;\s*public\s+static\s+class\s+[A-Za-z_]\w*\s*\{(.*)\}\s*',text,re.S)
    if not outer:raise ValueError('class')
    body=outer[1].strip()
    ty=r'Dictionary\s*<\s*string\s*,\s*long\s*>'
    method=re.compile(r'public\s+static\s+'+ty+r'\s+(\w+)\s*\(\s*'+ty+r'\s+(\w+)\s*\)\s*\{\s*return\s+new\s+'+ty+r'\s*\{\s*\{\s*"(\w+)"\s*,\s*checked\s*\(([^;{}]+)\)\s*\}\s*\}\s*;\s*\}')
    out=[]
    while body:
        m=method.match(body)
        if not m:raise ValueError('unrecognized C# handler')
        name,param,key,expr=m.groups()
        if re.search(r'--|\+\+|[^\w\s\[\]"*+()-]',expr):raise ValueError('expression')
        paths=[]
        def convert(node):
            if isinstance(node,ast.Subscript) and isinstance(node.value,ast.Name) and node.value.id==param and isinstance(node.slice,ast.Constant) and type(node.slice.value)==str:
                path=[identifier(node.slice.value)]
                if path not in paths:paths.append(path)
                return ['arg',paths.index(path)]
            if isinstance(node,ast.Constant) and type(node.value)==int and 0<=node.value<=2147483647:return ['number',node.value]
            if isinstance(node,ast.BinOp) and type(node.op) in (ast.Add,ast.Sub,ast.Mult):
                return [{ast.Add:'+',ast.Sub:'-',ast.Mult:'*'}[type(node.op)],convert(node.left),convert(node.right)]
            raise ValueError('non-arithmetic')
        tree=convert(ast.parse(re.sub(r'(?<=\d)[lL]\b','',expr.strip()),mode='eval').body)
        if not 1<=len(paths)<=2:raise ValueError('arity')
        out.append(dict(kind='API',operation='source',name=identifier(name),arity=len(paths),formula=tree,request=paths,response=[identifier(key)],offset=0))
        body=body[m.end():].strip()
    if not out or len({r['name'] for r in out})!=len(out):raise ValueError('handlers')
    return out

def formulas():
    a=['arg',0]
    for k in range(17):
        x=['number',k]
        yield ['+',['*',a,a],x]
        yield ['+',a,x]
        if k>1:yield ['*',a,x]

def make_catalog():
    from native_source import rebuild,KIT,ZIG,digest
    cache=KIT/'integer-signatures-v1.json'
    version=digest(ZIG.read_bytes())
    if cache.exists():
        data=json.loads(cache.read_text('utf8'))
        if data['compiler']==version:return data['items']
    items=[(tree,rebuild(tree,1)) for tree in formulas()]
    with tempfile.NamedTemporaryFile(dir=KIT,mode='w',delete=False) as tmp:
        json.dump(dict(compiler=version,items=items),tmp)
    os.replace(tmp.name,cache)
    return items

def infer_coefficients(raw):
    # Compare only complete compiler-generated arithmetic leaf sections. Never load input DLLs.
    from native_source import fingerprint,rebuild
    from itertools import product
    _,target=fingerprint(raw,section=True)
    x=['arg',0]
    square=['*',x,x]
    forms=[
        lambda a,b:['+',['+',square,['*',a,x]],b],
        lambda a,b:['+',['*',a,x],b],
        lambda a,b:['+',['*',a,square],b],
        lambda a,b:['+',square,b],
        lambda a,b:['+',x,b],
    ]
    scales={1:(71,83),4:(0x13253749,0x24564819)}
    solutions=[]
    for i,form in enumerate(forms):
        for wa,wb in product((1,4) if i<3 else (1,), (1,4)):
            def sample(a,b):return form(['number',a],['number',b])
            a,b=scales[wa][0],scales[wb][0]
            base=rebuild(sample(a,b),1,section=True)
            if len(target)!=len(base):continue
            positions=set()
            def infer(width,alternative):
                diff=[j for j,(left,right) in enumerate(zip(base,alternative)) if left!=right]
                if len(diff)!=width or diff[-1]-diff[0]+1!=width or positions.intersection(diff):return None
                positions.update(diff)
                return int.from_bytes(target[diff[0]:diff[-1]+1],'little',signed=True)
            m=infer(wa,rebuild(sample(scales[wa][1],b),1,section=True)) if i<3 else 0
            k=infer(wb,rebuild(sample(a,scales[wb][1]),1,section=True))
            if m is None or k is None or m<0 or k<0:continue
            if any(t!=s and j not in positions for j,(t,s) in enumerate(zip(target,base))):continue
            tree=sample(m,k)
            if tree not in solutions and rebuild(tree,1,section=True)==target:solutions.append(tree)
    return solutions

def polynomial_signatures():
    # Compare entire compiled sections, with no use of supplied code as compiler input.
    from native_source import rebuild
    power=[['number',1],['arg',0]]
    for degree in range(2,7):
        power.append(['*',power[-1],power[1]])
        if degree<3:continue
        for tree in [power[degree]]+[[op,power[degree],power[k]] for k in range(degree) for op in ('+','-')]:
            yield tree,rebuild(tree,1),degree

def analyze(dll,cs,samples=None):
    from native_source import fingerprint,rebuild,digest
    if dll.stat().st_size>32*1024**2 or cs.stat().st_size>256*1024:raise ValueError('size')
    raw=dll.read_bytes();source=cs.read_bytes()
    name,code=fingerprint(raw)
    api=csharp(source)
    items=make_catalog()
    matches=[tree for tree,signature in items if signature==code]
    original=len(matches)
    if original and (original!=1 or matches[0] not in list(formulas())):raise ValueError('ambiguous')
    if not original:matches=infer_coefficients(raw)
    coefficient_matches=0 if original else len(matches)
    checked=0
    degree=None
    if not matches:
        for tree,signature,d in polynomial_signatures():
            checked+=1
            if signature==code:
                matches.append(tree)
                degree=d
    polynomial_matches=len(matches) if checked else 0
    fit_info={}
    if samples is not None:
        from numeric_fit import fit
        if samples.stat().st_size>16384:raise ValueError('sample size')
        tree,fit_info=fit(samples.read_bytes())
        if rebuild(tree,1,section=True)!=fingerprint(raw,section=True)[1]:raise ValueError('observation mismatch')
        if not matches:
            matches=[tree]
            degree=len(fit_info['coefficients_ascending'])-1
    static={}
    if not matches and samples is None:
        from numeric_leaf import derive
        tree,static=derive(raw)
        degree=len(static['coefficients_ascending'])-1
        matches=[tree]
    if len(matches)!=1 or rebuild(matches[0],1)!=code:raise ValueError('no unique match')
    record=dict(kind='DLL',name=name,arity=1,operation='source',formula=matches[0],offset=0,request=[],response=[])
    return dict(mode='independent_cs',dll_sha256=digest(raw),source_sha256=digest(source),code_sha256=code,methods=1,handlers=len(api),candidates=len(items),catalog_matches=original,coefficient_matches=coefficient_matches,polynomials_checked=checked,polynomial_matches=polynomial_matches,degree=degree,method='catalog' if original else ('coefficient_fit' if coefficient_matches else ('polynomial' if polynomial_matches else ('static_arithmetic' if static else 'interpolation'))),static_analysis=static,matched=1,db_candidates=0,examples_used=fit_info.get('training',0)+fit_info.get('holdout',0),numeric_fit=fit_info,contracts=[record,*api])

def create(dll,cs,samples=None):
    proc=subprocess.run([str(Path(sys.executable).with_name('python.exe')),'-B','-I',str(ROOT/'independent.py'),str(dll.resolve()),str(cs.resolve())]+([str(samples.resolve())] if samples else []),capture_output=True,timeout=180,creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode:raise ValueError('式を特定できないか、数値例・DLL・C#の照合に失敗しました。')
    raw=json.dumps(json.loads(proc.stdout),sort_keys=True).encode()
    token=hashlib.sha256(raw).hexdigest()[:20]
    directory=ROOT/'Evidence'
    directory.mkdir(exist_ok=True)
    (directory/(token+'.json')).write_bytes(raw)
    return '【互換解析:'+token+'】'

def dialog(root,with_samples=False):
    from tkinter import messagebox,filedialog,simpledialog
    dll=filedialog.askopenfilename(parent=root,title='解析許可のあるx64整数DLL（実行なし）',filetypes=[('DLL','*.dll')])
    if not dll:return
    cs=filedialog.askopenfilename(parent=root,title='許可されたC#処理関数。項目名と式を保存します',filetypes=[('C#','*.cs')])
    if not cs:return
    samples=None
    if with_samples:
        selected=filedialog.askopenfilename(parent=root,title='許可済みの数値例。x,yの2列、末尾4件は検証用',filetypes=[('CSV','*.csv')])
        if not selected:return
        samples=Path(selected)
    from concurrent.futures import ThreadPoolExecutor
    import tkinter as tk
    from tkinter import ttk
    progress=tk.Toplevel(root)
    progress.title('DLLとC#の照合')
    progress.transient(root)
    progress.grab_set()
    ttk.Label(progress,text='計算式を照合しています。対象DLLは実行しません。',padding=16).pack()
    bar=ttk.Progressbar(progress,mode='indeterminate',length=320)
    bar.pack(pady=12);bar.start()
    pool=ThreadPoolExecutor(max_workers=1)
    task=pool.submit(create,Path(dll),Path(cs),samples)
    pool.shutdown(wait=False)
    def poll():
        if not task.done():
            progress.after(200,poll)
            return
        bar.stop()
        progress.destroy()
        try:tag=task.result()
        except (ValueError,OSError,subprocess.TimeoutExpired):
            messagebox.showerror('判定保留','DLL・C#・数値例を一括で照合できませんでした。入力と対応範囲を確認してください。',parent=root);return
        simpledialog.askstring('DB候補式なしで照合済み','DB設計識別子と一緒に再申請へ貼り付けます。',initialvalue=tag,parent=root)
    progress.after(200,poll)

if __name__=='__main__':
    sys.path.insert(0,str(ROOT))
    print(json.dumps(analyze(*map(Path,sys.argv[1:]))))
