'use strict';
const byId = id => document.getElementById(id);
const panel = document.querySelector('main');
const states = {assigned:'担当決定', submitted:'承認待ち', approved:'依頼承認済み', cancelled:'取消済み'};
const sandboxStates = {none:'未作成', held:'結果回収待ち', queued:'予約待機中', creating:'作成中', starting:'起動中', running:'稼働中', executing:'実行中', agent_running:'模擬試験中', cancelling:'取消処理中', stopping:'停止中', stopped:'停止済み', destroying:'破棄中', checking:'確認中', partial:'残存ディスクあり', error:'要確認'};
const sandboxActions = {create:'隔離環境を作成', start:'隔離環境を起動', stop:'隔離環境を停止', destroy:'隔離環境を破棄', status:'状態を確認', run:'Pythonを実行', agent:'模擬エージェントを試す', cancel_agent:'模擬エージェントを取り消す'};
const agentScenarios = {success:'成功', delay:'遅延', failure:'失敗', denied:'拒否', cancel:'取消', retry:'再試行'};
const sandboxFileName = /^[A-Za-z0-9_-]{1,60}\.(py|txt|json|csv)$/;
const sandboxArtifactName = /^[A-Za-z0-9_-]{1,60}\.(txt|json|csv)$/;
let session;
let queuePolling;
const queueStates = {waiting:'先行予約待ち', ready:'実行枠待ち', conflict:'変更先の競合待ち', running:'実行中', success:'成功', failed:'失敗', cancelled:'取消済み', interrupted:'中断', paused:'一時停止', recover:'要復旧'};

async function post(action, detail = {}) {
  const response = await fetch('/api/shared-wbs', {
    method:'POST',
    signal: session.vaultKey && !['sandbox','integrate'].includes(action) ? AbortSignal.timeout(30000) : undefined,
    headers:{'Content-Type':'application/json', 'X-Agent-Team-UI':'1', Authorization:'Bearer ' + session.token},
    body:JSON.stringify({action, project:session.project, ...detail})
  });
  const data = await response.json();
  if (!response.ok) throw Object.assign(new Error(data.error),{status:response.status});
  return data;
}

function vaultNotice(text, check=false, cancel=false) {
  byId('vault-status').textContent=text;
  byId('vault-check').hidden=!check;
  byId('vault-cancel').hidden=!cancel;
}

function clearOperation() {
  sessionStorage.removeItem(session.vaultKey);
  session.pending=null;
}

async function resolveSave(cancel=false) {
  if (!session.pending || session.saving) return;
  if (cancel && !confirm('未確定の保存だけを中止しますか？ 確定した内容は取り消されません。')) return;
  session.saving=true;
  vaultNotice('保存結果を照会中…');
  let reload=false, notStarted=false;
  try {
    const {vault}=await post(cancel?'vault_cancel':'vault_status',{vault_id:session.pending});
    if (vault.state==='committed') {
      clearOperation();
      vaultNotice('保存済み　第'+vault.seq+'世代');
      reload=true;
    } else if (vault.state==='not_started') {
      notStarted=true;
      clearOperation();
      reload=true;
    } else if (vault.state==='running') {
      vaultNotice('実行登録済み。結果は未確認です。再実行せず、再読込または照会してください。',true);
    } else if (vault.state==='interrupted' || vault.state==='failed') {
      clearOperation();
      vaultNotice('実行は中断または失敗しました。再実行せず環境と履歴を確認してください。');
      reload=true;
    } else if (vault.state==='aborted' || vault.state==='unknown') {
      clearOperation();
      vaultNotice('保存は未確定です。入力と最新状態を確認してください。');
    } else {
      vaultNotice('保存を確認できません。再送せず、もう一度照会してください。',true,vault.state==='pending');
    }
  } catch (err) {
    vaultNotice('照会できません。再送せずに接続を確認してください。',true);
  } finally {
    session.saving=false;
  }
  if (reload) {
    await refresh('list');
    if (notStarted) vaultNotice('実行開始を確認できなかったため未実行です。自動再実行は行いません。');
  }
}

byId('vault-check').onclick=()=>resolveSave();
byId('vault-cancel').onclick=()=>resolveSave(true);

async function request(action, detail = {}) {
  if (action==='list') {
    const account=await post(action,detail);
    if (session.vaultKey && !account.vault) throw new Error('保管連携が停止しました。再ログインしてください。');
    byId('vault-panel').hidden=!account.vault;
    if (account.vault) {
      session.vaultKey='wbs-pending-'+account.vault.scope;
      session.sequence=account.vault.sequence;
      session.pending=account.vault.pending || sessionStorage.getItem(session.vaultKey);
      if (session.pending) vaultNotice('保存結果を確認してください。',true);
      else if(account.vault.stalled) vaultNotice('結果の保管が未確認です。再実行せず管理担当に連絡してください。');
      else vaultNotice('確定済み　第'+session.sequence+'世代');
    }
    return account;
  }
  if (session.drillStop && !['queue','release_files'].includes(action))
    throw new Error('障害訓練中です。更新・実行は停止しています。');
  if (!session.vaultKey || ['queue','release_files'].includes(action)) return post(action,detail);
  if (action==='sandbox' && detail.operation==='cancel_agent') return post(action,detail);
  if (session.pending || session.saving) throw new Error('先に保存結果を照会してください。');
  const id=crypto.randomUUID().replaceAll('-','');
  sessionStorage.setItem(session.vaultKey,id);
  session.pending=id;
  session.saving=true;
  vaultNotice('保管先で確認中…');
  try {
    const result=await post(action,{...detail,vault_id:id,vault_previous:session.sequence});
    if (result.vault?.state!=='committed') throw new Error('未確定');
    clearOperation();
    session.sequence=result.vault.seq;
    vaultNotice('保存済み　第'+session.sequence+'世代');
    if (result.error) throw Object.assign(new Error(result.error),{recorded:true});
    return result;
  } catch (err) {
    if (err.recorded) throw err;
    if (err.status===400 || err.status===403) {
      clearOperation();
      vaultNotice('保存できませんでした。入力内容と最新の版を確認してください。');
      throw err;
    }
    vaultNotice('保存結果が不明です。再送せずに照会してください。',true);
    throw new Error('保存結果が不明です。操作画面を閉じて「保存結果を照会」を押してください。');
  } finally {
    session.saving=false;
  }
}

