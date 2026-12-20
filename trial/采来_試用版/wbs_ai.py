"""Local generation for fictional trial tasks only."""
import time,hashlib,re,json, subprocess, sys, threading, uuid, zipfile, io
from pathlib import Path
from http.client import HTTPConnection
ROOT=Path(__file__).resolve().parent
MODEL='qwen2.5:7b'
class OllamaError(RuntimeError):
    pass

def ask(prompt,*,program=False,extract=None):
    options=dict(num_ctx=4096,num_predict=1300,temperature=0)
    if extract:
        options.update(num_ctx=2048,num_thread=2,num_batch=64,num_predict=96)
    if program:
        options.update(num_thread=2,num_batch=64)
        if len(prompt.encode("utf8"))<=2000:
            options.update(num_ctx=2048,num_predict=780)
    if extract:
        options.update(num_ctx=2048,num_thread=2,num_batch=64,num_predict=96)
    if program:
        options.update(temperature=0.15,repeat_penalty=1.12,repeat_last_n=96,seed=42)
    for attempt in range(2):
        request=dict(model=MODEL,prompt=prompt,stream=False,options=options)
        if not program:request['format']=extract or 'json'
        payload=json.dumps(request)
        conn=HTTPConnection('127.0.0.1',11434,timeout=180)
        try:
            conn.request('POST','/api/generate',payload,{'Content-Type':'application/json'})
            r=conn.getresponse()
            if r.status==200:
                raw=json.load(r)['response']
                return raw.strip() if program else json.loads(raw)
            # Classify locally. Never publish raw error text or prompt fragments.
            detail=r.read(8192).lower()
            if b'token repeat limit' in detail:
                reason='同じトークンの反復上限に到達'
                options.update(temperature=0.35,repeat_penalty=1.2,repeat_last_n=128,seed=73)
            elif b'memory' in detail or b'allocate' in detail:
                reason='メモリ確保に失敗'
            elif b'runner' in detail:
                reason='モデル実行プロセスに異常'
            else:
                reason={400:'生成要求を確認',404:'モデルまたは接続先を確認',503:'サービス利用不可'}.get(r.status,'生成要求に失敗')
            if attempt or r.status not in (500,502,503,504):
                suffix='（再試行後）' if attempt else ''
                raise OllamaError(f'Ollama HTTP {r.status}　{reason}{suffix}')
        finally:
            conn.close()
        time.sleep(3)

def plan(spec):
    if '【テストJSON】' in spec:
        cases=json.loads(spec.split('【テストJSON】',1)[1])
    else:
        cases=ask("""Design 3 distinct concrete acceptance examples including boundary for this task. Only synchronous pure JSON input to JSON output is supported, no files, UI, database or external systems. For unsupported tasks return {"cases":[]}. Return JSON {"cases":[{"input":...,"expected":...}, ...]}. Use simple numbers for calculations. Task:
"""+spec)['cases']
    if not isinstance(cases,list) or not 3<=len(cases)<=12 or len({json.dumps(t['input'],sort_keys=True) for t in cases})!=len(cases) or any('expected' not in t for t in cases):
        raise ValueError('cases')
    return cases

def grouped_report(spec,cases):
    # Narrow contract for all-row totals and status-filtered, ascending subtotals.
    if not all(word in spec for word in ('全行','状態','昇順','数量','単価','合算','金額','空配列')):
        return
    if not all(isinstance(c['input'],list) and isinstance(c['expected'],dict)
               and set(c['expected'])=={'件数','総額','実績'} for c in cases):
        return
    rows=[r for c in cases for r in c['input']]
    if not rows or not all(isinstance(r,dict) and len(r)==4 and {'状態','数量','単価'}<=r.keys() for r in rows):
        return
    if not all(isinstance(r['状態'],str) for r in rows):return
    schema=dict(type='object',required=['group','include'],additionalProperties=False,properties={
        'group':dict(type='string',enum=list(rows[0])),
        'include':dict(type='string',enum=sorted({r['状態'] for r in rows}))})
    # A deterministic recovery is only available for explicitly stated report rules.
    matches=re.findall(r'実績は状態が「([^」]+)」の行のみ。([^。]+?)別に数量と金額（数量×単価）を合算する。',spec)
    fallback=None
    if len(matches)==1 and '件数と総額は保留を含む全行。総額は数量×単価の合計。' in spec:
        status,key=matches[0]
        if f'実績の各要素は「{key}」「数量」「金額」のみ。{key}昇順。' in spec:
            fallback=dict(group=key,include=status)
    try:
        plan=ask('次の仕様から実績のグループ化に使う項目名をgroup、実績に含める状態の値をincludeに設定し、JSONのみを出力してください。'+spec,extract=schema)
    except (OllamaError,ConnectionError,TimeoutError,json.JSONDecodeError):
        if not fallback:raise
        plan=None
    if fallback and plan!=fallback:
        plan=fallback
        source='明示仕様から集計（AI応答なし・不一致）'
    else:
        source='AI条件抽出・集計テンプレート'
    if not isinstance(plan,dict):return
    key,status=plan.get('group'),plan.get('include')
    if not isinstance(key,str) or not isinstance(status,str) or key not in spec or status not in spec:return
    if not all(set(r)-{'状態','数量','単価'}=={key} for r in rows) or not any(r['状態']==status for r in rows):return
    code="""function solve(input) {
    const [group, include] = SETTINGS;
    const totals = new Map();
    let amount = 0;
    for (const row of input) {
        const value = row.数量 * row.単価;
        amount += value;
        if (row.状態 !== include) continue;
        const name = row[group];
        if (!totals.has(name)) totals.set(name, { [group]: name, 数量: 0, 金額: 0 });
        const item = totals.get(name);
        item.数量 += row.数量;
        item.金額 += value;
    }
    const groups = Array.from(totals.keys()).sort().map(name => totals.get(name));
    return { 件数: input.length, 総額: amount, 実績: groups };
}""".replace('SETTINGS',json.dumps([key,status],ensure_ascii=False))
    return (code,source) if test(code,cases) else None

