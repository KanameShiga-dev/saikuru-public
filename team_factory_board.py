"""Opt-in shared WBS for the single-project comparison lab."""
from contextlib import ExitStack, closing
import copy
import json
import uuid
import sqlite3
import team_integration
from team_factory_incident import Drill
import team_factory_drafts as drafts
import team_factory_vm as vm
from pathlib import Path
import re
import tempfile
import threading

import team_factory_backup as snapshots
from team_factory_vault import Client, Conflict, Vault, checksum, encode, serve
from team_shared_wbs import SharedWBS


def open_board(directory, access, seed=None):
    root = Path(directory)/'factory-vault'
    if seed:
        if (Path(directory)/snapshots.WBS).exists():
            raise ValueError('保管試験には既存の共通WBSを含まない専用の開発データ領域を指定してください。')
        return VaultBoard(root, access, None if seed == 'resume' else Path(seed).resolve())
    if root.exists():
        raise ValueError('保管連携の指定が必要です。通常保存には切り替えません。')
    return SharedWBS(directory, access)


class VaultBoard:
    writes = {'assign','template','submit','approve','cancel','link','add','approve_extra',
              'cancel_extra','handover','calendar_plan','calendar_progress','review_release',
              'return_release','accept_release','rollback','integrate','sandbox','schedule',
              'cancel_schedule','pause_schedule','resume_schedule','recover_schedule','abandon_schedule'}

    def __init__(self, root, access, seed):
        projects = json.loads(access or '{}').get('projects', {})
        if len(projects) != 1:
            raise ValueError('試験用の共通WBSを1案件だけ指定してください。')
        self.project = next(iter(projects))
        self.drafts = drafts.configured()
        self.access = access
        self.lock = threading.RLock()
        self.clients = {}
        self.pending = {}
        self.workers = set()
        self.closed = False
        self.stalled = False
        self.unconfirmed = {}
        self.failed_runs = set()
        self.restarting = False
        self.view = None
        self.sequence = 0
        ledger = (root/'vault.sqlite3').resolve()
        if root.exists() and not ledger.is_file():
            raise Conflict('保管台帳がありません。初回退避からの自動再作成を中止しました。')
        if seed is None:
            if not ledger.is_file():
                raise Conflict('再開する保管台帳がありません。')
            with closing(snapshots.connect(ledger,'ro')) as db:
                head = db.execute('SELECT environment,seq FROM head WHERE id=1').fetchone()
            if not head or not head[1]:
                raise Conflict('確定済みの保管世代がありません。')
            environment = head[0]
        else:
            meta = snapshots.verify(seed)
            environment = meta['environment']
        self.vault = Vault(root, environment, self.project, 'board')
        self.drill = Drill(root,projects[self.project])
        with ExitStack() as stack:
            self.port = stack.enter_context(serve(self.vault))
            with self.vault.transaction() as (_,head):
                seq = head['seq']
                self.epoch = head['epoch']
                if head['frozen'] or head['owner'] != 'board':
                    raise Conflict('保管サービスの更新権を確認してください。')
            if not seq:
                init = dict(id='bootstrap',previous=0,request={'seed':checksum(encode(meta))})
                result = self._client('bootstrap').apply(init,lambda _:None,seed)
                if result['state'] != 'committed':
                    raise Conflict('初期退避の確定を確認できません。')
            # Construct access policy once, away from the published copy. Opening
            # a confirmed view must never run startup recovery on a live worker.
            template = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            self.template = SharedWBS(template,self.access)
            self.runner = self.template.lifecycle
            stack.callback(self.runner.close)
            self._publish()
            if not self.drill.active and vm.interrupted(self.view.path):
                # An interrupted result upload is not evidence that the VM stopped.
                # Allow its owner to check/cancel it; don't start any VM on startup.
                self.stalled = self.restarting = True
                self._recover()
            self.service = stack.pop_all()

    def _recover(self):
        with self.vault.transaction() as (db,head):
            if db.execute("SELECT 1 FROM operations WHERE state='pending'").fetchone():
                return
        operation = dict(id=uuid.uuid4().hex,previous=self.sequence,request={'action':'startup-recovery'})
        result = self._client('bootstrap').apply(operation,lambda f:vm.recover(f/snapshots.WBS),private_vm=True)
        if result['state'] == 'committed':
            self._publish()
            self.stalled = self.restarting = False

    def _client(self, actor):
        if actor not in self.clients:
            key = self.vault.authorize('board',actor)
            self.clients[actor] = Client(self.port,key,self.epoch)
        return self.clients[actor]

    def _publish(self):
        # The live view is always a disposable copy. Never mutate the seed.
        with ExitStack() as stack:
            folder = Path(stack.enter_context(tempfile.TemporaryDirectory()))/'confirmed'
            seq = self.vault.restore(folder)
            view = self._copy(folder)
            if self.view:
                self.cache.close()
            self.view, self.sequence = view, seq
            self.cache = stack.pop_all()

    def _copy(self, folder):
        view = copy.copy(self.template)
        view.path = folder/snapshots.WBS
        view.lifecycle = vm.StagedLifecycle(view.path,self.pending)
        return view

    def close(self):
        with self.lock:
            self.closed = True
            self.cache.close()
            self.service.close()

    def review_page(self, name):
        from team_spec_registry import review_page
        with self.lock:
            return review_page(self.view.path.with_name(snapshots.SPECS),name)

    def request(self, authorization, body):
        with self.lock:
            try:
                result = self._request(authorization, body)
            except drafts.Unavailable:
                self.drill.detect(self,'保全失敗')
                raise
        if isinstance(result, vm.Job):
            return self._execute(result)
        return result

    def _reconcile(self):
        """Resolve lost responses without ever dispatching a delayed VM intent."""
        for op, (client, staged, jobs, result_run) in list(self.unconfirmed.items()):
            status = client.send('lookup',dict(id=op))['state']
            if status not in ('committed','aborted'):
                continue
            if status == 'committed':
                self._publish()
                if jobs:
                    # Retrying a lost correction receipt must not create a second event.
                    correction = dict(id=checksum(encode(['not_started',op]))[:32],previous=self.sequence,
                                      request=dict(action='not_started',intent=op))
                    result = client.apply(correction,lambda f:vm.not_started(f/snapshots.WBS,jobs),
                                          private_vm=True)
                    if result['state'] != 'committed':
                        continue
                    self._publish()
                self.pending = staged.pending
                if result_run:
                    self.failed_runs.discard(result_run)
            del self.unconfirmed[op]
        self.stalled = bool(self.restarting or self.unconfirmed or self.failed_runs)

    def _request(self, auth, body):
        action = body.get('action')
        project = body.get('project')
        if action in ('queue','release_files'):
            result = self.view.request(auth,body)
            if action == 'queue':
                result['vault'] = dict(sequence=self.sequence,stalled=self.stalled)
            return result
        account = self.view.request(auth,dict(project=project,action='list'))
        actor = account['user']
        if isinstance(action,str) and action.startswith('incident_'):
            return self.drill.handle(self,actor,body)
        if self.drill.active:
            account['drill'] = dict(active=True,operator=actor in self.drill.people)
            if action!='list':
                raise Conflict('障害訓練中です。更新と再送は停止しています。')
            account['vault'] = dict(sequence=self.sequence,scope=checksum(encode([self.vault.environment,project,actor])),stalled=True)
            return account
        if action in ('draft_list','draft_save'):
            return drafts.request(self,actor,account['items'],body)
        client = self._client(actor)
        if action == 'list':
            if self.unconfirmed:
                self._reconcile()
                account = self.view.request(auth,dict(project=project,action='list'))
            scope = checksum(encode([self.vault.environment,project,actor]))
            with self.vault.transaction() as (db,head):
                pending = db.execute("SELECT op FROM operations WHERE actor=? AND state='pending'",(actor,)).fetchone()
            if head['seq'] != self.sequence:
                self._publish()
                account = self.view.request(auth,dict(project=project,action='list'))
            if self.drill.enabled:
                account['drill'] = dict(active=False,operator=actor in self.drill.people)
            if self.drafts:
                account['draftStores'] = list(self.drafts)
            account['vault'] = dict(sequence=self.sequence,scope=scope,
                                    pending=pending['op'] if pending else None, stalled=self.stalled)
            return account

        if action == 'sandbox' and body.get('operation') == 'cancel_agent':
            return self.runner.operate(project,actor,account['manager'],body)
        op = body.get('vault_id')
        if not isinstance(op,str) or not re.fullmatch('[0-9a-f]{32}',op):
            raise ValueError('保管用の操作番号が必要です。画面を再読込してください。')
        if action in ('vault_status','vault_cancel'):
            result = client.send('lookup',dict(id=op))
            if action == 'vault_cancel' and result['state'] == 'pending':
                # Board writes are serialized. No handler can still be staging this operation.
                self.vault.cancel_pending(op,result['attempt'])
                result = client.send('lookup',dict(id=op))
                if self.restarting:
                    self._recover()
            if self.unconfirmed:
                self._reconcile()
            if op in self.unconfirmed and result['state']=='committed':
                return dict(vault=dict(state='checking'))
            if result['state']=='committed' and result['seq'] > self.sequence:
                self._publish()
            return dict(vault=self._status(client,op,result))
        if self.stalled or self.closed:
            raise Conflict('保管結果が未確認です。再実行せず、管理担当に確認してください。')
        if action not in self.writes:
            raise ValueError('この操作には対応していません。')
        previous = body.get('vault_previous')
        if type(previous) is not int or previous < 1:
            raise ValueError('保管世代を再確認してください。')
        data = {k:v for k,v in body.items() if k not in ('vault_id','vault_previous')}
        operation = dict(id=op,previous=previous,request=dict(previous=previous,digest=checksum(encode(data))))
        def mutate(working):
            return working.request(auth,data)

        return self._save(client,operation,data,mutate)

    def _status(self, client, op, result):
        if result['state'] == 'committed':
            state = vm.run_state(self.view.path,op)
            if state:
                if state[0] == 'finished':
                    receipt = client.send('lookup',dict(id=state[1]))
                    return dict(receipt,operation=op)
                return dict(result,state=state[0])
        return result

    def _save(self, client, operation, data, mutate):
        response = {}
        staged = None
        jobs = []

        def prepare(folder):
            nonlocal staged, jobs
            working = self._copy(folder)
            staged = working.lifecycle
            response.update(mutate(working))
            jobs = staged.claim(operation['id'],data)

        result = client.apply(operation,prepare,private_vm=True)
        if result['state']=='checking' and self.drill.enabled:
            self.drill.detect(self,'受付異常')
            return dict(vault=result)
        if result['state']=='checking' and staged and (jobs or not data or staged.pending != self.pending):
            # A lost reply may be resolved without repeating a VM side effect.
            confirmed = client.send('lookup',dict(id=operation['id']))
            if confirmed['state']=='committed':
                result = confirmed
        if result['state']=='pending':
            status = client.send('lookup',dict(id=operation['id']))
            if status['state']=='unknown':
                raise Conflict('別の保存が未確定です。担当者の照会後に再読込してください。')
        if result['state'] != 'committed':
            if staged and (jobs or not data or staged.pending != self.pending):
                self.unconfirmed[operation['id']] = (client,staged,jobs,operation['request'].get('run'))
                self.stalled = True
            return dict(vault=result)
        if result['seq'] > self.sequence:
            self._publish()
        if staged is None:
            return dict(vault=self._status(client,operation['id'],result))
        self.pending = staged.pending
        if staged.media:
            staged.media.unlink(missing_ok=True)
        for job in jobs:
            if job.ticket is not None:
                thread = threading.Thread(target=self._background,args=(job,),daemon=True)
                self.workers.add(thread)
                thread.start()
        if staged.direct:
            return staged.direct
        return dict(response,vault=result)

    def _background(self, job):
        try:
            self._execute(job)
        finally:
            with self.lock:
                self.workers.discard(threading.current_thread())

    def _execute(self, job):
        # No board or vault lock is held while waiting for the guest.
        project,_,_,actor,_,_ = job.event
        result_id = uuid.uuid4().hex
        handled = False
        try:
            with self.lock:
                if self.closed or self.stalled or self.drill.active:
                    raise Conflict('実行を保留しました。')
                with self.vault.transaction() as (db, head):
                    if head['frozen'] or head['epoch'] != self.epoch or head['owner'] != 'board':
                        raise Conflict('実行前に更新権が変更されました。')
                    self.vault._history(db,head)
            outcome = self.runner.invoke(job.event,job.files,job.quantity,job.run)
            with self.lock:
                if self.closed or self.drill.active:
                    return dict(vault=dict(state='interrupted'))

                def complete(working):
                    value = working.lifecycle.finish(job,outcome,result_id)
                    if job.integration and 'report' in value:
                        try:
                            return team_integration.request(working.lifecycle,project,actor,
                                                            job.integration,completed=value['report'])
                        except ValueError as exc:
                            # Preserve the execution report but never switch a stale candidate.
                            with closing(sqlite3.connect(working.path)) as db, db:
                                db.execute("UPDATE vault_runs SET state='failed' WHERE run=?",(job.run,))
                            return dict(error=str(exc))
                    return value

                operation = dict(id=result_id,previous=self.sequence,
                                 request=dict(action='vm_result',run=job.run,intent=job.op,
                                              digest=checksum(encode(outcome[:2]))))
                client = self._client(actor)
                with self.vault.finishing_run(client.key,operation):
                    response = self._save(client,operation,{},complete)
                if response['vault']['state'] != 'committed':
                    self.failed_runs.add(job.run)
                    self.stalled = True
                handled = True
                return response
        finally:
            if not handled:
                with self.lock:
                    self.failed_runs.add(job.run)
                    self.stalled = True
