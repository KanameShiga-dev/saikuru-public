"""Project-scoped assignments and revisioned proposals for the local WBS."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import team_vm
import team_vm_queue
import team_integration
import team_acceptance
import team_gantt
import team_handover

TEMPLATES = {
    'waterfall': ['要件定義', '設計', '実装', '結合・総合試験', '受入確認'],
    'agile': ['スプリント計画', '開発・検証', 'スプリントレビュー', '振り返り'],
    'hybrid': ['全体要件・設計', '反復開発', '反復レビュー', '全体結合試験', '受入確認'],
}


def create_stages(db, project, actor, policy, body):
    if actor != policy['manager']:
        raise PermissionError('工程を作成できるのは案件責任者です。')
    prefix, owner = body.get('prefix'), body.get('owner')
    stages = TEMPLATES.get(body.get('template'))
    if not stages or not identifier(prefix) or len(prefix) > 75 or owner not in policy['members']:
        raise ValueError('工程名、方式、担当者を確認してください。')
    previous = ''
    for index, title in enumerate(stages, start=1):
        item = f'{prefix}.{index}'
        if db.execute('SELECT 1 FROM revisions WHERE project=? AND item=?', (project, item)).fetchone():
            raise ValueError('同じ作業番号があります。別の工程名を指定してください。')
        db.execute("""INSERT INTO revisions(project,item,revision,owner,proposal,state,actor)
                      VALUES (?,?,1,?,'','assigned',?)""", (project, item, owner, actor))
        db.execute('INSERT INTO stages VALUES (?,?,?,?)', (project, item, title, previous))
        previous = item
    return dict(created=len(stages))


def reopen_following(db, project, item, actor):
    following = db.execute("""
        WITH RECURSIVE successors(item) AS (
            SELECT item FROM stages WHERE project=? AND predecessor=?
            UNION ALL SELECT s.item FROM stages s JOIN successors x ON s.predecessor=x.item
            WHERE s.project=?
        )
        SELECT r.*, d.parent, d.specs, d.requests FROM revisions r
        LEFT JOIN row_details d USING(project,item,revision)
        WHERE project=? AND item IN (SELECT item FROM successors)
        AND revision=(SELECT MAX(revision) FROM revisions WHERE project=r.project AND item=r.item)
    """, (project, item, project, project)).fetchall()
    for row in following:
        requests = json.loads(row['requests'] or '[]')
        if row['state'] != 'approved' and not any(req['state'] == 'approved' for req in requests):
            continue
        if db.execute('SELECT 1 FROM vm_bindings WHERE project=? AND item=?', (project,row['item'])).fetchone():
            raise ValueError('後続工程の専用環境を停止し、必要な成果を保存して破棄してください。')
        for req in requests:
            if req['state'] == 'approved':
                req['state'] = 'submitted'
        state = 'submitted' if row['state'] == 'approved' else row['state']
        key = (project, row['item'], row['revision'] + 1)
        db.execute("""INSERT INTO revisions(project,item,revision,owner,author,proposal,state,actor)
                      VALUES (?,?,?,?,?,?,?,?)""", (*key, row['owner'], row['author'], row['proposal'], state, actor))
        db.execute('INSERT INTO row_details VALUES (?,?,?,?,?,?)',
                   (*key, row['parent'], row['specs'], json.dumps(requests)))


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r'[\w.-]{1,80}', value)


def project_progress(items, database, allowed):
    states = [row['state'] for row in items]
    states.extend(req['state'] for row in items for req in row['requests'])
    specs = {spec for row in items for spec in row['specs']}
    result = dict(approved=states.count('approved'), total=states.count('approved') + states.count('submitted'),
                  met=0, required=0, stale=len(specs))
    if not specs or not database.is_file():
        return result
    with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        for spec in specs:
            name = spec.split('@')[0]
            if name not in allowed:
                continue
            current = db.execute("""
                SELECT spec, plan, (SELECT report FROM reviews WHERE approval=a.id ORDER BY id DESC LIMIT 1)
                FROM approvals a WHERE name=? ORDER BY id DESC LIMIT 1
            """, (name,)).fetchone()
            if not current or current[0] != spec:
                continue
            result['stale'] -= 1
            required = set(json.loads(current[1])['required'])
            result['required'] += len(required)
            if current[2]:
                passed = {row['criterion'] for row in json.loads(current[2])['criteria'] if row['status'] == 'met'}
                result['met'] += len(required & passed)
    return result


def change_extra(action, body, requests, actor, owner, approver, revision):
    if action == 'add':
        if actor != owner:
            raise PermissionError('現担当者のみ追加できます。')
        requests.append(dict(id=revision, proposal=proposal_text(body), state='submitted', author=actor))
        return
    key = body.get('request_id')
    target = next((req for req in requests if req['id'] == key), None)
    if type(key) is not int or not target or target['state'] != 'submitted':
        raise ValueError('対象の依頼は承認待ちではありません。')
    if action == 'approve_extra':
        if actor != approver or actor == target['author']:
            raise PermissionError('起案者以外の承認担当者が必要です。')
        target['state'] = 'approved'
    else:
        if actor != owner:
            raise PermissionError('現担当者のみ取り消せます。')
        target['state'] = 'cancelled'


def proposal_text(body):
    proposal = body.get('proposal')
    if not isinstance(proposal, str) or not proposal.strip():
        raise ValueError('依頼内容を入力してください。')
    return proposal


class SharedWBS:
    def __init__(self, directory, access):
        self.users = {}
        self.sandbox_checks = {}
        if not access:
            return
        try:
            settings = json.loads(access)
            for user in settings['users']:
                name, token = user['id'], user['token']
                if (not identifier(name) or name in self.users.values()
                        or not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{32,128}', token)):
                    raise ValueError
                digest = hashlib.sha256(token.encode()).digest()
                if digest in self.users:
                    raise ValueError
                self.users[digest] = name
            self.projects = settings['projects']
            for key, project in self.projects.items():
                members = project['members']
                for role in ('reviewer','recipient'):
                    if role in project and (not identifier(project[role]) or project[role] not in members):
                        raise ValueError
                names = project.get('specs', [])
                if not isinstance(names, list) or not all(identifier(name) for name in names):
                    raise ValueError
                if (not identifier(key) or not isinstance(members, list)
                        or not set(members) <= set(self.users.values())
                        or project['manager'] not in members or project['approver'] not in members):
                    raise ValueError
        except (KeyError, ValueError, TypeError, AttributeError):
            raise ValueError('共通WBSの利用者・案件設定を確認してください。') from None
        self.path = Path(directory) / 'shared-wbs.sqlite3'
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS revisions (
                    project TEXT, item TEXT, revision INTEGER, owner TEXT, author TEXT,
                    proposal TEXT, state TEXT, actor TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(project,item,revision));
                CREATE TABLE IF NOT EXISTS row_details (
                    project TEXT, item TEXT, revision INTEGER, parent TEXT,
                    specs TEXT, requests TEXT, PRIMARY KEY(project,item,revision));
                CREATE TABLE IF NOT EXISTS stages (
                    project TEXT, item TEXT, title TEXT, predecessor TEXT, PRIMARY KEY(project,item));
            """)
            team_integration.setup(db)
            team_acceptance.setup(db)
            team_gantt.setup(db)
        self.lifecycle = team_vm.Lifecycle(self.path)

    def request(self, authorization, body):
        scheme, _, token = authorization.partition(' ')
        actor = self.users.get(hashlib.sha256(token.encode()).digest())
        if scheme != 'Bearer' or not actor:
            raise PermissionError('共通WBSの個人認証が必要です。')
        project = body.get('project')
        policy = self.projects.get(project) if identifier(project) else None
        if not policy or actor not in policy['members']:
            raise PermissionError('この案件は操作できません。')
        action = body.get('action')
        if action=='handover':
            return team_handover.change(self.path,project,actor,body)
        if action in ('calendar_plan','calendar_progress'):
            return team_gantt.update(self.path,project,actor,actor==policy['manager'],body)
        if action in ('review_release','return_release','accept_release'):
            return team_acceptance.decide(self.path,project,policy,actor,body)
        if action in ('integrate','rollback','release_files'):
            if actor != policy['manager']:
                raise PermissionError('統合版は案件責任者だけが操作できます。')
            return team_integration.request(self.lifecycle,project,actor,body)
        if action in ('sandbox', 'schedule'):
            return self.lifecycle.operate(project, actor, actor == policy['manager'], body)
        if action in ('pause_schedule','resume_schedule','recover_schedule','abandon_schedule'):
            return self.lifecycle.control(project, actor, body)
        if action == 'cancel_schedule':
            return self.lifecycle.cancel(project, actor, body.get('ticket'))
        if action == 'queue':
            with closing(sqlite3.connect(self.path)) as db:
                db.row_factory = sqlite3.Row
                db.execute('BEGIN')
                return team_vm_queue.snapshot(db, project, actor)
        if action == 'sandbox_check':
            return self.check_sandbox(project, actor, body)
        if action == 'list':
            with closing(sqlite3.connect(self.path)) as db:
                db.row_factory = sqlite3.Row
                db.execute('BEGIN')
                rows = db.execute("""
                    SELECT r.*, d.parent, d.specs, d.requests, s.title, s.predecessor FROM revisions AS r
                    LEFT JOIN row_details d USING(project,item,revision)
                    LEFT JOIN stages s USING(project,item)
                    WHERE project=? AND revision=(
                        SELECT MAX(revision) FROM revisions WHERE project=r.project AND item=r.item)
                    ORDER BY item
                """, (project,))
                items = [dict(row) for row in rows]
                bindings = {b['item']: b for b in db.execute('SELECT * FROM vm_bindings WHERE project=?', (project,))}
                calendar = team_gantt.load(db,project)
                for row in items:
                    row['calendar'] = calendar.get(row['item'])
                    row['sandbox'] = team_vm.view(bindings.get(row['item']), row, actor, actor == policy['manager'])
                    if row['sandbox'] and row['owner'] == actor:
                        last = db.execute("""
                            SELECT report FROM vm_reports WHERE project=? AND item=? AND revision=? AND owner=?
                            ORDER BY rowid DESC LIMIT 1
                        """, (project, row['item'], row['revision'], actor)).fetchone()
                        if last:
                            row['sandbox']['report'] = json.loads(last[0])
                            row['sandbox']['handover'] = team_handover.status(db,(project,row['item'],row['revision'],actor))
                    binding = (project, row['item'], row['revision'], actor)
                    row['can_check'] = (row['owner'] == actor and row['state'] == 'approved'
                                        and binding in self.sandbox_checks)
                    row['parent'] = row['parent'] or ''
                    row['specs'] = json.loads(row['specs'] or '[]')
                    row['requests'] = json.loads(row['requests'] or '[]')
                names = policy.get('specs', [])
                progress = project_progress(items, self.path.with_name('sandbox-specs.sqlite3'), names)
                with team_acceptance.registry(self.path) as source:
                    acceptance = team_acceptance.status(db,source,project,policy,actor)
                return dict(acceptance=acceptance,user=actor, manager=actor == policy['manager'], spec_names=names,
                            approver=actor == policy['approver'], items=items, progress=progress,
                            integration=team_integration.status(db,project) if actor == policy['manager'] else None,
                            templates=TEMPLATES, **team_vm_queue.snapshot(db, project, actor))

        if action == 'template':
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute('BEGIN IMMEDIATE')
                return create_stages(db, project, actor, policy, body)
        item, revision = body.get('item'), body.get('revision')
        if not identifier(item) or type(revision) is not int or revision < 0:
            raise ValueError('作業番号と版を確認してください。')
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            current = db.execute("""
                SELECT * FROM revisions WHERE project=? AND item=? ORDER BY revision DESC LIMIT 1
            """, (project, item)).fetchone()
            if revision != (current['revision'] if current else 0):
                raise ValueError('担当または内容が更新されました。再読込してください。')
            if db.execute('SELECT 1 FROM vm_bindings WHERE project=? AND item=?', (project,item)).fetchone():
                raise ValueError('担当・依頼の変更前に専用環境を停止し、必要な成果を保存して破棄してください。')
            if action in ('approve', 'approve_extra'):
                pending = db.execute("""
                    WITH RECURSIVE prior(item) AS (
                        SELECT predecessor FROM stages WHERE project=? AND item=?
                        UNION ALL SELECT s.predecessor FROM stages s JOIN prior p ON s.item=p.item
                        WHERE s.project=?
                    )
                    SELECT r.item FROM prior p JOIN revisions r ON r.item=p.item
                    LEFT JOIN row_details d USING(project,item,revision)
                    WHERE r.project=? AND r.revision=(
                        SELECT MAX(revision) FROM revisions WHERE project=r.project AND item=r.item)
                    AND (r.state!='approved' OR EXISTS (
                        SELECT 1 FROM json_each(d.requests) WHERE json_extract(value,'$.state')='submitted'))
                """, (project, item, project, project)).fetchone()
                if pending:
                    raise ValueError(f'先に {pending["item"]} の依頼を承認してください。')
            details = db.execute("""
                SELECT parent,specs,requests FROM row_details WHERE project=? AND item=? AND revision=?
            """, (project, item, revision)).fetchone()
            parent = details['parent'] if details else ''
            specs = json.loads(details['specs']) if details else []
            requests = json.loads(details['requests']) if details else []
            if action == 'assign':
                owner = body.get('owner')
                if actor != policy['manager'] or owner not in policy['members']:
                    raise PermissionError('担当者を割り当てられません。')
                if current and current['owner'] == owner:
                    raise ValueError('既に担当しています。')
                if not current:
                    parent = body.get('parent', '')
                    if parent != '' and (not identifier(parent) or not db.execute(
                            'SELECT 1 FROM revisions WHERE project=? AND item=?', (project, parent)).fetchone()):
                        raise ValueError('同じ案件の親作業を指定してください。')
                requests = []
                author, proposal, state = None, '', 'assigned'
            elif not current:
                raise ValueError('先に担当を割り当ててください。')
            else:
                owner, author, proposal = current['owner'], current['author'], current['proposal']
                state = current['state']
                if action == 'link':
                    if actor != policy['manager']:
                        raise PermissionError('案件責任者のみ仕様を変更できます。')
                    links = body.get('specs')
                    if not isinstance(links, list):
                        raise ValueError('仕様一覧を指定してください。')
                    linked = {}
                    for spec in links:
                        if not isinstance(spec, str):
                            raise ValueError('仕様IDを確認してください。')
                        name, _, version = spec.partition('@')
                        if name not in policy.get('specs', []) or not identifier(version) or name in linked:
                            raise ValueError('案件で許可された仕様を1版ずつ指定してください。')
                        linked[name] = spec
                    if set(links) == set(specs):
                        raise ValueError('仕様の変更がありません。')
                    specs = links
                    if state == 'approved':
                        state = 'submitted'
                    for req in requests:
                        if req['state'] == 'approved':
                            req['state'] = 'submitted'
                elif action in ('add', 'approve_extra', 'cancel_extra'):
                    change_extra(action, body, requests, actor, owner, policy['approver'], revision + 1)
                elif action == 'approve':
                    if actor != policy['approver'] or actor == author:
                        raise PermissionError('指定された起案者以外の承認担当者が必要です。')
                    if current['state'] != 'submitted':
                        raise ValueError('承認待ちの依頼がありません。')
                    state = 'approved'
                elif action in ('submit', 'cancel'):
                    if actor != owner:
                        raise PermissionError('現担当者のみ依頼を変更できます。')
                    if action == 'cancel':
                        if current['state'] != 'submitted':
                            raise ValueError('取消対象の依頼がありません。')
                        state = 'cancelled'
                    else:
                        proposal = proposal_text(body)
                        author, state = actor, 'submitted'
                else:
                    raise ValueError('未対応の操作です。')
            db.execute("""
                INSERT INTO revisions(project,item,revision,owner,author,proposal,state,actor)
                VALUES (?,?,?,?,?,?,?,?)
            """, (project, item, revision + 1, owner, author, proposal, state, actor))
            db.execute('INSERT INTO row_details VALUES (?,?,?,?,?,?)',
                       (project, item, revision + 1, parent, json.dumps(specs), json.dumps(requests)))
            if action not in ('approve', 'approve_extra'):
                reopen_following(db, project, item, actor)
            return dict(item=item, revision=revision + 1, state=state)

    def check_sandbox(self, project, actor, body):
        """Run only the host-bound health check; no user content crosses the boundary."""
        if set(body) != {'project', 'action', 'item', 'revision'}:
            raise ValueError('接続確認には作業番号と版だけを指定してください。')
        item, revision = body['item'], body['revision']
        if not identifier(item) or type(revision) is not int:
            raise ValueError('作業番号または版が不正です。')
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("""
                SELECT owner, revision, state FROM revisions
                WHERE project=? AND item=? ORDER BY revision DESC LIMIT 1
            """, (project, item)).fetchone()
        if row != (actor, revision, 'approved'):
            raise PermissionError('承認済みの最新版を現担当者だけが確認できます。')
        check = self.sandbox_checks.get((project, item, revision, actor))
        if not check:
            raise ValueError('この作業に検証環境が接続されていません。')
        try:
            available = bool(check())
        except OSError:
            available = False
        return {'available': available}
