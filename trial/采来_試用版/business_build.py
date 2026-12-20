import io,json,zipfile,sys,subprocess,tempfile,re
from pathlib import Path
ROOT=Path(__file__).resolve().parent
def business(spec):
    return bool(re.search(r'【業務アプリ】|Excel|エクセル|xlsx|データベース|SQLite|\bDB\b|業務画面|入力画面',spec.split('【テストJSON】')[0],re.I))

def design(ask,spec,hint=''):
    prompt="""Design a single-table desktop business app. Use EXACT Japanese names in task. Return ONLY JSON object with keys title (short Japanese), fields (object mapping input names to text or integer or positive), formula (empty array or [outputName,leftInput,operator,rightInput], operator is * or + or -), group (grouping field name or empty string), sums (array of numeric names to sum by group). Do NOT put calculated output in fields. positive means positive integer. Supported: mandatory text and nonnegative integers, one integer formula, one group, Excel xlsx import/export, local SQLite, data entry/edit/search. No external systems. For unsupported requirements return {"unsupported":true}. Task:
"""
    return ask(prompt+spec+hint)

def validate(d,spec):
    if d.get('unsupported'):raise ValueError('unsupported')
    f,a,g,s=d['fields'],d['formula'],d['group'],d['sums']
    if len(a)==1 and isinstance(a[0],list):a=d['formula']=a[0]
    if a:
        out,l,op,r=a
        if op not in ('+','-','*') or f[l]=='text' or f[r]=='text' or out in (l,r):raise ValueError('formula')
        f.pop(out,None)
    names=list(f)+([a[0]] if a else [])
    if not f or not all(re.fullmatch(r'[\wー（）()・ ％%]{1,24}',n) and n in spec for n in names):raise ValueError('fields')
    if not re.fullmatch(r'[\wー（）()・ ]{1,30}',d['title']):raise ValueError('title')
    for k,v in f.items():
        if v=='nonnegative':f[k]='integer'
        elif v not in ('text','integer','positive'):raise ValueError('type')
    if bool(g)!=bool(s) or (g and g not in f) or len(set(s))!=len(s) or any(k not in names or k==g or f.get(k)=='text' for k in s):raise ValueError('group')
    if ('別に' in spec or '別集計' in spec) and not g:raise ValueError('missing group')
    expr=re.search(r'([\w]+)[＝=]([\w]+)([×*+＋-])([\w]+)',spec.replace(' ',''))
    if expr:
        out,l,op,r=expr.groups()
        if a!=[out,l,{'×':'*','＋':'+'}.get(op,op),r]:raise ValueError('formula mismatch')
    return {k:d[k] for k in ('title','fields','formula','group','sums')}

def build(row,ask,job):
    spec=row['proposal']
    if re.search(r'PostgreSQL|MySQL|SQL Server|Oracle|外部DB|マクロ|VBA|複数テーブル',spec,re.I):raise ValueError('unsupported')
    hint=''
    for i in range(2):
        job['result']=dict(state='running',message='業務アプリの設計中' if not i else '設計を修正中')
        try:
            d=validate(design(ask,spec,hint),spec)
            break
        except (KeyError,ValueError,TypeError,IndexError) as exc:
            if i:raise
            hint='\nCorrect schema error '+str(exc)[:50]+'. Use task field names verbatim. Formula must be flat. Omit calculated output from fields.'
    job['result']=dict(state='running',message='Excel・SQLite・業務画面の結合試験中')
    with tempfile.TemporaryDirectory(dir=ROOT) as name:
        p=Path(name)
        (p/'design.json').write_text(json.dumps(d,ensure_ascii=False,indent=2),'utf8')
        for f in ('ledger_app.py','check_app.py'):(p/f).write_bytes((ROOT/f).read_bytes())
        (p/'台帳を開く.pyw').write_text("from ledger_app import *\nwith closing(connect(ROOT/'trial.sqlite3')) as db:\n    root=tk.Tk()\n    screen(root,db)\n    root.mainloop()\n",'utf8')
        subprocess.run([sys.executable,'-B','-X','utf8','check_app.py','--build'],cwd=p,timeout=35,check=True,stdin=subprocess.DEVNULL,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
        (p/'使い方.txt').write_text(f"""采来　{row['item']}　第{row['revision']}版　{d['title']}
架空データ専用。ZIPを新しいフォルダーに展開し「台帳を開く.pyw」を開きます。
このPCの Python と openpyxl 3.1.5 を使用します。
入力例.xlsx を Excel取込 すると追加登録されます。重複取込に注意してください。
全件出力は新しいファイル名を指定してください。検索は表示だけに反映します。
保存先は同じフォルダーの trial.sqlite3。フォルダーを分けると別の台帳になります。
入力項目　{list(d['fields'])}
計算　{d['formula']}　集計キー　{d['group']}　合計項目　{d['sums']}
AI生成の設計は design.json で確認できます。仕様との一致は利用前にご確認ください。
自動結合試験合格。再試験は python -B check_app.py で実行できます。
""",'utf8')
        buf=io.BytesIO()
        with zipfile.ZipFile(buf,'w',zipfile.ZIP_DEFLATED) as z:
            for f in p.iterdir():
                if f.is_file():z.write(f,f.name)
        with zipfile.ZipFile(buf) as z:
            if z.testzip():raise ValueError('zip')
        return buf.getvalue()
