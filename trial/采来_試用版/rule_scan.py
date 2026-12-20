"""Translate only recognized metadata into typed operations, never copy SQL."""
import re
ID=r'([\wー]+)'
CMP=r'(>=|<=|<>|!=|=|>|<)'
def index(t,name):
    if t['fields'].get(name)!='integer':raise ValueError('数値規則の対象列が未対応です')
    return list(t['fields']).index(name)

def add(t,rule):
    t.setdefault('rules',[]).append(rule)

def check(t,expr):
    m=re.fullmatch(r'\s*'+ID+r'\s*'+CMP+r'\s*(-?\d{1,15})\s*',expr.replace('"',''))
    if not m:raise ValueError('複合CHECKは移植対象外です')
    add(t,['check',index(t,m[1]),m[2],int(m[3])])

def assign(t,event,expr):
    m=re.fullmatch(ID+r'\s*(?::=|=)\s*NEW\.'+ID+r'\s*([*+-])\s*NEW\.'+ID,expr.strip(),re.I)
    if not m:raise ValueError('計算式が対象外です')
    o,l,op,r=m.groups()
    if o in (l,r) or any(a[0]=='calc' and a[1]==event for a in t.get('rules',[])):raise ValueError('依存計算は対象外です')
    add(t,['calc',event,index(t,o),index(t,l),op,index(t,r)])

def sqlite(c,tables):
    for t in tables:
        n=t['name']
        ddl=c.execute("select sql from sqlite_schema where type='table' and name=?",(n,)).fetchone()[0]
        exprs=re.findall(r'\bCHECK\s*\(([^()]*)\)',ddl,re.I)
        if len(exprs)!=len(re.findall(r'\bCHECK\s*\(',ddl,re.I)) or re.search(r'\bGENERATED\b|\bAS\s*\(',ddl,re.I):raise ValueError('未対応の式があります')
        for expr in exprs:check(t,expr)
        for sql, in c.execute("select sql from sqlite_schema where type='trigger' and tbl_name=?",(n,)):
            sql=' '.join(sql.replace('"','').split())
            head=r'CREATE TRIGGER [\wー]+ '
            tail=r' ON '+re.escape(n)+r'(?: FOR EACH ROW)? '
            m=re.fullmatch(head+r'AFTER (INSERT|UPDATE)'+tail+r'BEGIN UPDATE '+re.escape(n)+r' SET (.+?) WHERE '+re.escape(t['key'])+r'\s*=\s*NEW\.'+re.escape(t['key'])+r'\s*; END;?',sql,re.I)
            if m:
                assign(t,m[1].upper(),m[2]);continue
            m=re.fullmatch(head+r'BEFORE (INSERT|UPDATE)'+tail+r"WHEN NEW\."+ID+r"\s*"+CMP+r"\s*(-?\d{1,15}) BEGIN SELECT RAISE\(ABORT,\s*'[^']*'\); END;?",sql,re.I)
            if not m:raise ValueError('未対応トリガーのため移植を中止しました')
            add(t,['reject',m[1].upper(),index(t,m[2]),m[3],int(m[4])])
    return tables

def postgres(db,schema,tables):
    by={t['name']:t for t in tables}
    for n,expr in db.execute("""SELECT c.relname,pg_get_expr(p.conbin,p.conrelid) FROM pg_constraint p JOIN pg_class c ON p.conrelid=c.oid JOIN pg_namespace s ON c.relnamespace=s.oid WHERE s.nspname=%s AND p.contype='c'""",(schema,)):
        check(by[n],expr.strip('()'))
    for n,flags,src,language,enabled,plain in db.execute("""SELECT c.relname,g.tgtype,p.prosrc,l.lanname,g.tgenabled,g.tgqual IS NULL AND g.tgnargs=0 AND g.tgattr::text='' FROM pg_trigger g JOIN pg_class c ON c.oid=g.tgrelid JOIN pg_namespace s ON c.relnamespace=s.oid JOIN pg_proc p ON p.oid=g.tgfoid JOIN pg_language l ON p.prolang=l.oid WHERE s.nspname=%s AND NOT g.tgisinternal""",(schema,)):
        m=re.fullmatch(r'BEGIN\s+([^;]+);\s*RETURN NEW;\s*END;?', ' '.join(src.replace('"','').split()),re.I)
        if not m or language!='plpgsql' or not plain or enabled!='O' or flags not in (7,19,23):raise ValueError('未対応のPostgreSQLトリガーです')
        for bit,event in [(4,'INSERT'),(16,'UPDATE')]:
            if flags&bit and not m[1].lower().startswith('new.'):raise ValueError('代入先が対象外です')
            if flags&bit:assign(by[n],event,m[1][4:])
    return tables
