"""14.2: loopback-only vault for one synthetic lab environment and project."""
from contextlib import closing, contextmanager
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import base64
import json
from pathlib import Path
import re
import secrets
import sqlite3
import tempfile
from threading import Thread

import team_factory_backup as snapshots


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode()


def checksum(data):
    return sha256(data).hexdigest()


class Conflict(ValueError):
    """A stale or changed operation must not overwrite the committed state."""


def materialize(folder, manifest, files):
    """Only a fresh, unpublished folder may receive files from the vault."""
    for name in files:
        if name not in snapshots.DATABASES and not re.fullmatch(
                r'(?:submission|evidence|runtime)/(?:[\w.-]+/)*[\w.-]+|ael-trace\.json', name):
            raise ValueError('対象外のファイルです。')
        if any(part in ('.', '..') or part.endswith('.') for part in name.split('/')):
            raise ValueError('相対名が不正です。')
    folder.mkdir()
    for name, data in files.items():
        target = folder/name
        target.parent.mkdir(exist_ok=True, parents=True)
        with target.open('xb') as stream:
            stream.write(data)
    (folder/snapshots.MANIFEST).write_bytes(encode(manifest))
    snapshots.inspect_copy(folder)


class Vault:
    """The durable DB owns the write epoch, pending operation and committed bytes."""

    def __init__(self, root, environment, project, owner):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root/'vault.sqlite3'
        self.environment = environment
        self.project = project
        self.access = {}
        self.finishing = None
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS head (
                    id INTEGER PRIMARY KEY CHECK(id=1), environment TEXT, project TEXT,
                    owner TEXT, epoch INTEGER, seq INTEGER, frozen INTEGER);
                CREATE TABLE IF NOT EXISTS operations (
                    op TEXT PRIMARY KEY, actor TEXT, request TEXT, attempt INTEGER,
                    epoch INTEGER, previous INTEGER, state TEXT, result TEXT);
                CREATE TABLE IF NOT EXISTS generations (
                    seq INTEGER PRIMARY KEY, manifest BLOB, delta BLOB, digest TEXT);
                CREATE TABLE IF NOT EXISTS objects (digest TEXT PRIMARY KEY, content BLOB);
            """)
            db.execute('INSERT OR IGNORE INTO head VALUES(1,?,?,?,1,0,0)',(environment,project,owner))
            if db.execute('SELECT environment,project FROM head').fetchone() != (environment,project):
                raise Conflict('保管領域が異なります。')

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            yield db, db.execute('SELECT * FROM head').fetchone()

    def freeze(self, epoch):
        with self.transaction() as (db, head):
            self._history(db, head)
            if epoch != head['epoch'] or head['frozen']:
                raise Conflict('更新権を再確認してください。')
            db.execute('UPDATE head SET epoch=epoch+1, frozen=1')
            db.execute("UPDATE operations SET state='aborted' WHERE state='pending'")
            return head['seq']

    def activate(self, epoch, owner, verified_seq):
        # Local operator only. No remote activation route.
        with self.transaction() as (db, head):
            self._history(db, head)
            if (not head['frozen'] or epoch != head['epoch'] or head['seq'] != verified_seq
                    or owner == head['owner']):
                raise Conflict('復元先と確定番号を確認してください。')
            db.execute('UPDATE head SET owner=?, frozen=0', (owner,))

    def cancel_pending(self, operation, attempt):
        """Local operator intervention after checking that the job is stopped."""
        with self.transaction() as (db, _):
            if db.execute("""UPDATE operations SET state='aborted'
                             WHERE op=? AND attempt=? AND state='pending'""",
                          (operation,attempt)).rowcount != 1:
                raise Conflict('未確定の処理を確認してください。')

    def authorize(self, device, actor):
        key = secrets.token_urlsafe(32)
        self.access[checksum(key.encode())] = (device, actor)
        return key

    def revoke(self, key):
        self.access.pop(checksum(key.encode()), None)

    def _identity(self, key):
        identity = self.access.get(checksum(key.encode()))
        if identity is None:
            raise PermissionError
        return identity

    @contextmanager
    def finishing_run(self, key, operation):
        """The board holds its writer lock while committing a completed guest.
        Pin this exception to the local result handler, never an HTTP action name.
        The previous-sequence check still fences every late pending commit.
        """
        self.finishing = (checksum(key.encode()), operation['id'], checksum(encode(operation['request'])))
        try:
            yield
        finally:
            self.finishing = None

    def command(self, key, action, body):
        device, actor = self._identity(key)
        op = body['id']
        if not re.fullmatch('[a-zA-Z0-9_-]{1,80}',op):
            raise ValueError('操作IDを確認してください。')
        request = None if action == 'lookup' else checksum(encode(body['request']))
        with self.transaction() as (db, head):
            self._identity(key)
            row = db.execute('SELECT * FROM operations WHERE op=?',(op,)).fetchone()
            if row:
                if row['actor'] != actor:
                    raise PermissionError
                if action != 'lookup' and row['request'] != request:
                    raise Conflict('同じ操作IDで内容が変わっています。')
            # Validate in this transaction, including when returning an earlier receipt.
            manifest, files = self._history(db, head)
            if row and row['state'] == 'committed':
                return json.loads(row['result'])
            if action == 'lookup':
                return dict(state=row['state'],attempt=row['attempt']) if row else dict(state='unknown')
            if action == 'status':
                return dict(state=row['state'] if row else 'unknown')
            if (head['frozen'] or device != head['owner'] or body['epoch'] != head['epoch']
                    or body['previous'] != head['seq']):
                raise Conflict('更新権または確定番号が変わりました。')
            if action == 'begin':
                finishing = self.finishing == (checksum(key.encode()), op, request)
                if not finishing and db.execute("SELECT 1 FROM operations WHERE state='pending'").fetchone():
                    return dict(state='pending')
                attempt = row['attempt']+1 if row else 1
                db.execute("INSERT OR REPLACE INTO operations VALUES(?,?,?,?,?,?,'pending',NULL)",
                           (op,actor,request,attempt,head['epoch'],head['seq']))
                return dict(state='reserved',attempt=attempt)
            if (not row or row['state'] != 'pending' or row['attempt'] != body['attempt']
                    or row['epoch'] != head['epoch'] or row['previous'] != head['seq']):
                raise Conflict('処理権がありません。')
            if action == 'base':
                return dict(state='base', manifest=manifest,
                            files={n:base64.b64encode(v).decode() for n,v in files.items()})
            if action == 'abort':
                db.execute("UPDATE operations SET state='aborted' WHERE op=?",(op,))
                return dict(state='aborted')
            if action != 'commit':
                raise ValueError('操作が不正です。')
            result = self._commit(db, head, row, body, manifest['files'] if manifest else {})
        # Reopen after commit before reporting success.
        manifest, _ = self.read(result['seq'])
        if manifest['operation'] != op:
            raise Conflict('確定結果が一致しません。')
        return result

    def _commit(self, db, head, row, body, before):
        manifest = body['manifest']
        if manifest['generation'] != '00000001' or manifest['trigger'] != 'update':
            raise ValueError('転送用の一式が必要です。')
        if manifest['environment'] != self.environment:
            raise Conflict('環境が一致しません。')
        files = {name:base64.b64decode(data,validate=True) for name,data in body['files'].items()}
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            materialize(Path(tmp)/'00000001', manifest, files)
        previous = head['seq']
        seq = previous+1
        after = manifest['files']
        delta = {name:[before.get(name,{}).get('sha256'),after.get(name,{}).get('sha256')]
                 for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
        manifest.update(generation=f'{seq:08d}', previous=previous, epoch=head['epoch'],
                        owner=head['owner'], project=self.project, operation=row['op'],
                        actor=row['actor'], request=row['request'], attempt=row['attempt'],
                        committed_at=snapshots.now())
        for name,data in files.items():
            digest = after[name]['sha256']
            db.execute('INSERT OR IGNORE INTO objects VALUES(?,?)',(digest,data))
            if db.execute('SELECT content FROM objects WHERE digest=?',(digest,)).fetchone()[0] != data:
                raise Conflict('既存の保管内容と一致しません。')
        record, changes = encode(manifest), encode(delta)
        db.execute('INSERT INTO generations VALUES(?,?,?,?)',(seq,record,changes,checksum(record+changes)))
        result = self._receipt(seq, manifest)
        db.execute('UPDATE head SET seq=?',(seq,))
        db.execute("UPDATE operations SET state='committed',result=? WHERE op=?",
                   (encode(result),row['op']))
        return result

    @staticmethod
    def _record(db, seq):
        row = db.execute('SELECT manifest,delta,digest FROM generations WHERE seq=?',(seq,)).fetchone()
        if not row or checksum(row[0]+row[1]) != row[2]:
            raise Conflict('世代記録が欠落または破損しています。')
        return json.loads(row[0]),json.loads(row[1])

    @staticmethod
    def _receipt(seq, manifest):
        return dict(state='committed', seq=seq, version=manifest['version'], operation=manifest['operation'])

    def _history(self, db, head, requested=None):
        """Replay the full chain and bind every receipt to its own generation.
        Return the requested view only after checking the actual end of the ledger.
        """
        end = head['seq']
        count, latest = db.execute('SELECT count(*),coalesce(max(seq),0) FROM generations').fetchone()
        committed = db.execute("SELECT count(*) FROM operations WHERE state='committed'").fetchone()[0]
        if count != end or latest != end or committed != end:
            raise Conflict('最新確定番号・世代数・確定操作数が一致しません。')
        if requested is None:
            requested = end
        elif not 1 <= requested <= end:
            raise Conflict('確定世代がありません。')

        selected = None, {}
        files = {}
        hashes = {}
        for seq in range(1, end+1):
            manifest, delta = self._record(db, seq)
            if (manifest['previous'] != seq-1 or manifest['generation'] != f'{seq:08d}'
                    or manifest['environment'] != head['environment'] or manifest['project'] != head['project']):
                raise Conflict('世代の対象または更新順序が一致しません。')
            op = db.execute("SELECT * FROM operations WHERE op=? AND state='committed'",
                            (manifest['operation'],)).fetchone()
            if (not op or any(op[k] != manifest[k] for k in ('actor','request','epoch','attempt','previous'))
                    or op['result'] != encode(self._receipt(seq, manifest))):
                raise Conflict('確定操作と世代の記録が一致しません。')

            for name, (old, new) in delta.items():
                if hashes.get(name) != old:
                    raise Conflict('変更前の内容が一致しません。')
                if new is None:
                    del files[name]
                    del hashes[name]
                else:
                    row = db.execute('SELECT content FROM objects WHERE digest=?',(new,)).fetchone()
                    if not row or checksum(row[0]) != new:
                        raise Conflict('変更後の内容が一致しません。')
                    files[name] = row[0]
                    hashes[name] = new
            if hashes != {n:v['sha256'] for n,v in manifest['files'].items()}:
                raise Conflict('復元結果と完全版が一致しません。')
            if seq == requested:
                selected = manifest, files.copy()
        return selected

    def read(self, seq):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN')
            return self._history(db, db.execute('SELECT * FROM head').fetchone(), seq)

    def restore(self, destination):
        """Offline replay of all committed changes into a new lab directory."""
        with self.transaction() as (db, head):
            manifest, files = self._history(db, head)
            if manifest is None:
                raise Conflict('確定世代がありません。')
            target = Path(destination).resolve()
            if target.exists():
                raise Conflict('新規の復元先を指定してください。')
            with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
                stage = Path(tmp)/manifest['generation']
                materialize(stage,manifest,files)
                stage.rename(target)
            return head['seq']


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        try:
            auth = self.headers.get('Authorization','')
            if not auth.startswith('Bearer '):
                raise PermissionError
            key = auth[7:]
            self.server.vault._identity(key)
            size = int(self.headers.get('Content-Length','0'))
            if not 0 < size <= 64*1024*1024:
                self.send_error(413)
                return
            body = json.loads(self.rfile.read(size))
            action = self.path.removeprefix('/')
            result = self.server.vault.command(key,action,body)
        except PermissionError:
            self.send_error(403)
            return
        except Conflict:
            self.send_error(409)
            return
        except (ValueError, KeyError, TypeError):
            self.send_error(400)
            return
        except (OSError, sqlite3.Error):
            self.send_error(503)
            return
        data = encode(result)
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@contextmanager
def serve(vault, port=0):
    with ThreadingHTTPServer(('127.0.0.1',port),Handler) as server:
        server.vault = vault
        worker = Thread(target=server.serve_forever,kwargs={'poll_interval':0.05},daemon=True)
        worker.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            worker.join()


class Client:
    def __init__(self, port, key, epoch):
        self.port, self.key, self.epoch = port, key, epoch

    def send(self, action, body):
        with closing(HTTPConnection('127.0.0.1', self.port, timeout=15)) as http:
            try:
                http.request('POST','/'+action,encode(dict(body,epoch=self.epoch)),
                             {'Authorization':'Bearer '+self.key,'Content-Type':'application/json'})
                response = http.getresponse()
                data = response.read()
            except (OSError, HTTPException):
                return dict(state='checking')
        if response.status == 403:
            raise PermissionError
        if response.status == 409:
            raise Conflict('操作内容または更新権・確定番号を再確認してください。')
        if response.status == 503:
            return dict(state='checking')
        if response.status != 200:
            raise ValueError('保管要求を確認してください。')
        return json.loads(data)

    def apply(self, operation, mutate, seed=None, *, private_vm=False):
        """Run a trusted lab change only on a private copy of the committed state."""
        reservation = self.send('begin',operation)
        if reservation['state'] != 'reserved':
            return reservation
        ticket = dict(operation,attempt=reservation['attempt'])
        with tempfile.TemporaryDirectory() as tmp:
            if operation['previous']:
                base = self.send('base',ticket)
                if base['state'] != 'base':
                    return base
                manifest = base['manifest']
                files = {n:base64.b64decode(v,validate=True) for n,v in base['files'].items()}
            else:
                # Bootstrap only from a verified 14.1 generation.
                manifest = snapshots.verify(seed)
                files = {n:(seed/n).read_bytes() for n in manifest['files']}
            folder = Path(tmp).resolve()/manifest['generation']
            materialize(folder,manifest,files)
            (folder/snapshots.MANIFEST).unlink()
            version = manifest['version']
            try:
                mutate(folder)
                names = [p.relative_to(folder).as_posix() for p in folder.rglob('*')
                         if p.is_file() and p.relative_to(folder).as_posix() not in snapshots.DATABASES]
                if private_vm:
                    return self._checkpoint(ticket, folder, names, manifest)
                plan = snapshots.plan(folder,names,manifest['environment'],version)
                return self.save(ticket,folder,plan)
            except (ValueError, PermissionError):
                # Aborting only a matching pending attempt cannot undo a committed update.
                self.send('abort',ticket)
                raise

    def _checkpoint(self, ticket, folder, names, base):
        # Only for a detached WBS copy with all connections closed. Busy flags
        # describe work in another process, never writers to this directory.
        # Keep the operator's 14.1 live-backup quiescence gate intact.
        start = snapshots.now()
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp).resolve()
            for name in snapshots.DATABASES:
                snapshots.copy_db(folder/name,stage/name)
            files = {n:(stage/n).read_bytes() for n in snapshots.DATABASES}
            plan = snapshots.inputs(folder,names,base['environment'],base['version'])
            for name in names:
                files[name] = (folder/name).read_bytes()
                if checksum(files[name]) != plan['inputs'][name]:
                    raise ValueError('保管対象が変化しました。')
            for name in snapshots.DATABASES:
                if snapshots.database_digest(stage/name) != plan['inputs'][name]:
                    raise ValueError('作業用DBの複製が一致しません。')
            manifest = dict(plan, format=1, generation='00000001', trigger='update',
                            frozen_at=start, checked_at=snapshots.now(), summary=snapshots.summary(stage),
                            files={n:dict(size=len(v),sha256=checksum(v)) for n,v in files.items()})
            return self.send('commit',dict(ticket,manifest=manifest,
                             files={n:base64.b64encode(v).decode() for n,v in files.items()}))

    def save(self, operation, source, plan):
        with tempfile.TemporaryDirectory() as tmp:
            store = Path(tmp).resolve()/'transfer'
            manifest = snapshots.backup(source,store,plan,'end')
            manifest['trigger'] = 'update'
            folder = store/manifest['generation']
            files = {name:base64.b64encode((folder/name).read_bytes()).decode()
                     for name in manifest['files']}
            return self.send('commit',dict(operation,manifest=manifest,files=files))
