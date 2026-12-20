import json,re,subprocess,sys,io,zipfile,tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parent

class MissingEvidence(ValueError):pass

def relational(spec):
    return bool(re.search(r'【互換解析|【DB設計|既存DB|既存業務DB|多重ループ|再帰処理|外部API|DLL|動的SQL|外部関数|【自由描画】|【描画部品】|プロシージャ|複数テーブル|外部DB|外部データベース|PostgreSQL|自由な画面|【連携アプリ】|テーブル連携',spec,re.I))

def design(ask,spec):
    return ask("""Create a relational desktop app schema. Return JSON only. Japanese names exactly from task. Example format {"title":"台帳","color":"#126a70","tables":[{"name":"部署","columns":1,"fields":{"部署名":"text"}},{"name":"社員","columns":2,"fields":{"部署":"ref:部署","氏名":"text","年齢":"integer"}}]}. Put parents first. Each field is text, integer (nonnegative), positive or ref:TableName. Use table name as reference field name. No ID fields. One or more tables, 1 to 3 columns. Task:
"""+spec)

def validate(d,spec):
    tables=d['tables']
    if not tables or not re.fullmatch(r'#[0-9a-fA-F]{6}',d['color']) or not re.fullmatch(r'[\wー・ ]{1,32}',d['title']):raise ValueError('header')
    seen=set()
    for t in tables:
        n=t['name']
        f=t['fields']
        if n not in spec or n in seen or not re.fullmatch(r'[\wー]{1,20}',n) or not f or t['columns'] not in (1,2,3):raise ValueError('table')
        for key,k in f.items():
            if not re.fullmatch(r'[\wー]{1,20}',key) or key not in spec:raise ValueError('field')
            if k not in ('integer','positive','text') and not (k.startswith('ref:') and k[4:] in seen):raise ValueError('type')
        if len(tables)>1 and seen and not any(k.startswith('ref:') for k in f.values()) and t==tables[-1]:raise ValueError('no link')
        seen.add(n)
    if '複数' in spec and len(seen)<2:raise ValueError('missing table')
    for ref in re.findall(r'([\wー]+)参照',spec):
        if not any('ref:'+ref in t['fields'].values() for t in tables):raise ValueError('missing reference')
    return d