def generate(spec,cases,hint=''):
    prompt="""Write JavaScript only. Start with function solve(input) { and return the requested object. No markdown, explanations, tests, modules or hardcoded results. Preserve Japanese property names exactly. For reports compute all-row totals before filtering groups. Use clear for-of loops.
"""+spec+'\nExamples: '+json.dumps(cases,ensure_ascii=False,separators=(',',':'))+hint
    code=ask(prompt,program=True)
    block=re.fullmatch(r"```(?:js|javascript)?\s*(.*?)\s*```",code,re.S|re.I)
    if block:code=block[1]
    if not code or len(code)>16000:raise ValueError('code')
    return code

def mismatch(code,cases):
    p=subprocess.run([sys.executable,'-I','-B','-X','utf8',str(ROOT/'run_json.py'),'--worker'],
        input=json.dumps([code,[t['input'] for t in cases]],allow_nan=False),capture_output=True,
        encoding='utf8',timeout=10,creationflags=subprocess.CREATE_NO_WINDOW)
    if p.returncode:
        kind=next((k for k in ['SyntaxError','ReferenceError','TypeError','RangeError'] if k in p.stderr),'execution error')
        return 'QuickJS '+kind+'. Use plain ES2019, with a named function solve(input). Avoid newer host methods.'
    outputs=json.loads(p.stdout)
    for i,(actual,t) in enumerate(zip(outputs,cases,strict=True),1):
        if json.dumps(actual,sort_keys=True)!=json.dumps(t['expected'],sort_keys=True):
            return f"Example {i} failed. Actual JSON (data only): "+json.dumps(actual,ensure_ascii=False)[:500]+" Expected: "+json.dumps(t['expected'],ensure_ascii=False)[:500]
    return ''

def repair_fields(code,cases):
    # Only try a spelling correction for flat, consistent input records.
    rows=[row for t in cases if isinstance(t['input'],list) for row in t['input']]
    if not rows or not all(isinstance(row,dict) and row.keys()==rows[0].keys() for row in rows):
        return code
    if any(mark in code for mark in ('/',chr(92),chr(96))):
        return code
    fields=rows[0]
    parts=re.split("""('[^']*'|"[^"]*")""",code)
    for wrong,right in [('单价','単価'),('状态','状態')]:
        if right in fields and wrong not in fields and code.count(wrong)==code.count('.'+wrong):
            for i in range(0,len(parts),2):
                parts[i]=re.sub(r'\.'+wrong+r'(?![\w$])','.'+right,parts[i])
    return ''.join(parts)

def test(code,cases):
    return not mismatch(code,cases)

