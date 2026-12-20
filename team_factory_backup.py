"""14.1: operator-triggered, verified snapshots of the factory comparison lab."""
import argparse
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile

import team_acceptance
from team_vm import BUSY
from team_vm_queue import WAITING, fingerprint

WBS = 'shared-wbs.sqlite3'
SPECS = 'sandbox-specs.sqlite3'
DATABASES = (WBS, SPECS)
TRIGGERS = ('start', 'end', 'before-version')
MANIFEST = 'manifest.json'


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def connect(path, mode):
    return sqlite3.connect(path.as_uri() + '?mode=' + mode, uri=True, timeout=5)


@contextmanager
def freeze(source):
    # Keep both reservations until publication. Separate readers avoid backing
    # up from a connection that itself has an open write transaction.
    with ExitStack() as stack:
        for name in DATABASES:
            db = stack.enter_context(closing(connect(source/name, 'rw')))
            db.execute('BEGIN IMMEDIATE')
            if name == WBS:
                states = {r[0] for r in db.execute('SELECT DISTINCT state FROM vm_bindings')}
                queue = {r[0] for r in db.execute('SELECT DISTINCT state FROM vm_queue')}
                if states.intersection(BUSY.values()) or queue.intersection((*WAITING, 'running', 'recover')):
                    raise ValueError('実行中または回収待ちの作業があります。')
        yield


def database_digest(path):
    # A SQLite backup may change the file header. Compare the logical content
    # before publication and keep a separate byte digest for later verification.
    h = hashlib.sha256()
    with closing(connect(path, 'ro')) as db:
        for statement in db.iterdump():
            h.update(statement.encode('utf8'))
            h.update(b'\n')
    return h.hexdigest()


def inventory(source, names):
    names = tuple(names)
    # Only enumerate the dedicated submission tree. Unlisted files are never copied.
    submissions = source/'submission'
    if submissions.exists():
        if submissions.resolve() != submissions or not submissions.is_dir():
            raise ValueError('必須提出物の保管場所を確認してください。')
        required = {p.relative_to(source).as_posix() for p in submissions.rglob('*') if p.is_file()}
        if required.difference(names):
            raise ValueError('必須提出物の指定漏れがあります。')
    result = {}
    for name in names:
        path = source/name
        if (not re.fullmatch(r'(?:submission|evidence|runtime)/(?:[\w.-]+/)*[\w.-]+|ael-trace\.json', name)
                or name != path.relative_to(source).as_posix() or '..' in Path(name).parts
                or path.resolve() != path or not path.is_file()):
            raise ValueError('指定ファイルが対象外または欠落しています。')
        result[name] = digest(path)
    return result