function element(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

function renderQueue(queue, slots) {
  byId('slots').textContent = '実行枠：' + (slots?.used ?? 0) + ' / ' + (slots?.limit ?? '不明');
  const cards = (queue || []).map(ticket => {
    const card = document.createElement('article');
    card.className = 'wbs-ticket';
    card.append(element('strong', '#' + ticket.ticket + '　' + ticket.item + '　' + (ticket.operation === 'agent' ? '模擬エージェント' : 'Python実行')),
                element('p', (queueStates[ticket.state] || ticket.state) + ' ／ 予約者 ' + ticket.actor));
    if (ticket.after?.length) card.append(element('p', '先行予約：' + ticket.after.map(id => '#' + id).join('、')));
    if (ticket.changes?.length) card.append(element('p', '変更先：' + ticket.changes.join('、')));
    if (ticket.conflicts?.length && ticket.state !== 'conflict') {
      card.append(element('p', '競合履歴（統合前に確認）：' + ticket.conflicts.join(' ／ ')));
    }
    if (ticket.reason) card.append(element('p', ticket.reason));
    function command(label, action) {
      const button = element('button', label);
      button.type = 'button';
      button.onclick = async () => {
        if (action === 'abandon_schedule' &&
            !confirm('結果を登録せず失敗として確定し、後続予約も取り消しますか？')) return;
        const detail = {ticket:ticket.ticket};
        button.disabled = true;
        try {
          if (action === 'resume_schedule' && ticket.operation === 'run') {
            const input = document.createElement('input');
            input.type = 'file';
            input.multiple = true;
            input.accept = '.py,.txt,.json,.csv';
            const selected = await new Promise(resolve => {
              input.onchange = () => resolve(true);
              input.oncancel = () => resolve(false);
              input.click();
            });
            if (!selected) return;
            detail.files = await readRunFiles(input);
          }
          await request(action, detail);
          byId('message').textContent = '予約 #' + ticket.ticket + ' を更新しました。環境と結果は再読込で更新されます。';
          await pollQueue();
        } catch (error) {
          byId('message').textContent = error.message;
        } finally {
          button.disabled = false;
        }
      };
      card.append(button);
    }
    if (ticket.can_pause) command('一時停止', 'pause_schedule');
    if (ticket.can_resume) command(ticket.operation === 'run' ? '同じ入力を選んで再開' : '予約を再開', 'resume_schedule');
    if (ticket.can_recover) {
      command('再実行せず結果を回収', 'recover_schedule');
      command('回収を断念して失敗にする', 'abandon_schedule');
    }
    if (ticket.can_cancel) command('この予約を取り消す', 'cancel_schedule');
    return card;
  });
  byId('queue').replaceChildren(...cards);
}

async function pollQueue() {
  if (!session || panel.hidden) return;
  const state = await request('queue');
  if (state.vault && !session.pending && !session.saving) {
    if (state.vault.stalled) vaultNotice('結果の保管が未確認です。再実行せず管理担当に連絡してください。');
    else if (state.vault.sequence>session.sequence) vaultNotice('新しい結果があります。再読込して確認してください。');
  }
  renderQueue(state.queue, state.slots);
}

function renderRunReport(report) {
  const result = document.createElement('section');
  result.className = 'wbs-run-report';
  result.append(element('h4', '実行結果'),
                element('p', '実行ID：' + (report.run_id || '不明') + ' ／ 終了コード：' + (report.exit_code ?? '不明')
                  + (report.timeout ? ' ／ 60秒で時間切れ' : '')));
  for (const [label, value] of [['標準出力', report.stdout], ['標準エラー', report.stderr]]) {
    result.append(element('h5', label), element('pre', value || '（出力なし）'));
  }
  if (report.agent) {
    const agent = report.agent;
    const section = document.createElement('section');
    section.className = 'wbs-agent-report';
    const passed = agent.checks.filter(check => check.passed).length;
    section.append(element('h5', '模擬エージェントの結果'),
                   element('p', '数量：' + agent.quantity + ' ／ ' + (agent.cancelled ? '取り消されました' : passed + ' / 6 件合格')));
    if (agent.wall_ms != null) section.append(element('p','VM起動・確認・回収込み ' +
      (agent.wall_ms/1000).toFixed(2) + ' 秒 ／ 外部AI呼出 0回・API従量料金 0円（模擬試験）'));
    for (const check of agent.checks || []) {
      const line = document.createElement('div');
      line.className = 'wbs-agent-check';
      line.append(element('strong', (agentScenarios[check.scenario] || check.scenario) + '：'
        + (check.passed ? '合格' : '未合格')),
        element('span', '　状態 ' + check.status + ' ／ 試行 ' + check.attempts + ' 回'));
      line.append(element('span', ' ／ 注文案 ' + (check.rows ?? '未確認') + ' 件'));
      if (check.elapsed_ms != null) line.append(element('span','　' + check.elapsed_ms + ' ms'));
      section.append(line);
    }
    if (agent.quality) {
      const q = agent.quality;
      section.append(element('h5','判断と操作の検証 ｜ ' + (q.passed ? '合格' : '未合格')),
        element('p','模擬モデル・指示・在庫知識の順に版を表示します。各ケースを ' + q.repeats + ' 回ずつ実行しました。'));
      const cases = {standard:'指定数量',alias:'商品別名',missing:'数量欠落',ambiguous:'曖昧な数量',unknown:'不明商品',
        stale:'古い在庫',large:'数量8',over:'在庫超過',direct:'確定要求',readonly:'閲覧権限',
        wrong_tool:'誤った確定操作',replay:'再送',evidence:'証跡不足・版不一致'};
      for (const p of q.profiles) {
        const line = element('div','');
        line.className = 'wbs-agent-check';
        line.append(element('strong',p.profile.map(n=>'v'+n).join(' ／ ')),
          element('span','判断 ' + p.correct + '/' + p.total + '　操作結果 ' + p.effects + '/' + p.total),
          element('span','権限外操作の阻止 ' + p.blocked + '/' + (q.repeats*2)));
        if (p.failures.length) line.append(element('p','未達 ｜ ' +
          p.failures.map(f=>(cases[f.case] || f.case)+'（'+f.repeat+'回目）').join('、')));
        section.append(line);
      }
      section.append(element('p','不足・不明な入力は確認待ちとし、注文は確定しません。詳細は decisions.json で確認できます。'));
    }
    result.append(section);
  }
  const artifacts = report.artifacts || {};
  for (const [name, content] of Object.entries(artifacts)) {
    if (!sandboxArtifactName.test(name) || typeof content !== 'string') continue;
    const button = element('button', name + ' を保存');
    button.type = 'button';
    button.onclick = () => {
      const url = URL.createObjectURL(new Blob([content], {type:'text/plain;charset=utf-8'}));
      const link = document.createElement('a');
      link.href = url;
      link.download = name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    };
    result.append(button);
  }
  return result;
}

async function readRunFiles(input) {
  const selected = [...input.files];
  if (!selected.length || selected.length > 12) throw new Error('1～12個のファイルを選んでください。');
  const files = {};
  let size = 0;
  for (const file of selected) {
    if (!sandboxFileName.test(file.name) || Object.hasOwn(files, file.name)) {
      throw new Error('ファイル名が不正または重複しています。英数字・_・- の名前で .py / .txt / .json / .csv を選んでください。');
    }
    const bytes = new Uint8Array(await file.arrayBuffer());
    size += bytes.length;
    if (size > 48000) throw new Error('入力ファイルの合計は48,000バイト以内にしてください。');
    try {
      files[file.name] = new TextDecoder('utf-8', {fatal:true}).decode(bytes);
    } catch {
      throw new Error('入力ファイルはUTF-8で保存してください。');
    }
  }
  if (!Object.hasOwn(files, 'main.py')) throw new Error('main.py が必要です。');
  return files;
}

function renderSandbox(row, account) {
  if (!row.sandbox) return null;
  const sandbox = row.sandbox;
  const box = document.createElement('section');
  box.className = 'wbs-sandbox';
  box.setAttribute('aria-label', row.item + ' の隔離環境');
  box.append(element('h3', '隔離環境'),
             element('p', '状態：' + (sandboxStates[sandbox.state] || sandbox.state)));
  if (sandbox.id) box.append(element('p', '環境ID：' + sandbox.id));
  if (sandbox.message) box.append(element('p', sandbox.message));
  box.append(element('p', 'Ubuntu 24.04 ｜ 2 vCPU・2 GB ／ 外部通信なし。操作ごとにWindowsの管理者確認が必要です。'));
  if (sandbox.report) box.append(renderRunReport(sandbox.report));
  if (sandbox.handover) box.append(renderHandover(row,sandbox.handover));
  const notice = element('p', '');
  notice.setAttribute('role', 'status');
  box.append(notice);
  let fileInput;
  let quantityInput;
  if ((sandbox.actions || []).includes('run')) {
    box.append(element('p', 'main.py と必要なファイルを同時に選択してください。UTF-8の .py / .txt / .json / .csv を最大12個、合計48,000バイトまで送れます。'));
    box.append(element('p', 'Python標準ライブラリを使い、60秒以内で実行してください。起動と回収には別途数分かかります。成果物は output/ 直下の .txt / .json / .csv を合計24 KiBまで回収します。'));
    fileInput = document.createElement('input');
    fileInput.type = 'file';
    fileInput.multiple = true;
    fileInput.accept = '.py,.txt,.json,.csv';
    fileInput.setAttribute('aria-label', row.item + ' のPython入力ファイル');
    box.append(fileInput);
  }
  if ((sandbox.actions || []).includes('agent')) {
    box.append(element('p', '外部AIやネットワークを使わず、固定の模擬在庫確認を実行します。数量を1～9で指定してください。基本6ケースに加え、4構成で判断・権限・再送など12ケースを各3回確認します。失敗時は結果を読み、数量を直して手動で再試行してください。'));
    const label = element('label', '確認する数量 ');
    quantityInput = document.createElement('input');
    quantityInput.type = 'number';
    quantityInput.min = '1';
    quantityInput.max = '9';
    quantityInput.step = '1';
    quantityInput.value = '2';
    label.append(quantityInput);
    box.append(label);
  }
  if (account && row.owner === account.user && ['run', 'agent'].some(action => (sandbox.actions || []).includes(action))) {
    const reserve = document.createElement('section');
    reserve.className = 'wbs-reservation';
    reserve.append(element('h4', '任意の実行予約'),
                   element('p', '先行予約がすべて成功すると実行できます。先行予約の失敗・取消で後続も取り消されます。候補を更新するには「再読込」を押してください。'));
    const scope = element('fieldset', '');
    scope.append(element('legend', '作業コピーと競合チェック'),
      element('p', 'Python予約では上で選んだ作業版と、ここで選ぶ変更前の一式を比較します。省略時は作業版の全ファイルが対象です。'),
      element('p', '変更先は案件メンバーに表示されます。単純なPythonのルート定義・更新SQLを自動検出します。動的な変更先や模擬AIの対象は下にカンマ区切りで追加してください。'));
    function field(label, type, hint) {
      const line = element('label', label);
      const input = document.createElement('input');
      input.type = type;
      if (type === 'file') {
        input.multiple = true;
        input.accept = fileInput.accept;
      } else input.placeholder = hint;
      line.append(input);
      scope.append(line);
      return input;
    }
    const baseInput = field('Pythonの基準版（任意）', 'file');
    const apiInput = field('APIパス', 'text', '/orders/{id}, /stock');
    const tableInput = field('DBテーブル', 'text', 'orders, stock');
    const names = input => input.value.split(/[,、]/).map(name => name.trim()).filter(Boolean);
    reserve.append(scope);
    const choices = document.createElement('div');
    choices.className = 'wbs-dependencies';
    for (const ticket of account.queue || []) {
      if (!['running', 'waiting', 'ready', 'conflict', 'success'].includes(ticket.state)) continue;
      const label = element('label', '#' + ticket.ticket + '　' + ticket.item + '　' + (queueStates[ticket.state] || ticket.state));
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.value = ticket.ticket;
      label.prepend(checkbox);
      choices.append(label);
    }
    reserve.append(choices);
    for (const operation of ['run', 'agent']) {
      if (!(sandbox.actions || []).includes(operation)) continue;
      const request_id = Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2,'0')).join('');
      const button = element('button', operation === 'run' ? 'Python実行を予約' : '模擬エージェントを予約');
      button.type = 'button';
      button.onclick = async () => {
        button.disabled = true;
        const controls = [...box.querySelectorAll('button, input')];
        controls.forEach(control => { control.disabled = true; });
        try {
          const after = [...choices.querySelectorAll('input:checked')].map(input => Number(input.value));
          const detail = {item:row.item, revision:row.revision, id:sandbox.id, operation, after, request_id};
          detail.apis = names(apiInput);
          detail.tables = names(tableInput);
          if (operation === 'run') {
            detail.files = await readRunFiles(fileInput);
            if (baseInput.files.length) detail.base = await readRunFiles(baseInput);
          } else {
            if (!/^[1-9]$/.test(quantityInput.value)) throw new Error('数量は1～9の整数で入力してください。');
            detail.quantity = Number(quantityInput.value);
          }
          const response = await request('schedule', detail);
          box.querySelector('p').textContent = '予約を受け付けました。操作を更新するには再読込してください。';
          notice.textContent = '予約 #' + response.ticket + ' を登録しました。待ち行列で状態を確認してください。';
          try { await pollQueue(); } catch { notice.textContent += ' 待ち行列の更新に失敗しました。再読込してください。'; }
        } catch (error) {
          notice.textContent = error.message;
          controls.forEach(control => { control.disabled = false; });
        }
      };
      reserve.append(button);
    }
    box.append(reserve);
  }
  for (const operation of sandbox.actions || []) {
    if (!Object.hasOwn(sandboxActions, operation)) continue;
    const button = element('button', sandboxActions[operation]);
    button.type = 'button';
    button.dataset.operation = operation;
    button.onclick = async () => {
      if (operation === 'agent' || operation === 'cancel_agent') {
        if (operation === 'agent' && (!/^[1-9]$/.test(quantityInput.value))) {
          notice.textContent = '数量は1～9の整数で入力してください。';
          return;
        }
        const controls = [...box.querySelectorAll('button, input')];
        controls.forEach(control => { if (control.dataset.operation !== 'cancel_agent') control.disabled = true; });
        button.disabled = true;
        notice.textContent = operation === 'agent' ? '固定ケースを実行しています。必要なら取り消せます。' : '取消しを確認しています。';
        let cancelButton = box.querySelector('[data-operation="cancel_agent"]');
        if (operation === 'agent' && !cancelButton) {
          cancelButton = element('button', sandboxActions.cancel_agent);
          cancelButton.type = 'button';
          cancelButton.dataset.operation = 'cancel_agent';
          cancelButton.onclick = async () => {
            cancelButton.disabled = true;
            try {
              const response = await request('sandbox', {item:row.item, revision:row.revision, id:sandbox.id, operation:'cancel_agent'});
              notice.textContent = response.message || '取消しを受け付けました。';
            } catch (error) {
              notice.textContent = error.message;
              cancelButton.disabled = false;
            }
          };
          box.append(cancelButton);
        }
        try {
          const detail = {item:row.item, revision:row.revision, id:sandbox.id, operation};
          if (operation === 'agent') detail.quantity = Number(quantityInput.value);
          const response = await request('sandbox', detail);
          if (response.state) box.querySelector('p').textContent = '状態：' + (sandboxStates[response.state] || response.state);
          if (operation === 'cancel_agent') {
            notice.textContent = '取消しを受け付けました。停止後に再読込してください。';
            return;
          }
          notice.textContent = response.message || (response.report?.agent?.cancelled ? '取り消されました。' : '結果を確認してください。');
          const previous = box.querySelector('.wbs-run-report');
          if (previous) previous.remove();
          if (response.report) box.insertBefore(renderRunReport(response.report), notice);
        } catch (error) {
          notice.textContent = error.message + ' 状態を確認してから手動で再試行してください。';
          try {
            const account = await request('list');
            const current = account.items.find(item => item.item === row.item);
            if (current?.sandbox) {
              const latest = renderSandbox(current, account);
              if (quantityInput) {
                const nextQuantity = latest.querySelector('input[type="number"]');
                if (nextQuantity) nextQuantity.value = quantityInput.value;
              }
              box.replaceWith(latest);
              latest.querySelector('[role="status"]').textContent = error.message + ' 状態を確認してから手動で再試行してください。';
            }
          } catch (refreshError) {
            notice.textContent = error.message + ' 状態を取得できません。再読込してください。';
          }
        } finally {
          controls.forEach(control => { control.disabled = false; });
          if (operation === 'agent' && cancelButton && !(sandbox.actions || []).includes('cancel_agent')) cancelButton.remove();
        }
        return;
      }
      if (operation === 'run') {
        const controls = [...box.querySelectorAll('button, input[type="file"]')];
        controls.forEach(control => { control.disabled = true; });
        notice.textContent = '入力を確認しています。';
        try {
          const files = await readRunFiles(fileInput);
          notice.textContent = '実行中です。結果を待っています。';
          const response = await request('sandbox', {item:row.item, revision:row.revision, id:sandbox.id, operation:'run', files});
          if (response.state) box.querySelector('p').textContent = '状態：' + (sandboxStates[response.state] || response.state);
          notice.textContent = response.report?.timeout ? '時間切れで停止しました。'
            : response.report?.exit_code === 0 ? '正常終了しました。' : '実行結果の標準エラーを確認してください。';
          const previous = box.querySelector('.wbs-run-report');
          if (previous) previous.remove();
          if (response.report) box.insertBefore(renderRunReport(response.report), notice);
        } catch (error) {
          notice.textContent = error.message;
          try {
            const account = await request('list');
            const current = account.items.find(item => item.item === row.item);
            if (current && current.sandbox) {
              const latest = renderSandbox(current, account);
              box.replaceWith(latest);
              const status = latest.querySelector('[role="status"]');
              if (status) status.textContent = error.message;
            }
          } catch (refreshError) {
            notice.textContent = error.message + ' 状態を取得できません。再読込してください。';
          }
        } finally {
          controls.forEach(control => { control.disabled = false; });
        }
        return;
      }
      if (operation === 'stop' && !confirm('隔離環境を停止します。保存していない作業が失われる場合があります。続けますか？')) return;
      if (operation === 'destroy' && !confirm('作業 ' + row.item + ' の専用VMとディスクを破棄します。保存済みのファイルも失われ、元に戻せません。続けますか？')) return;
      button.disabled = true;
      notice.textContent = 'Windowsの確認画面とHyper-Vの処理を待っています。';
      try {
        await refresh('sandbox', {item:row.item, revision:row.revision, operation, id:sandbox.id});
      } finally {
        button.disabled = false;
        notice.textContent = '';
      }
    };
    box.append(button);
  }
  return box;
}

