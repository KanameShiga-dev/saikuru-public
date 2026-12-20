"""Offline Hyper-V guests, bound to one approved WBS revision."""
import base64
import json
import team_vm_assets as assets
import team_mock_agent
import team_handover
import team_vm_queue as queue
from contextlib import closing
from pathlib import Path
import re
import sqlite3
import subprocess
import threading
import time
import uuid


BUSY = {'agent': 'agent_running', 'run': 'executing', 'create': 'creating', 'start': 'starting', 'stop': 'stopping',
        'destroy': 'destroying', 'status': 'checking'}
MESSAGES = {
    'held': '実行予約の一覧から結果を回収してください。',
    'error': '実機の状態を再確認してください。処理が完了しなかった可能性があります。',
    'partial': '作成または破棄が中断されました。残った専用資源を確認してください。',
    'checking': 'Hyper-V に確認中です。',
    'executing': '隔離環境で実行中です。起動と回収を含め数分かかります。',
    'agent_running': '模擬AIを検証中です。取消後は停止を確認して再読込してください。',
}


def run_hyperv(operation, identifier, run=''):
    if operation not in BUSY or not re.fullmatch('[0-9a-f]{32}', identifier):
        raise ValueError('不正な操作です。')
    script = (Path(__file__).parent / 'tools' / 'wbs_vm.ps1').read_text(encoding='utf-8')
    if run and not re.fullmatch('[0-9a-f]{32}', run):
        raise ValueError('試験IDが不正です。')
    command = f"$operation='{operation}'\n$key='{identifier}'\n$run='{run}'\n" + script
    payload = base64.b64encode(command.encode('utf-16le')).decode('ascii')
    launcher = r"""
    $ErrorActionPreference='Stop'
    try {
        $process=Start-Process -FilePath "$PSHOME\powershell.exe" -WorkingDirectory "$env:SystemRoot\System32" -Verb RunAs -WindowStyle Hidden -PassThru -Wait -ArgumentList '-NoProfile','-NonInteractive','-EncodedCommand','PAYLOAD'
        exit $process.ExitCode
    } catch { exit 90 }
    """.replace('PAYLOAD', payload)
    result = subprocess.run([r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe',
                             '-NoProfile', '-NonInteractive', '-Command', launcher],
                            creationflags=subprocess.CREATE_NO_WINDOW, capture_output=True)
    return {10:'stopped', 11:'running', 12:'none', 13:'partial', 14:'interrupted', 90:'cancelled'}.get(result.returncode, 'error')


def view(binding, row, actor, manager):
    current = row['owner'] == actor and row['state'] == 'approved'
    if not binding:
        if current:
            return dict(id='', state='none', actions=['create'], message='')
        return None
    assigned = current and binding['owner'] == actor and binding['revision'] == row['revision']
    if not assigned and not manager:
        return None
    state = binding['state']
    actions = []
    if state == 'stopped':
        if assigned:
            actions.extend(['start', 'run', 'agent'])
        actions.append('destroy')
    if state == 'running':
        actions.append('stop')
    if state == 'agent_running' and assigned:
        actions.append('cancel_agent')
    if state == 'partial':
        actions.append('destroy')
    if state == 'queued':
        return dict(id=binding['id'], state='queued', actions=[], message='実行予約の一覧で進捗を確認してください。')
    if state not in BUSY.values():
        actions.append('status')
    message = MESSAGES.get(state, '')
    if binding['revision'] != row['revision']:
        message += ' 旧版の環境です。新規作成前に案件責任者が停止・破棄してください。'
    return dict(id=binding['id'], state=state, actions=actions, message=message)


