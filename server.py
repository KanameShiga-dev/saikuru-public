"""Loopback-only dashboard and worker bridge. Python 3.11+, standard library only."""
import argparse
import hmac
import json
import mimetypes
import os
import re
import secrets
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from team_deployment import DeploymentError, require_pair
from urllib.parse import urlparse, parse_qs

from team_config import ROOT, default_provider_settings, discover, environment_status, load_config, validate_config
from team_engine import Engine, canonical
from team_store import Store
from team_usage import UsageMonitor
from team_folders import listing, create as create_folder, project_folder
from team_models import ModelCatalog
from mobile_gateway import start_gateway, wifi_address
from team_ledger import Ledger
from team_archive import Archives
from team_move import Moves
from team_cli_update import CliUpdateMonitor
from team_harness import Harnesses
from team_ui_automation import UiAutomation
from team_consultation import Consultations
import team_workspace


class WorkflowRequestError(ValueError):
    """Fixed-code errors for the new workflow boundary; no raw diagnostic echo."""
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def workflow_call(operation):
    try:
        return operation()
    except OSError:
        raise WorkflowRequestError('workflow_local_io_check_required') from None
    except (ValueError, KeyError, TypeError) as error:
        message = str(error)
        if re.fullmatch(r'(?:workflow|work_package|dependency)_[a-z_]+',message): code = message
        elif message.startswith('[INPUT_GUARD_CONFIRM]') or 'AIへ送る前' in message or '情報保護' in message:
            code = 'workflow_sensitive_input_blocked'
        else: code = 'workflow_input_or_maintenance_check_required'
        raise WorkflowRequestError(code) from None


def workflow_body(body, fields, action):
    if set(body) != set(fields) or body.get('action') != action:
        raise WorkflowRequestError('workflow_request_invalid')


class DataLock:
    def __init__(self, directory):
        Path(directory).mkdir(parents=True, exist_ok=True)
        self.file = (Path(directory) / 'instance.lock').open('a+b')
        if self.file.tell() == 0:
            self.file.write(b'0'); self.file.flush()
        self.file.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise RuntimeError('同じデータフォルダを使用する統括サービスが既に起動しています。')

    def close(self):
        self.file.close()


