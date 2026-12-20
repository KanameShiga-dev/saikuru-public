"""Inspect metadata only. Never issue SELECT against a business table."""
import rule_scan
import sqlite3,json,re,hashlib,sys,os
from contextlib import closing
from pathlib import Path
ROOT=Path(__file__).resolve().parent
def sqlite_schema(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True)) as c:
        c.execute('pragma query_only=on')
        c.execute('pragma trusted_schema=off')
        tables={}
        for name, in c.execute("select name from pragma_table_list where schema='main' and type='table' and name not like 'sqlite_%' order by name"):
            cols=c.execute('select name,type,pk from pragma_table_xinfo(?) where hidden=0',(name,)).fetchall()
            links=c.execute('select "from","table","to" from pragma_foreign_key_list(?)',(name,)).fetchall()
            tables[name]=(cols,links)
        return rule_scan.sqlite(c,convert(tables))

def postgres_schema(settings,schema):
    sys.path.insert(0,str(ROOT/'PGTest/driver'))
    import psycopg
    host=settings['HOST']
    with psycopg.connect(host=host,port=int(settings['PORT']),user=settings['USER'],password=settings['PASSWORD'],dbname=settings['NAME'],sslmode='disable' if host=='127.0.0.1' else 'verify-full',connect_timeout=6,options='-c default_transaction_read_only=on -c statement_timeout=8000 -c search_path=pg_catalog') as db:
        db.execute('SET TRANSACTION READ ONLY')
        tables={}
        for n,k,t,pk in db.execute("""SELECT c.relname,a.attname,t.typname,EXISTS(SELECT 1 FROM pg_constraint p WHERE p.conrelid=c.oid AND p.contype='p' AND a.attnum=ANY(p.conkey))
         FROM pg_class c JOIN pg_namespace ns ON c.relnamespace=ns.oid JOIN pg_attribute a ON a.attrelid=c.oid JOIN pg_type t ON a.atttypid=t.oid
         WHERE ns.nspname=%s AND c.relkind='r' AND a.attnum>0 AND NOT a.attisdropped ORDER BY c.relname,a.attnum""",(schema,)):
            tables.setdefault(n,([],[]))[0].append((k,t,pk))
        for n,f,other,k,s in db.execute("""SELECT c.relname,a.attname,d.relname,b.attname,m.nspname FROM pg_constraint p JOIN pg_class c ON c.oid=p.conrelid JOIN pg_namespace ns ON ns.oid=c.relnamespace JOIN pg_class d ON d.oid=p.confrelid JOIN pg_namespace m ON m.oid=d.relnamespace
         JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum=p.conkey[1] JOIN pg_attribute b ON b.attrelid=d.oid AND b.attnum=p.confkey[1] WHERE p.contype='f' AND ns.nspname=%s""",(schema,)):
            if s!=schema:raise ValueError('別スキーマ参照')
            tables[n][1].append((f,other,k))
        import procedure_scan
        return procedure_scan.inspect(db,schema,rule_scan.postgres(db,schema,convert(tables)))

def convert(tables):
    if not tables:raise ValueError('対象表がありません')
    keys={}
    for n,(cols,links) in tables.items():
        pk=[k for k,t,p in cols if p and t.lower() in ('integer','int','bigint','int4','int8','smallint','int2')]
        if len(pk)!=1 or sum(bool(p) for k,t,p in cols)!=1 or len(cols)<2:raise ValueError('単一の整数主キーと1項目以上が必要です')
        if any(not re.fullmatch(r'[\wー ]{1,24}',x) for x in [n,*[c[0] for c in cols]]) or n.lower()=='history':raise ValueError('表名・列名の形式が対象外です')
        keys[n]=pk[0]
    out=[]
    pending=dict(tables)
    while pending:
        n=next((name for name,(_,links) in pending.items() if all(other not in pending for _,other,_ in links)),None)
        if n is None:raise ValueError('循環参照は対象外です')
        cols,links=pending.pop(n)
        refs={}
        for f,other,k in links:
            if other not in keys or (k and k!=keys[other]) or f==keys[n] or f in refs:raise ValueError('外部キーの形式が対象外です')
            refs[f]='ref:'+other
        fields={}
        for k,t,pk in cols:
            if pk:continue
            if k in refs:fields[k]=refs[k]
            elif t.lower() in ('integer','int','smallint','bigint','int2','int4','int8'):fields[k]='integer'
            elif t.lower().split('(')[0] in ('text','varchar','char','bpchar','character varying'):fields[k]='text'
            else:raise ValueError('文字列・整数以外の型があります')
        out.append(dict(name=n,key=keys[n],fields=fields))
    return out
def register(tables):
    raw=json.dumps(tables,ensure_ascii=False).encode()
    directory=ROOT/'Schema'
    directory.mkdir(exist_ok=True)
    token=hashlib.sha256(raw).hexdigest()[:20]
    (directory/(token+'.json')).write_bytes(raw)
    return '【DB設計:'+token+'】'

def read(token):
    if not re.fullmatch('[a-f0-9]{20}',token):raise ValueError('schema id')
    raw=(ROOT/'Schema'/(token+'.json')).read_bytes()
    if hashlib.sha256(raw).hexdigest()[:20]!=token:raise ValueError('schema changed')
    return json.loads(raw)

def dialog(root):
    from tkinter import messagebox,filedialog,simpledialog
    pg=messagebox.askyesnocancel('既存DBの構造を解析','許可されたDBだけを選んでください。表名・項目名・関連をローカル保存し、生成ZIPに含めます。\nはい  PostgreSQL（SAI_SOURCE_*）\nいいえ  SQLiteファイル',parent=root)
    if pg is None:return
    try:
        if pg:
            schema=simpledialog.askstring('PostgreSQL','解析するスキーマ名',parent=root)
            if not schema:return
            data=postgres_schema({k:os.environ['SAI_SOURCE_'+k] for k in ('HOST','PORT','USER','PASSWORD','NAME')},schema)
        else:
            path=filedialog.askopenfilename(parent=root,filetypes=[('SQLite','*.db *.sqlite *.sqlite3')])
            if not path:return
            data=sqlite_schema(path)
        token=register(data)
    except Exception as exc:
        messagebox.showerror('解析中止',str(exc) if type(exc)==ValueError else '接続設定、ファイル形式、読取権限を確認してください。',parent=root)
        return
    simpledialog.askstring('解析完了','表数 '+str(len(data))+'　次の文字列をコピーして承認前の依頼に貼り付けてください。',initialvalue=token,parent=root)
