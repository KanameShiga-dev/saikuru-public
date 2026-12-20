"""VM intent/result checkpoints for the protected shared board.

A stage owns a detached SQLite copy. No operation may dispatch work from it.
"""
from contextlib import closing
from dataclasses import dataclass
import sqlite3
import uuid

import team_vm
import team_vm_queue as queue
from team_factory_vault import Conflict


@dataclass
class Job:
    event: tuple
    previous: str
    files: dict
    quantity: int
    ticket: int | None
    run: str
    op: str = ''
    integration: dict | None = None


class StagedLifecycle(team_vm.Lifecycle):
    def __init__(self, path, pending):
        super().__init__(path, initialize=False)
        self.pending = pending.copy()
        self.direct = None
        self.media = None

    def _dispatch(self):
        # claim() below runs once per checkpoint; dispatch follows confirmation.
        return

    def release_media(self, media):
        self.media = media

    def _perform(self, event, previous, files, quantity, ticket=None, run=None):
        self.direct = Job(event,previous,files,quantity,None,uuid.uuid4().hex)
        return {'deferred':True}

    def claim(self, op, data):
        jobs = []
        if self.direct:
            self.direct.op = op
            if data['action'] == 'integrate':
                self.direct.integration = data
            jobs.append(self.direct)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('BEGIN IMMEDIATE')
            selected, waiting = queue.claim(db,team_vm.BUSY)
            for ticket in selected:
                run = db.execute('SELECT run_id FROM vm_queue WHERE ticket=?',(ticket,)).fetchone()[0]
                jobs.append(Job(*self.pending.pop(ticket),ticket,run,op))
            for ticket in self.pending.keys() - waiting:
                del self.pending[ticket]
            if jobs:
                db.execute("""CREATE TABLE IF NOT EXISTS vault_runs (
                    run TEXT PRIMARY KEY, op TEXT, ticket INTEGER, machine TEXT, operation TEXT,
                    project TEXT, item TEXT, revision INTEGER, actor TEXT, input_hash TEXT,
                    state TEXT, result_op TEXT)""")
                for job in jobs:
                    project,item,revision,actor,machine,operation = job.event
                    db.execute("""INSERT INTO vault_runs VALUES (?,?,?,?,?,?,?,?,?,?,'running',NULL)""",
                               (job.run,op,job.ticket,machine,operation,project,item,revision,actor,
                                queue.fingerprint(job.files)))
        return jobs

    def finish(self, job, outcome, result_op):
        state, report, issue = outcome
        with closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute("""SELECT machine,input_hash FROM vault_runs
                WHERE run=? AND op=? AND state='running'""",(job.run,job.op)).fetchone()
            if not row or row != (job.event[4],queue.fingerprint(job.files)):
                raise Conflict('実行記録を照合できません。')
            if report and (report.get('run_id') != job.run or
                           (not report.get('agent',{}).get('cancelled') and report.get('input_sha256') != row[1])):
                raise Conflict('実行番号または入力が一致しません。')
        try:
            response = self.record(job.event,job.previous,job.ticket,job.run,outcome) or {}
        except ValueError as exc:
            # record() persists failure/cancellation before raising for direct operations.
            response = dict(error=str(exc))
        terminal = 'failed' if issue or response.get('error') else 'finished'
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('UPDATE vault_runs SET state=?,result_op=? WHERE run=?',
                       (terminal,result_op,job.run))
        return response


def not_started(path, jobs):
    """Only the process that withheld dispatch can prove the guest never ran."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        for job in jobs:
            machine = job.event[4]
            if db.execute("""UPDATE vault_runs SET state='not_started'
                    WHERE run=? AND op=? AND machine=? AND state='running'""",
                    (job.run,job.op,machine)).rowcount != 1:
                raise Conflict('未実行の記録を照合できません。')
            if job.ticket is not None:
                queue.update(db,job.ticket,'interrupted','開始確認が届かなかったため未実行です。')
            if job.previous == 'none':
                db.execute('DELETE FROM vm_bindings WHERE id=?',(machine,))
            else:
                db.execute('UPDATE vm_bindings SET state=? WHERE id=?',(job.previous,machine))
            db.execute('INSERT INTO vm_events VALUES (?,?,?,?,?,?,?,CURRENT_TIMESTAMP)',
                       (*job.event,'not_started'))


def run_state(path, op):
    with closing(sqlite3.connect(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='vault_runs'").fetchone():
            return None
        return db.execute("SELECT state,result_op FROM vault_runs WHERE op=? AND (ticket IS NULL OR state='not_started')",(op,)).fetchone()


def interrupted(path):
    with closing(sqlite3.connect(path)) as db:
        if db.execute("SELECT 1 FROM vm_queue WHERE state IN ('waiting','ready','conflict','running')").fetchone():
            return True
        return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='vault_runs'").fetchone()
                    and db.execute("SELECT 1 FROM vault_runs WHERE state='running'").fetchone())


def recover(path):
    # Startup only. Existing lifecycle recovery pauses waiting jobs and flags lost workers.
    team_vm.Lifecycle(path).close()
    with closing(sqlite3.connect(path)) as db, db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='vault_runs'").fetchone():
            db.execute("UPDATE vault_runs SET state='interrupted' WHERE state='running'")
