"""Read-only translation of closed, checked Int64 methods and pure JSON handlers."""
import ast,hashlib,json,re,subprocess,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def identifier(name):
    if not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]{0,60}',name) or re.search('secret|token|password|auth',name,re.I):
        raise ValueError('identifier')
    return name

def managed(raw):
    sys.path.insert(0,str(ROOT/'PEReader'))
    import dnfile
    from dncil.cil.body.reader import read_method_body_from_bytes
    pe=dnfile.dnPE(data=raw)
    try:
        if not pe.is_dll() or not pe.net or not pe.net.struct.Flags&1 or pe.net.struct.EntryPointTokenOrRva:raise ValueError('not a managed library')
        md=pe.net.mdtables
        if any(getattr(md,t,None) for t in ('Field','ImplMap','ModuleRef','File','ManifestResource','GenericParam','MethodSpec')):raise ValueError('state or dependencies')
        methods=[]
        for row in md.MethodDef.rows:
            sig=row.Signature.value
            if not row.Flags.mdStatic or not row.Flags.mdPublic or not row.Rva or sig not in (b'\x00\x01\x0a\x0a',b'\x00\x02\x0a\x0a\x0a'):
                raise ValueError('signature')
            count=sig[1]
            body=read_method_body_from_bytes(pe.get_data(row.Rva,65536))
            if body.exception_handlers or body.local_var_sig_tok:raise ValueError('control flow')
            stack=[]
            for ins in body.instructions:
                op=ins.opcode.name
                if op=='ldarg.0' or (op=='ldarg.1' and count==2):stack.append((['arg',int(op[-1])],64))
                elif re.fullmatch(r'ldc\.i4\.[0-8]',op):stack.append((['number',int(op[-1])],32))
                elif op in ('ldc.i4.s','ldc.i4','ldc.i8') and 0<=ins.operand<=2147483647:stack.append((['number',ins.operand],64 if op=='ldc.i8' else 32))
                elif op=='conv.i8':stack[-1]=(stack[-1][0],64)
                elif op in ('mul.ovf','add.ovf','sub.ovf'):
                    r,b=stack.pop();l,a=stack.pop()
                    if a!=64 or b!=64:raise ValueError('integer width')
                    stack.append(([{'mul.ovf':'*','sub.ovf':'-','add.ovf':'+'}[op],l,r],64))
                elif op=='ret' and ins is body.instructions[-1] and len(stack)==1 and stack[0][1]==64:break
                else:raise ValueError('unsupported operation')
            else:raise ValueError('missing return')
            methods.append(dict(kind='DLL',operation='source',name=identifier(str(row.Name)),arity=count,formula=stack[0][0],request=[],response=[],offset=0))
        if not methods:raise ValueError('empty')
        return methods
    finally:pe.close()

def handlers(raw):
    module=ast.parse(raw.decode('utf-8-sig'))
    items=[]
    for fn in module.body:
        if not isinstance(fn,ast.FunctionDef) or fn.decorator_list or fn.returns or len(fn.body)!=1 or not isinstance(fn.body[0],ast.Return):raise ValueError('handler body')
        a=fn.args
        if a.vararg or a.kwarg or a.defaults or a.posonlyargs or a.kwonlyargs or len(a.args)!=1 or a.args[0].annotation:raise ValueError('arguments')
        paths=[];response=[]
        def key(node):
            if not isinstance(node,ast.Constant) or not isinstance(node.value,str):raise ValueError('static JSON keys only')
            return identifier(node.value)
        def convert(node):
            if isinstance(node,ast.Subscript):
                path=[]
                while isinstance(node,ast.Subscript):
                    path.insert(0,key(node.slice));node=node.value
                if not isinstance(node,ast.Name) or node.id!=a.args[0].arg:raise ValueError('input')
                if path not in paths:paths.append(path)
                return ['arg',paths.index(path)]
            if isinstance(node,ast.Constant) and type(node.value)==int and 0<=node.value<2**31:return ['number',node.value]
            if isinstance(node,ast.BinOp) and type(node.op) in (ast.Add,ast.Mult,ast.Sub):
                return [{ast.Mult:'*',ast.Add:'+',ast.Sub:'-'}[type(node.op)],convert(node.left),convert(node.right)]
            raise ValueError('unsupported service expression')
        value=fn.body[0].value
        while isinstance(value,ast.Dict):
            if len(value.keys)!=1:raise ValueError('response')
            response.append(key(value.keys[0]))
            value=value.values[0]
        formula=convert(value)
        if not 1<=len(paths)<=2 or not response:raise ValueError('shape')
        items.append(dict(kind='API',operation='source',name=identifier(fn.name),arity=len(paths),formula=formula,request=paths,response=response,offset=0))
    if not items or len({x['name'] for x in items})!=len(items):raise ValueError('no unique handlers')
    return items

def analyze(dll,service):
    if dll.stat().st_size>16*1024*1024 or service.stat().st_size>256*1024:raise ValueError('size')
    data=dll.read_bytes();raw=service.read_bytes()
    methods=managed(data)
    funcs=handlers(raw)
    return dict(mode='implementation',dll_sha256=hashlib.sha256(data).hexdigest(),source_sha256=hashlib.sha256(raw).hexdigest(),methods=len(methods),handlers=len(funcs),examples_used=0,contracts=methods+funcs)

def create(dll,service):
    proc=subprocess.run([str(Path(sys.executable).with_name('python.exe')),'-B','-I','-X','utf8',str(ROOT/'source_analysis.py'),str(dll.resolve()),str(service.resolve())],timeout=15,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
    if proc.returncode:raise ValueError('未対応のメソッド・型・関数があるか、入力形式が不正です。')
    data=json.loads(proc.stdout)
    raw=json.dumps(data,ensure_ascii=False,sort_keys=True).encode()
    key=hashlib.sha256(raw).hexdigest()[:20]
    folder=ROOT/'Evidence'
    folder.mkdir(exist_ok=True)
    (folder/(key+'.json')).write_bytes(raw)
    return '【互換解析:'+key+'】'

def dialog(root):
    from tkinter import messagebox,filedialog,simpledialog
    dll=filedialog.askopenfilename(parent=root,title='解析許可のある.NET DLL（実行しません）',filetypes=[('.NET DLL','*.dll')])
    if not dll:return
    service=filedialog.askopenfilename(parent=root,title='許可されたJSON処理関数のPythonファイル。関数名・式・項目名を保存します',filetypes=[('Python','*.py')])
    if not service:return
    try:token=create(Path(dll),Path(service))
    except (OSError,ValueError,subprocess.TimeoutExpired):
        messagebox.showerror('復元中止','対象の全メソッドと関数を確認できませんでした。対応範囲を確認してください。',parent=root);return
    simpledialog.askstring('静的解析完了','DB設計の識別子と一緒に承認前の依頼に貼り付けてください。',initialvalue=token,parent=root)
if __name__=='__main__':print(json.dumps(analyze(Path(sys.argv[1]),Path(sys.argv[2]))))