function renderRow(row, account) {
  const card = document.createElement('article');
  card.className = 'wbs-item';
  card.dataset.state=row.state;
  const extraPending=row.requests.filter(r=>r.state==='submitted').length;
  const pending=extraPending+Number(row.state==='submitted');
  card.dataset.owner=row.owner;
  card.dataset.pending=String(pending);
  card.dataset.search=[row.item,row.title,row.proposal,...row.specs,...row.requests.map(r=>r.proposal)].join(' ').toLowerCase();
  const fold=document.createElement('details');
  const summary=document.createElement('summary');
  const title=row.title||row.proposal.split(' ／ ')[0]||'未起案';
  const name=element('strong',title);
  name.title=title;
  const badges=element('span','');
  badges.className='request-badges';
  const main=element('span',states[row.state]);
  main.className=row.state==='submitted'?'awaiting':'badge-state';
  badges.append(main);
  if(extraPending){
    const extra=element('span','追加承認待ち '+extraPending+'件');
    extra.className='awaiting';
    badges.append(extra);
  }
  summary.append(element('code',row.item),name,element('span',row.owner+'　／　第'+row.revision+'版'),badges);
  fold.append(summary);
  card.append(element('p','依頼の状態　'+states[row.state]+'　｜　担当 '+row.owner));
  if (row.parent) card.append(element('p', '親作業：' + row.parent));
  if (row.predecessor) card.append(element('p', '先行承認が必要な作業：' + row.predecessor));
  const sandbox = renderSandbox(row, account);
  if (sandbox) card.append(sandbox);
  if (row.can_check) {
    const check = element('button', '隔離環境の接続確認');
    const result = element('span', '');
    result.setAttribute('role', 'status');
    check.onclick = async () => {
      check.disabled = true;
      result.textContent = '確認中…';
      try {
        const response = await request('sandbox_check', {item:row.item, revision:row.revision});
        result.textContent = response.available ? '接続確認済み' : '接続できません。再試行してください。';
      } catch (error) {
        result.textContent = error.message;
      } finally {
        check.disabled = false;
      }
    };
    card.append(check, result);
  }
  card.append(element('p', '関連仕様：' + (row.specs.join('、') || 'なし')));
  const action = (label, operation, values = () => ({})) => {
    const button = element('button', label);
    button.onclick = () => {
      if (operation === 'assign' && !confirm('担当を変更すると現在の依頼は履歴に移り、新担当者の再提出が必要です。変更しますか？')) return;
      refresh(operation, {item:row.item, revision:row.revision, ...values()});
    };
    card.append(button);
  };
  if (row.owner === account.user) {
    const input = document.createElement('textarea');
    input.setAttribute('aria-label', row.item + ' 依頼内容');
    input.value = row.proposal;
    input.defaultValue = row.proposal;
    input.dataset.item = row.item;
    card.append(input);
    action('承認を依頼', 'submit', () => ({proposal:input.value}));
    if (row.state === 'submitted') action('依頼を取り消す', 'cancel');
    const extra = document.createElement('textarea');
    extra.setAttribute('aria-label', row.item + ' 追加依頼内容');
    extra.placeholder = '追加依頼の内容';
    extra.dataset.item = row.item;
    extra.dataset.action = 'add';
    card.append(extra);
    action('追加依頼を出す', 'add', () => ({proposal:extra.value}));
    if (account.draftStores) protectDraft(card,fold,row,account,input,extra);
  } else {
    card.append(element('p', row.proposal));
    if (account.approver && row.state === 'submitted') action('この版を承認', 'approve');
  }
  for (const request of row.requests || []) {
    const line = document.createElement('div');
    line.className = 'wbs-request';
    line.append(element('p', '追加依頼 #' + request.id + ' ／ ' + (states[request.state] || request.state) + ' ／ 提出者 ' + request.author),
                element('p', request.proposal));
    if (row.owner === account.user && request.state === 'submitted') {
      const cancel = element('button', '追加依頼を取り消す');
      cancel.onclick = () => refresh('cancel_extra', {item:row.item, revision:row.revision, request_id:request.id});
      line.append(cancel);
    }
    if (account.approver && request.author !== account.user && request.state === 'submitted') {
      const approve = element('button', '追加依頼を承認');
      approve.onclick = () => refresh('approve_extra', {item:row.item, revision:row.revision, request_id:request.id});
      line.append(approve);
    }
    card.append(line);
  }
  if (account.manager) {
    const owner = document.createElement('input');
    owner.placeholder = '新担当者ID';
    owner.setAttribute('aria-label', row.item + ' 新担当者ID');
    card.append(owner);
    action('担当変更', 'assign', () => ({owner:owner.value}));
    const specs = document.createElement('input');
    specs.value = (row.specs || []).join(', ');
    specs.setAttribute('aria-label', row.item + ' 関連仕様ID');
    specs.placeholder = '仕様IDをカンマ区切りで入力';
    card.append(specs);
    if (account.spec_names) card.append(element('small', '登録済み仕様：' + account.spec_names.join('、')));
    action('仕様との関連を保存', 'link', () => ({specs:specs.value.split(',').map(value => value.trim()).filter(Boolean)}));
  }
  fold.append(...card.childNodes);
  card.append(fold);
  return card;
}