def inputs(source, names, environment, version):
    if not all(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', v) for v in (environment, version)):
        raise ValueError('環境番号と実行版を確認してください。')
    hashes = inventory(source, names)
    for name in DATABASES:
        hashes[name] = database_digest(source/name)
    return dict(environment=environment, version=version, inputs=hashes)


def plan(source, names, environment, version):
    with freeze(source):
        return inputs(source, names, environment, version)


def copy_db(source, dest):
    with closing(connect(source, 'ro')) as db, closing(sqlite3.connect(dest)) as out:
        db.backup(out)
        out.execute('PRAGMA journal_mode=DELETE')


def check_release(db, registry, project, active, latest):
    if active == 0:
        if latest or db.execute('SELECT 1 FROM integration_versions WHERE project=?', (project,)).fetchone():
            raise ValueError('判断履歴に対応する有効な統合版がありません。')
        return
    release = db.execute('SELECT scenario FROM integration_versions WHERE project=? AND version=?',
                         (project, active)).fetchone()
    if not release:
        raise ValueError('有効な統合版の実体がありません。')
    specs = json.loads(release['scenario']).get('specs', [])
    # A decision is tied to its activation. A later rollback may legitimately
    # reuse the version number but must not inherit the former receipt.
    activation = db.execute("""SELECT max(seq) FROM integration_events
        WHERE project=? AND active=? AND outcome IN ('合格','復元')""", (project, active)).fetchone()[0]
    if activation is None:
        raise ValueError('有効な統合版の切替記録がありません。')
    if latest and latest['version'] == active:
        snapshot = json.loads(latest['snapshot'])
        if snapshot['version'] != active or snapshot['evidence'] != latest['evidence']:
            raise ValueError('受領履歴と審査時の記録が一致しません。')
        if snapshot['seq'] == activation and latest['action'] in ('review_release', 'accept_release'):
            policy = dict(specs=[s.partition('@')[0] for s in specs],
                          reviewer=snapshot['reviewer'], recipient=snapshot['recipient'])
            evidence = team_acceptance.inspect_release(db, registry, project, policy, {'active': active})
            if evidence['problems'] or fingerprint(evidence) != latest['evidence']:
                raise ValueError('仕様DBと審査・受領時の証跡が一致しません。')
            return
    for spec in specs:
        if not team_acceptance.criteria(registry, spec):
            raise ValueError('有効な統合版の仕様承認または試験証跡がありません。')


def summary(folder):
    counts = {}
    versions = []
    schema = {}
    for name in DATABASES:
        with closing(connect(folder/name, 'ro')) as db:
            if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)] or db.execute(
                    'PRAGMA foreign_key_check').fetchone():
                raise ValueError(name + ' の整合性エラー')
            schema[name] = db.execute('PRAGMA user_version').fetchone()[0]
            tables = [r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            counts[name] = {t: db.execute('SELECT count(*) FROM "' + t.replace('"', '""') + '"').fetchone()[0]
                            for t in sorted(tables)}
            if name == SPECS:
                for table in ('approvals', 'reviews'):
                    if table not in tables:
                        raise ValueError('仕様管理DBの形式が異なります。')
                continue
            db.row_factory = sqlite3.Row
            for bundle, checksum, run, report in db.execute("""SELECT v.bundle,v.digest,v.run,r.report
                    FROM integration_versions v LEFT JOIN vm_reports r
                    ON v.project=r.project AND v.run=r.run_id AND v.actor=r.owner"""):
                evidence = json.loads(report) if report else {}
                if (fingerprint(json.loads(bundle)) != checksum or evidence.get('input_sha256') != checksum
                        or evidence.get('run_id') != run):
                    raise ValueError('保存済み提出物と実行証跡が一致しません。')
            if db.execute("""SELECT project FROM integration_versions
                             EXCEPT SELECT project FROM integration_events""").fetchone():
                raise ValueError('統合版の切替履歴がありません。')
            with closing(connect(folder/SPECS, 'ro')) as registry:
                for project, active in db.execute("""SELECT project,active FROM integration_events e
                        WHERE seq=(SELECT max(seq) FROM integration_events WHERE project=e.project)
                        ORDER BY project"""):
                    latest = db.execute("""SELECT version,action,evidence,snapshot FROM release_decisions
                        WHERE project=? ORDER BY id DESC LIMIT 1""", (project,)).fetchone()
                    check_release(db, registry, project, active, latest)
                    versions.append(dict(project_sha256=hashlib.sha256(project.encode()).hexdigest(),
                                         active=active, last_decision=list(latest[:2]) if latest else None))
            approved = db.execute("""SELECT count(*) FROM revisions r WHERE state='approved' AND
                revision=(SELECT max(revision) FROM revisions WHERE project=r.project AND item=r.item)""").fetchone()[0]
    return dict(counts=counts, versions=versions, approved=approved, schema=schema)


def inspect_copy(folder):
    manifest = json.loads((folder/MANIFEST).read_text(encoding='utf8'))
    files = manifest['files']
    if (manifest['format'] != 1 or folder.name != manifest['generation']
            or set(files) != set(manifest['inputs']) or not set(DATABASES) <= set(files)):
        raise ValueError('世代または対象一覧が一致しません。')
    actual = {p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()}
    if actual != set(files) | {MANIFEST}:
        raise ValueError('不足または余分なファイルがあります。')
    for name, entry in files.items():
        path = folder/name
        if (path.resolve() != path or path.stat().st_size != entry['size'] or digest(path) != entry['sha256']):
            raise ValueError('世代内のファイルが一致しません。')
    if summary(folder) != manifest['summary']:
        raise ValueError('件数または版が一致しません。')
    return manifest


def verify(folder):
    if folder.parent.name.startswith('.pending-') or not re.fullmatch(r'[0-9]{8}', folder.name):
        raise ValueError('確定済み世代を指定してください。')
    return inspect_copy(folder)


def backup(source, store, expected, trigger):
    if trigger not in TRIGGERS or source == store or source in store.parents:
        raise ValueError('退避契機と別領域の保存先を確認してください。')
    names = sorted(set(expected['inputs']) - set(DATABASES))
    with freeze(source):
        start = now()
        current = inputs(source, names, expected['environment'], expected['version'])
        hashes = current['inputs']
        if current != expected:
            raise ValueError('退避対象が変更されています。対象版を再確認してください。')
        store.mkdir(parents=True, exist_ok=True)
        generations = sorted(p for p in store.iterdir() if re.fullmatch(r'[0-9]{8}', p.name))
        if generations and verify(generations[-1])['environment'] != expected['environment']:
            raise ValueError('異なる対象環境の保管先です。')
        number = int(generations[-1].name) + 1 if generations else 1
        generation = f'{number:08d}'
        with tempfile.TemporaryDirectory(dir=store, prefix='.pending-') as tmp:
            stage = Path(tmp)/generation
            stage.mkdir()
            for name in DATABASES:
                copy_db(source/name, stage/name)
            for name in names:
                dest = stage/name
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source/name, dest)
                if digest(dest) != hashes[name]:
                    raise ValueError('複製中に対象ファイルが変更されました。')
            for name in DATABASES:
                if database_digest(stage/name) != hashes[name]:
                    raise ValueError(name + ' の複製元と内容が一致しません。')
            files = {n:dict(size=(stage/n).stat().st_size,sha256=digest(stage/n)) for n in hashes}
            metadata = summary(stage)
            if inventory(source,names) != {n:hashes[n] for n in names}:
                raise ValueError('対象の再照合に失敗しました。')
            manifest = dict(expected, format=1, generation=generation, trigger=trigger,
                            frozen_at=start, checked_at=now(), files=files, summary=metadata)
            (stage/MANIFEST).write_text(json.dumps(manifest,indent=2,sort_keys=True),encoding='utf8')
            inspect_copy(stage)
            stage.rename(store/generation)
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    create = sub.add_parser('plan')
    create.add_argument('source',type=Path)
    create.add_argument('environment')
    create.add_argument('version')
    create.add_argument('output',type=Path)
    create.add_argument('files',nargs='*')
    save = sub.add_parser('backup')
    save.add_argument('source',type=Path)
    save.add_argument('store',type=Path)
    save.add_argument('plan',type=Path)
    save.add_argument('trigger',choices=TRIGGERS)
    sub.add_parser('verify').add_argument('folder',type=Path)
    args = parser.parse_args()
    if args.action == 'plan':
        result = plan(args.source.resolve(),args.files,args.environment,args.version)
        with args.output.open('x',encoding='utf8') as f:
            json.dump(result,f,indent=2,sort_keys=True)
        print('対象一覧を作成しました。',len(result['inputs']))
        return
    if args.action == 'backup':
        result = backup(args.source.resolve(),args.store.resolve(),
                        json.loads(args.plan.read_text(encoding='utf8')),args.trigger)
    else:
        result = verify(args.folder.resolve())
    print('検証済み', result['generation'], result['trigger'], len(result['files']))
    if args.action == 'backup':
        print('静止開始', result['frozen_at'], '解除確認', now())


if __name__ == '__main__':
    try:
        main()
    except (OSError, sqlite3.Error, ValueError) as exc:
        # Do not print paths or database contents in the operator log.
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        raise SystemExit('処理中止　' + reason) from None
