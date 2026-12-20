"""One isolated incident drill per lab. No messaging or resubmission capability."""
from contextlib import closing
import os
import re
import sqlite3
import time

from team_attachments import screen_sensitive
from team_factory_vault import Conflict


class Drill:
    def __init__(self, root, policy):
        self.path = root.parent/'manual-drill.sqlite3'
        self.people = [policy['manager'],policy['approver']]
        self.enabled = self.path.exists() or os.environ.get('SAIKURU_INCIDENT_DRILL')=='1'
        self.active = False
        if self.enabled:
            if self.people[0]==self.people[1]:
                raise ValueError('訓練担当と代行者を分けてください。')
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS events(
                    number INTEGER PRIMARY KEY, kind TEXT, at_ms INTEGER, actor TEXT,
                    version INTEGER, detail TEXT, op TEXT UNIQUE, outcome TEXT)""")
                self.active = bool(db.execute('SELECT 1 FROM events').fetchone())

    def detect(self,board,source):
        if self.enabled and not self.active:
            self.handle(board,self.people[0],dict(action='incident_start',source=source,
                                                detail='自動検知・更新停止'))

    def handle(self, board, actor, body):
        if not self.enabled or actor not in self.people:
            raise PermissionError('訓練担当または代行者が必要です。')
        kind = body['action']
        with closing(sqlite3.connect(self.path.as_uri()+'?mode=rw',uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            events = [dict(r) for r in db.execute('SELECT * FROM events ORDER BY number')]
            now = time.time_ns()//1000000
            owner = next((r['actor'] for r in reversed(events) if r['kind']=='incident_take'),self.people[0])
            if kind=='incident_status':
                return summary(events,owner,self.people,now)
            if kind=='incident_start':
                if events:
                    raise Conflict('すでに停止中です。')
                if body.get('source') not in ('受付異常','保全失敗','手動申告'):
                    raise ValueError('検知区分を選んでください。')
            elif not events:
                raise Conflict('訓練を開始してください。')
            elif kind=='incident_take':
                if actor==owner:
                    raise Conflict('すでに担当中です。')
            elif owner!=actor:
                raise PermissionError('引継ぎ後に操作してください。')
            elif kind not in ('incident_report','incident_note','incident_check'):
                raise ValueError('訓練では模擬報告、下書きと照合だけが可能です。')
            detail = body.get('detail','')
            if not isinstance(detail,str) or not 0<len(detail.strip())<=240:
                raise ValueError('影響・状況を240字以内で入力してください。')
            screen_sensitive('drill',detail)
            op = None
            outcome = '保留'
            if kind=='incident_start':
                detail = body['source']+' ／ '+detail
                outcome = '受付・自動実行・書込停止'
            elif kind=='incident_take':
                detail = owner+' → '+actor+' ／ '+detail
                owner = actor
            elif kind=='incident_report':
                last = next((r for r in reversed(events) if r['kind']==kind),None)
                due = last['at_ms']+900000 if last else events[0]['at_ms']+300000
                outcome = '達成' if now<=due else '未達'
            elif kind=='incident_check':
                op = body.get('operation')
                if not isinstance(op,str) or not re.fullmatch('[0-9a-f]{32}',op):
                    raise ValueError('操作IDを確認してください。')
                if any(r['op']==op for r in events):
                    return summary(events,owner,self.people,now)
                outcome = '要確認'
                try:
                    with board.vault.transaction() as (ledger,head):
                        board.vault._history(ledger,head)
                        record = ledger.execute('SELECT state FROM operations WHERE op=?',(op,)).fetchone()
                        if record and record['state']=='committed':
                            outcome = '確定済み'
                except (Conflict,sqlite3.Error):
                    outcome = '要確認（保管先未確認）'
            db.execute('INSERT INTO events VALUES(NULL,?,?,?,?,?,?,?)',
                       (kind,now,actor,board.sequence,detail,op,outcome))
            events.append(dict(db.execute('SELECT * FROM events ORDER BY number DESC LIMIT 1').fetchone()))
        self.active = True
        return summary(events,owner,self.people,now)


def summary(events,owner,people,now):
    reports = [r for r in events if r['kind']=='incident_report']
    due = None
    if events:
        due = reports[-1]['at_ms']+900000 if reports else events[0]['at_ms']+300000
    return dict(events=events,owner=owner,people=people,now=now,due=due,
                incident=events[0]['at_ms'] if events else None,
                first=reports[0]['outcome'] if reports else '保留',
                follow=[r['outcome'] for r in reports[1:]] or ['保留'])
