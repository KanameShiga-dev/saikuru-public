"""Separate, operator-provisioned stores for the comparison lab only."""
from contextlib import closing
from pathlib import Path
import hashlib
import json
import os
import sqlite3
import time

from team_attachments import screen_sensitive
from team_factory_vault import Conflict


class Unavailable(Conflict):
    """The designated store did not confirm a valid copy."""


def provision(path):
    path = Path(path)
    with path.open('xb'):
        pass
    with closing(sqlite3.connect(path)) as db:
        db.execute("""CREATE TABLE drafts(
            id INTEGER PRIMARY KEY, scope TEXT, version INTEGER, content TEXT,
            saved INTEGER, digest TEXT, UNIQUE(scope,version))""")


def configured():
    stores = {}
    for name in ('primary', 'alternate'):
        value = os.getenv('SAIKURU_DRAFT_' + name.upper())
        if value:
            target = Path(value)
            if not target.is_absolute() or not target.drive.startswith(chr(92)*2):
                raise ValueError('承認済みの独立共有先を指定してください。')
            stores[name] = target
    if 'alternate' in stores and (not stores.get('primary') or stores['primary']==stores['alternate']):
        raise ValueError('自動保全先と代替先を分けてください。')
    return stores


def digest(scope, version, content, saved):
    raw = json.dumps([scope,version,content,saved],ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def read(path, scope):
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
        rows = db.execute('SELECT version,content,saved,digest FROM drafts WHERE scope=? ORDER BY id DESC',(scope,)).fetchall()
    result = []
    for version, content, saved, signature in rows:
        if digest(scope,version,content,saved) != signature:
            raise Unavailable('下書きの照合に失敗しました。')
        result.append(dict(version=version,values=json.loads(content),saved=saved,digest=signature))
    return result


def request(board, actor, items, body):
    item = body.get('item')
    row = next((r for r in items if r['item']==item and r['owner']==actor),None)
    store = body.get('store','primary')
    if not row or store not in board.drafts:
        raise PermissionError('下書きの担当または保全先を確認してください。')
    path = board.drafts[store]
    scope = json.dumps([board.vault.environment,board.project,actor,item])
    try:
        with board.vault.transaction() as (_,head):
            if head['seq'] != board.sequence:
                raise Conflict('最新の作業を再読込してください。')
            if body['action']=='draft_list':
                return dict(rows=read(path,scope))
            if board.closed or board.stalled or head['frozen'] or head['epoch']!=board.epoch or head['owner']!='board':
                raise Conflict('更新権を確認できません。')
            version = body.get('version')
            if type(version)!=int or version!=row['revision']:
                raise Conflict('作業版が変わりました。')
            values = body.get('values')
            if not isinstance(values,dict) or set(values)!={'proposal','extra','editor'}:
                raise ValueError('下書きの入力欄を確認してください。')
            for field,value in values.items():
                if not isinstance(value,str) or len(value.encode())>48000:
                    raise ValueError('各入力欄は48,000バイト以内です。')
                screen_sensitive(field,value)
            content = json.dumps(values,ensure_ascii=False,sort_keys=True)
            saved = int(time.time()*1000)
            signature = digest(scope,version,content,saved)
            with closing(sqlite3.connect(path.as_uri()+'?mode=rw',uri=True)) as db, db:
                db.execute('BEGIN IMMEDIATE')
                old = db.execute('SELECT digest FROM drafts WHERE scope=? AND version=?',(scope,version)).fetchone()
                if (old[0] if old else None)!=body.get('previous'):
                    raise Conflict('別画面の控えを再確認してください。')
                db.execute('INSERT OR REPLACE INTO drafts(scope,version,content,saved,digest) VALUES(?,?,?,?,?)',
                           (scope,version,content,saved,signature))
            found = read(path,scope)
            if not found or found[0]['digest']!=signature or found[0]['values']!=values:
                raise Unavailable('下書きの再読込に失敗しました。')
            return found[0]
    except sqlite3.Error as exc:
        raise Unavailable('保全先に接続できません。') from exc
