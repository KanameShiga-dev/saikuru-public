"""Local, review-only traceability for the three WBS design boundaries."""
from datetime import datetime,timezone
from html import escape
import hashlib,json,sys,tempfile,unittest
from pathlib import Path
from .check import SPEC,SCOPES,hashes,sources
from .review import ROOT,LABELS,EXPECTED,boundary

REPORT='ael-trace.json'
RULES={
    SPEC:('12.1','共通WBSからの資産操作は仮想環境の管理処理を通す','test_factory_access.AccessTests',
          {'test_guest_boundary':'承認前・担当外の接続を拒否','test_vm_permissions_lifecycle_and_retry':'作成権限と再試行'}),
    'QUEUE@1':('13.1','予約処理は変更範囲の判定を経由し、資産操作へ直接依存しない','test_factory_queue.ScheduleTests',
          {'test_three_conflicts_only_block_related_jobs':'競合する作業だけを待機','test_failure_blocks_following':'先行失敗時は後続を取り消す'}),
    'RECEIPT@1':('13.2','受領判定は統合記録を参照し、資産操作へ直接依存しない','test_factory_integration.AcceptanceTests',
          {'test_two_people_and_atomic_receipt':'評価と受領を分離し二重受領を拒否','test_evidence_changed_during_review':'審査中の証跡変更を拒否'})}
COMMON=['ael_wbs/'+n+'.py' for n in ('check','review','trace','linux')]
# All three behavior suites enter through SharedWBS, independently of AEL scopes.
BEHAVIOR_COMMON=('team_shared_wbs.py','team_vm.py','team_factory_board.py','team_factory_vm.py',
                 'team_factory_vault.py','team_factory_backup.py','tests/test_factory_vm_board.py')
VAULT_TESTS={
    SPEC:('test_direct_vm_intent_before_run_and_replay','実行前の保管と重複防止'),
    'QUEUE@1':('test_queue_control_and_completion','予約制御と完了結果の保管'),
    'RECEIPT@1':('test_integration_once_and_rollback','統合試験の一回実行と版の復元')}
for spec,(case,criterion) in VAULT_TESTS.items():
    RULES[spec][3][case]=criterion


def case_path(cls,name):
    if name in {case for case,_ in VAULT_TESTS.values()}:
        return 'test_factory_vm_board.ProtectedVMTests.'+name
    return cls+'.'+name


def snapshot(root,key):
    test='tests/'+RULES[key][2].split('.')[0]+'.py'
    paths=[test,*COMMON,*BEHAVIOR_COMMON]
    current=hashes(sources(root,key),key)
    current.update({n:hashlib.sha256((root/n).read_bytes()).hexdigest() for n in paths if n not in current})
    return current

def compare(key,row,root=ROOT):
    if not isinstance(row,dict) or not isinstance(row.get('snapshot'),dict):
        return 'inconclusive',[]
    try:
        current=snapshot(root,key)
    except (OSError,UnicodeError):
        return 'inconclusive',['対象ファイルを読み取れません']
    changed=[name for name,value in current.items() if row['snapshot'].get(name)!=value]
    if changed:return 'stale',changed
    ael=row.get('ael')
    cases=row.get('cases')
    if isinstance(cases,dict) and 'failed' in (row.get('syntax'),*cases.values()):
        return 'failed',[]
    if not isinstance(cases,dict) or not isinstance(ael,dict):
        return 'inconclusive',[]
    if ael.get('spec')!=key or ael.get('version')!='ael 0.2.0':
        return 'inconclusive',[]
    expected={n:current[n] for n in SCOPES[key]}
    if ael.get('hashes')!=expected:
        return 'stale',['AEL実行時の対象版が不一致']
    if ael.get('status')=='failed':
        return 'failed',[]
    if (ael.get('runs')==EXPECTED and ael.get('status')=='passed' and row.get('syntax')=='passed'
            and cases==dict.fromkeys(RULES[key][3],'passed')):
        return 'passed',[]
    return 'inconclusive',[]

def run(bundle):
    sys.path.insert(0,str(ROOT/'tests'))
    results={}
    for key,(_,_,cls,tests) in RULES.items():
        before=snapshot(ROOT,key)
        cases={}
        for name in tests:
            r=unittest.TestResult()
            unittest.defaultTestLoader.loadTestsFromName(case_path(cls,name)).run(r)
            cases[name]=('failed' if r.failures else 'passed' if r.testsRun==1 and r.wasSuccessful()
                         and not r.skipped and not r.expectedFailures else 'inconclusive')
        results[key]=dict(snapshot=before,cases=cases,ael=bundle.get(key),
                          syntax=boundary(sources(ROOT,key)[SCOPES[key][0]]),
                          utc=datetime.now(timezone.utc).isoformat(timespec='seconds'))
    return results

def panel(path,root=ROOT):
    try:
        data=json.loads(path.read_text(encoding='utf8'))
    except (OSError,UnicodeError,json.JSONDecodeError):
        data={}
    html=['<section aria-label="設計検査"><h2>設計制約と受入試験</h2><p>検査記録と現在の版を照合。正式承認は別に行います。</p>']
    for key,(number,goal,cls,tests) in RULES.items():
        row=data.get(key) if isinstance(data,dict) else None
        status,changes=compare(key,row,root)
        row=row if isinstance(row,dict) else {}
        style={'passed':'met','failed':'unmet'}.get(status,'pending')
        html.append(f'<article><h3>WBS {number}　{key}　<strong class="{style}">{LABELS[status]}</strong></h3><p>{goal}</p>')
        if changes:html.append('<p>再検査対象　'+escape('、'.join(changes))+'</p>')
        names=SCOPES[key]
        html.append('<p>定義　'+names[3]+'<br>参照経路　'+' → '.join(names[:3])+'</p>')
        html.append('<p>動作試験の共通依存先　'+'、'.join(BEHAVIOR_COMMON)+'</p>')
        def label(v):return LABELS.get(str(v),'未確認')
        ael=row.get('ael') or {}
        cases=row.get('cases') or {}
        html.append('<p>検査時点　'+escape(str(row.get('utc','未記録'))[:32])+'<br>AEL　'+label(ael.get('status') if isinstance(ael,dict) else None)+'　Python構文検査　'+label(row.get('syntax'))+'</p><ul>')
        for name,criterion in tests.items():
            state=label(cases.get(name) if isinstance(cases,dict) else None)
            html.append(f'<li>{criterion}　{state}<br><code>{case_path(cls,name)}</code></li>')
        html.append('</ul><details><summary>検査時の対象ファイルと SHA-256</summary>')
        if isinstance(row.get('snapshot'),dict):
            for n,v in row['snapshot'].items():
                html.append(escape(n)+'　<code>'+escape(str(v)[:64])+'</code><br>')
        html.append('</details></article>')
    return ''.join(html)+'</section>'

if __name__=='__main__':
    raw,out=map(Path,sys.argv[1:])
    report=run(json.loads(raw.read_text(encoding='utf8')))
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        file=Path(tmp)/REPORT
        file.write_text(json.dumps(report,indent=2),encoding='utf8')
        file.replace(out/REPORT)
    statuses={k:compare(k,r)[0] for k,r in report.items()}
    print(statuses)
    sys.exit(0 if set(statuses.values())=={'passed'} else 1)
