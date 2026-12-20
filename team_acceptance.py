"""Independent release review and receipt for the project-scoped WBS."""
from contextlib import closing, contextmanager
import hashlib
import json
import sqlite3

from team_attachments import screen_sensitive
import team_integration
import team_scenarios
from team_vm_queue import fingerprint


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS release_decisions (
        id INTEGER PRIMARY KEY, project TEXT, version INTEGER, evidence TEXT,
        action TEXT, actor TEXT, note TEXT, snapshot TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP)""")


@contextmanager
def registry(path):
    source = path.with_name('sandbox-specs.sqlite3')
    if not source.is_file():
        yield None
        return
    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        db.execute('BEGIN')
        yield db


def criteria(source, spec):
    if source is None:
        return None
    row = source.execute("""SELECT a.id,a.spec,a.plan,r.id,r.report FROM approvals a
        LEFT JOIN reviews r ON r.approval=a.id WHERE a.name=?
        ORDER BY a.id DESC,r.id DESC LIMIT 1""",(spec.partition('@')[0],)).fetchone()
    if not row or row[1]!=spec or not row[4]:
        return None
    plan, report = json.loads(row[2]), json.loads(row[4])
    digest = hashlib.sha256(json.dumps(plan,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    if (report.get('scope')!='approved' or report.get('approval_id')!=row[0]
            or report.get('spec')!=spec or report.get('plan_sha256')!=digest):
        return None
    results = {r['criterion']:r for r in report.get('criteria',[])}
    module = report.get('module_sha256')
    if not module:
        return None
    required = []
    for key in plan['required']:
        group = results.get(key,{})
        cases = group.get('results',[])
        planned = [c for c in plan['cases'] if c['criterion']==key]
        passed = bool(planned) and group.get('status')=='met' and len(cases)==len(planned)
        for case, test in zip(cases,planned):
            test_digest = hashlib.sha256(json.dumps([test['inputs'],test['expected']]).encode()).hexdigest()
            passed = passed and (case.get('status')=='met' and case.get('module_sha256')==module
                and case.get('case_sha256')==test_digest and case.get('actual')==test['expected']
                and case.get('spec')==spec and case.get('criterion')==key)
        required.append(dict(name=key,passed=passed,count=len(cases),planned=len(planned)))
    return dict(spec=spec,approval=row[0],review=row[3],module=report['module_sha256'],
                required=required,report_hash=fingerprint(report))


def inspect_release(db, source, project, policy, head):
    version = head['active']
    release = db.execute('SELECT * FROM integration_versions WHERE project=? AND version=?',
                         (project,version)).fetchone()
    problems = []
    specs = []
    scenario = json.loads(release['scenario'])
    if not scenario.get('specs'):
        problems.append('統合版に仕様が関連付けられていません。')
    for spec in scenario.get('specs',[]):
        item = criteria(source,spec) if spec.partition('@')[0] in policy.get('specs',[]) else None
        if not item:
            problems.append(spec+' の現行承認版または試験証跡がありません。')
        else:
            specs.append(item)
            if not item['required'] or not all(c['passed'] for c in item['required']):
                problems.append(spec+' に未達・未確認の必須条件があります。')
    # Include inherited changes, not just the most recent integration request.
    participants = set()
    links = []
    current = release
    while current:
        participants.add(current['actor'])
        for ticket in json.loads(current['tickets']):
            try:
                work = team_integration.approved(db,project,ticket)
            except ValueError:
                problems.append(f'予約 #{ticket} の担当・版・承認を再確認してください。')
                continue
            participants.add(work['actor'])
            links.append(dict(ticket=ticket,item=work['item'],revision=work['revision']))
        if not current['parent']:
            break
        current = db.execute('SELECT * FROM integration_versions WHERE project=? AND version=?',
                             (project,current['parent'])).fetchone()
        if current is None:
            problems.append('統合元の履歴がありません。')
    reviewer, recipient = policy.get('reviewer'),policy.get('recipient')
    if not reviewer or not recipient:
        problems.append('評価者と受領者の指定が必要です。')
    elif reviewer==recipient or reviewer in participants or recipient in participants:
        problems.append('評価者・受領者は実装と統合を担当していない別々の人を指定してください。')
    run = db.execute('SELECT report FROM vm_reports WHERE project=? AND run_id=? AND owner=?',
                     (project,release['run'],release['actor'])).fetchone()
    report = json.loads(run[0]) if run else {}
    if (fingerprint(json.loads(release['bundle']))!=release['digest']
            or report.get('input_sha256')!=release['digest'] or report.get('run_id')!=release['run']
            or report.get('timeout') is not False or report.get('exit_code')!=0
            or report.get('stdout','').replace('\r\n','\n').rstrip('\n')!=release['expected']):
        problems.append('統合版の内容または実行証跡を照合できません。')
    checks = team_scenarios.evaluate(scenario,report.get('artifacts',{}))['results'] if scenario else []
    if (len(specs)>1 and not checks) or not all(c['passed'] for c in checks):
        problems.append('仕様横断試験が未確認または未達です。')
    activation = db.execute("""SELECT max(seq) FROM integration_events
        WHERE project=? AND active=? AND outcome IN ('合格','復元')""",(project,version)).fetchone()[0]
    if not activation:
        problems.append('統合版の切替記録がありません。')
    return dict(project=project,version=version,seq=activation,digest=release['digest'],
                run=release['run'],report_hash=fingerprint(report),specs=specs,checks=checks,
                reviewer=reviewer,recipient=recipient,links=links,problems=problems)


def status(db, source, project, policy, actor):
    head = team_integration.status(db,project)
    if not head['active']:
        return None
    evidence = inspect_release(db,source,project,policy,head)
    key = fingerprint(evidence)
    history = [dict(r) for r in db.execute("""SELECT id,version,action,actor,note,created,evidence
        FROM release_decisions WHERE project=? ORDER BY id DESC LIMIT 10""",(project,))]
    for event in history:
        if actor not in (policy['manager'],policy.get('reviewer'),policy.get('recipient')):
            event.pop('note')
        event['current'] = event.pop('evidence')==key
    last = history[0] if history else None
    decision = last['action'] if last and last['current'] else None
    available = not evidence['problems']
    state = ('保留' if not available or decision=='return_release' else
             '受領済み' if decision=='accept_release' else
             '受領待ち' if decision=='review_release' else '独立レビュー待ち')
    return dict(**evidence,state=state,history=history,evidence=key,latest=last['id'] if last else 0,
                can_review=available and actor==evidence['reviewer'] and decision not in ('review_release','accept_release'),
                can_accept=available and actor==evidence['recipient'] and decision=='review_release')


def decide(path, project, policy, actor, body):
    action = body['action']
    note = body.get('note')
    if not isinstance(note,str) or not 1<=len(note.strip())<=400:
        raise ValueError('確認内容または差戻し理由を400文字以内で記入してください。')
    screen_sensitive('decision',note)
    with closing(sqlite3.connect(path)) as db, registry(path) as source, db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        view = status(db,source,project,policy,actor)
        if not view or (view['evidence'],view['latest'])!=(body.get('evidence'),body.get('latest')):
            raise ValueError('統合版・証跡・判断が更新されました。再読込してください。')
        if not (view['can_accept'] if action=='accept_release' else view['can_review']):
            raise PermissionError('担当または証跡を確認してください。')
        required = [s['spec'] for s in view['specs']]
        if action!='return_release' and (body.get('confirmed')!=required or body.get('version')!=view['version']):
            raise ValueError('対象版とすべての仕様を確認してください。')
        snapshot = {k:v for k,v in view.items() if k not in ('history','can_review','can_accept')}
        db.execute("""INSERT INTO release_decisions(project,version,evidence,action,actor,note,snapshot)
                      VALUES(?,?,?,?,?,?,?)""",(project,view['version'],view['evidence'],action,actor,
                      note.strip(),json.dumps(snapshot)))
        return dict(version=view['version'],action=action)