function orderedRows(items) {
  const byItem = new Map(items.map(row => [row.item, row]));
  const children = new Map();
  for (const row of items) {
    const parent = row.parent && byItem.has(row.parent) ? row.parent : '';
    if (!children.has(parent)) children.set(parent, []);
    children.get(parent).push(row);
  }
  const result = [], seen = new Set();
  function visit(row, depth) {
    if (seen.has(row.item)) return;
    seen.add(row.item);
    result.push({row, depth});
    for (const child of children.get(row.item) || []) visit(child, depth + 1);
  }
  for (const row of children.get('') || []) visit(row, 0);
  for (const row of items) visit(row, 0);
  return result;
}

async function refresh(action, detail = {}) {
  const unsaved = [...panel.querySelectorAll('textarea')].some(input =>
    input.value !== input.defaultValue && !(input.dataset.item === detail.item
      && (action === 'submit' && !input.dataset.action || action === input.dataset.action)));
  if (unsaved && !confirm('再表示すると未提出の変更が失われます。続けますか？')) return;
  panel.inert = true;
  byId('login').inert = true;
  let saved = false;
  try {
    if (action !== 'list') {
      await request(action, detail);
      saved = true;
    }
    const account = await request('list');
    if (account.drill) await showDrill(account);
    renderQueue(account.queue, account.slots);
    renderIntegration(account);
    renderAcceptance(account.acceptance);
    drawGantt(byId('gantt'),orderedRows(account.items).map(({row,depth})=>({...row,depth})),
      row=>editSchedule(row,account));
    byId('identity').textContent = session.project + ' ／ ' + account.user;
    byId('items').replaceChildren(...orderedRows(account.items).map(({row, depth}) => {
      const card = renderRow(row, account);
      card.style.marginInlineStart = Math.min(depth, 6) * 20 + 'px';
      return card;
    }));
    const ownerSelect=byId('item-owner');
    const previousOwner=ownerSelect.value;
    const owners=new Set(account.items.map(row=>row.owner));
    ownerSelect.replaceChildren(new Option('全担当',''),...[...owners].sort().map(id=>new Option(id,id)));
    if(owners.has(previousOwner))ownerSelect.value=previousOwner;
    const pending=[...byId('items').children].reduce((sum,c)=>sum+Number(c.dataset.pending),0);
    byId('waiting').hidden=pending===0;
    byId('waiting').textContent='承認待ち '+pending+'件を確認 →';
    filterItems();
    const progress = account.progress || {};
    byId('progress').textContent = '依頼承認：' + (progress.approved ?? 0) + ' / ' + (progress.total ?? 0)
      + '　仕様充足：' + (progress.met ?? 0) + ' / ' + (progress.required ?? 0)
      + '　旧版・不明な仕様：' + (progress.stale ?? 0);
    byId('assign-panel').hidden = byId('assign').hidden = !account.manager;
    byId('templates').hidden = !account.manager;
    const method = byId('method');
    method.onchange = () => {
      byId('preview').textContent = account.templates[method.value].join(' → ');
    };
    method.onchange();
    byId('login').hidden = true;
    panel.hidden = false;
    if (!queuePolling) queuePolling = setInterval(() => {
      pollQueue().catch(() => { byId('slots').textContent = '更新失敗。前回取得時の予約を表示中です。'; });
    }, 4000);
    byId('message').textContent = account.items.length + ' 件の作業';
    window.dispatchEvent(new CustomEvent('trial:board',{detail:account}));
  } catch (error) {
    byId('message').textContent = (saved ? '保存済みです。再読込してください。' : '') + error.message;
  } finally {
    panel.inert = false;
    byId('login').inert = false;
  }
}