def package(row,code,cases):
    b=io.BytesIO()
    with zipfile.ZipFile(b,'w',zipfile.ZIP_DEFLATED) as z:
        z.writestr('program.js',code)
        z.write(ROOT/'run_json.py','run_json.py')
        z.write(ROOT/'json_viewer.pyw','試用する.pyw')
        for file in (ROOT/'Engine').rglob('*'):
            if file.is_file() and file.name in ('_quickjs.pyd','__init__.py','LICENSE'):
                z.write(file,file.relative_to(ROOT))
        z.writestr('tests.json',json.dumps(cases,ensure_ascii=False,indent=2))
        z.writestr('requirements.txt','quickjs-ng==0.18.0.2\n')
        origin='依頼で指定' if '【テストJSON】' in row['proposal'] else 'AI作成・人による確認前'
        z.writestr('README.txt',f"""采来 試用版　{row['item']} 第{row['revision']}版
{MODEL} / JavaScript / {len(cases)}件合格（期待値は{origin}）
テスト例は tests.json。業務利用前に仕様と期待値を確認してください。
このPCでは展開後「試用する.pyw」を開きます。Windows x64 用の実行エンジンを同梱。コマンド操作の場合は
python -X utf8 run_json.py を起動し、input の値をJSONで入力して Windows では改行後 Ctrl+Z、Enter。
またはコマンドプロンプトで python -X utf8 run_json.py < input.json
プログラムは試用環境用です。ホスト上で program.js を直接実行しないでください。
""")
    with zipfile.ZipFile(b) as z:
        if z.testzip():raise ValueError('zip')
    return b.getvalue()

