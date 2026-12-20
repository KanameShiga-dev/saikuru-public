'use strict';
window.addEventListener('DOMContentLoaded',()=>{
  const el=(tag,text)=>{const e=document.createElement(tag);e.textContent=text;return e};
  const banner=el('aside','');
  banner.id='trial-banner';
  banner.append(el('strong','采来　試用版'),el('span','架空データ専用　／　承認後は担当者でローカルAI開発'));
  document.body.prepend(banner);
  document.title='【試用】'+document.title;
  if(location.pathname!=='/shared-wbs'){
    const link=el('a','共通WBSで試す →');
    link.href='/shared-wbs';
    banner.append(link,el('span','この画面は閲覧用です。'));
    return;
  }
  const login=document.getElementById('login');
  login.hidden=true;
  const box=el('section','');
  box.id='trial-roles';
  const heading=el('h2','役割を選んで試す');
  box.append(heading,el('p','初めての方は担当者から。demo01 を開いて依頼内容を入力し、「承認を依頼」を押してください。'));
  const group=el('div','');
  for(const [role,title,help] of [['dev','担当者','依頼を提出'],['qa','承認者','提出された内容を確認'],['pm','管理者','新しい作業を割当']]){
    const b=el('button','');
    b.type='button';b.id='trial-'+role;
    b.append(el('strong',title),el('small',help));
    b.onclick=async()=>{
      box.inert=true;
      document.getElementById('project').value='sample';
      document.getElementById('token').value='trial-'+role;
      login.requestSubmit();
      while(document.querySelector('main').inert) await new Promise(resolve=>setTimeout(resolve,50));
      box.inert=false;
      if(document.querySelector('main').hidden)return;
      box.hidden=true;
      banner.append(el('span',title+'（'+role+'）'));
      const change=el('button','役割を切り替える');
      change.type='button';change.id='trial-change';
      change.onclick=()=>switchRole();
      function switchRole(next){
        if([...document.querySelectorAll('main textarea')].some(e=>e.value!==e.defaultValue)
             && !confirm('未提出の入力は失われます。役割を切り替えますか？'))return;
        if(next)sessionStorage.setItem('trial-explicit-role',next);
        location.reload();
      };
      banner.append(change);
      change.switchRole=switchRole;
      if(role==='pm')document.getElementById('assign-panel').open=true;
      const item=document.querySelector('#items .wbs-item details');
      if(item && role!=='pm')item.open=true;
    };
    group.append(b);
  }
  box.append(group,el('p','管理者が割り当てる場合、担当者ID は dev です。承認者ID は qa、管理者ID は pm です。'),
    el('p','提出・承認済みの内容は次回も残ります。編集中の下書きは保存されません。'));
  login.before(box);
  const next=sessionStorage.getItem('trial-explicit-role');
  sessionStorage.removeItem('trial-explicit-role');
  if(['qa','pm','dev'].includes(next))queueMicrotask(()=>document.getElementById('trial-'+next).click());
});