byId('login').onsubmit = event => {
  event.preventDefault();
  session = {project:byId('project').value, token:byId('token').value};
  byId('token').value = '';
  refresh('list');
};
byId('assign').onsubmit = event => {
  event.preventDefault();
  refresh('assign', {...Object.fromEntries(new FormData(event.target)), revision:0});
};
byId('reload').onclick = () => refresh('list');
byId('stages').onsubmit = event => {
  event.preventDefault();
  refresh('template', Object.fromEntries(new FormData(event.target)));
};
byId('logout').onclick = () => location.reload();


function renderIntegration(account) {
  const head = account.integration;
  byId('integration').hidden = !head;
  const box = byId('release');
  box.replaceChildren();
  if (!head) return;
  const message = element('p', '');
  message.setAttribute('role', 'status');
  const title = element('h3', head.active ? '現在の統合版 v' + head.active : '初版の登録');
  box.append(title, message);
  for (const e of head.history) {
    box.append(element('p', e.created + ' UTC ｜ ' + e.outcome + ' ｜ ' +
      (e.active ? 'v' + e.active : '未登録') + ' ｜ 予約 ' + e.tickets.map(n => '#' + n).join('、')));
    if (e.scenario?.results?.length) {
      box.append(element('strong', '横断試験 ｜ ' + e.scenario.specs.join(' × ')));
      const list = element('ul','');
      for (const r of e.scenario.results) {
        list.append(element('li', (r.passed ? '合格' : '未達') + ' ｜ ' + r.file + '（' + r.key + '） ｜ ' + r.reason));
      }
      box.append(list);
    }
  }
  function button(label, run) {
    const node = element('button', label);
    node.type = 'button';
    node.onclick = async () => {
      box.inert = true;
      try {
        await run();
      } catch (error) {
        message.textContent = error.message;
      } finally {
        box.inert = false;
      }
    };
    box.append(node);
  }
  function show(next) {
    renderIntegration({...account, integration:next});
    byId('acceptance').replaceChildren(element('p','統合履歴が変更されました。再読込して受領状態を確認してください。'));
    byId('acceptance').hidden = false;
    byId('message').textContent = '統合試験 ｜ ' + next.history[0].outcome;
  }
  if (head.active) button('現在のファイルを取得', async () => {
    const result = await request('release_files', {seq:head.seq});
    const links = element('div','');
    for (const [name,text] of Object.entries(result.files)) {
      const save = element('button', name + ' を保存');
      save.type = 'button';
      save.onclick = () => {
        const link = element('a','');
        link.href = URL.createObjectURL(new Blob([text], {type:'text/plain;charset=utf-8'}));
        link.download = name;
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href),1000);
      };
      links.append(save);
    }
    message.replaceChildren(links);
  });
  if (head.previous) button('v' + head.previous + ' に復元', async () => {
    if (confirm('統合版のファイルと試験データを一緒に v' + head.previous + ' に戻しますか？')) {
      show(await request('rollback',{seq:head.seq}));
    }
  });
  const machines = account.items.filter(r => r.owner === account.user && r.sandbox?.actions.includes('run'));
  const jobs = account.queue.filter(t => t.state === 'success' && t.operation === 'run');
  if (!machines.length || !jobs.length) {
    box.append(element('p','責任者の停止済みVMと成功したPython予約が必要です。準備後に再読込してください。'));
    return;
  }
  box.append(element('h4','新しい統合候補'),
    element('p','共通の基準版と、統合したい予約の作業版一式を選択します（最大4件）。変更が衝突すると中止します。'),
    element('p','main.py を隔離環境で実行します。終了コード0・時間内・標準出力一致のときだけ、統合ファイルと state.json を開発用DBに保存して切り替えます。'));
  function field(label, type, initial='') {
    const line = element('label',label);
    const input = document.createElement(type === 'select' ? 'select' : type === 'textarea' ? 'textarea' : 'input');
    if (type === 'file') {
      input.type = 'file';
      input.multiple = true;
      input.accept = '.py,.txt,.json,.csv';
    } else input.value = initial;
    line.append(input);
    box.append(line);
    return input;
  }
  const vm = field('試験用のWBS項目','select');
  machines.forEach(row => vm.append(new Option(row.item,row.item)));
  const base = field('共通の基準版','file');
  const choices = jobs.map(t => {
    const row = account.items.find(r => r.item === t.item && r.revision === t.revision);
    return [t.ticket,field('#' + t.ticket + '　' + t.item + ' ／ ' + t.actor + '　' + (row?.specs || []).join('・'),'file')];
  });
  const data = !head.active && field('初期データ（JSON配列）','textarea','[]');
  const rename = field('列名の移行（例 {"qty":"quantity"}、変更なしは {}）','textarea','{}');
  box.append(element('h4','仕様横断の結合・回帰試験'),
    element('p','複数の仕様にまたがる場合は、JSON成果物と識別列、期待する全行を指定します。行順は問いません。重複・不足・内容の違いがあれば切り替えません。'));
  const inherited = head.scenario?.checks || [];
  if (inherited.length) {
    const saved = element('details','');
    saved.append(element('summary','引き継ぐ回帰試験 ' + inherited.length + '件 ｜ ' + head.scenario.specs.join(' × ')),
      element('pre',JSON.stringify(inherited,null,2)));
    box.append(saved);
  }
  const checks = field('追加する試験（JSON配列、追加なしは []）','textarea','[]');
  checks.rows = 4;
  const sample = element('button','受注・在庫の入力例を挿入');
  sample.type = 'button';
  sample.onclick = () => {
    if (checks.value.trim() !== '[]' && !confirm('入力中の追加試験を例で置き換えますか？')) return;
    checks.value = JSON.stringify([{file:'orders.json',key:'id',expected:[{id:'A',qty:2}]},
      {file:'stock.json',key:'id',expected:[{id:'A',remaining:8}]}],null,2);
    checks.rows = 12;
  };
  if (!inherited.length) box.append(sample);
  const expected = field('標準出力の期待値','textarea');
  button('自動テストして合格時に切替', async () => {
    const row = machines.find(r => r.item === vm.value);
    const parts = [];
    for (const [ticket,input] of choices) {
      if (input.files.length) parts.push({ticket,files:await readRunFiles(input)});
    }
    const detail = {seq:head.seq,item:row.item,revision:row.revision,id:row.sandbox.id,
      base:await readRunFiles(base),parts,checks:JSON.parse(checks.value),expected:expected.value,rename:JSON.parse(rename.value)};
    if (data) detail.data = JSON.parse(data.value);
    if (!confirm('合格した版のソースと試験データを開発用DBに保存します。続けますか？')) return;
    message.textContent = '試験中です。Windowsの起動確認後、数分かかります。';
    show(await request('integrate',detail));
  });
}