def build(row,ask,job):
    from trial_pg import cluster,BASE
    import os
    spec=row['proposal']
    if re.search('MySQL|Oracle|SQL Server|https?://|postgres(ql)?://',spec,re.I):raise ValueError('unsupported')
    job['result']=dict(state='running',message='テーブル関連・画面を設計中')
    token=re.search(r'【DB設計:([a-f0-9]{20})】',spec)
    if token:
        import catalog
        tables=catalog.read(token[1])
        if '【互換解析:' not in spec and any(v[0]=='call' and v[2][0]=='external' for pr in tables[0].get('procedures',[]) for st in pr['steps'] if st[0]=='dynamic' for v in st[3]):
            raise MissingEvidence('外部関数の計算式がありません。実装を照合して再申請してください。')
        nums=[t['name'] for t in tables]
        abstract=[[('ref'+str(nums.index(k[4:])) if k.startswith('ref:') else k) for k in t['fields'].values()] for t in tables]
        prompt='Plan a desktop app layout for anonymized tables '+json.dumps(abstract)+'. Return JSON only with color (dark hex #RRGGBB), columns (one integer 1 to 3 per table as an array), style (form or list). '
        preferences=[word for word in ('青色','緑色','一覧優先','入力優先','1列','2列','3列') if word in spec]
        if len(abstract)>6 or len(prompt)>2000:
            a=ask('Choose a desktop theme for a database app. Return JSON only with color (dark hex #RRGGBB), style (form or list), and columns (one integer 1 to 3). '+str(preferences))
            width=a.get('columns')
            if isinstance(width,list):width=width[0]
            a['columns']=[min(len(t['fields']),int(width)) for t in tables]
        else:a=ask(prompt+str(preferences))
        if '青色' in spec:a['color']='#175898'
        elif '緑色' in spec:a['color']='#16634F'
        if not re.fullmatch('#[0-9a-fA-F]{6}',a['color']):raise ValueError('palette')
        requested=re.search(r'全画面([123])列',spec)
        if requested:a['columns']=[int(requested[1])]*len(tables)
        for t,c in zip(tables,a['columns'],strict=True):
            if type(c)!=int or not 1<=c<=3:raise ValueError('layout')
            t['columns']=c
        d=dict(title='業務管理',color=a['color'],tables=tables,style='list' if '一覧優先' in spec else 'form' if '入力優先' in spec or a.get('style')!='list' else 'list')
    elif re.search('既存|DB設計',spec):raise ValueError('schema required')
    else:
        for i in range(2):
            try:
                d=validate(design(ask,spec.strip()+(' Use exact names and ref:TableName.' if i else '')),spec)
                break
            except (TypeError,ValueError,KeyError,AttributeError):
                if i:raise
    procedures=d['tables'][0].get('procedures',[])
    if re.search('プロシージャ|動的SQL|外部関数',spec,re.I) and not procedures:raise ValueError('procedure missing')
    steps=[s for proc in procedures for s in proc['steps']]
    if '相互再帰' in spec and not any(s[0]=='recur' and len(s)==3 for s in steps):raise ValueError('mutual cycle missing')
    if '再帰' in spec and not any(s[0]=='recur' for s in steps):raise ValueError('recursive call missing')
    if '多重ループ' in spec:
        peak=depth=0
        for step in steps:
            depth+=(step[0]=='for')-(step[0]=='end')
            peak=max(peak,depth)
        if peak<2:raise ValueError('missing inner loop')
    observed=re.search(r'【互換解析:([a-f0-9]{20})】',spec)
    if not observed and any(k in spec for k in ('入出力例なし','仕様書なし','内部処理全体')):raise ValueError('implementation required')
    if not observed and any(k in spec for k in ('未知のDLL','仕様不明','仕様が提供されていない','【互換解析')):raise ValueError('evidence required')
    deferred=[v for step in steps if step[0]=='dynamic' for v in step[3] if v[0]=='call' and v[2][0]=='external']
    if deferred and not observed:raise MissingEvidence('外部関数の計算式がありません。実装を照合して再申請してください。')
    bridge=not observed and any(k in spec for k in ('第三者製DLL','計算サービス','外部サービス','実サービス'))
    if bridge:
        for proc in procedures:proc['runtime_bridge']=True
    if '循環判定' in spec and not any('transition' in p for p in procedures):raise ValueError('no runtime transition')
    if '外部API' in spec or 'DLL' in spec or bridge or observed:
        from trial_services import connect_plan,binding,unify
        requested={k for k,v in [('API','外部API'),('DLL','DLL')] if v in spec}
        if any(k in spec for k in ('計算サービス','外部サービス','実サービス')):requested.add('API')
        evidence=None
        if observed:
            import compatibility
            evidence=compatibility.read(observed[1])
            if ('入出力例なし' in spec or '内部処理全体' in spec) and evidence.get('mode') not in ('implementation','native_js','independent_cs'):raise ValueError('implementation required')
            if evidence.get('mode')=='native_js' and (not token or token[1]!=evidence['db']):raise ValueError('DB revision mismatch')
            if deferred:
                if evidence.get('mode')!='independent_cs':raise MissingEvidence('外部関数の実装資料が必要です。')
                by_name={}
                for v in deferred:
                    _,ns,name=v[2]
                    matches=[r for r in evidence['contracts'] if r['name'].casefold()==name.casefold() and r['arity']==len(v[1])]
                    if len(matches)!=1 or by_name.setdefault(name,ns)!=ns:raise MissingEvidence('外部関数との対応が一意ではありません。')
                    v[2]=matches[0]['formula']
                d['external_bindings']=[ns+'.'+name for name,ns in by_name.items()]
            requested={'DLL','API'}
        for proc in procedures:connect_plan(proc,requested,auto=bool(observed) or bridge or '未登録' in spec,evidence=evidence)
        unify(procedures)
        if observed:
            compatibility.attach(evidence,procedures)
            d['compatibility']=observed[1]
        used={binding(proc,key)[0] for proc in procedures for key,_ in proc.get('services',[])}
        if requested-used:raise ValueError('unregistered connector')
    if '動的SQL' in spec and not any(s[0]=='dynamic' for s in steps):raise ValueError('missing dynamic')
    if '外部関数' in spec and not any(s[0]=='dynamic' and any(v[0] in ('call','service') for v in s[3]) for s in steps):raise ValueError('missing function')
    if '【描画部品】' in spec or '【自由描画】' in spec:
        import drawing
        job['result']=dict(state='running',message='描画コードの生成・隔離試験中')
        d['drawing']=drawing.generate(spec,d['tables'],ask)
    elif '独自部品' in spec or 'カスタム部品' in spec or '独自の画面部品' in spec:
        from widget_runtime import generate
        job['result']=dict(state='running',message='独自部品の表示と集計方法を生成中')
        d['widget']=generate(d['tables'],spec,ask)
    d['project']=row['item']+'-v'+str(row['revision'])
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        p=Path(temp)
        (p/'design.json').write_text(json.dumps(d,ensure_ascii=False,indent=2),'utf8')
        for f in ('observed_protocol.py','transitions.py','runtime_bridge.py','autolink.py','trial_services.py','batch_sql.py','procedure_runtime.py','run_json.py','drawing.py','rule_runtime.py','widget_runtime.py','relation_app.py','relation_check.py','studio.py','studio_check.py'):(p/f).write_bytes((ROOT/f).read_bytes())
        for pg,name in [(False,'台帳を開く'),(True,'PostgreSQLで開く')]:
            (p/(name+'.pyw')).write_text('from relation_app import main\nmain('+str(pg)+')\n','utf8')
        (p/'業務画面.pyw').write_text('from studio import launch\nlaunch()\n','utf8')
        if 'drawing' in d:
            import shutil
            shutil.copytree(ROOT/'Engine',p/'Engine',ignore=shutil.ignore_patterns('__pycache__'))
        if bridge:
            import shutil
            from runtime_bridge import LIB
            lib=Path('psycopg_binary.libs')/LIB
            (p/'driver'/lib.parent).mkdir(parents=True)
            shutil.copyfile(BASE/'driver'/lib,p/'driver'/lib)
        def check(pg,params):
            env={k:v for k,v in os.environ.items() if not k.upper().startswith(('SAI_APPROVED_','SAI_CALC_','SAI_RPC_METHOD_'))}
            env.update(params)
            env['PYTHONPATH']=str(BASE/'driver')
            subprocess.run([sys.executable,'-B','-X','utf8','relation_check.py']+(['--pg'] if pg else []),cwd=p,env=env,stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=50,creationflags=subprocess.CREATE_NO_WINDOW)
        job['result']=dict(state='running',message='画面・関連・Excelを試験中')
        check(False,{})
        if observed:
            job['result']=dict(state='running',message='推定したJSON形式をPC内で照合中')
            subprocess.run([sys.executable,'-B','-X','utf8',str(ROOT/'check_observed_wire.py'),str(p)],cwd=p,stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=30,creationflags=subprocess.CREATE_NO_WINDOW)
        subprocess.run([sys.executable,'-B','-X','utf8','studio_check.py'],cwd=p,stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=35,creationflags=subprocess.CREATE_NO_WINDOW)
        job['result']=dict(state='running',message='独立したPostgreSQLで接続・整合性を試験中')
        with cluster() as params:
            if bridge and 'API' in requested:
                with cluster() as service:
                    calc={('SAI_CALC_DBNAME' if k=='SAI_DB_NAME' else k.replace('SAI_DB_','SAI_CALC_')):v for k,v in service.items()}
                    check(True,{**params,**calc})
            else:check(True,params)
        b=io.BytesIO()
        with zipfile.ZipFile(b,'w',zipfile.ZIP_DEFLATED) as z:
            for name in ('observed_protocol.py','transitions.py','runtime_bridge.py','autolink.py','trial_services.py','batch_sql.py','procedure_runtime.py','run_json.py','drawing.py','rule_runtime.py','widget_runtime.py','studio.py','業務画面.pyw','relation_app.py','design.json','台帳を開く.pyw','PostgreSQLで開く.pyw','入力例.xlsx'):z.write(p/name,name)
            if 'drawing' in d:
                for file in (p/'Engine').rglob('*'):
                    if file.is_file() and file.name in ('_quickjs.pyd','__init__.py','LICENSE'):z.write(file,file.relative_to(p))
            for file in (BASE/'driver').rglob('*'):
                if file.is_file() and '__pycache__' not in file.parts:z.write(file,file.relative_to(BASE))
            contracts={k:v for proc in procedures for k,v in proc.get('contracts',{}).items()}
            if contracts:
                z.writestr('接続仕様.json',json.dumps([dict(contract=k,kind=v[0],arguments=v[1],expression=v[2],rpc_method_variable='SAI_RPC_METHOD_'+k.upper() if v[0]=='API' else None,endpoint_variable='SAI_APPROVED_'+k.upper() if v[0]=='API' else None) for k,v in contracts.items()],indent=2))
            if (p/'検査記録.json').is_file():z.write(p/'検査記録.json','検査記録.json')
            z.writestr('移植結果.json',json.dumps(dict(tables=len(d['tables']),procedures=d['tables'][0].get('procedures',[]),drawing='drawing' in d,rules={t['name']:t.get('rules',[]) for t in d['tables']},widget=d.get('widget'),tested=['SQLite','PostgreSQL']),ensure_ascii=False,indent=2))
            if observed:
                z.write(p/'通信試験.json','通信試験.json')
                z.writestr('互換解析.json',json.dumps(evidence,indent=2,ensure_ascii=False))
                if evidence.get('mode')=='independent_cs':
                    if evidence.get('method')=='static_arithmetic':
                        z.writestr('整数演算照合.json',json.dumps(evidence['static_analysis'],indent=2))
                    if evidence.get('method')=='interpolation':
                        z.writestr('数値照合.json',json.dumps(evidence['numeric_fit'],indent=2))
                    z.writestr('互換範囲.txt','DLLはDBから独立した整数式候補との実行セクション照合、C#は入力と出力が整数辞書の関数を静的解析しました。外部関数は名前と引数数により対応付けています。通信はHTTP POSTとJSONを前提に、通常はローカルで計算します。元環境での副作用や全入力での一致は保証しません。')
                elif evidence.get('mode')=='native_js':
                    z.writestr('互換範囲.txt','単一のx64整数関数についてDB由来の候補を再コンパイルし、実行セクションを照合しました。JavaScriptのJSON処理関数はソースから抽出しました。復元範囲は整数式と項目対応です。元DLL、元サービスの実行環境や通信仕様全体は含みません。HTTP POSTとJSONを前提とし、未設定時はローカル計算します。')
                elif evidence.get('mode')=='implementation':
                    z.writestr('互換範囲.txt','許可された.NET DLLの整数演算メソッドとPythonのJSON処理関数を静的に変換しました。解析に入出力例は使用していません。対応式とDB規則の一致を確認しました。通信方式はHTTP POSTとJSONを前提とし、既定ではローカルで計算します。既存サービスの認証や副作用、通信規約全体は復元していません。')
                else:z.writestr('互換範囲.txt','解析対象のDLL本体・元の通信記録は非同梱です。DLLは実行せず、入出力例とDB規則が一致した数値処理を代替実装しています。通信は既定でローカル計算です。接続仕様.jsonで指定する承認済みURLがある場合のみ推定JSON形式のPOSTを使用します。互換性は検証した例に限定されます。')
            z.writestr('使い方.txt',f"""采来 試用版　{d['project']}　{d['title']}
業務規則は移植結果.jsonを参照してください。外部関数は解析可能な算術式を現地計算し、元の接続先は呼びません。多重ループは8重、再帰は32段、全反復の合計は1万回までです。
互換解析.jsonがある場合は互換範囲.txtの設定が優先されます。標準の試験用価格APIはPC内のHTTPサービスです。通常の絶対値計算はWindows標準DLLです。未登録モードでは式ごとに試験用APIを生成し、システムのCランタイムの関数を解決します。任意のURLやDLLパスを依頼から実行することはありません。外部APIを使う場合は承認済みの整数配列POST先だけを環境変数で指定します。入力値ごとに事前計算・照合し、不一致なら更新しません。
今回の連携方式は移植結果.jsonを参照してください。runtime_bridge が true の場合、絶対値には同梱のOpenSSL DLLを利用し、SAI_CALC_* 設定時のみ別のPostgreSQL計算サービスを使用します。未設定時はPC内の試験用HTTP APIです。
「業務画面.pyw」の業務処理ボタンで移植済みの手続きを選択できます。入力と結果は試験用DBで確認してください。
「業務画面.pyw」は空白ページから設計できます。設計モードで移動・右下でサイズ変更・ダブルクリックで設定後、画面保存してください。
解析元とは別の空のDBを使います。設計・項目名はdesign.jsonに含まれます。
新しいフォルダーに展開し「台帳を開く.pyw」を起動。SQLiteはtrial.sqlite3に保存します。
親から順に登録、子では参照先を選択します。Excel追加取込は全表を追記し参照IDを振り直します。入力例.xlsxで試せます。
画面設計で項目の行・列と見出し色を変更できます。「自由配置」では項目をドラッグで移動し、右端で幅を変更できます。layout.jsonに保存します。
外部DBは別の「PostgreSQLで開く.pyw」。このPCのPython 3.14 x64用ドライバーを同梱。
試験専用のDBとtrialスキーマ、同スキーマの専用ユーザーが必要です。接続時に案件別のテーブルを作成します。
環境変数 SAI_DB_HOST、SAI_DB_PORT、SAI_DB_NAME、SAI_DB_USER、SAI_DB_PASSWORD を承認済み環境で設定してください。
127.0.0.1以外はTLS verify-full。接続先の証明書を検証できる環境が必要です。SQLiteとの同期機能はありません。
架空データ専用。SQLite・一時PostgreSQLで画面登録、参照制約、全表Excel往復、再接続を試験済み。
""")
        with zipfile.ZipFile(b) as z:
            if z.testzip():raise ValueError('archive')
        return b.getvalue()
