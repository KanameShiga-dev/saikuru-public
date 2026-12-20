"""Versioned integration of synthetic WBS releases. Only the guest executes code."""
from contextlib import closing
import json
import re
import sqlite3
import team_scenarios

from team_attachments import screen_sensitive
from team_vm_assets import validate_files
from team_vm_queue import fingerprint


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS integration_versions (
            project TEXT, version INTEGER, parent INTEGER, baseline TEXT, bundle TEXT,
            digest TEXT, tickets TEXT, run TEXT, expected TEXT, actor TEXT,
            created TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(project,version));
        CREATE TABLE IF NOT EXISTS integration_events (
            project TEXT, seq INTEGER, active INTEGER, outcome TEXT, actor TEXT,
            tickets TEXT, run TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(project,seq));
    """)
    for table in ('integration_versions','integration_events'):
        if 'scenario' not in {r[1] for r in db.execute(f'PRAGMA table_info({table})')}:
            db.execute(f"ALTER TABLE {table} ADD COLUMN scenario TEXT NOT NULL DEFAULT '{{}}'")


def status(db, project):
    history = [dict(r) for r in db.execute("""SELECT seq,active,outcome,actor,tickets,created,scenario
        FROM integration_events WHERE project=? ORDER BY seq DESC LIMIT 10""", (project,))]
    for event in history:
        event['scenario'] = json.loads(event['scenario'])
        event['tickets'] = json.loads(event['tickets'])
    head = history[0] if history else dict(seq=0,active=0)
    version = db.execute("SELECT parent,digest,scenario FROM integration_versions WHERE project=? AND version=?",
                         (project,head['active'])).fetchone()
    return dict(seq=head['seq'], active=head['active'], previous=version['parent'] if version else 0,
                scenario=json.loads(version['scenario']) if version else {},
                digest=version['digest'] if version else '', history=history)


def snapshot(db, project, version):
    row = db.execute("SELECT * FROM integration_versions WHERE project=? AND version=?",
                     (project,version)).fetchone()
    if not row:
        raise ValueError('統合版がありません。')
    files = json.loads(row['bundle'])
    if fingerprint(files) != row['digest']:
        raise ValueError('保存版の整合性を確認できません。')
    return row, files


def approved(db, project, ticket):
    row = db.execute("""SELECT q.* FROM vm_queue q JOIN revisions r
        ON r.project=q.project AND r.item=q.item AND r.revision=q.revision AND r.owner=q.actor
        WHERE q.project=? AND q.ticket=? AND q.state='success' AND q.operation='run'
        AND r.state='approved' AND NOT EXISTS (SELECT 1 FROM revisions n WHERE
        n.project=r.project AND n.item=r.item AND n.revision>r.revision)""",(project,ticket)).fetchone()
    if not row:
        raise ValueError('同じ案件の現行承認版で成功したPython予約を選択してください。')
    return row


def candidate(db, project, current, body):
    base, parts = body.get('base'), body.get('parts')
    validate_files(base)
    if not isinstance(parts,list) or not 1 <= len(parts) <= 4:
        raise ValueError('作業版は1～4件で指定してください。')
    baseline = fingerprint(base)
    files = base.copy()
    if current:
        prior, files = snapshot(db,project,current)
        data = json.loads(files.pop('state.json'))
        if baseline not in (prior['baseline'], fingerprint(files)):
            raise ValueError('基準版が現在の統合版と一致しません。')
    else:
        data = body.get('data',[])
    tickets = []
    for part in parts:
        if not isinstance(part,dict) or type(part.get('ticket')) is not int or not 0 < part['ticket'] < 2**63:
            raise ValueError('予約番号を確認してください。')
        ticket = part['ticket']
        row = approved(db,project,ticket)
        work = part.get('files')
        validate_files(work)
        if ticket in tickets or row['base_hash'] != baseline or row['input_hash'] != fingerprint(work):
            raise ValueError('予約の重複または基準版・作業版の不一致があります。')
        tickets.append(ticket)
        for name in sorted(base.keys() | work.keys()):
            if work.get(name) == base.get(name):
                continue
            if files.get(name) not in (base.get(name),work.get(name)):
                raise ValueError('同じファイルに異なる変更があります。先に競合を解消してください。')
            if name in work:
                files[name] = work[name]
            else:
                files.pop(name,None)
    if 'state.json' in files or 'state.json' in base:
        raise ValueError('state.json は移行データ専用です。')
    rename = body.get('rename',{})
    if not isinstance(data,list) or not all(isinstance(r,dict) for r in data):
        raise ValueError('初期データはJSONオブジェクトの配列で指定してください。')
    if not isinstance(rename,dict) or not all(isinstance(v,str) and re.fullmatch(r'[A-Za-z_]\w{0,59}',v)
                                               for v in [*rename,*rename.values()]):
        raise ValueError('移行は列名と新しい列名の対応で指定してください。')
    if rename and not data:
        raise ValueError('移行するデータがありません。')
    migrated = []
    for record in data:
        result = {rename.get(k,k):v for k,v in record.items()}
        if not rename.keys() <= record.keys() or len(result) != len(record):
            raise ValueError('移行元の列がないか、移行先の列が重複しています。')
        migrated.append(result)
    files['state.json'] = json.dumps(migrated,ensure_ascii=False,allow_nan=False)
    validate_files(files)
    expected = body.get('expected')
    if not isinstance(expected,str) or not expected.strip() or len(expected.encode()) >= 4096:
        raise ValueError('標準出力の期待値を指定してください。')
    screen_sensitive('expected',expected)
    return files,baseline,tickets,expected.replace('\r\n','\n').rstrip('\n')


def record(db, project, actor, head, active, outcome, tickets, run, scenario=None):
    db.execute("""INSERT INTO integration_events(project,seq,active,outcome,actor,tickets,run,scenario)
                  VALUES(?,?,?,?,?,?,?,?)""",(project,head['seq']+1,active,outcome,actor,json.dumps(tickets),run,json.dumps(scenario or {})))
    return status(db,project)


def request(lifecycle, project, actor, body, *, completed=None):
    with closing(sqlite3.connect(lifecycle.path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        head = status(db,project)
        if type(body.get('seq')) is not int or head['seq'] != body['seq']:
            raise ValueError('統合履歴が更新されています。再読込してください。')
        if body['action']=='release_files':
            return dict(files=snapshot(db,project,head['active'])[1])
        if body['action']=='rollback':
            version = head['previous']
            previous,_ = snapshot(db,project,version)
            return record(db,project,actor,head,version,'復元',json.loads(previous['tickets']),previous['run'])
        files,baseline,tickets,expected = candidate(db,project,head['active'],body)
        scenario = team_scenarios.plan(db,project,head['active'],tickets,body.get('checks',[]))
    job = dict(project=project,action='sandbox',operation='run',files=files,
               item=body.get('item'),revision=body.get('revision'),id=body.get('id'))
    if completed is None:
        response = lifecycle.operate(project,actor,True,job)
        if response.get('deferred'):
            return response
        report = response['report']
    else:
        # Only the vault result handler supplies this argument. Revalidate the
        # candidate against the latest committed state without running it again.
        report = completed
    evidence = team_scenarios.evaluate(scenario,report['artifacts'])
    passed = (all(r['passed'] for r in evidence['results']) and report.get('input_sha256') == fingerprint(files)
              and not report['timeout'] and report['exit_code']==0
              and report['stdout'].replace('\r\n','\n').rstrip('\n')==expected)
    with closing(sqlite3.connect(lifecycle.path)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        if status(db,project)['seq'] != head['seq']:
            raise ValueError('試験中に統合版が更新されたため反映しませんでした。')
        active = head['active']
        if passed:
            for ticket in tickets:
                approved(db,project,ticket)
            active = head['seq']+1
            db.execute("""INSERT INTO integration_versions
                (project,version,parent,baseline,bundle,digest,tickets,run,expected,actor,scenario)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""",(project,active,head['active'],baseline,json.dumps(files),
                    fingerprint(files),json.dumps(tickets),report['run_id'],expected,actor,json.dumps(scenario)))
        return record(db,project,actor,head,active,'合格' if passed else '不合格・切替なし',tickets,report['run_id'],evidence)