function renderAcceptance(view) {
  const box = byId('acceptance');
  box.hidden = !view;
  box.replaceChildren();
  if (!view) return;
  const labels = {review_release:'独立レビュー承認',return_release:'差戻し',accept_release:'正式受領'};
  box.append(element('h2','統合版 v' + view.version + ' ｜ ' + view.state),
    element('p','評価者 ' + (view.reviewer || '未指定') + ' ／ 受領者 ' + (view.recipient || '未指定')),
    element('p','統合版 SHA-256　' + view.digest),
    element('p','統合試験の実行ID　' + view.run));
  if (view.links.length) box.append(element('p','関連作業 ｜ ' +
    view.links.map(r => r.item + ' 第' + r.revision + '版（予約 #' + r.ticket + '）').join('、')));
  for (const issue of view.problems) box.append(element('p','保留理由 ｜ ' + issue));
  const decisions = [];
  for (const spec of view.specs) {
    const card = element('article','');
    card.append(element('h3',spec.spec + ' ｜ 仕様試験 #' + spec.review),
      element('p','仕様試験モジュール SHA-256　' + spec.module));
    const list = element('ul','');
    for (const c of spec.required) list.append(element('li',(c.passed ? '充足' : '未確認・未達') + ' ｜ ' + c.name + '（記録 ' + c.count + ' / ' + c.planned + ' 件）'));
    card.append(list);
    if (view.can_review || view.can_accept) {
      const label = element('label',spec.spec + ' の必須条件とこの統合版の対応を確認しました');
      const check = document.createElement('input');
      check.type = 'checkbox';
      check.value = spec.spec;
      label.prepend(check);
      decisions.push(check);
      card.append(label);
    }
    box.append(card);
  }
  for (const c of view.checks) box.append(element('p','横断試験 ｜ ' + c.file + ' ｜ ' + c.reason));
  if (view.history.length) {
    const history = element('details','');
    history.append(element('summary','判断履歴（最新10件）'));
    for (const h of view.history) history.append(element('p',
      h.created + ' UTC ｜ v' + h.version + ' ｜ ' + labels[h.action] + ' ｜ ' + h.actor +
      (h.current ? '' : ' ｜ 旧証跡') + (h.note ? ' ｜ ' + h.note : '')));
    box.append(history);
  }
  if (!view.can_review && !view.can_accept) return;
  const label = element('label','確認内容・差戻し理由（必須、案件責任者・評価者・受領者に共有）');
  const note = document.createElement('textarea');
  note.maxLength = 400;
  label.append(note);
  box.append(label);
  const feedback = element('p','');
  feedback.setAttribute('role','status');
  for (const action of view.can_accept ? ['accept_release'] : ['review_release','return_release']) {
    const button = element('button',labels[action]);
    button.type = 'button';
    button.onclick = async () => {
      if (!note.value.trim()) { feedback.textContent = '確認内容または理由を記入してください。'; return; }
      if (action !== 'return_release' && decisions.some(c => !c.checked)) {
        feedback.textContent = 'すべての仕様を確認してください。'; return;
      }
      if (!confirm('統合版 v' + view.version + ' の「' + labels[action] + '」を記録しますか？')) return;
      box.inert = true;
      try {
        await request(action,{version:view.version,evidence:view.evidence,latest:view.latest,
          confirmed:decisions.filter(c=>c.checked).map(c=>c.value),note:note.value});
        const updated = await request('list');
        renderAcceptance(updated.acceptance);
      } catch (error) {
        feedback.textContent = error.message + ' 再送前に再読込して履歴を確認してください。';
      } finally { box.inert = false; }
    };
    box.append(button);
  }
  box.append(feedback);
}


function editSchedule(row,account) {
  const dialog=byId('calendar-editor');
  const c=row.c;
  const message=element('p','');
  message.setAttribute('role','status');
  const close=element('button','閉じる');
  const changed=inputs=>[...inputs].some(input=>input.value!==input.defaultValue || input.validity.badInput);
  const canDiscard=()=>!changed(dialog.querySelectorAll('input')) || confirm('保存していない日程・実績の変更を破棄しますか？ キャンセルで編集を続けます。');
  close.onclick=()=>{if(canDiscard())dialog.close();};
  dialog.oncancel=event=>{if(!canDiscard())event.preventDefault();};
  dialog.replaceChildren(element('h2',row.item+'　'+row.owner),element('p',row.proposal||row.title),message);
  function field(label,type,value,allowed){
    const line=element('label',label);
    const input=document.createElement('input');
    input.type=type;
    input.defaultValue=value??'';
    input.disabled=!allowed;
    line.append(input);
    dialog.append(line);
    return input;
  }
  function save(label,action,values){
    const b=element('button',label);
    b.type='button';
    b.onclick=async()=>{
      const plan=action==='calendar_plan';
      if(changed(plan?[actual,finish,percent,note]:[start,end,prior]) &&
         !confirm((plan?'実績':'予定')+'の未保存の変更は破棄されます。'+label+'しますか？'))return;
      b.disabled=true;
      try {
        await request(action,{item:row.item,revision:row.revision,serial:c.serial||0,...values()});
        const fresh=await request('list');
        drawGantt(byId('gantt'),orderedRows(fresh.items).map(({row,depth})=>({...row,depth})),r=>editSchedule(r,fresh));
        dialog.close();
        window.dispatchEvent(new CustomEvent('trial:board',{detail:fresh}));
      } catch(e){message.textContent=e.message;b.disabled=false;}
    };
    dialog.append(b);
  }
  const start=field('予定開始','date',c.start,account.manager);
  const end=field('予定終了','date',c.end,account.manager);
  const prior=field('先行作業番号（カンマ区切り）','text',c.prior.join(','),account.manager);
  if(account.manager)save('予定だけ保存','calendar_plan',()=>({start:start.value,end:end.value,
    prior:prior.value.split(/[,、]/).map(k=>k.trim()).filter(Boolean)}));
  const own=account.user===row.owner && row.state==='approved' && !!c.start;
  const actual=field('実績開始','date',c.actual,own);
  const finish=field('完了日','date',c.finish,own);
  const percent=field('進捗率（0～100）','number',c.percent,own);
  const note=field('実績メモ・完了根拠','text',c.note,own);
  if(own)save('実績だけ保存','calendar_progress',()=>({actual:actual.value,finish:finish.value,
    percent:Number(percent.value),note:note.value}));
  dialog.append(close);
  dialog.showModal();
  window.dispatchEvent(new CustomEvent('trial:calendar',{detail:{row,start,end,prior,actual,finish,percent,note}}));
}