window.addEventListener('DOMContentLoaded',()=>{
  if(location.pathname!=='/shared-wbs')return;
  const node=(tag,text='')=>{const n=document.createElement(tag);n.textContent=text;return n;};
  const guide=node('section');
  guide.id='next-guide';
  guide.setAttribute('aria-label','操作ガイド');
  const select=node('select');
  select.setAttribute('aria-label','ガイド対象');
  const text=node('div'),title=node('strong'),hint=node('p'),jump=node('button');
  text.setAttribute('role','status');
  text.append(title,hint);
  guide.append(select,text,jump);
  panel.prepend(guide);
  const ai=node('section'),build=node('button','AI開発・試験・ZIP作成'),status=node('p');
  ai.hidden=true;
  build.type='button';build.id='wbs-ai-build';status.id='wbs-ai-status';
  status.setAttribute('role','status');
  ai.append(node('h3','選択中の依頼をローカルAIで開発'),node('p','架空データ専用。既存DBは起動パネルの「既存DBの構造を解析」で取得した識別子を依頼に記載してください。接続情報は入力しないでください。一括処理はDB再解析後に「プロシージャ移植」と指定。動的INSERT、多重FOR、再帰の実行時循環判定、HTTP・JSON-RPC・PostgreSQL、同梱のOpenSSL DLLに対応。入出力例がない場合は起動パネルで.NET DLLとPythonまたはx64 DLLとJavaScriptを解析し、DB設計・互換解析の両識別子を依頼に貼り付けてください。x64 DLLは固定式・係数・多項式で一致しない場合、整数演算から式を復元して再照合します。一致しないときは起動パネルの「固定式にないDLLを数値CSVで照合」を使用します。資料がない場合は【解析資料なし】、追加資料を再承認する場合は【保留再解析】とDB設計・互換解析の両識別子を記載します。接続先やDLLのパスは依頼に記載しないでください。例「【自由描画】stock.qty 在庫合計が10未満なら赤、それ以外は緑の丸を表示」。新規の複数テーブルは【連携アプリ】と書き、親子の項目・参照先・画面の列数を指定します。Excel、SQLite、PostgreSQL、自由配置に対応。単一台帳は依頼の先頭に【業務アプリ】と書き、項目名・型・計算式を指定します。Excel入出力、専用SQLite、登録・編集・検索画面に対応。通常のJSON処理も利用できます。完了後は起動パネルの「成果物フォルダーを開く」から取得できます。'),build,status);
  const details=node('details'),summary=node('summary','対応する形式・入力時の注意');
  details.append(summary,ai.querySelector('p'));
  ai.append(details);
  guide.after(ai);
  const retry=node('button','状態を再確認');
  retry.type='button';retry.hidden=true;retry.onclick=()=>aiRequest();
  status.after(retry);
  const note=node('strong');
  build.before(note);
  let serial=0;
  async function aiRequest(start=false){
    const id=++serial;
    const row=data?.items.find(r=>r.item===select.value);
    ai.dataset.item=select.value;
    ai.hidden=!(row&&row.state==='approved'&&row.owner===data.user&&!row.requests?.length);
    if(ai.hidden)return;
    build.disabled=true;retry.hidden=true;
    note.textContent=(row.proposal||'').split('\n')[0].slice(0,58);
    status.dataset.state='checking';
    build.textContent=row.item+' 第'+row.revision+'版　AI開発・試験・ZIP作成';
    status.textContent=start?'開始中…':'状態を確認中…';
    try{
      const result=await post(start?'ai_build':'ai_status',{item:row.item,revision:row.revision});
      if(id!==serial)return;
      status.textContent=result.message||'承認済みです。実行するとPC内のOllamaに依頼内容を渡します。';
      status.dataset.state=result.state;
      if(result.state==='done'){
        status.textContent+='　起動パネルの「成果物フォルダーを開く」から取得できます。';
        build.textContent='同じ版で再作成';
      }
      if(result.state==='running'){
        setTimeout(()=>{if(id===serial)aiRequest()},1800);
        return;
      }
    }catch(e){
      if(id!==serial)return;
      status.textContent=e.message+'　再送前に状態を再確認してください。';
      retry.hidden=false;return;
    }
    if(id===serial)build.disabled=false;
  }
  select.addEventListener('change',()=>aiRequest());
  build.onclick=()=>{
    if(status.dataset.state==='done'&&!confirm('この版は作成済みです。別のZIPを作成しますか？'))return;
    aiRequest(true);
  };
  const dialog=byId('calendar-editor');
  const roles={dev:'担当者',qa:'承認者',pm:'管理者'};
  const nextKey='trial-guide-role';
  const recommended=byId('trial-'+sessionStorage.getItem(nextKey));
  if(recommended){
    recommended.classList.add('trial-next');
    recommended.prepend(node('span','次はこちら → '));
  }
  let data,target,marked;
  function mark(field) {
    marked?.classList.remove('trial-next');
    marked=field;
    marked?.classList.add('trial-next');
  }
  function point(label,description,button,field,go){
    title.textContent=label;
    hint.textContent=description;
    jump.textContent=button;
    jump.hidden=!field&&!go;
    target=field;
    mark(field);
    jump.onclick=go||(()=>{
      const card=target.closest('.wbs-item');
      if(card?.hidden)byId('item-clear').click();
      const fold=target.closest('details');
      if(fold)fold.open=true;
      target.scrollIntoView({block:'center',inline:'nearest'});
      target.focus({preventScroll:true});
    });
  }
  function role(id,description){
    sessionStorage.setItem(nextKey,id);
    point('次は「'+roles[id]+'」です',description,roles[id]+'へ切替',byId('trial-change'),()=>byId('trial-change').switchRole(id));
  }
  function update(){
    if(!data||dialog.open)return;
    const row=data.items.find(r=>r.item===select.value);
    sessionStorage.removeItem(nextKey);
    if(session.pending||data.vault?.stalled)return point('保存状態を確認してください','同じ依頼を再送せず、保管状況を確認してください。','保管状況へ',byId('vault-check').hidden?byId('vault-status'):byId('vault-check'));
    if(!row){
      if(!data.manager)return role('pm','管理者が新しい作業を割り当てます。');
      const f=byId('assign').elements;
      if(!f.namedItem('item').value.trim())return point('新規作業番号を入力','未使用の番号を指定します。例　demo02','番号欄へ',f.namedItem('item'));
      if(!Object.hasOwn(roles,f.owner.value))return point('担当者IDを入力','担当者は dev、管理者は pm です。親作業は任意です。','担当者欄へ',f.owner);
      return point('作業を割り当てる','番号と担当者を確認して「割り当てる」を押してください。','割当ボタンへ',byId('assign').querySelector('button'));
    }
    const id=row.item;
    const card=[...byId('items').children].find(c=>c.querySelector('summary code')?.textContent===id);
    const action=label=>[...card.querySelectorAll('button')].find(b=>b.textContent===label);
    const input=card.querySelector('textarea[data-item]:not([data-action])');
    const c=row.calendar;
    if(row.state==='submitted'){
      if(!data.approver)return role('qa','提出済みです。承認者が依頼内容を確認します。');
      return point('依頼内容を確認','内容に問題がなければ「この版を承認」を押してください。','作業カードへ',action('この版を承認'));
    }
    if(row.state!=='approved'){
      if(row.owner!==data.user)return role(row.owner,'作業の目的、内容、完了条件を入力します。');
      if(!input.value.trim())return point('依頼内容を入力','例　CSVの受注数量と売上を商品ごとに集計し、Excelに出力する。','依頼内容へ',input);
      return point('承認を依頼','入力内容を確認して「承認を依頼」を押します。','提出ボタンへ',action('承認を依頼'));
    }
    if(c?.percent===100)return point('完了しました','実績が100％で保存されています。次の作業は管理者が割り当てます。','',null);
    if(!c?.start&&!data.manager){
      if(row.owner!==data.user)return role(row.owner,'承認済み。担当者でAI開発できます。予定の登録は管理者から行えます。');
      if(!row.requests?.length)return point('承認済み　AI開発へ',id+' 第'+row.revision+'版。予定登録は任意です。','開発欄へ',build,()=>ai.scrollIntoView({block:'center'}));
      return point('追加依頼を確認','追加依頼があるためAI開発できません。','作業カードへ',card);
    }
    if(c?.start&&row.owner!==data.user)return role(row.owner,'予定は登録済みです。担当者が実績開始日と進捗率を入力します。');
    const task=[...byId('gantt').querySelectorAll('td button')].find(b=>b.textContent.startsWith(id+'　'));
    if(!task)return point('ガントの表示を確認','絞り込みを解除し、日程を入力する末端の作業を選んでください。','ガントへ',byId('gantt'));
    const progress=c?.percent||0;
    point(c?.start?'進捗を報告（現在 '+progress+'％）':'承認済み　次は予定を登録',
      c?.start?'実績開始日と進捗率を入力します。100％の場合は完了日と根拠も必要です。':'予定開始日と終了日を入力します。先行作業がなければ空欄で進めます。',
      c?.start?'実績を入力':'予定を入力',task,()=>task.click());
  }
  select.onchange=()=>{sessionStorage.setItem('trial-guide-item',select.value);update();};
  window.addEventListener('trial:board',event=>{
    data=event.detail;queueMicrotask(()=>aiRequest());
    const chosen=sessionStorage.getItem('trial-guide-item');
    const items=data.items;
    select.replaceChildren(...items.map(r=>new Option(r.item,r.item)));
    if(data.manager)select.add(new Option('新規割当',''));
    if([...select.options].some(o=>o.value===chosen))select.value=chosen;
    else if(items.length)select.value=(items.find(r=>r.state==='submitted'&&data.approver)||items.find(r=>r.owner===data.user&&r.calendar?.percent!==100)||items[0]).item;
    update();
  });
  byId('items').addEventListener('click',e=>{
    if(e.target.closest('button')?.textContent!=='承認を依頼')return;
    const field=e.target.closest('.wbs-item')?.querySelector('textarea[data-item]:not([data-action])');
    const duplicate=field&&data.items.find(r=>r.item!==field.dataset.item&&r.proposal?.trim()===field.value.trim()&&field.value.trim());
    if(duplicate&&!confirm(duplicate.item+' と依頼文が同じです。課題を確認してください。このまま提出しますか？'))e.stopImmediatePropagation();
  },true);
  byId('items').addEventListener('click',e=>{
    const item=e.target.closest('summary')?.querySelector('code')?.textContent;
    if(item&&item!==select.value){select.value=item;select.dispatchEvent(new Event('change'))}
  });
  byId('assign').addEventListener('submit',()=>sessionStorage.setItem('trial-guide-item',byId('assign').elements.namedItem('item').value));
  panel.addEventListener('input',e=>{
    if(e.target.closest('#assign') && data?.manager)select.value='';
    if(e.target.matches('textarea[data-item]:not([data-action])'))select.value=e.target.dataset.item;
    if(e.target.closest('#assign,#items')){
      sessionStorage.setItem('trial-guide-item',select.value);
      if(ai.dataset.item!==select.value)aiRequest();
      update();
    }
  });
  new MutationObserver(()=>{if(data&&!dialog.open)update();}).observe(byId('gantt'),{childList:true,subtree:true});
  dialog.addEventListener('close',update);
  window.addEventListener('trial:calendar',event=>{
    const {row,start,end,prior,actual,finish,percent,note}=event.detail;
    select.value=row.item;
    sessionStorage.setItem('trial-guide-item',row.item);
    const callout=node('div');
    callout.id='trial-calendar-help';
    callout.setAttribute('role','status');
    dialog.querySelector('h2').after(callout);
    const save=label=>[...dialog.querySelectorAll('button')].find(b=>b.textContent===label);
    const help=(field,message)=>{
      mark(field);
      callout.textContent=message;
      for(const e of dialog.querySelectorAll('[aria-describedby="trial-calendar-help"]'))e.removeAttribute('aria-describedby');
      field?.setAttribute('aria-describedby',callout.id);
    };
    const guideFields=()=>{
      if(!start.disabled&&(!row.c.start||percent.disabled||[start,end,prior].some(x=>x.value!==x.defaultValue))){
        if(!start.value)return help(start,'① 予定開始日を入力してください。例　2026/12/21');
        if(!end.value||end.value<start.value)return help(end,'② 予定終了日は開始日以降にします。例　2026/12/25');
        return help(save('予定だけ保存'),'③ 先行作業がなければ空欄で「予定だけ保存」を押してください。');
      }
      if(percent.disabled)return help(null,row.c.start?'実績は担当者が入力します。':'予定は管理者が登録します。');
      if(!actual.value&&percent.value!=='0')return help(actual,'実績開始日を入力してください。');
      if(!actual.value&&!row.c.actual&&!percent.valueAsNumber)return help(actual,'① 作業を始めた日を入力してください。');
      if(!percent.value||!percent.validity.valid||percent.valueAsNumber<0||percent.valueAsNumber>100||(!+percent.value&&actual.value))
        return help(percent,'② 進捗率を整数で入力します。例　30（未開始は開始日なしで0）');
      if(+percent.value===100){
        if(!finish.value||finish.value<actual.value)return help(finish,'完了日を実績開始日以降で入力してください。');
        if(!note.value.trim())return help(note,'完了根拠を入力します。例　集計結果を全件照合済み。');
      }
      if(note.value.length>200)return help(note,'実績メモを200文字以内にしてください。');
      help(save('実績だけ保存'),+percent.value===100?'完了日と根拠を確認し「実績だけ保存」を押してください。':'③ メモは任意です。例　CSV読込が完了。「実績だけ保存」で反映します。');
    };
    dialog.oninput=guideFields;
    guideFields();
  });
});