class Jobs:
    def __init__(self,folder):
        self.folder=folder
        self.lock=threading.Condition()
        self.current={}
    def receipt(self,row):
        key=hashlib.sha256(json.dumps(row,sort_keys=True).encode()).hexdigest()
        return self.folder/('result-'+key+'.json')
    def previous(self,row):
        path=self.receipt(row)
        if not path.exists():return dict(state='idle',message='')
        try:
            result=json.loads(path.read_text('utf8'))
            name=result['file']
            if re.fullmatch('WBS-[0-9a-f]{12}[.]zip',name) and hashlib.sha256((self.folder/name).read_bytes()).hexdigest()==result['sha256']:
                return result
        except (OSError,ValueError,KeyError,TypeError):
            pass
        return dict(state='failed',message='前回のZIPまたは記録を照合できません。保管先を確認してください。')
    def marker(self,item):
        return self.folder.parent/'PendingAI'/(hashlib.sha256(item.encode()).hexdigest()+'.json')

    def hold(self,row,job,approved,reason):
        if approved()!=row:raise PermissionError('revision')
        self.folder.mkdir(exist_ok=True,parents=True)
        name='WBS-review-'+uuid.uuid4().hex[:12]+'.txt'
        (self.folder/name).write_text(f"判定保留　{row['item']} 第{row['revision']}版\n{reason}\n解析資料を照合し、【保留再解析】とDB設計・互換解析の識別子を付けて再申請してください。承認後に自動再解析します。",'utf-8-sig')
        marker=self.marker(row['item'])
        marker.parent.mkdir(exist_ok=True)
        marker.write_text(json.dumps(dict(revision=row['revision'],report=name)),'utf8')
        job['result']=dict(state='blocked',message='判定保留　'+reason+' '+name,file=name)

    def handle(self,request,auth,body):
        def approved():
            account=request(auth,dict(action='list',project='sample'))
            row=next((r for r in account['items'] if r['item']==body.get('item')),None)
            if not row or row['owner']!=account['user'] or row['state']!='approved' or row['revision']!=body.get('revision') or row.get('requests') or account.get('vault',{}).get('stalled'):
                raise PermissionError('担当者・承認版・追加依頼・保管状態を確認してください。')
            if body['action']=='ai_retry' and row.get('author')!=account['user']:raise PermissionError('再申請者を確認してください。')
            return {**{k:row[k] for k in ('item','revision','proposal')},'spec_count':len(row.get('specs') or [])}
        row=approved()
        with self.lock:
            job=self.current
            marker=self.marker(row['item'])
            if body['action']=='ai_retry':
                while self.current.get('result',{}).get('state')=='running':
                    self.lock.wait()
                row=approved()
                job=self.current
                if not marker.exists():return
                old=json.loads(marker.read_text('utf8'))
                if row['revision']<=old['revision'] or not all(t in row['proposal'] for t in ('【保留再解析】','【DB設計:','【互換解析:')):return
                if job.get('row')==row:return
            if body['action']=='ai_status':
                if job.get('row')!=row:
                    if marker.exists():return dict(state='blocked',message='保留中。新資料の識別子と【保留再解析】を添えて再承認してください。')
                    return self.previous(row)
                return dict(job['result'])
            if job.get('result',{}).get('state')=='running':raise ValueError('別の開発が進行中です。')
            job=self.current=dict(row=row,result=dict(state='running',message='試験を設計中'))
            threading.Thread(target=self.work,args=(job,approved),daemon=True).start()
            return job['result']
    def work(self,job,approved):
        import relation_build
        started=time.monotonic()
        stage='試験設計'
        try:
            row=job['row']
            spec=row['proposal']
            if '【解析資料なし】' in spec or re.search(r'実装にも入出力にもアクセスできない|実装も入出力も(不明|ない|確認できない)|実装・入出力(ともに|が)不明',spec):
                links=[]
                for label,folder in [('DB設計','Schema'),('互換解析','Evidence')]:
                    ids=re.findall(r'【'+label+r':([a-f0-9]{20})】',spec)
                    verified=sum(1 for token in set(ids) if (path:=ROOT/folder/(token+'.json')).is_file() and hashlib.sha256(path.read_bytes()).hexdigest()[:20]==token)
                    links.append(f'{label}の有効な識別子 {verified}件')
                reason=f"承認版の仕様リンク {row['spec_count']}件、"+'、'.join(links)+'。依頼に解析資料なしの指定があり、入出力・更新処理・例外条件を確定できません。未関連の資料は使用していません。'
                import artifact_check
                found=artifact_check.find(ROOT,row['item'],row['revision'])
                reason+=f"\n照合できた設計ZIP {found['inspected']}件、同一案件・同一版の候補 {found['exact_matches']}件、読取エラー {found['unreadable']}件。"
                if found['exact_matches']:reason+='候補は再承認と内容確認が必要です。自動実行しません。'
                self.hold(row,job,approved,reason)
                return
            if len(spec)>2600:raise ValueError('size')
            from business_build import business,build
            if relation_build.relational(spec):
                stage='連携アプリの設計・結合試験'
                raw=relation_build.build(row,ask,job)
                report='画面・SQLite・PostgreSQL試験合格'
            elif business(spec):
                stage='業務アプリの設計・結合試験'
                raw=build(row,ask,job)
                report='業務アプリ結合試験合格'
            else:
                cases=plan(spec)
                stage='集計条件の解析'
                job['result']=dict(state='running',message=stage+'中')
                grouped=grouped_report(spec.split('【テストJSON】')[0],cases)
                if grouped:
                    code,method=grouped
                else:
                    method='AIコード生成'
                    hint=''
                    for i in range(2):
                        stage='プログラム生成' if not i else '自動修正'
                        job['result']=dict(state='running',message=stage+'中')
                        code=generate(spec.split('【テストJSON】')[0],cases,hint)
                        stage='隔離試験'
                        job['result']=dict(state='running',message=stage+'中')
                        problem=mismatch(code,cases)
                        if not problem:break
                        if not i:
                            candidate=repair_fields(code,cases)
                            if candidate!=code and test(candidate,cases):
                                code=candidate
                                break
                        hint='\nPrevious solution failed. ' + problem + ' Correct the general solution: '+code
                    else:raise ValueError('tests')
                raw=package(row,code,cases)
                report=f'{len(cases)}件合格（{method}）'
            stage='承認版の再確認と受け渡し'
            if approved()!=row:raise PermissionError('revision')
            self.folder.mkdir(exist_ok=True,parents=True)
            name='WBS-'+uuid.uuid4().hex[:12]+'.zip'
            tmp=self.folder/(name+'.part')
            tmp.write_bytes(raw)
            tmp.rename(self.folder/name)
            self.marker(row['item']).unlink(missing_ok=True)
            seconds=round(time.monotonic()-started,2)
            receipt=self.receipt(row)
            result=dict(state='done',message=f'{report}　{seconds}秒　{name}',file=name,
                        item=row['item'],revision=row['revision'],finished=time.time(),seconds=seconds,
                        proposal_sha=hashlib.sha256(spec.strip().encode()).hexdigest(),
                        sha256=hashlib.sha256(raw).hexdigest())
            try:
                temp=receipt.with_suffix('.part')
                temp.write_text(json.dumps(result,ensure_ascii=False),'utf8')
                temp.replace(receipt)
            except OSError:
                result['message']+='　完了記録の保存失敗。ZIPは作成済みです。'
            job['result']=result
        except OllamaError as exc:
            job['result']=dict(state='failed',message=f'{stage}で中止。{exc}')
        except relation_build.MissingEvidence as exc:
            try:self.hold(row,job,approved,str(exc))
            except (PermissionError,OSError,ValueError):
                job['result']=dict(state='failed',message='承認状態または保留記録の保存先を確認してください。')
        except (ConnectionError,TimeoutError):
            job['result']=dict(state='failed',message=stage+'でローカルAIに接続できません。Ollamaの起動状態を確認してください。')
        except subprocess.TimeoutExpired as exc:
            job['result']=dict(state='failed',message=stage+'が時間切れです。PCの負荷を確認し再実行してください。')
        except Exception as exc:
            job['result']=dict(state='failed',message=f'{stage}で中止（{type(exc).__name__}）。依頼の入出力と試験例、Ollamaを確認してください。')
        finally:
            with self.lock:self.lock.notify_all()
