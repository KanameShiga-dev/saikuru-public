"""14.4 Read-only backup inspection and a separate retention decision ledger."""
import argparse
from contextlib import closing
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import socket
import os
import sqlite3
import subprocess

import team_factory_backup as backup
from team_attachments import screen_sensitive


def account():
    output = subprocess.check_output([str(Path(os.environ['SystemRoot'])/'System32'/'whoami.exe'),'/user','/fo','csv','/nh'])
    return next(csv.reader([output.decode(errors='replace')]))[1]


def approved_root(policy):
    text = policy['share']
    if not re.fullmatch(r'\\\\[A-Za-z0-9.-]+\\[^\\]+(?:\\[^\\]+)*', text):
        raise ValueError('独立した共有先が必要です。')
    host = text.split(chr(92))[2].lower().rstrip('.')
    if not host or any(part in ('.','..') for part in text.split(chr(92))[3:]):
        raise ValueError('保管先の識別番号と場所を確認してください。')
    if host in ('localhost',socket.gethostname().lower(),socket.getfqdn().lower()) or host.startswith('127.'):
        raise ValueError('元端末は指定できません。')
    return Path(text).resolve(strict=True)


def instant(value):
    t = datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise ValueError('時差を含む確定日時を指定してください。')
    return t.astimezone(timezone.utc)


def run(policy, action, generation=None, *, confirmed=None, decision=None, reason=None):
    actor = account()
    if not isinstance(policy['operators'],list) or not actor:
        raise PermissionError('台帳の利用者設定を確認してください。')
    if actor!=policy['manager'] and (actor not in policy['operators'] or action=='decide'):
        raise PermissionError('台帳の操作権限がありません。')
    if policy.get('approved') is not True or not all(
            isinstance(policy.get(k),str) and policy[k].strip()
            for k in ('store','environment','approval','independence','encryption','access')):
        raise ValueError('保管先の承認と証跡が必要です。')
    root = approved_root(policy)
    scope = (policy['store'],policy['environment'])
    now = instant(backup.now())
    if action!='list' and not re.fullmatch('[0-9]{8}',generation or ''):
        raise ValueError('8桁の世代番号が必要です。')
    path = root/'retention.sqlite3'
    if path.is_symlink():
        raise ValueError('台帳の場所を確認してください。')
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        db.executescript("""
        CREATE TABLE IF NOT EXISTS records(
          kind TEXT, generation TEXT, confirmed TEXT, due TEXT, hashes TEXT,
          actor TEXT, registered TEXT, evidence TEXT, PRIMARY KEY(kind,generation));
        CREATE TABLE IF NOT EXISTS decisions(
          number INTEGER PRIMARY KEY, kind TEXT,generation TEXT,actor TEXT,
          decided TEXT, decision TEXT, reason TEXT);
        CREATE TABLE IF NOT EXISTS location(id INTEGER PRIMARY KEY, store TEXT, environment TEXT);
        """)
        db.execute('BEGIN IMMEDIATE')
        db.execute('INSERT OR IGNORE INTO location VALUES(1,?,?)',scope)
        if tuple(db.execute('SELECT store,environment FROM location WHERE id=1').fetchone())!=scope:
            raise ValueError('保管先番号または環境が一致しません。')
        if action in ('recovery','drill'):
            folder = root/generation
            if action=='recovery':
                if folder.resolve()!=folder:
                    raise ValueError('世代の場所を確認してください。')
                meta = backup.verify(folder)
                if meta['environment']!=scope[1]:
                    raise ValueError('対象環境が異なります。')
                start = instant(meta['checked_at'])
                hashes = sorted({v['sha256'] for v in meta['files'].values()})
                days = 30
            else:
                record = root/'drills'/(generation+'.json')
                if record.resolve()!=record or not confirmed:
                    raise ValueError('確定した訓練記録と確定日時が必要です。')
                start = instant(confirmed)
                hashes = [backup.digest(record)]
                days = 90
            if start>now:
                raise ValueError('未来の確定日時です。')
            evidence = {k:policy[k] for k in ('approval','independence','encryption','access')}
            db.execute('INSERT INTO records VALUES(?,?,?,?,?,?,?,?)',
                       (action,generation,start.isoformat(),(start+timedelta(days=days)).isoformat(),
                        json.dumps(hashes),actor,now.isoformat(),json.dumps(evidence)))
        elif action=='decide':
            kind=decision[0]
            status=decision[1]
            target=db.execute('SELECT due FROM records WHERE kind=? AND generation=?',(kind,generation)).fetchone()
            if not target or instant(target[0])>now or status not in ('保全継続','処理待ち') or not reason or not reason.strip():
                raise ValueError('期限到来後に保全判断と理由を記録してください。')
            screen_sensitive('reason',reason)
            db.execute('INSERT INTO decisions VALUES(NULL,?,?,?,?,?,?)',
                       (kind,generation,actor,now.isoformat(),status,reason))
        elif action!='list':
            raise ValueError('未対応の操作です。')
        records=[dict(r) for r in db.execute('SELECT * FROM records ORDER BY due')]
        refs={}
        for r in records:
            r['hashes']=json.loads(r['hashes'])
            r['id']=r['kind']+'/'+r['generation']
            for digest in r['hashes']:
                refs.setdefault(digest,set()).add(r['id'])
        for r in records:
            r['related']=sorted(set().union(*(refs[h] for h in r.pop('hashes')))-{r['id']})
            r['due_now']=now>=instant(r['due'])
            r['history']=[dict(d) for d in db.execute(
                'SELECT * FROM decisions WHERE kind=? AND generation=? ORDER BY number',
                (r['kind'],r['generation']))]
        return dict(store=scope[0],environment=scope[1],records=records)


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='action',required=True)
    sub.add_parser('list')
    for action in ('recovery','drill','decide'):
        cmd=sub.add_parser(action)
        cmd.add_argument('generation')
        if action=='drill':
            cmd.add_argument('confirmed')
        if action=='decide':
            cmd.add_argument('decision',nargs=2,metavar=('区分','判断'))
            cmd.add_argument('reason')
    args=vars(parser.parse_args())
    config=Path(__file__).parent/'data'/'retention-policy.json'
    try:
        result=run(json.loads(config.read_text(encoding='utf-8-sig')),**args)
    except (OSError,sqlite3.Error,KeyError,ValueError,subprocess.CalledProcessError) as exc:
        raise SystemExit('処理を保留しました。設定・権限・世代・登録済み番号を確認してください。') from None
    print(json.dumps(result,ensure_ascii=False,indent=2))