class App:
    def __init__(self, directory, port):
        self.data_lock = DataLock(directory)
        self.spec_database = Path(directory) / 'sandbox-specs.sqlite3'
        from team_factory_board import open_board
        self.shared_wbs = open_board(directory, os.environ.pop('SAIKURU_WBS_ACCESS', ''),
                                     os.environ.pop('SAIKURU_WBS_VAULT_SEED', ''))
        self.store = Store(directory)
        from team_validation_evidence import use_data_directory_key
        use_data_directory_key(directory)
        from team_attachments import Attachments
        self.attachments = Attachments(self.store)
        self.ledger = Ledger(directory)
        self.harnesses = Harnesses(self.ledger)
        self.ui_automation = UiAutomation(directory, settings=lambda: self.config.get('decision', {}))
        self.config = load_config(directory)
        team_workspace.configure(self.config)
        self.commands = discover()
        self.models = ModelCatalog(self.commands)
        # Determine the credential path before checking CLI sign-in. A stored long-lived
        # token must not trigger the regular OAuth refresh on service startup.
        from team_claude_auth import ClaudeAuth
        from team_config import claude_config_directory
        self.claude_auth = ClaudeAuth(claude_config_directory(), notify=self.notify_claude_auth)
        # 2026-10-15: never `claude auth status` (a CLI start may refresh the shared login); apply_claude_auth reads
        # the sign-in from the stored token or the login file instead.
        self.health = environment_status(self.commands, check_auth=False)
        from team_claude_login import ClaudeLogin
        self.claude_login = ClaudeLogin(self)
        self.port = port
        self.origin = f'http://127.0.0.1:{port}'
        self.cookie = secrets.token_urlsafe(32)
        # Removed from the process environment before worker CLIs are launched.
        # Never return this capability through a browser state endpoint.
        self.maintenance_token = os.environ.pop('SAIKURU_MAINTENANCE_TOKEN', '')
        self.engine = Engine(self.store, self.config, self.commands, self.origin)
        self.consultations = Consultations(self)
        self.archives = Archives(self.ledger, self.engine)
        self.moves = Moves(self.ledger, self.engine, self.archives)
        self.engine.project_blocked = lambda path: self.archives.blocked(path) or self.moves.blocked(path)
        from team_web_trial import WebTrials
        self.web_trials = WebTrials(self)
        for job in self.store.all('job'):
            self.engine.sync_handoff(job['id'])
        self.usage = UsageMonitor(self.commands, self.engine.shutdown,
                                  settings=lambda: self.config.get('provider_settings') or default_provider_settings())
        self.engine.usage_snapshot = self.usage.snapshot
        self.cli_update = CliUpdateMonitor(self, 'codex')
        self.claude_update = CliUpdateMonitor(self, 'claude')
        self.copilot_update = CliUpdateMonitor(self, 'copilot')
        self.mobile = None
        self.mobile_error = None
        from team_notifications import Notifications
        self.notifications = Notifications(self)
        # Claude sign-in (2026-10-12, plans A and C): the long-lived token and the hold after a sign-in failure.
        self.engine.claude_auth = self.claude_auth
        # Read live (not the status cached every minute): a stale "logged out" re-held tasks right after a new login
        # had released them (2026-10-15 11:06).
        self.engine.claude_logged_in = self.claude_auth.logged_in
        self.apply_claude_auth()
        self.claude_auth.check_token()

    def notify_claude_auth(self, message):
        """A sign-in problem is told at once when PC notifications are on (not only in business hours: work stops)."""
        self.store.event('claude_auth', message)
        if self.config.get('notifications', {}).get('windows_enabled'):
            from team_notifications import windows_message
            windows_message(message)

    def apply_claude_auth(self):
        """Show the sign-in state of Claude workers: a stored long-lived token counts as signed in; a hold is shown."""
        claude = self.health.get('claude')
        if not claude or not claude.get('available'):
            return
        if self.claude_auth.configured():
            claude.update(authenticated=True, long_lived_token=True,
                          note='長期の鍵でログイン済み（自動更新なし、有効期限は約1年）。モデル接続は実行時に確認。')
        else:
            logged_in = self.claude_auth.logged_in()
            claude['long_lived_token'] = False
            if logged_in is None:
                claude.pop('authenticated', None)
                claude['note'] = 'CLI起動済み。ログイン情報のファイルを読めないため、ログイン状態を判定できません。'
            else:
                claude['authenticated'] = logged_in
                claude['note'] = ('通常のログインで動作中（約8時間ごとに自動更新）。長期の鍵を入れると、ログインが消えにくくなります。'
                                  if logged_in else '未ログイン。長期の鍵を入れるか、Claude にログインし直してください。')
        problem = self.claude_auth.token_problem()
        if problem:
            claude['note'] = problem
        if self.claude_auth.snapshot()['held']:
            claude['note'] = ('ログインが切れたため、Claude の担当の作業を止めています。ログインし直すか、'
                              '長期の鍵を入れ直すと自動で再開します。')

    def claude_status(self):
        """environment_status for Claude (CLI version only); the sign-in comes from apply_claude_auth."""
        current = environment_status({'claude': self.commands.get('claude')}, check_auth=False)
        self.health.update(current)
        self.apply_claude_auth()
        return current

    def update_monitors(self):
        return (self.cli_update, self.claude_update, self.copilot_update)

    def cli_updating(self):
        return any(m.snapshot()['state'] == 'updating' for m in self.update_monitors())

    def refresh_claude_auth(self):
        self.claude_status()
        if self.health.get('claude', {}).get('authenticated'):
            self.usage.refresh_now('claude')

    def auth_loop(self):
        # Right after a restart a CLI's first start can time out; re-check those soon (every 10s, 3 times)
        # instead of showing "cannot start" until the next minute (Copilot was otherwise never re-checked).
        for _ in range(3):
            pending = {name: command for name, command in self.commands.items() if command and (
                not self.health.get(name, {}).get('available')
                or (name == 'claude' and 'authenticated' not in self.health.get(name, {})))}
            if not pending or self.engine.shutdown.wait(10):
                break
            current = environment_status(pending, check_auth=False)
            self.health.update(current)
            self.apply_claude_auth()
            if self.health.get('claude', {}).get('authenticated'):
                self.usage.refresh_now('claude')
        while not self.engine.shutdown.wait(60):
            previous = self.health.get('claude', {}).get('authenticated')
            if self.claude_auth.refresh() == 'released':
                self.store.event('claude_auth', 'Claude Code のログインが戻りました。止めていた Claude の担当の作業を再開します。')
            self.claude_auth.check_token()
            self.claude_status()
            current = {'claude': self.health.get('claude', {})}
            if current.get('claude', {}).get('authenticated') and previous is not True:
                self.usage.refresh_now('claude')

    def prepare_new_request(self, project):
        """Job registration must be side-effect-free; ledger/harness changes use their separate workflows."""
        return ['台帳登録・ハーネス作成はジョブ登録から分離しました。必要な場合は対象と差分を確認する専用操作を利用してください。']

    def save_config(self, config):
        validate_config(config)
        with self.store.lock:
            path = self.store.directory / 'config.json'
            backup = self.store.directory / ('config-backup-' + str(time.time_ns()) + '.json')
            backup.write_bytes(path.read_bytes())
            temp = path.with_suffix('.tmp')
            temp.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding='utf-8')
            os.replace(temp, path)
            self.config = config
            self.engine.config = config
            self.store.event('config_changed', '統括サービスの設定を更新しました。実行中タスクは元のプロファイルを継続します。')

    ENDED_JOB_STATUSES = ('accepted', 'accepted_with_pending_checks', 'cancelled')
    # Heavy parts of a finished job's tasks (most of the state's size): the screen reads them through task_detail().
    MIN_RECENT_JOBS = 10
    SLIM_FIELDS = ('result', 'instruction', 'instruction_history', 'decision_record', 'agent_run_history', 'agent_run')

    @classmethod
    def slim_task(cls, task):
        slim = {k: v for k, v in task.items() if k not in cls.SLIM_FIELDS}
        run = task.get('agent_run')
        if isinstance(run, dict):
            slim['agent_run'] = {k: run[k] for k in ('status', 'sandbox') if k in run}
        # The WBS table of a finished request still shows each review's outcome; the full report stays on demand.
        result = task.get('result')
        if isinstance(result, dict):
            slim['result_status'] = result.get('status')
            if result.get('rule_results'):
                slim['rule_results'] = result['rule_results']
        slim['slim'] = True
        return slim

    def task_detail(self, task_id):
        task = self.store.get(task_id, 'task')
        return {k: task[k] for k in self.SLIM_FIELDS if k in task}

    def quality(self, job_id):
        """SQAH Phase 3: a read-only QA view of one job. It decides nothing and writes nothing."""
        from team_quality_view import quality_view
        with self.store.lock:
            job = self.store.get(job_id, 'job')
            if job.get('workflow_contract_version') == 1:
                records = self.engine._workflow_projection_records(job)
                records['events'] += self.store.job_events(job_id,'deliverable_missing')
                return quality_view(job,**records)
            events = [e for e in self.store.events(500) if e.get('job_id') == job_id]
            return quality_view(job, self.store.for_job('task', job_id), self.store.for_job('approval', job_id), events)

    def history_days(self):
        days = self.config.get('history_days', 7)
        return days if type(days) is int and 1 <= days <= 3650 else 7

    def state(self):
        # 2026-10-13: the screen gets running work and work finished within history_days (default 7). Older work stays
        # in the database and is read through archive() on demand; sending all of it made every refresh take seconds.
        cutoff = time.time() - self.history_days() * 86400
        # The decoded objects are rebuilt only after a write (store.revision) or when the window moves by a minute.
        key = (self.store.revision, self.history_days(), int(time.time() // 60))
        cached = getattr(self, '_state_cache', None)
        if cached and cached[0] == key:
            jobs_total, shown, tasks, approvals = cached[1]
        else:
            jobs = self.store.all('job')
            # At least the 10 most recently finished jobs stay on screen even when they are older than the window.
            recent = {j['id'] for j in sorted((j for j in jobs if j.get('status') in self.ENDED_JOB_STATUSES),
                                              key=lambda j: j.get('updated_at', 0), reverse=True)[:self.MIN_RECENT_JOBS]}
            shown = [j for j in jobs if j.get('status') not in self.ENDED_JOB_STATUSES or j.get('updated_at', 0) >= cutoff
                     or j['id'] in recent]
            # A finished job no longer changes: keep its slimmed tasks and approvals until the job itself changes,
            # and read only the shown jobs' rows (indexed by job_id) instead of decoding every task in the database.
            ended_cache = getattr(self, '_ended_cache', {})
            fresh, tasks, approvals = {}, [], []
            for job in shown:
                if job.get('status') in self.ENDED_JOB_STATUSES:
                    ckey = (job['id'], job.get('updated_at'), job.get('status'),
                            self.store.revision if job.get('workflow_contract_version') == 1 else None)
                    rows = ended_cache.get(ckey)
                    if rows is None:
                        rows = ([self.slim_task(t) for t in self.store.for_job('task', job['id'])],
                                self.store.for_job('approval', job['id']))
                    fresh[ckey] = rows
                    tasks.extend(rows[0])
                    approvals.extend(rows[1])
                else:
                    tasks.extend(self.store.for_job('task', job['id']))
                    approvals.extend(self.store.for_job('approval', job['id']))
            self._ended_cache = fresh
            jobs_total = len(jobs)
            self._state_cache = (key, (jobs_total, shown, tasks, approvals))
        from team_p0_contract import progress as p0_progress
        visible_jobs = []
        actionable = {}
        for job in shown:
            if job.get('workflow_contract_version') == 1:
                with self.store.lock:
                    current = self.store.get(job['id'],'job')
                    records = self.engine._workflow_projection_records(current)
                    view = self.engine.workflow_view(job['id'])
                    visible_jobs.append(dict(current,workflow=view,p0_progress=p0_progress(current,**records)))
                    actionable.update({item['id']:item['actionable'] for item in view['pending_decisions']})
            else:
                visible_jobs.append(dict(job,p0_progress=p0_progress(job,tasks,approvals))
                                    if job.get('p0_contract_version') == 1 else job)
        approvals = [dict(a,actionable=actionable[a['id']]) if a['id'] in actionable else a for a in approvals]
        approvals = [dict(a, command_changes=self.engine.question_command_changes(a))
                     if a.get('kind') == 'question' and a.get('status') == 'pending' else a
                     for a in approvals]
        return {'jobs': visible_jobs, 'tasks': tasks,
                'approvals': approvals, 'events': self.store.events(),
                'history': {'days': self.history_days(), 'hidden_jobs': jobs_total - len(shown)},
                'config': self.config, 'providers': self.health, 'paused': self.engine.paused,
                'sample_project': str(ROOT / 'sample-project'), 'workspace_root': str(team_workspace.root()),
                'server_time': time.time(),
                'usage': self.usage.snapshot(), 'cli_update': self.cli_update.snapshot(),
                'claude_update': self.claude_update.snapshot(), 'copilot_update': self.copilot_update.snapshot(),
                'notifications': self.notifications.snapshot()}

    def public_state(self):
        """Keep P0 maintenance diagnostics out of the end-user state feed."""
        return self.redact_state(self.state())

    @staticmethod
    def redact_state(state):
        exposed = dict(state)
        exposed['approvals'] = [
            (dict(approval, payload={'summary': approval.get('business_summary', ''), 'questions': []})
             if approval.get('intended_role') == 'maintainer' else approval)
            for approval in state['approvals']]
        maintenance_tasks = {a['task_id'] for a in state['approvals']
                             if a.get('intended_role') == 'maintainer'}
        maintenance_tasks.update(job['p0_interruption'].get('interrupted_task_id')
                                 for job in state['jobs']
                                 if isinstance(job.get('p0_interruption'), dict)
                                 and job['p0_interruption'].get('recovery_status') in ('maintenance_required', 'network_wait'))
        network_tasks = {job['p0_interruption'].get('interrupted_task_id')
                         for job in state['jobs'] if isinstance(job.get('p0_interruption'), dict)
                         and job['p0_interruption'].get('recovery_status') == 'network_wait'}
        # A stop the person can restart (続ける／やめる) is theirs to decide; diagnostics stay hidden as before.
        continuable = {task_id for job in state['jobs']
                       for task_id in (job.get('workflow') or {}).get('continue_task_ids', [])}
        exposed['tasks'] = [
            ({'id': task['id'], 'job_id': task['job_id'], 'status': task['status'],
              'role': task.get('role'), 'after': task.get('after'),
              'title': ('担当工程' if task.get('status') in ('queued', 'running', 'awaiting_approval', 'succeeded')
                        else '通信回復後の再開待ち' if task['id'] in network_tasks
                        else '止まった作業' if task['id'] in continuable else '保守対応待ち'),
              'attempt': task.get('attempt', 0),
              'instruction': '', 'result': None, 'agent_name': None, 'common_agents': [],
              'profile': {'adapter': '', 'model': '', 'effort': ''},
              'summary': ('' if task.get('status') in ('queued', 'running', 'awaiting_approval', 'succeeded')
                          else '通信が切れました。途中成果を保持して再開を待っています。' if task['id'] in network_tasks
                          else '作業が途中で止まりました。途中成果は保存されています。' if task['id'] in continuable
                          else '開発エンジンの確認が必要です。途中成果は保存されています。')}
             if task['id'] in maintenance_tasks else task)
            for task in state['tasks']]
        exposed['jobs'] = []
        for job in state['jobs']:
            stop = job.get('p0_interruption')
            if job.get('p0_contract_version') == 1 and isinstance(stop, dict):
                public_stop = {k: v for k, v in stop.items()
                               if k not in ('failure_signature', 'interruption_reason', 'public_reason', 'failure_category')}
                if stop.get('recovery_status') == 'maintenance_required':
                    reason = {'test_temp_scope': 'test_temp_unavailable',
                              'codex_sandbox': 'execution_environment',
                              'format': 'report_format',
                              'task_timeout': 'time_limit', 'timeout': 'time_limit',
                              'claude_auth': 'authentication', 'codex_auth': 'authentication',
                              'copilot_auth': 'authentication', 'authentication': 'authentication',
                              'usage_limit': 'provider_limit', 'usage_limit_wait': 'provider_limit',
                              'rate_limit': 'provider_limit', 'quota_exceeded': 'provider_limit',
                              'provider': 'provider_failure'}.get(stop.get('interruption_reason'))
                    category = stop.get('failure_category')
                    if category in ('authentication', 'provider_limit', 'timeout', 'sandbox_setup'):
                        reason = {'authentication': 'authentication', 'provider_limit': 'provider_limit',
                                  'timeout': 'time_limit', 'sandbox_setup': 'execution_environment'}[category]
                    if reason:
                        public_stop['public_reason'] = reason
                shown = dict(job, p0_interruption=public_stop)
                if (job.get('workflow') or {}).get('continue_task_ids') and isinstance(job.get('p0_progress'), dict):
                    shown['p0_progress'] = dict(job['p0_progress'], current='あなたの判断待ち（続ける／やめる）',
                                                next_action='続けるか、やめるかを決める')
                exposed['jobs'].append(shown)
            else:
                exposed['jobs'].append(job)
        maintenance_tasks.discard(None)
        exposed['events'] = [
            (dict(event, message='開発エンジンの確認が必要です。', details=None)
             if event.get('task_id') in maintenance_tasks else event)
            for event in state['events']]
        return exposed

    def archive(self, query='', job_id='', limit=50, offset=0):
        """Finished work older than the screen's period: a summary list matching the text, or one job with its tasks."""
        if not isinstance(query, str) or len(query) > 200:
            raise ValueError('検索語は200文字以内で入力してください。')
        if job_id:
            job = self.store.get(job_id, 'job')
            if job.get('status') not in self.ENDED_JOB_STATUSES:
                raise ValueError('終了した依頼だけ、ここで取得できます。')
            return {'job': job, 'tasks': self.store.for_job('task', job_id), 'approvals': self.store.for_job('approval', job_id)}
        cutoff = time.time() - self.history_days() * 86400
        words = [w for w in str(query).lower().split() if w]
        rows = []
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        for job in sorted(self.store.all('job'), key=lambda j: (j.get('updated_at', 0), j['id']), reverse=True):
            if job.get('status') not in self.ENDED_JOB_STATUSES or job.get('updated_at', 0) >= cutoff:
                continue
            text = ' '.join(str(job.get(k) or '') for k in ('title', 'goal', 'project')).lower()
            if all(w in text for w in words):
                rows.append({k: job.get(k) for k in ('id', 'title', 'status', 'project', 'created_at', 'updated_at')})
        total = len(rows)
        return {'jobs': rows[offset:offset + limit], 'days': self.history_days(), 'total': total,
                'next_offset': offset + limit if offset + limit < total else None}


class Handler(BaseHTTPRequestHandler):
    server_version = 'AgentTeam/0.1'

    def log_message(self, *_):
        pass  # Requests can contain personal task details; don't write access logs.

    @property
    def app(self):
        return self.server.app

    def common(self):
        if self.headers.get('Host') != f'127.0.0.1:{self.app.port}':
            raise PermissionError('無効なホストです。127.0.0.1のURLを使用してください。')
        origin = self.headers.get('Origin')
        if origin and origin != self.app.origin:
            raise PermissionError('他のサイトからの要求は拒否しました。')
        if self.headers.get('Sec-Fetch-Site') == 'cross-site':
            raise PermissionError('他のサイトからの要求は拒否しました。')

    def authorized(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get('Cookie', ''))
            actual = cookie['agent_team'].value
        except (KeyError, ValueError):
            return False
        return hmac.compare_digest(actual, self.app.cookie)

    def maintenance_authorized(self):
        expected = getattr(self.app, 'maintenance_token', '')
        supplied = self.headers.get('X-Saikuru-Maintenance', '')
        return bool(expected and supplied and hmac.compare_digest(supplied, expected))

    def send(self, status, value, content_type='application/json; charset=utf-8', set_cookie=False):
        body = json.dumps(value, ensure_ascii=False).encode() if not isinstance(value, bytes) else value
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        if set_cookie:
            self.send_header('Set-Cookie', f'agent_team={self.app.cookie}; HttpOnly; SameSite=Strict; Path=/')
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        try:
            self.common()
            path = urlparse(self.path).path
            if path == '/spec-reviews':
                if not self.authorized():
                    raise PermissionError('作業ボードから開いてください。')
                from team_spec_registry import review_page
                name = parse_qs(urlparse(self.path).query).get('name', [''])[0]
                board = getattr(self.app, 'shared_wbs', None)
                page = (board.review_page(name) if hasattr(board, 'review_page')
                        else review_page(self.app.spec_database, name))
                return self.send(200, page.encode(), 'text/html; charset=utf-8')
            if path in ('/api/workflow/job','/api/maintenance/workflow','/api/workflow/controls'):
                if not self.authorized(): raise PermissionError('画面を再読み込みしてください。')
                maintenance = path == '/api/maintenance/workflow'
                if maintenance and not self.maintenance_authorized(): raise PermissionError('保守担当の認証が必要です。')
                query = parse_qs(urlparse(self.path).query,keep_blank_values=True)
                if set(query) != {'id'} or len(query['id']) != 1: raise WorkflowRequestError('workflow_request_invalid')
                if path == '/api/workflow/controls':
                    return self.send(200,workflow_call(lambda:self.app.engine.workflow_controls_view(query['id'][0])))
                return self.send(200,workflow_call(lambda:self.app.engine.workflow_view(query['id'][0],maintainer=maintenance)))
            if path == '/health':
                return self.send(200, {'status': 'ok', 'app': 'agent-team', 'version': '0.1.0'})
            if path == '/api/project-history':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                from team_history import snapshot
                query = parse_qs(urlparse(self.path).query)
                return self.send(200, snapshot(self.app, (query.get('job_id') or [''])[0],
                    max(0, int((query.get('before') or ['0'])[0]))))
            if path == '/api/decision-wait-stats':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                from team_waits import statistics
                query = parse_qs(urlparse(self.path).query)
                try:
                    start = float(query['from'][0]) if query.get('from') else None
                    end = float(query['to'][0]) if query.get('to') else None
                    result = statistics(self.app.store, self.app.config.get('business_hours'), start, end)
                except ValueError as exc:
                    return self.send(400, {'error':str(exc)})
                return self.send(200, result)
            if path == '/api/attachments/meta':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query = parse_qs(urlparse(self.path).query)
                return self.send(200, self.app.attachments.select([(query.get('id') or [''])[0]])[0])
            if path == '/api/attachments/image':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query = parse_qs(urlparse(self.path).query)
                image, raw = self.app.attachments.read((query.get('id') or [''])[0])
                return self.send(200, raw, image['mime'])
            if path == '/api/state':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                return self.send(200, self.app.public_state())
            if path == '/api/recovery/user-target':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query = parse_qs(urlparse(self.path).query)
                return self.send(200, self.app.engine.user_recovery_target(
                    (query.get('job_id') or [''])[0], (query.get('task_id') or [None])[0]))
            if path == '/api/workflow/entry-check':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                project = (parse_qs(urlparse(self.path).query).get('project') or [''])[0]
                if canonical(project) not in [canonical(p) for p in self.app.config['approved_roots']]:
                    raise ValueError('未登録のプロジェクトです。')
                return self.send(200, {'problems': self.app.engine.wbs_entry_problems(project)})
            if path == '/api/maintenance/state':
                if not self.maintenance_authorized():
                    raise PermissionError('保守担当の認証が必要です。')
                return self.send(200, self.app.state())
            if path == '/api/notifications':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                return self.send(200, self.app.notifications.snapshot())
            if path == '/api/context-optimization':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                from team_context_metrics import comparisons, summary
                from team_context_optimizer import load_estimators, overview
                tasks = self.app.store.all('task')
                return self.send(200, dict(overview(self.app.config, load_estimators(self.app.store.directory)),
                                           records=summary(tasks), comparisons=comparisons(self.app.store.all('job'), tasks)))
            if path == '/api/job/artifact':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query=parse_qs(urlparse(self.path).query)
                job=self.app.store.get((query.get('job_id') or [''])[0],'job')
                relative=(query.get('path') or [''])[0]
                if not any(a.get('path')==relative for a in job.get('artifacts',[])):
                    raise ValueError('登録された成果物を選択してください。')
                from consultation_read_tools import safe_path
                artifact=safe_path(Path(job['project']).resolve(),relative)
                return self.send(200,{'path':relative,'content':artifact.read_text(encoding='utf-8')})
            if path == '/api/job/readme':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query = parse_qs(urlparse(self.path).query)
                job = self.app.store.get((query.get('job_id') or [''])[0], 'job')
                from consultation_read_tools import safe_path
                readme = safe_path(Path(job['project']).resolve(), 'README.md')
                return self.send(200, {'content': readme.read_text(encoding='utf-8')[:20000]})
            if path == '/api/job/p0-artifact':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query = parse_qs(urlparse(self.path).query)
                job = self.app.store.get((query.get('job_id') or [''])[0], 'job')
                from team_p0_contract import p0_artifact_text
                return self.send(200, p0_artifact_text(job, (query.get('path') or [''])[0]))
            if path == '/api/job/web-trial/settings':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query = parse_qs(urlparse(self.path).query)
                return self.send(200, self.app.web_trials.settings((query.get('job_id') or [''])[0]))
            if path == '/api/job/web-trial':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query = parse_qs(urlparse(self.path).query)
                return self.send(200, self.app.web_trials.status((query.get('job_id') or [''])[0]))
            if path == '/api/tasks/detail':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                detail_id = parse_qs(urlparse(self.path).query).get('id', [''])[0]
                detail_task = self.app.store.get(detail_id, 'task')
                detail_job = self.app.store.get(detail_task['job_id'], 'job')
                maintenance_question = any(
                    item.get('task_id') == detail_id and item.get('intended_role') == 'maintainer'
                    for item in self.app.store.for_job('approval', detail_job['id']))
                if (detail_job.get('p0_contract_version') == 1
                        and (maintenance_question or (
                            (detail_job.get('p0_interruption') or {}).get('interrupted_task_id') == detail_id
                            and (detail_job.get('p0_interruption') or {}).get('recovery_status') in ('maintenance_required', 'network_wait')))
                        and not self.maintenance_authorized()):
                    return self.send(200, {'id': detail_id, 'job_id': detail_job['id'],
                                           'status': detail_task['status'],
                                           'summary': '開発エンジンの確認が必要です。途中成果は保存されています。'})
                return self.send(200, self.app.task_detail(detail_id))
            if path == '/api/jobs/evaluation':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                from team_evaluation import snapshot
                return self.send(200, snapshot(self.app.store, parse_qs(urlparse(self.path).query).get('id', [''])[0]))
            if path == '/api/quality/job':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                return self.send(200, self.app.quality(parse_qs(urlparse(self.path).query).get('id', [''])[0]))
            if path == '/api/jobs/archive':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query = parse_qs(urlparse(self.path).query)
                archived = self.app.archive(query.get('q', [''])[0], query.get('id', [''])[0],
                                            int((query.get('limit') or ['50'])[0]),
                                            int((query.get('offset') or ['0'])[0]))
                if 'job' in archived and not self.maintenance_authorized():
                    projected = self.app.redact_state({
                        'jobs': [archived['job']], 'tasks': archived['tasks'],
                        'approvals': archived['approvals'], 'events': []})
                    archived = {'job': projected['jobs'][0], 'tasks': projected['tasks'],
                                'approvals': projected['approvals']}
                return self.send(200, archived)
            if path == '/api/ledger/consultation/models':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query = parse_qs(urlparse(self.path).query)
                return self.send(200, self.app.consultations.choices(
                    query.get('adapter', ['codex'])[0], query.get('refresh', ['0'])[0] == '1'))
            if path == '/api/ledger/consultation':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                ident = parse_qs(urlparse(self.path).query).get('id', [''])[0]
                return self.send(200, self.app.consultations.get(ident))
            if path == '/api/ui-automation/history':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                return self.send(200, self.app.ui_automation.history())
            if path == '/api/instruction-health':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query = parse_qs(urlparse(self.path).query)
                from team_ledger import inside
                from team_workspace import root as ledger_root
                from team_instruction_health import inspect_instructions
                project = inside((query.get('project') or [''])[0])
                return self.send(200, inspect_instructions(project, ledger_root(), deep=True))
            if path in ('/api/ledger', '/api/ledger/export'):
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                snapshot = self.app.ledger.snapshot(self.app.config['approved_roots'], instruction_checks=True)
                # Existing persisted job records are the source of ledger warning issues.
                issues = []
                for job in self.app.store.all('job'):
                    for issue in job.get('warning_issues') or []:
                        issues.append(dict(issue, project=job.get('project', ''), job_title=job.get('title', '')))
                snapshot['warning_issues'] = issues
                snapshot['development_issues'] = self.app.ledger.issues()
                issues_by_project = {}
                for issue in issues:
                    issues_by_project.setdefault(canonical(issue['project']), []).append(issue)
                for project in snapshot['projects']:
                    project['warning_issues'] = issues_by_project.get(canonical(project['path']), [])
                return self.send(200, snapshot)
            if path == '/api/ledger/preview-status':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query = parse_qs(urlparse(self.path).query)
                return self.send(200, self.app.archives.preview_status((query.get('id') or [''])[0]))
            if path == '/api/ledger/move/preview-status':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query = parse_qs(urlparse(self.path).query)
                return self.send(200, self.app.moves.preview_status((query.get('id') or [''])[0]))
            if path in ('/api/jobs/previews', '/api/previews/image'):
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                import team_preview
                query = parse_qs(urlparse(self.path).query)
                if path == '/api/previews/image':
                    return self.send(200, team_preview.image((query.get('job') or [''])[0], (query.get('key') or [''])[0],
                                                             int((query.get('page') or ['0'])[0] or 0)), 'image/png')
                job = self.app.store.get((query.get('id') or [''])[0], 'job')
                snapshot = team_preview.snapshot(job)
                if any(f['status'] == 'pending' for f in snapshot['files']) and not snapshot['rendering']:
                    team_preview.start(job)
                    snapshot = team_preview.snapshot(job)
                return self.send(200, snapshot)
            if path == '/api/skills':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                from team_skill_import import inbox as skill_inbox
                if (parse_qs(urlparse(self.path).query).get('for') or [''])[0] == 'request':
                    return self.send(200,{'skills':self.app.engine.handoff.selectable_skills()})
                return self.send(200,{'skills':self.app.engine.handoff.skill_library(),
                                     'projects':self.app.ledger.snapshot()['projects'],
                                     'inbox':skill_inbox()})
            if path == '/api/handoff':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                query = parse_qs(urlparse(self.path).query)
                job_id = (query.get('job') or [''])[0]
                job = self.app.store.get(job_id, 'job')
                self.app.engine.sync_handoff(job_id)
                before = (query.get('before') or [''])[0]
                before = int(before) if before.isdigit() else None
                return self.send(200, {'records':self.app.engine.handoff.history(job_id,job['project'],before),
                    'conflicts':self.app.engine.handoff.pending_conflicts(job_id),
                    'facts':self.app.engine.handoff.current_facts(job_id),
                    'skill_candidates':self.app.engine.handoff.skill_candidates(job['project']),
                    'released_skills':self.app.engine.handoff.released_skills(job['project'])})
            if path == '/api/mobile':
                if not self.authorized():
                    raise PermissionError('画面を再読み込みしてください。')
                gateway = self.app.mobile
                return self.send(200, {'available': gateway is not None,
                    'url': gateway.origin if gateway else None,
                    'code': gateway.secret['code'] if gateway else None,
                    'fingerprint': gateway.fingerprint if gateway else None,
                    'error': self.app.mobile_error})
            files = {'/history': 'history.html', '/history.js': 'history.js', '/history.css': 'history.css', '/': 'index.html', '/app.js': 'app.js', '/style.css': 'style.css', '/theme.css': 'theme.css', '/shell.js': 'shell.js',
                     '/spec-reviews.css': 'spec-reviews.css',
                     '/gantt.js': 'gantt.js', '/gantt.css': 'gantt.css',
                     '/shared-wbs': 'shared-wbs.html', '/shared-wbs.js': 'shared-wbs.js',
                     '/skills': 'skills.html', '/skills.js': 'skills.js', '/skills.css': 'skills.css',
                     '/operation-tests': 'operation-tests.html', '/operation-tests.js': 'operation-tests.js',
                     '/context-optimization': 'context-optimization.html', '/context-optimization.js': 'context-optimization.js',
                     '/attachments.js': 'attachments.js', '/skill-picker.js': 'skill-picker.js', '/ledger': 'ledger.html', '/ledger.js': 'ledger.js', '/ledger-consultation.js': 'ledger-consultation.js', '/ledger.css': 'ledger.css'}
            if path not in files:
                return self.send(404, {'error': '見つかりません。'})
            file = ROOT / 'web' / files[path]
            return self.send(200, file.read_bytes(), (mimetypes.guess_type(file)[0] or 'text/plain') + '; charset=utf-8', path in ('/', '/ledger', '/operation-tests', '/history', '/context-optimization', '/shared-wbs'))
        except PermissionError as exc:
            self.send(403, {'error': str(exc)})
        except WorkflowRequestError as exc:
            self.send(400, {'error':'対象版または操作条件を再確認してください。','code':exc.code})
        except ValueError as exc:
            if path in ('/api/attachments/image', '/api/attachments/meta', '/api/ledger/consultation/models', '/api/job/p0-artifact'):
                self.send(400, {'error': str(exc)[:300]})
            else:
                self.send(500, {'error': 'ファイルを読み込めませんでした。'})
        except OSError:
            self.send(500, {'error': 'ファイルを読み込めませんでした。'})

    def do_POST(self):
        try:
            self.common()
            path = urlparse(self.path).path
            size = int(self.headers.get('Content-Length', '0'))
            max_size = 7_100_000 if path == '/api/attachments' else 300000 if path in ('/api/harness/apply', '/api/harness/structure-preview','/api/shared-wbs') else 100000
            if not 0 < size <= max_size or self.headers.get_content_type() != 'application/json':
                raise ValueError('JSONリクエストのサイズまたは形式が不正です。')
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError('JSONオブジェクトが必要です。')
            if path == '/worker/tool-result':
                token = self.headers.get('Authorization', '').removeprefix('Bearer ')
                return self.send(200, self.app.engine.tool_result(token, body))
            if path == '/worker/tool':
                token = self.headers.get('Authorization', '').removeprefix('Bearer ')
                consultation = self.app.consultations.tool_request(token, body)
                if consultation is not None:
                    return self.send(200, consultation)
                return self.send(200, self.app.engine.tool_request(token, body))
            if not self.authorized() or self.headers.get('X-Agent-Team-UI') != '1':
                raise PermissionError('ブラウザからの認証済み操作が必要です。')
            if path == '/api/shared-wbs':
                if 'vault_id' in body and not hasattr(self.app.shared_wbs, 'vault'):
                    raise ValueError('保管連携の起動状態が変わりました。再ログインしてください。')
                return self.send(200, self.app.shared_wbs.request(self.headers.get('Authorization', ''), body))
            engine = self.app.engine
            if path == '/api/recovery/user-question':
                if set(body) != {'job_id', 'target'}:
                    raise ValueError('確認事項の指定が不正です。')
                result = engine.user_recovery_question(body['job_id'], body['target'])
            elif path == '/api/recovery/user-answer':
                if (not {'job_id', 'target', 'answers', 'confirmed'} <= set(body)
                        or set(body) - {'job_id', 'target', 'answers', 'confirmed', 'command_change'}):
                    raise ValueError('確認事項への回答が不正です。')
                result = engine.user_recovery_answer(body['job_id'], body['target'], body['answers'],
                                                     body['confirmed'], body.get('command_change'))
            elif path == '/api/recovery/user-request':
                if not {'job_id', 'target', 'confirmed'} <= set(body) or set(body) - {'job_id', 'target', 'confirmed', 'include_diagnostic'}:
                    raise ValueError('復旧調査の指定が不正です。')
                result = engine.user_recovery_request(body['job_id'], body['target'], body['confirmed'],
                                                      body.get('include_diagnostic', False))
            elif path == '/api/recovery/user-repair':
                if set(body) != {'job_id', 'target', 'confirmed'}:
                    raise ValueError('修復の指定が不正です。')
                result = engine.user_recovery_repair(body['job_id'], body['target'], body['confirmed'])
            elif path == '/api/recovery/user-retry':
                if set(body) != {'job_id', 'target', 'confirmed'}:
                    raise ValueError('復旧操作の指定が不正です。')
                result = engine.user_recovery_retry(body['job_id'], body['target'], body['confirmed'])
            elif path == '/api/recovery/user-continue':
                if set(body) != {'job_id', 'task_id', 'target', 'confirmed'} or body['confirmed'] is not True:
                    raise ValueError('続ける作業の指定が不正です。')
                result = engine.user_continue(body['job_id'], body['task_id'], body['target'])
            elif path == '/api/recovery/network-check':
                if set(body) != {'job_id', 'target'}:
                    raise ValueError('接続確認の指定が不正です。')
                result = engine.user_network_check(body['job_id'], body['target'])
            elif path == '/api/recovery/recheck-criteria':
                if set(body) != {'id', 'confirmed'}:
                    raise ValueError('保存済みレビューの指定が不正です。')
                result = engine.recheck_saved_criterion_report(body['id'], body['confirmed'])
            elif path == '/api/recovery/recheck-artifacts':
                if set(body) != {'id', 'confirmed'}:
                    raise ValueError('保存済みレビューの指定が不正です。')
                result = engine.recheck_saved_artifact_report(body['id'], body['confirmed'])
            elif path == '/api/workflow/recovery/assess':
                if not self.maintenance_authorized():
                    raise PermissionError('保守担当の認証が必要です。')
                workflow_body(body, ('action', 'job_id', 'task_id'), 'assess_recovery')
                task = workflow_call(lambda:self.app.store.get(body['task_id'], 'task'))
                if task['job_id'] != body['job_id']: raise WorkflowRequestError('workflow_request_invalid')
                result = workflow_call(lambda:engine.native_recovery_assessment(
                    task['id'], actor='authenticated_maintenance_session'))
            elif path == '/api/workflow/recovery/reconcile':
                if not self.maintenance_authorized():
                    raise PermissionError('保守担当の認証が必要です。')
                workflow_body(body, ('action', 'job_id', 'task_id', 'target', 'writer_stopped',
                    'checked_changes', 'external_effects', 'note'), 'reconcile_recovery')
                if any(not isinstance(body[key], str) or not body[key].strip() or len(body[key]) > 128
                       for key in ('job_id', 'task_id')):
                    raise WorkflowRequestError('workflow_request_invalid')
                task = workflow_call(lambda:self.app.store.get(body['task_id'], 'task'))
                if task['job_id'] != body['job_id']: raise WorkflowRequestError('workflow_request_invalid')
                result = workflow_call(lambda:engine.reconcile_native_recovery(task['id'], body['target'],
                    writer_stopped=body['writer_stopped'], checked_changes=body['checked_changes'],
                    external_effects=body['external_effects'], note=body['note'], actor='authenticated_maintenance_session'))
            elif path == '/api/workflow/control':
                action = body.get('action')
                fields = {'cancel_job':('action','job_id','target','confirmed'),
                    'retry_task':('action','job_id','task_id','target','checked_changes','note','handoff_allowed'),
                    'confirm_recovery':('action','job_id','task_id','target','writer_stopped','checked_changes')}
                if not isinstance(action,str) or action not in fields: raise WorkflowRequestError('workflow_control_action_invalid')
                workflow_body(body,fields[action],action)
                target = body['target']
                if not isinstance(target,dict): raise WorkflowRequestError('workflow_control_target_changed')
                if action == 'cancel_job':
                    if body['confirmed'] is not True: raise WorkflowRequestError('workflow_control_confirmation_required')
                    workflow_call(lambda:engine._validate_workflow_control_target(target,body['job_id'],action))
                    result = workflow_call(lambda:engine.cancel_job(body['job_id'],workflow_target=target))
                    result = {'cancelled':True,'edits_restored':False,'formal_receipt':False}
                else:
                    task = workflow_call(lambda:self.app.store.get(body['task_id'],'task'))
                    if task['job_id'] != body['job_id']: raise WorkflowRequestError('workflow_control_task_invalid')
                    job = self.app.store.get(task['job_id'],'job')
                    maintenance = (action == 'confirm_recovery' or task.get('recovery_check_required')
                        or task.get('recovery_confirmation') or self.app.store.has_operation_history(job['id']))
                    if maintenance and not self.maintenance_authorized(): raise PermissionError('保守担当の認証が必要です。')
                    workflow_call(lambda:engine._validate_workflow_control_target(target,body['job_id'],action,task['id']))
                    if action == 'confirm_recovery':
                        result = workflow_call(lambda:engine.confirm_recovery(task['id'],target['task_revision'],
                            target['job_revision'],target['attempt_id'],writer_stopped=body['writer_stopped'],
                            checked_changes=body['checked_changes'],workflow_target=target,
                            actor='authenticated_maintenance_session'))
                    else:
                        if body['checked_changes'] is not True or type(body['handoff_allowed']) is not bool:
                            raise WorkflowRequestError('workflow_control_confirmation_required')
                        if not isinstance(body['note'],str) or len(body['note']) > 4000:
                            raise WorkflowRequestError('workflow_request_invalid')
                        from team_dlp import require_clean_input
                        workflow_call(lambda:require_clean_input(body['note'],False,'再試行の補足'))
                        workflow_call(lambda:engine.retry(task['id'],body['note'],body['handoff_allowed'],workflow_target=target,
                            actor='authenticated_maintenance_session' if maintenance else None))
                        with self.app.store.lock:
                            latest = self.app.store.get(task['id'],'task')
                            pending = any(a['status'] == 'pending' for a in self.app.store.for_job('approval',job['id']))
                            result = {'queued':latest['status'] == 'queued','task_status':latest['status'],
                                'decision_required':pending,'next_action':'review_pending_decision' if pending else 'observe_dispatch',
                                'started':False,'formal_receipt':False}
            elif path == '/api/workflow/feature-review/prepare':
                workflow_body(body,('job_id','work_package_id','work_package_revision','action'),'request_feature_review')
                result = workflow_call(lambda:engine.request_feature_review(body['job_id'],body['work_package_id'],
                    expected_wp_revision=body['work_package_revision']))
            elif path == '/api/workflow/feature-review/decide':
                workflow_body(body,('approval_id','allow','confirmation','note','action'),'decide_feature_review')
                result = workflow_call(lambda:engine.decide_feature_review(body['approval_id'],body['allow'],body['confirmation'],
                    body['note'],actor='authenticated_local_app_session'))
            elif path == '/api/workflow/feature-rework':
                workflow_body(body,('job_id','work_package_id','work_package_revision','confirmation','note','action'),'rework_job')
                result = workflow_call(lambda:engine.request_package_rework(body['job_id'],body['work_package_id'],
                    body['confirmation'],body['note'],expected_wp_revision=body['work_package_revision'],actor='authenticated_local_app_session'))
            elif path == '/api/attachments':
                result = self.app.attachments.upload(body)
            elif path == '/api/ledger/consultation/open':
                result = self.app.consultations.open(body)
            elif path == '/api/ledger/consultation/send':
                result = self.app.consultations.send(body)
            elif path == '/api/ledger/consultation/title':
                result = self.app.consultations.rename(body)
            elif path == '/api/ledger/consultation/cancel':
                result = self.app.consultations.cancel(body)
            elif path == '/api/ledger/consultation/submit':
                result = self.app.consultations.submit(body)
            elif path == '/api/ui-automation/start':
                result = self.app.ui_automation.start(body)
            elif path == '/api/ui-automation/next':
                result = self.app.ui_automation.next(body)
            elif path == '/api/ui-automation/cancel':
                result = self.app.ui_automation.cancel(body)
            elif path == '/api/harness/preview':
                result = self.app.harnesses.preview(body)
            elif path == '/api/harness/fill-preview':
                result = self.app.harnesses.fill_preview(body)
            elif path == '/api/harness/fill-apply':
                result = self.app.harnesses.fill_apply(body)
            elif path == '/api/harness/structure-preview':
                result = self.app.harnesses.structure_preview(body)
            elif path == '/api/harness/apply':
                result = self.app.harnesses.apply(body)
            elif path == '/api/codex-usage/refresh':
                success = self.app.usage.refresh_now('codex')
                result = {'success': success, 'usage': self.app.usage.snapshot()['codex']}
            elif path == '/api/notifications':
                if set(body) != {'windows_enabled'} or type(body['windows_enabled']) is not bool:
                    raise ValueError('通知の有効・無効を指定してください。')
                config = dict(self.app.config)
                config['notifications'] = {'windows_enabled': body['windows_enabled'], 'business_hours_only': True}
                self.app.save_config(config)
                result = self.app.notifications.snapshot()
            elif path == '/api/notifications/test':
                from team_notifications import windows_summary
                windows_summary({'decision':0,'completion':0,'accepted':0}, preview=True)
                result = {'ok':True,'note':'Windowsへテスト通知を送信しました。実際の表示は端末で確認してください。'}
            elif path == '/api/claude-auth/refresh':
                self.app.refresh_claude_auth()
                result = {'authenticated': self.app.health.get('claude', {}).get('authenticated')}
            elif path == '/api/claude-auth/login':
                if body:
                    raise ValueError('ログイン情報は画面へ入力しないでください。')
                result = self.app.claude_login.start()
            elif path == '/api/claude-auth/login-status':
                result = self.app.claude_login.snapshot()
                result['authenticated'] = self.app.health.get('claude', {}).get('authenticated')
            elif path == '/api/ledger/update':
                result = self.app.ledger.update(body)
            elif path == '/api/ledger/issues/save':
                result = self.app.ledger.save_issue(body)
            elif path == '/api/ledger/add':
                result = self.app.ledger.add(body)
            elif path == '/api/job/web-trial/prepare':
                result = self.app.web_trials.prepare(body)
            elif path == '/api/job/web-trial/start':
                result = self.app.web_trials.start(body)
            elif path == '/api/job/web-trial/stop':
                result = self.app.web_trials.stop(body)
            elif path == '/api/ledger/scan':
                result = self.app.ledger.scan()
            elif path == '/api/ledger/backup':
                result = {'backup': self.app.ledger.backup()}
            elif path == '/api/ledger/archive/preview':
                result = self.app.archives.request_preview(dict(body, operation='archive'))
            elif path == '/api/ledger/archive/start':
                result = self.app.archives.start(body)
            elif path == '/api/ledger/delete/preview':
                result = self.app.archives.request_preview(dict(body, operation='delete'))
            elif path == '/api/ledger/delete/start':
                result = self.app.archives.start(body)
            elif path == '/api/ledger/move/preview':
                result = self.app.moves.request_preview(body)
            elif path == '/api/ledger/move/start':
                result = self.app.moves.start(body)
            elif path == '/api/jobs':
                if body.get('consent') is not True:
                    raise ValueError('ジョブ登録内容の確認が必要です。登録だけではAIは起動しません。')
                if not isinstance(body.get('title'),str) or not isinstance(body.get('goal'),str) or not body['title'].strip() or not body['goal'].strip() or len(body['goal'])>16000:
                    raise ValueError('依頼名と内容を入力してください（内容は16,000文字まで）。')
                self.app.attachments.select(body.get('attachment_ids',[]))
                # Registration does not grant ledger or harness mutation permission.
                # Input Guard (Security by Default): secrets are refused; personal data / confidential names need confirmation.
                from team_dlp import require_clean_input
                from team_validation_gate import validate_commands
                validation_commands = validate_commands(body.get('validation_commands'))
                found = require_clean_input(str(body.get('title', '')) + '\n' + str(body.get('goal', ''))
                                            + '\n' + '\n'.join(validation_commands),
                                            body.get('sensitive_confirmed') is True, '依頼名・依頼内容')
                route = body.get('route', 'full')
                if route not in ('full', 'light_eval'):
                    raise ValueError('実行経路の指定が不正です。')
                if route == 'light_eval':
                    gate = self.app.config.get('routing_evaluation') or {}
                    root = Path(str(gate.get('root') or '')).resolve()
                    if (gate.get('enabled') is not True or not root.is_dir()
                            or self.app.store.directory.resolve().parent != root
                            or Path(str(body.get('project') or '')).resolve().parent != root):
                        raise ValueError('軽い経路は分離した評価環境だけで利用できます。')
                if route == 'light_eval' and found['confirm']:
                    raise ValueError('軽い経路の評価に個人情報・機密情報の確認が必要な入力は使えません。')
                goal, document = str(body.get('goal', '')), {}
                if body.get('kind') == 'documentation':
                    # 資料作成: the chosen folder is both the read source and the save folder; document tools only.
                    from team_document_capabilities import document_goal, require_supported
                    format_name = str(body.get('document_format', ''))
                    require_supported(format_name, goal)
                    folder = Path(str(body.get('project', ''))).resolve()
                    goal = document_goal(folder, folder, format_name, goal)
                    document = {'document_source': str(folder), 'document_format': format_name}
                role_profiles = body.get('role_profiles') or None
                if role_profiles is not None:
                    if not isinstance(role_profiles, dict):
                        raise ValueError('担当の指定が不正です。')
                    for profile in role_profiles.values():
                        self.app.models.validate(profile)
                # Token reduction for this request only: 'on' / 'off', or the same request twice (OFF, then ON) to
                # compare the token use (2026-10-10). The pair shares a comparison id.
                token_reduction = body.get('token_reduction') or None
                compare = body.get('token_reduction_compare') is True
                if token_reduction not in (None, 'on', 'off') or (compare and token_reduction):
                    raise ValueError('トークン削減は「設定に従う・ON・OFF・ON と OFF で比較」から1つ選んでください。')
                if compare and (body.get('auto_execute') is True or body.get('evaluation_confirmed') is not True):
                    raise ValueError('ON/OFF比較は検証用データだけで行ってください。「検証用の課題」を確認し、「計画後、自動で進める」を外してください。同じ保存先への二重実行を避け、各側の承認前に対象の状態を確認してください。')
                prepared = self.app.prepare_new_request(str(body.get('project', '')))
                runs = [('off', '（トークン削減 OFF）'), ('on', '（トークン削減 ON）')] if compare else [(token_reduction, '')]
                comparison_id = secrets.token_hex(16) if compare else None
                created = []
                with self.app.store.atomic():
                    for side, suffix in runs:
                        title = str(body.get('title', ''))
                        job = engine.create_job((title[:160 - len(suffix)] + suffix) if suffix else title, goal,
                                                str(body.get('project', '')), body.get('auto_execute') is True,
                                                attachment_ids=body.get('attachment_ids', []),
                                                skill_mode=str(body.get('skill_mode') or 'auto'), skill_ids=body.get('skill_ids', []),
                                                evaluation_mode=body.get('evaluation_mode') or None,
                                                evaluation_confirmed=body.get('evaluation_confirmed') is True,
                                                role_profiles=role_profiles, token_reduction=side, comparison_id=comparison_id,
                                                route=route, light_scope_file=body.get('light_scope_file'),
                                                light_acceptance=body.get('light_acceptance'),
                                                validation_commands=validation_commands,
                                                registration_actor='authenticated_local_app_session',
                                                workflow=body.get('workflow', 'standard'),
                                                **document)
                        self.app.store.event('new_request_harness', ' '.join(prepared), job_id=job['id'])
                        if found['confirm']:
                            self.app.store.event('input_guard', '利用者が確認して送信: ' + '、'.join(found['confirm']), job_id=job['id'])
                        created.append(job)
                result = dict(created[0], prepared=prepared, comparison=[j['id'] for j in created] if compare else None)
            elif path == '/api/jobs/artifact-url':
                result = engine.record_artifact_url(str(body.get('id', '')), str(body.get('url', '')), str(body.get('note', '')))
            elif path == '/api/jobs/rework':
                if self.app.store.get(str(body.get('id','')),'job').get('workflow_contract_version') == 1:
                    raise WorkflowRequestError('workflow_feature_target_required')
                result = engine.rework_from_rejection(str(body.get('id', '')), body.get('note', ''),
                    pending_item_indices=body.get('pending_item_indices'),
                    review_finding_indices=body.get('review_finding_indices'))
            elif path == '/api/jobs/plan-revision':
                if set(body) != {'id', 'plan', 'job_revision'}:
                    raise ValueError('改訂計画・依頼ID・表示した依頼版だけを指定してください。')
                result = engine.propose_plan_revision(body['id'], body['plan'], body['job_revision'],
                                                     actor='authenticated_local_app_session')
            elif path == '/api/jobs/prepare-start':
                if set(body) != {'approval_id', 'fingerprint', 'confirmed'}:
                    raise ValueError('表示した開始対象とファイル作成の確認だけを指定してください。')
                result = engine.prepare_plan_start(body['approval_id'], body['fingerprint'], body['confirmed'])
            elif path == '/api/decide':
                if type(body.get('allow')) is not bool:
                    raise ValueError('承認または拒否を選んでください。')
                pending = self.app.store.get(body['id'], 'approval')
                if pending.get('kind') == 'plan':
                    task = self.app.store.get(pending['task_id'], 'task')
                    job = self.app.store.get(task['job_id'], 'job')
                    if job.get('workflow_contract_version') == 1:
                        required = {'id', 'allow'}
                        allowed = required | {'note', 'workflow_confirmation', 'transfer_decisions', 'feature_checks'}
                        if not required <= set(body) or set(body) - allowed:
                            raise WorkflowRequestError('workflow_request_invalid')
                        if body['allow'] and 'workflow_confirmation' not in body:
                            raise WorkflowRequestError('workflow_request_invalid')
                        if 'transfer_decisions' in body and (not body['allow'] or not isinstance(body['transfer_decisions'], dict)):
                            raise WorkflowRequestError('workflow_request_invalid')
                        if 'feature_checks' in body:
                            labels = [w['wbs_id'] for w in pending['payload']['work_packages']]
                            if (not body['allow'] or not isinstance(body['feature_checks'], list)
                                    or any(label not in labels for label in body['feature_checks'])):
                                raise WorkflowRequestError('workflow_request_invalid')
                        if (not body['allow'] and 'workflow_confirmation' in body
                                and body['workflow_confirmation'] != pending.get('workflow_revision_digest')):
                            raise WorkflowRequestError('workflow_request_invalid')
                if pending.get('intended_role') == 'maintainer' and not self.maintenance_authorized():
                    raise PermissionError('保守担当の認証が必要です。')
                engine.decide(body['id'], body['allow'], body.get('note', ''), body.get('answers'), body.get('attachment_ids'),
                              body.get('review_checklist'), workflow_confirmation=body.get('workflow_confirmation'),
                              transfer_decisions=body.get('transfer_decisions'),
                              command_change=body.get('command_change'), feature_checks=body.get('feature_checks'))
                result = {'ok': True}
            elif path == '/api/jobs/acceptance-check':
                if set(body) != {'approval_id'}:
                    raise ValueError('受領前の検査には成果確認IDだけを指定してください。')
                result = engine.accept_completion(str(body.get('approval_id', '')),
                                                  '正式受領', check_only=True)
            elif path == '/api/jobs/formal-acceptance':
                result = engine.accept_completion(str(body.get('approval_id', '')),
                                                  body.get('confirmation'), body.get('note', ''),
                                                  actor='authenticated_local_app_session')
            elif path == '/api/jobs/revalidate':
                if set(body) != {'approval_id'}:
                    raise ValueError('検証の再実行には成果確認IDだけを指定してください。')
                result = engine.revalidate_completion(str(body.get('approval_id', '')),
                                                       actor='authenticated_local_app_session')
            elif path == '/api/jobs/review-confirmation':
                result = engine.acknowledge_completion_review(str(body.get('approval_id', '')),
                                                              body.get('confirmed'),
                                                              actor='authenticated_local_app_session')
            elif path == '/api/jobs/reconfirm-review':
                result = engine.reissue_completion_review(str(body.get('approval_id', '')),
                                                          body.get('confirmed'),
                                                          actor='authenticated_local_app_session')
            elif path == '/api/completion/evidence':
                result = engine.record_completion_evidence(
                    str(body.get('approval_id', '')), body.get('item_index'),
                    body.get('check_index'), body.get('evidence'), body.get('confirmed'),
                    entries=body.get('entries'))
            elif path == '/api/jobs/accept-without-fix':
                if body.get('confirmed') is not True:
                    raise ValueError('修正せずに受け入れへ進めることを確認してください。')
                engine.accept_without_fix(body['id'])
                result = {'ok': True}
            elif path == '/api/cancel':
                job = self.app.store.get(body['id'],'job')
                if job.get('workflow_contract_version') == 1:
                    if (set(body) != {'id','workflow_target','confirmed'} or body['confirmed'] is not True
                            or not isinstance(body['workflow_target'],dict)):
                        raise WorkflowRequestError('workflow_control_confirmation_required')
                    workflow_call(lambda:engine.cancel_job(body['id'],workflow_target=body['workflow_target']))
                else: engine.cancel_job(body['id'])
                result = {'ok': True}
            elif path == '/api/maintenance/recovery/confirm':
                if not self.maintenance_authorized():
                    raise PermissionError('保守担当の認証が必要です。')
                if set(body) != {'id', 'task_revision', 'job_revision', 'attempt_id', 'writer_stopped', 'checked_changes'}:
                    raise ValueError('停止確認の項目が不正です。')
                result = engine.confirm_recovery(body['id'], body['task_revision'], body['job_revision'], body['attempt_id'],
                    writer_stopped=body['writer_stopped'], checked_changes=body['checked_changes'])
            elif path == '/api/retry':
                if body.get('checked_changes') is not True:
                    raise ValueError('既に行われた変更を確認してください。')
                retry_task = self.app.store.get(body['id'], 'task')
                retry_job = self.app.store.get(retry_task['job_id'], 'job')
                if retry_job.get('workflow_contract_version') == 1:
                    if (('action' in body and body['action'] != 'retry_task')
                            or set(body)-{'id','action','checked_changes','note','handoff_allowed','workflow_target'}):
                        raise WorkflowRequestError('workflow_request_invalid')
                recovery_control = retry_job.get('workflow_contract_version') == 1 and (
                    retry_task.get('recovery_check_required') or retry_task.get('recovery_confirmation')
                    or self.app.store.has_operation_history(retry_job['id']))
                if ((recovery_control or (retry_job.get('p0_contract_version') == 1
                        and (retry_job.get('p0_interruption') or {}).get('recovery_status') in ('maintenance_required', 'network_wait')))
                        and not self.maintenance_authorized()):
                    raise PermissionError('保守担当の認証が必要です。')
                if retry_job.get('workflow_contract_version') == 1:
                    if not isinstance(body.get('workflow_target'),dict): raise WorkflowRequestError('workflow_control_target_changed')
                    workflow_call(lambda:engine.retry(body['id'],body.get('note',''),body.get('handoff_allowed') is True,
                        workflow_target=body['workflow_target']))
                else: engine.retry(body['id'], body.get('note', ''), body.get('handoff_allowed') is True)
                result = {'ok': True}
            elif path == '/api/document/resume':
                if body.get('confirmed') is not True:
                    raise ValueError('資料作成の再開を確認してください。')
                result=engine.resume_document(body['id'],body.get('format'))
            elif path == '/api/tasks/repair-review':
                if body.get('checked_changes') is not True:
                    raise ValueError('修正内容と作業範囲の確認が必要です。')
                result = engine.repair_review(body['id'],body.get('note',''),body.get('artifact_path',''))
            elif path == '/api/tasks/handoff':
                engine.handoff_task(body['id'], body.get('note', ''))
                result = {'ok': True}
            elif path == '/api/tasks/transfer':
                result = engine.transfer_scope(body['id'], body['target_id'], body.get('scope', ''),
                                               body.get('checked_changes') is True, body.get('resume') is True)
            elif path == '/api/tasks/advice':
                result = engine.diagnose_task(body['id'])
            elif path == '/api/conflicts/investigate':
                result = engine.investigate_conflicts(body['id'])
            elif path == '/api/tasks/model':
                model_task = self.app.store.get(body['id'], 'task')
                if (self.app.store.get(model_task['job_id'], 'job').get('p0_contract_version') == 1
                        and not self.maintenance_authorized()):
                    raise PermissionError('保守担当の認証が必要です。')
                profile = body.get('profile')
                if not isinstance(profile, dict):
                    raise ValueError('切替先のモデルを選択してください。')
                profile = {k: str(profile.get(k, '')) for k in ('adapter', 'model', 'effort')}
                self.app.models.validate(profile)
                if body.get('resume') is True and body.get('checked_changes') is not True:
                    raise ValueError('実施済みの変更を確認してください。')
                result = engine.switch_model(body['id'], profile, body.get('include_waiting') is True, body.get('resume') is True,
                                             body.get('auto_return') is True)
            elif path == '/api/tasks/restore':
                result = engine.restore_team_model(body['id'], body.get('include_waiting') is True)
            elif path == '/api/pause':
                if self.app.cli_updating():
                    raise ValueError('CLI更新中は一時停止の状態を変更できません。')
                engine.paused = body.get('paused') is True
                result = {'paused': engine.paused}
            elif path == '/api/stop':
                if self.app.cli_updating():
                    raise ValueError('CLI更新中は完了を待ってから全作業を中止してください。')
                engine.paused = True
                for job in self.app.store.all('job'):
                    if job['status'] in ('running', 'planning', 'awaiting_approval'):
                        engine.cancel_job(job['id'])
                result = {'ok': True}
            elif path == '/api/shutdown':
                engine.paused = True
                engine.shutdown.set()
                result = {'ok': True}
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            elif path == '/api/backup':
                primary = self.app.store.backup()
                handoff = 'handoff-' + primary
                self.app.engine.handoff.backup(self.app.store.directory / handoff)
                result = {'file':primary,'handoff_file':handoff}
            elif path == '/api/skills/apply':
                if body.get('reviewed') is not True:
                    raise ValueError('適用先の条件と情報共有の確認が必要です。')
                target=next((p for p in self.app.ledger.snapshot()['projects'] if p['id']==body.get('project_id')),None)
                if not target:
                    raise ValueError('台帳のプロジェクトを選択してください。')
                if canonical(target['path']) not in [canonical(p) for p in self.app.config['approved_roots']]:
                    raise ValueError('適用先をAI作業対象として登録してください。')
                engine.handoff.apply_skill(body.get('version_id',''),target['path'])
                self.app.store.event('project_skill_shared','確認したスキルを別の登録済みプロジェクトへ適用しました。')
                result={'ok':True}
            elif path == '/api/skills/unassign':
                if body.get('confirmed') is not True:
                    raise ValueError('解除の確認が必要です。')
                target=next((p for p in self.app.ledger.snapshot()['projects'] if p['id']==body.get('project_id')),None)
                if not target:
                    raise ValueError('台帳のプロジェクトを選択してください。')
                engine.handoff.unassign_skill(str(body.get('version_id','')),target['path'])
                self.app.store.event('skill_unassigned','スキルの適用を解除しました: '+(target.get('name') or target['path']))
                result={'ok':True}
            elif path == '/api/skills/delete':
                if body.get('confirmed') is not True:
                    raise ValueError('削除の確認が必要です。')
                skill=engine.handoff.delete_skill(str(body.get('version_id','')))
                moved=[]
                if skill.get('imported'):
                    from team_skill_import import remove_installed
                    moved=remove_installed(skill['name'],bool(body.get('remove_desktop')))
                self.app.store.event('skill_deleted','スキル「'+skill['name']+'」を削除しました（全プロジェクトで解除'
                                     +('、ファイルは控えへ移動' if moved else '')+'）。')
                result={'ok':True,'moved':moved}
            elif path == '/api/skills/rename':
                result = engine.handoff.rename_skill(str(body.get('version_id', '')), body.get('title', ''))
                self.app.store.event('skill_renamed', 'スキル「' + result['name'] + '」の表示名を'
                                     + ('「' + result['display_name'] + '」に変更しました。' if result['display_name'] else '元に戻しました。'))
            elif path == '/api/skills/import':
                from team_skill_import import import_skill, registry_fields
                projects=self.app.ledger.snapshot()['projects']
                chosen=[p for p in projects if p['id'] in (body.get('project_ids') or [])]
                if not chosen or len(chosen)!=len(set(body.get('project_ids') or [])):
                    raise ValueError('スキルを使う台帳のプロジェクトを1つ以上選んでください。')
                approved={canonical(p) for p in self.app.config['approved_roots']}
                if any(canonical(p['path']) not in approved for p in chosen):
                    raise ValueError('適用先をAI作業対象として登録してください。')
                preview,manifest_sha=import_skill(str(body.get('folder','')),body.get('reviewed'),bool(body.get('desktop')),[str(x) for x in (body.get('confirmed_reviews') or [])][:50])
                version=engine.handoff.register_imported_skill(registry_fields(preview,manifest_sha),[p['path'] for p in chosen])
                self.app.store.event('skill_imported','スキル「'+preview['name']+'」を取り込みました（スクリプト'+str(len(preview['scripts']))+'件、適用先'+str(len(chosen))+'件'
                                     +('、デスクトップにも配置' if body.get('desktop') else '')+'、誤検知と確認した箇所'+str(len(preview['reviews']))+'件）。')
                result={'ok':True,'version_id':version,'name':preview['name']}
            elif path in ('/api/skills/release','/api/skills/state'):
                job=self.app.store.get(body.get('job_id',''),'job')
                if path=='/api/skills/release':
                    version=engine.handoff.release_skill(job['project'],body.get('candidate_id',''),body)
                else:
                    version=body.get('version_id','')
                    engine.handoff.manage_skill(job['project'],version,body.get('enabled'))
                self.app.store.event('project_skill_changed','プロジェクトのスキル版・利用状態を画面で変更しました。',job_id=job['id'])
                result={'ok':True,'version_id':version}
            elif path == '/api/handoff/fact':
                job = self.app.store.get(body.get('job_id',''), 'job')
                self.app.engine.handoff.set_user_fact(job['project'],job['id'],body.get('key',''),
                    body.get('value',''),body.get('evidence',''))
                self.app.store.event('handoff_fact', '引き継ぎ情報を利用者が登録・訂正しました。',job_id=job['id'])
                result = {'ok':True}
            elif path == '/api/folders/list':
                result = listing(body.get('path'))
            elif path == '/api/folders/create':
                result = {'path': create_folder(body.get('parent'), body.get('name'))}
            elif path == '/api/projects':
                if body.get('consent') is not True:
                    raise ValueError('プロジェクト登録の確認が必要です。')
                project = project_folder(str(body.get('path', '')))
                with self.app.store.lock:
                    config = json.loads(json.dumps(self.app.config))
                    if canonical(project) not in [canonical(p) for p in config['approved_roots']]:
                        config['approved_roots'].append(str(project))
                        self.app.save_config(config)
                result = {'ok': True, 'path': str(project)}
            elif path == '/api/models':
                result = self.app.models.get(body.get('adapter'), body.get('refresh') is True)
            elif path == '/api/cli-update/check':
                result = self.app.cli_update.request_check()
            elif path == '/api/cli-update/install':
                result = self.app.cli_update.request_update(body.get('version'))
            elif path == '/api/claude-update/check':
                result = self.app.claude_update.request_check()
            elif path == '/api/claude-update/install':
                result = self.app.claude_update.request_update(body.get('version'))
            elif path == '/api/copilot-update/check':
                result = self.app.copilot_update.request_check()
            elif path == '/api/copilot-update/install':
                result = self.app.copilot_update.request_update(body.get('version'))
            elif path == '/api/context-optimization':
                from team_context_optimizer import update_settings
                with self.app.store.lock:
                    self.app.save_config(update_settings(json.loads(json.dumps(self.app.config)), body))
                result = {'ok': True, 'settings': self.app.config['context_optimization']}
            elif path == '/api/jobs/evaluation':
                from team_evaluation import record_effort
                result = record_effort(self.app.store, body)
            elif path == '/api/history-settings':
                days = body.get('days')
                if set(body) != {'days'} or type(days) is not int or not 1 <= days <= 3650:
                    raise ValueError('履歴の表示期間は1〜3650日の整数で指定してください。')
                with self.app.store.lock:
                    config = json.loads(json.dumps(self.app.config))
                    config['history_days'] = days
                    self.app.save_config(config)
                result = {'ok': True, 'days': days}
            elif path == '/api/decision-settings':
                config = json.loads(json.dumps(self.app.config))
                config['decision'] = body
                self.app.save_config(config)
                result = {'ok': True}
            elif path == '/api/decision-check':
                from team_decisions import route_agent
                settings = self.app.config.get('decision', {'provider':'ollama','model':'tev1:0.8b','shadow':True})
                if settings['provider'] not in ('ollama','disabled'):
                    raise ValueError('接続確認はローカルOllamaまたは停止モードで実施してください。クラウドへの試験送信は行いません。')
                result = route_agent('researcher','common-explorer',settings)
            elif path == '/api/profiles':
                config = json.loads(json.dumps(self.app.config))
                if 'provider_settings' in body:
                    # Saved together with the roles so enabling/disabling and reassigning is one validated change.
                    settings = body['provider_settings']
                    if not isinstance(settings, dict):
                        raise ValueError('プロバイダ設定が不正です。')
                    config['provider_settings'] = {'enabled': settings.get('enabled'),
                                                   'copilot_monthly_credits': settings.get('copilot_monthly_credits')}
                if 'auto_failover' in body:
                    # 2026-10-19: Claude <-> Copilot automatic switch on/off (validated as a bool by validate_config).
                    config['auto_failover'] = body['auto_failover']
                for role in ('planner', 'builder', 'researcher', 'reviewer'):
                    item = body.get(role)
                    if not isinstance(item, dict):
                        raise ValueError('全役割のプロファイルが必要です。')
                    self.app.models.validate(item)
                    name = role + '-' + str(time.time_ns())
                    config['profiles'][name] = {k: str(item.get(k, '')) for k in ('adapter', 'model', 'effort')}
                    config['roles'][role] = name
                self.app.save_config(config)
                result = {'ok': True}
            else:
                return self.send(404, {'error': '未対応の操作です。'})
            self.send(200, result)
        except WorkflowRequestError as exc:
            self.send(400, {'error':'対象版または操作条件を再確認してください。','code':exc.code})
        except PermissionError as exc:
            self.send(403, {'error': str(exc)})
        except (ValueError, KeyError, TypeError) as exc:
            self.send(400, {'error': str(exc)[:1000]})
        except Exception:
            self.send(500, {'error': '処理に失敗しました。再読み込みして状態を確認してください。'})


def make_server(directory, port=8790):
    # Read-only DB-pair check before the data lock, the stores and the listening socket exist.
    require_pair(directory)
    server =ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    try:
        server.app = App(directory, server.server_port)
    except Exception:
        server.server_close()
        raise
    return server


def mobile_loop(app):
    while not app.engine.shutdown.is_set():
        try:
            address = wifi_address()
            if app.mobile is not None and app.mobile.ip != address:
                app.mobile.shutdown()
                app.mobile.server_close()
                app.mobile = None
            if app.mobile is None:
                app.mobile = start_gateway(app.store.directory)
            app.mobile_error = None
        except Exception as exc:
            app.mobile_error = str(exc)[:300]
        app.engine.shutdown.wait(30)
    if app.mobile is not None:
        app.mobile.shutdown()
        app.mobile.server_close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8790)
    parser.add_argument('--data', type=Path, default=ROOT / 'data')
    args = parser.parse_args()
    try:
        server = make_server(args.data, args.port)
    except DeploymentError as exc:
        raise SystemExit(f'起動を中止しました（DB ペアの検査）: {exc}')
    team_workspace.prepare_default()
    if args.port == 8790:
        threading.Thread(target=mobile_loop, args=(server.app,), daemon=True).start()
    server.app.usage.start()
    server.app.notifications.start()
    server.app.cli_update.start()
    server.app.claude_update.start()
    server.app.copilot_update.start()
    threading.Thread(target=server.app.auth_loop, daemon=True).start()
    threading.Thread(target=server.app.engine.loop, daemon=True).start()
    print(f'采来 — サイクル —: {server.app.origin}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.app.engine.shutdown.set()
        if hasattr(server.app.shared_wbs, 'close'):
            server.app.shared_wbs.close()
        elif hasattr(server.app.shared_wbs, 'lifecycle'):
            server.app.shared_wbs.lifecycle.close()
        server.app.web_trials.close()
        server.app.consultations.shutdown()
        for ctx in list(server.app.engine.active.values()):
            ctx.cancel.set()
        deadline = time.time() + 15
        while server.app.engine.active and time.time() < deadline:
            time.sleep(.1)
        if server.app.archives.thread:
            server.app.archives.thread.join(timeout=10)
        if server.app.moves.thread:
            server.app.moves.thread.join(timeout=10)
        if server.app.cli_update.snapshot()['state'] == 'updating' and server.app.cli_update.thread:
            server.app.cli_update.thread.join(timeout=650)
        if server.app.claude_update.snapshot()['state'] == 'updating' and server.app.claude_update.thread:
            server.app.claude_update.thread.join(timeout=310)
        if server.app.copilot_update.snapshot()['state'] == 'updating' and server.app.copilot_update.thread:
            server.app.copilot_update.thread.join(timeout=310)
        server.server_close()
        server.app.notifications.stop()
        server.app.store.db.close()
        server.app.engine.handoff.close()
        server.app.data_lock.close()


if __name__ == '__main__':
    main()
