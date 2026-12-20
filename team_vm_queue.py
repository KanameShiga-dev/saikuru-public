"""Reservations for approved, offline WBS jobs. Source files stay in memory."""
import json
import hashlib
import uuid

import team_changes


LIMIT = 2
WAITING = ('waiting', 'ready', 'conflict')


def setup(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS vm_queue (
            ticket INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL, item TEXT NOT NULL,
            revision INTEGER NOT NULL, actor TEXT NOT NULL, vm TEXT NOT NULL,
            operation TEXT NOT NULL, dependencies TEXT NOT NULL, state TEXT NOT NULL,
            reason TEXT NOT NULL, run_id TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP,
            updated TEXT DEFAULT CURRENT_TIMESTAMP)
    """)
    db.execute('CREATE INDEX IF NOT EXISTS queue_project ON vm_queue(project, ticket)')
    columns = {row[1] for row in db.execute('PRAGMA table_info(vm_queue)')}
    for name, kind in [('input_hash','TEXT'), ('quantity','INTEGER'), ('request_id','TEXT'), ('request_hash','TEXT'),
                       ('base_hash','TEXT'), ('changes',"TEXT NOT NULL DEFAULT '{}'"), ('conflicts',"TEXT NOT NULL DEFAULT '[]'")]:
        if name not in columns:
            db.execute(f'ALTER TABLE vm_queue ADD COLUMN {name} {kind}')
    db.execute('CREATE UNIQUE INDEX IF NOT EXISTS queue_requests ON vm_queue(project,actor,request_id)')
    pause_waiting(db)
    db.execute("""UPDATE vm_queue SET state='recover', reason='環境の状態を確認し、停止後に結果を回収してください。',
                  updated=CURRENT_TIMESTAMP WHERE state='running' AND run_id IS NOT NULL""")
    db.execute("""UPDATE vm_queue SET state='interrupted', reason='旧予約のため実機を確認してください。'
                  WHERE state='running'""")


def pause_waiting(db):
    db.execute("""UPDATE vm_queue SET state='paused',reason='入力を照合して同じ予約を再開できます。',
                  updated=CURRENT_TIMESTAMP WHERE state IN ('waiting','ready','conflict') AND input_hash IS NOT NULL""")
    db.execute("""UPDATE vm_bindings SET state='stopped' WHERE state='queued' AND id IN
                  (SELECT vm FROM vm_queue WHERE state IN ('waiting','ready','conflict'))""")
    db.execute("""UPDATE vm_queue SET state='interrupted',reason='旧予約のため入力を再登録してください。'
                  WHERE state IN ('waiting','ready','conflict')""")


def fingerprint(files):
    return hashlib.sha256(json.dumps(files, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def used(db):
    return db.execute("""SELECT count(*) FROM vm_bindings WHERE state IN
        ('starting','running','stopping','executing','agent_running','checking','error')""").fetchone()[0]


def snapshot(db, project, actor):
    queue = []
    for row in db.execute("""SELECT ticket,item,revision,actor,operation,state,reason,dependencies,run_id,changes,conflicts
                             FROM vm_queue WHERE project=? ORDER BY ticket DESC""", (project,)):
        entry = dict(row)
        entry['changes'] = sorted(json.loads(entry['changes']))
        entry['conflicts'] = json.loads(entry['conflicts'])
        entry['after'] = json.loads(entry.pop('dependencies'))
        mine = entry['actor'] == actor
        entry['can_cancel'] = mine and entry['state'] in (*WAITING, 'paused')
        entry['can_pause'] = mine and entry['state'] in WAITING
        entry['can_resume'] = mine and entry['state'] == 'paused'
        entry['can_recover'] = mine and entry['state'] == 'recover'
        queue.append(entry)
    return dict(queue=queue, slots=dict(used=used(db), limit=LIMIT))


def reserve(db, project, actor, body, files):
    after = body['after']
    if (not isinstance(after, list) or any(type(n) is not int or not 0 < n < 2**63 for n in after)
            or len(set(after)) != len(after)):
        raise ValueError('先行予約の番号を確認してください。')
    for number in after:
        prior = db.execute('SELECT state FROM vm_queue WHERE project=? AND ticket=?',
                           (project, number)).fetchone()
        if not prior or prior[0] not in (*WAITING, 'running', 'success'):
            raise ValueError('同じ案件の有効な先行予約を選択してください。')
    scope = team_changes.scope(body, files)
    base_hash = fingerprint(body['base']) if body.get('base') is not None else None
    history = []
    if base_hash:
        for prior in db.execute("""SELECT ticket,changes FROM vm_queue
                WHERE project=? AND base_hash=? AND item<>? AND state='success' ORDER BY ticket""",
                (project,base_hash,body['item'])):
            common = team_changes.overlap(scope,json.loads(prior['changes']))
            if common:
                history.append(f"#{prior['ticket']} " + '、'.join(common))
    cursor = db.execute("""INSERT INTO vm_queue
        (project,item,revision,actor,vm,operation,dependencies,state,reason,input_hash,quantity,run_id,request_id,request_hash,changes,base_hash,conflicts)
        VALUES (?,?,?,?,?,?,?,'waiting','受付済み',?,?,?,?,?,?,?,?)""",
        (project, body['item'], body['revision'], actor, body['id'], body['operation'], json.dumps(after),
         fingerprint(files), body.get('quantity'), uuid.uuid4().hex, body.get('request_id'), fingerprint(body),
         json.dumps(scope), base_hash, json.dumps(history)))
    db.execute("UPDATE vm_bindings SET state='queued' WHERE id=?", (body['id'],))
    return cursor.lastrowid


def update(db, ticket, state, reason, run_id=None):
    db.execute("""UPDATE vm_queue SET state=?,reason=?,run_id=coalesce(?,run_id),updated=CURRENT_TIMESTAMP
                  WHERE ticket=? AND (state!=? OR reason!=?)""",
               (state, reason, run_id, ticket, state, reason))


def cancel(db, project, actor, ticket):
    if type(ticket) is not int or not 0 < ticket < 2**63:
        raise ValueError('予約番号を確認してください。')
    row = db.execute('SELECT vm,state FROM vm_queue WHERE project=? AND actor=? AND ticket=?',
                     (project, actor, ticket)).fetchone()
    if not row or row['state'] not in (*WAITING, 'paused'):
        raise PermissionError('自分の待機中の予約だけ取り消せます。')
    db.execute("UPDATE vm_bindings SET state='stopped' WHERE id=? AND state='queued'", (row['vm'],))
    update(db, ticket, 'cancelled', '担当者が待機中に取消')


def claim(db, busy):
    """Skip blocked rows so a later independent job can use a free slot."""
    free = LIMIT - used(db)
    selected = []
    active = {}
    for running in db.execute("SELECT project,ticket,changes FROM vm_queue WHERE state IN ('running','recover')"):
        active.setdefault(running['project'], {})[running['ticket']] = json.loads(running['changes'])
    pending = db.execute("SELECT * FROM vm_queue WHERE state IN ('waiting','ready','conflict','paused') ORDER BY ticket").fetchall()
    for row in pending:
        ticket = row['ticket']
        blocked = []
        for prior in json.loads(row['dependencies']):
            state = db.execute('SELECT state FROM vm_queue WHERE ticket=?', (prior,)).fetchone()[0]
            if state in ('failed', 'interrupted', 'cancelled'):
                db.execute("UPDATE vm_bindings SET state='stopped' WHERE id=? AND state='queued'", (row['vm'],))
                update(db, ticket, 'cancelled', f'先行予約 #{prior} が成功しなかったため取消')
                break
            if state != 'success':
                blocked.append(f'#{prior}')
        else:
            if row['state'] == 'paused':
                continue
            scope = json.loads(row['changes'])
            peers = active.setdefault(row['project'], {})
            conflicts = [f'#{other} ' + '、'.join(common) for other, changes in peers.items()
                         if (common := team_changes.overlap(scope, changes))]
            if conflicts:
                history = json.loads(row['conflicts'])
                history.extend(c for c in conflicts if c not in history)
                db.execute('UPDATE vm_queue SET conflicts=? WHERE ticket=?', (json.dumps(history),ticket))
            if blocked:
                update(db, ticket, 'waiting', '先行予約の成功待ち ' + '、'.join(blocked))
            elif conflicts:
                update(db, ticket, 'conflict', '変更先の競合待ち ' + ' ／ '.join(conflicts))
            elif free <= 0:
                update(db, ticket, 'ready', '実行枠待ち')
            else:
                db.execute("UPDATE vm_bindings SET state=? WHERE id=? AND state='queued'",
                           (busy[row['operation']], row['vm']))
                update(db, ticket, 'running', 'Windowsの確認待ち・実行中')
                peers[ticket] = scope
                selected.append(ticket)
                free -= 1
    waiting = {r[0] for r in db.execute("SELECT ticket FROM vm_queue WHERE state IN ('waiting','ready','conflict')")}
    return selected, waiting


def finish(db, ticket, report, cancelled):
    if cancelled or (report and report.get('agent', {}).get('cancelled')):
        state, reason = 'cancelled', '実行取消'
    elif not report or report['timeout'] or report['exit_code'] != 0:
        state, reason = 'failed', '実行または結果の回収に失敗'
    elif 'agent' in report and not report['agent'].get('passed',False):
        state, reason = 'failed', '模擬試験で未合格あり'
    else:
        state, reason = 'success', '実行成功'
    update(db, ticket, state, reason, report['run_id'] if report else None)