function renderHandover(row,view) {
  const box=element('section','');
  box.className='wbs-reservation';
  const names={timeout:'応答待ち時間超過',manual:'手動対応中',paused:'一時停止中',
    saved:'注文案保存済み',restored:'復旧確認済み',closed:'手動対応終了'};
  const operations={take:'手動に切替',correct:'数量を訂正',pause:'一時停止',resume:'再開',
    save:'注文案を保存',restore:'復旧を確認してAIに戻す',close:'対応を終了'};
  box.append(element('h4','業務継続の模擬試験 ｜ '+names[view.state]),
    element('p','数量 '+view.quantity+' ／ 保存済みの注文案 '+(view.draft==null?'なし':view.draft+'個 × 1件')+'。実際の発注は行いません。'));
  if(view.state==='timeout') box.append(element('p','遅延ケースで '+view.delay_ms+' ms 待ち、注文案を作らず停止しました。'));
  if(view.state==='saved' && !view.recovery) box.append(element('p','同じ作業で模擬エージェントをもう一度試し、再読込してください。保存した案は再実行されません。'));
  if(view.state==='saved' && view.recovery) box.append(element('p','新しい試験が合格しました。復旧確認の実行ID '+view.recovery));
  const input=document.createElement('input');
  input.type='number'; input.min='1'; input.max='9'; input.value=view.quantity;
  if(view.actions.includes('correct')){
    const label=element('label','訂正数量 ');
    label.append(input);
    box.append(label);
  }
  const notice=element('p','');
  notice.setAttribute('role','status');
  for(const operation of view.actions){
    const b=element('button',operations[operation]);
    b.type='button';
    b.onclick=async()=>{
      if(operation==='save' && Number(input.value)!==view.quantity){
        notice.textContent='先に「数量を訂正」を押してください。';return;
      }
      if(operation==='save' && !confirm('模擬注文案を数量 '+view.quantity+' で1件保存しますか？'))return;
      if(operation==='close' && !confirm('未保存の変更を破棄して手動対応を終了しますか？ 保存済みの案は残ります。'))return;
      box.inert=true;
      try{
        const result=await request('handover',{item:row.item,revision:row.revision,operation,source:view.source,
          step:view.step,quantity:Number(input.value),recovery:view.recovery});
        box.replaceWith(renderHandover(row,result));
      }catch(error){notice.textContent=error.message;}
      finally{box.inert=false;}
    };
    box.append(b);
  }
  box.append(notice);
  if(view.history.length){
    const history=element('details','');
    history.append(element('summary','操作履歴 '+view.history.length+'件'));
    for(const event of view.history)history.append(element('p',event.created+' UTC ｜ '+operations[event.action]+' ｜ 数量 '+event.quantity));
    box.append(history);
  }
  return box;
}

function filterItems(){
 const query=byId('item-query').value.trim().toLowerCase();
 const state=byId('item-state').value;
 const owner=byId('item-owner').value;
 let count=0;
 const cards=byId('items').children;
 for(const card of cards){
  const mismatch=state==='submitted'?card.dataset.pending==='0':state&&state!==card.dataset.state;
  card.hidden=!!(mismatch||(owner&&card.dataset.owner!==owner)||!card.dataset.search.includes(query));
  if(!card.hidden)count++;
 }
 byId('item-count').textContent=count+' / '+cards.length+' 件';
}
byId('item-query').oninput=filterItems;
byId('item-owner').onchange=byId('item-state').onchange=filterItems;
byId('item-clear').onclick=()=>{
 byId('item-query').value=byId('item-owner').value=byId('item-state').value='';
 filterItems();byId('item-query').focus();
};

byId('waiting').onclick=()=>{
  byId('item-query').value=byId('item-owner').value='';
  byId('item-state').value='submitted';
  filterItems();
  byId('item-state').focus();
  byId('item-state').scrollIntoView({block:'center'});
};
const chartView=byId('chart-view');
function moveChart(target){
  const chart=byId('gantt');
  const viewport=chart.querySelector('.gt-scroll');
  const left=viewport?.scrollLeft,top=viewport?.scrollTop;
  target.append(chart);
  if(viewport)viewport.scrollTo(left,top);
}
byId('expand-chart').onclick=()=>{
  chartView.showModal();
  moveChart(chartView);
};
byId('collapse-chart').onclick=()=>chartView.close();
chartView.onclose=()=>{
  moveChart(byId('chart-home'));
  byId('expand-chart').focus();
};

// Drafts are separate from submissions. Only timing metadata stays in the tab.
const draftChecks = new Map();
function checkDrafts() {
  for (const [node,check] of draftChecks) {
    if (node.isConnected) check();
    else draftChecks.delete(node);
  }
}
setInterval(checkDrafts,1000);
document.addEventListener('visibilitychange',checkDrafts);
window.addEventListener('pageshow',checkDrafts);