class Lifecycle:
    def __init__(self, path, *, initialize=True):
        self.path = path
        self.lock = threading.Lock()
        self.agent_lock = threading.Lock()
        self.active_agents = {}
        self.pending = {}
        self.closed = False
        if not initialize:
            return
        with closing(sqlite3.connect(path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS vm_bindings (
                    project TEXT, item TEXT, revision INTEGER, owner TEXT,
                    id TEXT UNIQUE, state TEXT, PRIMARY KEY(project,item));
                CREATE TABLE IF NOT EXISTS vm_events (
                    project TEXT, item TEXT, revision INTEGER, actor TEXT, id TEXT,
                    operation TEXT, state TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE TABLE IF NOT EXISTS vm_reports (
                    run_id TEXT PRIMARY KEY, project TEXT, item TEXT, revision INTEGER,
                    owner TEXT, report TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
                CREATE INDEX IF NOT EXISTS vm_report_scope ON vm_reports(project,item,revision,owner);
            """)
            team_handover.setup(db)
            queue.setup(db)
            placeholders = ','.join('?' for _ in BUSY)
            db.execute(f"UPDATE vm_bindings SET state='error' WHERE state IN ({placeholders})", tuple(BUSY.values()))

    def operate(self, project, actor, manager, body):
        fields = {'project','item','action','revision','id','operation'}
        if body.get('operation') == 'run':
            fields.add('files')
        if body.get('operation') == 'agent':
            fields.add('quantity')
        scheduled = body['action'] == 'schedule'
        if scheduled:
            fields.add('after')
            fields.update({'base','apis','tables'} & body.keys())
            if 'request_id' in body:
                fields.add('request_id')
                if not isinstance(body['request_id'],str) or not re.fullmatch('[0-9a-f]{32}',body['request_id']):
                    raise ValueError('依頼IDを確認してください。')
            if body.get('operation') not in ('run', 'agent'):
                raise ValueError('予約できるのはPythonと模擬試験です。')
        if set(body) != fields:
            raise ValueError('環境操作の指定を確認してください。')
        item, revision, operation = body['item'], body['revision'], body['operation']
        if not isinstance(item, str) or type(revision) is not int or not isinstance(body['id'], str):
            raise ValueError('作業番号と版を確認してください。')
        target = (project, item, revision, actor, body['id'])
        if operation == 'cancel_agent':
            with self.agent_lock:
                if target not in self.active_agents:
                    raise PermissionError('対象の模擬試験を取り消せません。')
                self.active_agents[target].touch()
                return dict(state='cancelling')
        with self.lock:
            if self.closed:
                raise ValueError('終了処理中です。')
            files = None
            with closing(sqlite3.connect(self.path)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute('BEGIN IMMEDIATE')
                if scheduled and 'request_id' in body:
                    prior = db.execute('SELECT ticket,request_hash FROM vm_queue WHERE project=? AND actor=? AND request_id=?',
                                       (project,actor,body['request_id'])).fetchone()
                    if prior:
                        if prior['request_hash'] != queue.fingerprint(body):
                            raise ValueError('同じ依頼IDで内容が変わっています。予約一覧を確認してください。')
                        return dict(ticket=prior['ticket'])
                row = db.execute('SELECT * FROM revisions WHERE project=? AND item=? ORDER BY revision DESC LIMIT 1',
                                 (project, item)).fetchone()
                binding = db.execute('SELECT * FROM vm_bindings WHERE project=? AND item=?',
                                     (project, item)).fetchone()
                allowed = view(binding, row, actor, manager) if row else None
                if not allowed or operation not in allowed['actions']:
                    raise PermissionError('この作業の環境を操作できません。')
                if revision != row['revision'] or body['id'] != allowed['id']:
                    raise ValueError('作業または環境が更新されました。再読込してください。')
                identifier = allowed['id'] or uuid.uuid4().hex
                if operation in ('agent','run','start','destroy'):
                    handover = team_handover.status(db,(project,item,binding['revision'],binding['owner']))
                    if handover and handover['state'] in ('manual','paused'):
                        raise ValueError('手動対応中です。注文案の保存または対応の終了が必要です。')
                if operation == 'agent':
                    files = team_mock_agent.inputs(body['quantity'])
                if operation == 'run':
                    assets.validate_files(body['files'])
                    files = body['files'].copy()
                event = (project,item,revision,actor,identifier,operation)
                if scheduled:
                    ticket = queue.reserve(db, project, actor, body, files)
                else:
                    if operation in ('start','run','agent') and queue.used(db) >= queue.LIMIT:
                        raise ValueError('実行枠が埋まっています。実行予約を利用してください。')
                    if not binding:
                        db.execute('INSERT INTO vm_bindings VALUES (?,?,?,?,?,?)',
                                   (project,item,revision,actor,identifier,BUSY[operation]))
                    else:
                        db.execute('UPDATE vm_bindings SET state=? WHERE id=?', (BUSY[operation],identifier))
                    db.execute('INSERT INTO vm_events VALUES (?,?,?,?,?,?,?,CURRENT_TIMESTAMP)', (*event,BUSY[operation]))
            job = (event, allowed['state'], files, body.get('quantity'))
            if scheduled:
                self.pending[ticket] = job
                self._dispatch()
                return dict(ticket=ticket)
        return self._perform(*job)

    def cancel(self, project, actor, ticket):
        with self.lock:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute('BEGIN IMMEDIATE')
                queue.cancel(db, project, actor, ticket)
            self.pending.pop(ticket, None)
            self._dispatch()
        return dict(ticket=ticket, state='cancelled')

    def close(self):
        with self.lock:
            self.closed = True
            self.pending.clear()
            with closing(sqlite3.connect(self.path)) as db, db:
                queue.pause_waiting(db)

    def control(self, project, actor, body):
        ticket, action = body.get('ticket'), body['action']
        if type(ticket) is not int or not 0 < ticket < 2**63:
            raise ValueError('予約番号を確認してください。')
        with self.lock:
            if self.closed:
                raise ValueError('終了処理中です。')
            with closing(sqlite3.connect(self.path)) as db, db:
                db.row_factory = sqlite3.Row
                db.execute('BEGIN IMMEDIATE')
                row = db.execute("""SELECT q.*, b.state AS machine FROM vm_queue q
                    JOIN vm_bindings b ON b.id=q.vm AND b.owner=q.actor AND b.revision=q.revision
                    AND b.project=q.project AND b.item=q.item
                    WHERE q.ticket=? AND q.project=? AND q.actor=?""", (ticket,project,actor)).fetchone()
                if not row:
                    raise PermissionError('本人の予約を指定してください。')
                state, machine = row['state'], row['machine']
                if action == 'pause_schedule' and state in queue.WAITING and machine == 'queued':
                    queue.update(db,ticket,'paused','予約者が一時停止しました。')
                elif action == 'resume_schedule' and state == 'paused' and machine == 'queued':
                    if row['operation'] == 'agent':
                        files = team_mock_agent.inputs(row['quantity'])
                    else:
                        files = body.get('files')
                        assets.validate_files(files)
                    if queue.fingerprint(files) != row['input_hash']:
                        raise ValueError('元の予約と入力が異なります。同じファイルを選択してください。')
                    event = (project,row['item'],row['revision'],actor,row['vm'],row['operation'])
                    queue.update(db,ticket,'waiting','再開受付済み')
                elif action in ('recover_schedule','abandon_schedule') and state == 'recover' and machine == 'held':
                    folder = assets.LAB / ('Saikuru-WBS-' + row['vm'])
                    disk = folder / 'guest.vhdx'
                    media = folder / 'job.iso'
                    if disk.resolve() != disk or media.resolve() != media:
                        raise ValueError('実行メディアまたは環境の状態を確認してください。')
                    if action == 'recover_schedule':
                        try:
                            report = assets.recover(disk, row['run_id'])
                        except OSError as exc:
                            raise ValueError('結果を読み取れません。停止状態を確認してください。') from exc
                        report['input_sha256'] = row['input_hash']
                        if row['operation'] == 'agent':
                            report['agent'] = team_mock_agent.evaluate(report,row['quantity'])
                        db.execute('INSERT INTO vm_reports VALUES (?,?,?,?,?,?,CURRENT_TIMESTAMP)',
                                   (row['run_id'],project,row['item'],row['revision'],actor,json.dumps(report)))
                        queue.finish(db,ticket,report,False)
                    else:
                        queue.update(db,ticket,'failed','予約者が結果の回収を断念しました。')
                    self.release_media(media)
                    db.execute("UPDATE vm_bindings SET state='stopped' WHERE id=?", (row['vm'],))
                else:
                    raise PermissionError('予約または環境の状態を確認して再読込してください。')
            if action == 'pause_schedule':
                self.pending.pop(ticket)
            elif action == 'resume_schedule':
                self.pending[ticket] = (event,'stopped',files.copy(),row['quantity'])
            self._dispatch()
        return dict(ticket=ticket)

    def release_media(self, media):
        media.unlink(missing_ok=True)

    def _dispatch(self):
        if self.closed:
            return
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            selected, waiting = queue.claim(db, BUSY)
            runs = {t: db.execute('SELECT run_id FROM vm_queue WHERE ticket=?',(t,)).fetchone()[0]
                    for t in selected}
        for ticket in self.pending.keys() - waiting - set(selected):
            del self.pending[ticket]
        for ticket in selected:
            job = self.pending.pop(ticket)
            threading.Thread(target=self._perform, args=(*job, ticket, runs[ticket]), daemon=True).start()

    def _perform(self, event, previous, files, quantity, ticket=None, run=None):
        try:
            return self._execute(event, previous, files, quantity, ticket, run)
        finally:
            with self.lock:
                self._dispatch()

    def _execute(self, event, previous, files, quantity, ticket, run):
        outcome = self.invoke(event, files, quantity, run)
        return self.record(event, previous, ticket, run, outcome)

    def invoke(self, event, files, quantity, run):
        identifier, operation = event[4:]
        target = event[:5]
        report = None
        issue = None
        try:
            if operation == 'agent':
                state, report = self.agent_job(target, files, quantity, run)
            elif operation == 'run':
                state, report = execute_job(identifier, files, run=run)
            else:
                state = run_hyperv(operation, identifier)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            state = 'error'
            issue = exc
        return state, report, issue

    def record(self, event, previous, ticket, run, outcome):
        project, item, revision, actor, identifier, operation = event
        state, report, issue = outcome
        cancelled = state == 'cancelled'
        if cancelled:
            state = previous
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if ticket is not None and not db.execute(
                    "SELECT 1 FROM vm_queue WHERE ticket=? AND state='running' AND run_id=?", (ticket,run)).fetchone():
                return
            if operation in ('status','stop') and db.execute(
                    "SELECT 1 FROM vm_queue WHERE vm=? AND state='recover'", (identifier,)).fetchone():
                if state == 'stopped':
                    state = 'held'
                elif state in ('none','partial'):
                    db.execute("UPDATE vm_queue SET state='failed',reason='実行環境がありません' WHERE vm=? AND state='recover'", (identifier,))
            if state == 'none':
                db.execute('DELETE FROM vm_bindings WHERE id=?', (identifier,))
            else:
                db.execute('UPDATE vm_bindings SET state=? WHERE id=?', (state,identifier))
            db.execute('INSERT INTO vm_events VALUES (?,?,?,?,?,?,?,CURRENT_TIMESTAMP)',
                       (*event,'cancelled' if cancelled else state))
            if report:
                db.execute('INSERT INTO vm_reports VALUES (?,?,?,?,?,?,CURRENT_TIMESTAMP)',
                           (report['run_id'],project,item,revision,actor,json.dumps(report)))
            if ticket is not None:
                queue.finish(db, ticket, report, cancelled)
        if ticket is not None:
            return
        if cancelled:
            raise ValueError('管理者確認が取り消されたか、起動できませんでした。')
        if issue:
            raise ValueError('実行または回収に失敗しました。環境の状態を確認してください。') from issue
        if operation in ('run', 'agent'):
            if not report:
                raise ValueError('実行結果を確認できません。状態を再確認してください。')
            return dict(state=state, report=report)
        return dict(state=state)

    def agent_job(self, target, files, quantity, run=None):
        identifier = target[-1]
        run = run or uuid.uuid4().hex
        flag = assets.LAB / ('Saikuru-WBS-' + identifier) / ('cancel-' + run)
        with self.agent_lock:
            self.active_agents[target] = flag
        try:
            started = time.monotonic()
            state, report = execute_job(identifier, files, agent_run=run)
        finally:
            with self.agent_lock:
                del self.active_agents[target]
                cancel_requested = flag.is_file()
                flag.unlink(missing_ok=True)
        if state == 'interrupted' or (state == 'stopped' and cancel_requested):
            return 'stopped', dict(run_id=run, exit_code=130, timeout=False, stdout='', stderr='',
                                   artifacts={}, agent=dict(quantity=quantity, checks=[], cancelled=True))
        if report:
            report['agent'] = team_mock_agent.evaluate(report, quantity)
            report['agent']['wall_ms'] = round((time.monotonic()-started)*1000)
        return state, report


def execute_job(identifier, files, agent_run=None, *, run=None):
    if not re.fullmatch('[0-9a-f]{32}', identifier):
        raise ValueError('環境IDが不正です。')
    folder = assets.LAB / ('Saikuru-WBS-' + identifier)
    if folder.resolve() != folder:
        raise ValueError('検証環境のパスが一致しません。')
    run = agent_run or run or uuid.uuid4().hex
    media = folder / 'job.iso'
    if media.exists():
        raise ValueError('前のメディアが残っています。')
    try:
        digest = assets.media(folder, files, run)
        state = run_hyperv('agent', identifier, run) if agent_run else run_hyperv('run', identifier)
    finally:
        media.unlink(missing_ok=True)
    if state != 'stopped':
        return state, None
    report = assets.recover(folder / 'guest.vhdx', run)
    report['input_sha256'] = digest
    return state, report