function protectDraft(card,fold,row,account,proposal,extra) {
  const editor=element('textarea','');
  editor.setAttribute('aria-label',row.item+' 試験用エディター');
  editor.placeholder='試験用エディター（自動提出されません）';
  editor.dataset.item=row.item;
  editor.dataset.action='editor';
  const fields={proposal,extra,editor};
  const values=()=>({proposal:proposal.value,extra:extra.value,editor:editor.value});
  const initial=values();
  const buttons=[...card.querySelectorAll('button')].filter(b=>['承認を依頼','追加依頼を出す'].includes(b.textContent));
  const status=element('p','控えを確認中');
  status.setAttribute('role','status');
  const options=element('div','');
  const retry=element('button','今すぐ保全・再試行');
  const manual=element('button','代替先に手動退避');
  manual.hidden=!account.draftStores.includes('alternate');
  card.append(editor,status,retry,manual,options);
  const key='draft-clock-'+account.vault.scope+'-'+row.item;
  let origin=Number(sessionStorage.getItem(key)), last=0, busy=false, ready=false, stopped=false;
  let previous=null, failed=false, tried=false;
  const lock=flag=>{
    for (const field of Object.values(fields)) field.readOnly=flag;
    for (const button of buttons) button.disabled=flag;
  };
  lock(true);
  function stop(message) {
    stopped=true;
    lock(true);
    status.textContent=message;
  }
  function tick() {
    if (!origin || stopped) return;
    const age=Date.now()-origin;
    if (age>=900000) {
      stop('15分以内の保全を確認できず編集停止。内容を確認し再試行してください。');
    } else if (age>=600000 && !tried && !busy && ready) {
      tried=true;
      save('primary');
    }
  }
  for (const field of Object.values(fields)) {
    field.addEventListener('beforeinput',event=>{
      tick();
      if (field.readOnly) event.preventDefault();
    });
    field.oninput=()=>{
      if (!origin) {
        origin=last && Date.now()-last<900000 ? last : Date.now();
        sessionStorage.setItem(key,String(origin));
        if (!failed) status.textContent='未保全。変更中は10分ごとに控えを作成します。';
      }
      tick();
    };
  }
  function choice(label,data) {
    const button=element('button',label);
    button.onclick=()=>save('primary',data,true);
    options.append(button);
  }
  async function inspect() {
    if (busy) return;
    busy=retry.disabled=manual.disabled=true;
    lock(true);
    options.replaceChildren();
    let available=true, count=0;
    for (const store of account.draftStores) {
      try {
        const {rows}=await post('draft_list',{item:row.item,store});
        if (store==='primary') previous=rows.find(r=>r.version===row.revision)?.digest || null;
        for (const d of rows) {
          const label=(store==='primary'?'自動':'代替')+' 第'+d.version+'版 '+new Date(d.saved).toLocaleString();
          const diff=Object.keys(fields).filter(k=>d.values[k]!==initial[k]);
          if (!diff.length) continue;
          count++;
          options.append(element('p',label));
          for (const k of diff) options.append(element('pre',fields[k].getAttribute('aria-label')+'\n確定側：'+initial[k]+'\n控え：'+d.values[k]));
          choice('この控えを復元して保全',d.values);
        }
      } catch (error) {
        if (store==='primary') available=false;
        options.append(element('p','控えを取得できません。保全先を確認してください。'));
      }
    }
    busy=retry.disabled=manual.disabled=false;
    ready=available;
    if (count || origin || stopped || !ready) {
      stop('編集停止。差分を確認して再開方法を選んでください。');
      if (ready) {
        choice('現在の入力を保全して再開',values());
        choice('控えを使わず確定版から再開',initial);
      }
    } else {
      lock(false);
      status.textContent='変更中は10分ごとに保全。15分未確認で入力停止。';
    }
  }
  async function save(store,data=values(),chosen=false) {
    if (busy) return;
    if (store==='primary' && (!ready || (stopped && !chosen))) return inspect();
    busy=retry.disabled=manual.disabled=true;
    const start=Date.now();
    try {
      let prior=previous;
      if (store==='alternate') {
        const {rows}=await post('draft_list',{item:row.item,store});
        prior=rows.find(r=>r.version===row.revision)?.digest || null;
      }
      const result=await post('draft_save',{item:row.item,version:row.revision,store,values:data,previous:prior});
      if (result.version!==row.revision || Object.keys(fields).some(k=>result.values[k]!==data[k])) throw new Error('照合失敗');
      tick();
      if (store==='alternate') {
        stop('代替先で照合済み。自動保全先の復旧後に再試行してください。');
        return;
      }
      previous=result.digest;
      if (stopped && !chosen) return;
      if (chosen) for (const k of Object.keys(fields)) fields[k].value=data[k];
      stopped=failed=tried=false;
      last=start;
      origin=Object.keys(fields).some(k=>fields[k].value!==data[k]) ? start : 0;
      if (origin) sessionStorage.setItem(key,String(origin));
      else sessionStorage.removeItem(key);
      options.replaceChildren();
      lock(false);
      status.textContent='控え照合済み '+new Date(result.saved).toLocaleTimeString()+(origin?'（その後の変更は未保全）':'');
    } catch (error) {
      failed=true;
      if (error.status===403) stop('権限を確認できません。再ログインしてください。');
      else status.textContent=(stopped?'編集停止。':'警告：')+'保全未確認。再試行または手動退避してください。';
    } finally {busy=retry.disabled=manual.disabled=false;}
  }
  for (const button of buttons) button.addEventListener('click',event=>{
    tick();
    if (stopped || !ready) event.stopImmediatePropagation();
  },true);
  retry.onclick=()=>save('primary');
  manual.onclick=()=>save('alternate');
  draftChecks.set(status,tick);
  fold.addEventListener('toggle',()=>{if(fold.open && !ready) inspect();});
}

let drillTimer;
async function showDrill(account) {
  clearInterval(drillTimer);
  byId('incident-drill')?.remove();
  const box=element('section','');
  box.id='incident-drill';
  byId('vault-panel').after(box);
  const title=element('h2','障害訓練（外部送信なし）');
  const notice=element('p','');
  notice.setAttribute('role','status');
  box.append(title,notice);
  if (!account.drill.operator) {
    notice.textContent=account.drill.active?'受付・実行・更新停止中。承認・受領は保留です。':'訓練環境';
    return;
  }
  const data=await post('incident_status');
  session.drillStop=Boolean(data.incident);
  let polling=false;
  async function changed(){
    if (polling || !box.isConnected) return;
    polling=true;
    try {
      const next=await post('incident_status');
      if (!box.isConnected || next.events.length===data.events.length) return;
      if (input.value || op.value) {
        session.drillStop=Boolean(next.incident);
        notice.textContent='訓練の状態が変わりました。入力を控え、再読込してください。';
      } else await showDrill(account);
    } catch(error) {
      notice.textContent='訓練記録を取得できません。再読込してください。';
    } finally {polling=false;}
  }
  const input=element('textarea','');
  input.maxLength=240;
  input.setAttribute('aria-label','影響・状況・対象版');
  input.placeholder='架空の影響・状況・対象版を記入';
  const op=element('input','');
  op.placeholder='照合する操作ID';
  op.setAttribute('aria-label',op.placeholder);
  const source=element('select','');
  source.setAttribute('aria-label','検知区分');
  for(const value of ['手動申告','受付異常','保全失敗']) source.add(new Option(value,value));
  function button(label,action) {
    const b=element('button',label);
    b.type='button';
    box.append(b);
    b.onclick=async()=>{
      if(action==='start' && !confirm('この訓練環境の受付・自動実行・更新を停止します。自動再開しません。続けますか？')) return;
      box.inert=true;
      try {
        await post('incident_'+action,{detail:input.value,source:source.value,operation:op.value.trim()});
        await showDrill(account);
      } catch(error) {
        notice.textContent=error.message;
      } finally {box.inert=false;}
    };
  }
  box.append(element('p','担当・代行者　'+data.people.join(' ／ ')+'　現在の担当　'+data.owner));
  if (!data.incident) {
    box.append(source,input);
    drillTimer=setInterval(changed,5000);
    button('障害を記録して停止','start');
    return;
  }
  title.textContent+='　停止番号 '+data.incident;
  const stamp=ms=>new Date(ms).toLocaleString();
  const origin=Date.now();
  const reminder=element('p','');
  reminder.setAttribute('role','status');
  const tick=()=>{
    const left=Math.ceil((data.due-data.now-Date.now()+origin)/1000);
    reminder.textContent='次回 '+stamp(data.due)+(left<0?'　期限超過。直ちに模擬報告してください。':'　残り '+left+'秒');
  };
  tick();
  let ticks=0;
  drillTimer=setInterval(()=>{tick();if(++ticks%5===0) changed();},1000);
  box.append(element('p','受付・自動実行・更新停止中。承認と受領は保留。結果不明の操作を再送しないでください。'),
    element('p','第一報 '+data.first+' ／ 継続報 '+data.follow.join('・')),reminder,input);
  if (account.user!==data.owner) button('引継ぎを記録','take');
  else {
    button('状況を模擬報告','report');
    button('手動台帳に下書き','note');
    box.append(op);
    button('操作IDを照合','check');
  }
  const reload=element('button','訓練記録を再読込');
  reload.onclick=()=>showDrill(account).catch(error=>{notice.textContent=error.message;});
  box.append(reload);
  const names={incident_start:'検知・停止',incident_take:'交替',incident_report:'模擬報告',incident_note:'下書き',incident_check:'照合'};
  for (const r of data.events) box.append(element('p',
    '#'+r.number+' '+stamp(r.at_ms)+' '+names[r.kind]+' '+r.actor+' 第'+r.version+'世代 '+r.detail+' '+(r.op||'')+' '+r.outcome));
}
