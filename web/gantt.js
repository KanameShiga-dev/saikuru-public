'use strict';
function drawGantt(root, source, edit) {
  const day=86400000;
  const today=new Date().toLocaleDateString('sv-SE',{timeZone:'Asia/Tokyo'});
  const num=d=>Date.parse(d+'T00:00:00Z')/day;
  const label=n=>new Date(n*day).toISOString().slice(0,10);
  function el(tag,text='',cls='') {
    const node=document.createElement(tag);
    node.textContent=text;
    node.className=cls;
    return node;
  }
  const children=new Map();
  const rows=source.map(r=>({...r,c:r.calendar || {percent:0,prior:r.predecessor?[r.predecessor]:[]}}));
  for(const row of rows) {
    if(!children.has(row.parent)) children.set(row.parent,[]);
    children.get(row.parent).push(row);
  }
  const leaves=rows.filter(r=>!children.has(r.item));
  const done=leaves.filter(r=>r.c.percent===100).length;
  const average=list=>Math.floor(list.reduce((s,r)=>s+r.c.percent,0)/Math.max(1,list.length));
  const min=dates=>dates.filter(Boolean).sort()[0];
  const max=dates=>dates.filter(Boolean).sort().at(-1);
  for(const r of rows.slice().reverse()) {
    const group=children.get(r.item);
    if(!group) continue;
    r.group=group.flatMap(k=>k.group || [k]);
    const all=r.group.map(k=>k.c);
    r.c={...r.c,start:min(all.map(k=>k.start))||r.c.start,end:max(all.map(k=>k.end))||r.c.end,
      actual:min(all.map(k=>k.actual)),finish:all.every(k=>k.finish)?max(all.map(k=>k.finish)):'',
      percent:average(r.group),note:r.group.filter(k=>k.c.percent===100).length+' / '+all.length+' 件完了'};
  }
  const first=num(min(rows.flatMap(r=>[r.c.start,r.c.actual]))||today);
  const last=num(max(rows.flatMap(r=>[r.c.end,r.c.finish,r.c.actual&&!r.c.finish?today:'']))||today);
  const late=r=>r.c.end && r.c.end<today && r.c.percent<100;
  const previous = [...root.querySelectorAll('.gt-tools select')].map(s=>s.value);
  root.replaceChildren();
  if (!rows.length) {root.append(el('p','作業を登録すると日程を表示します。'));return;}
  const tools=el('div','','gt-tools');
  const who=el('select'),filter=el('select'),scale=el('select');
  for (const [s,t] of [[who,'担当者'],[filter,'状態'],[scale,'表示単位']]) s.setAttribute('aria-label',t);
  who.add(new Option('全担当',''));
  new Set(rows.map(r=>r.owner)).forEach(k=>who.add(new Option(k,k)));
  ['すべて','未完了','遅延','完了'].forEach(k=>filter.add(new Option(k,k)));
  filter.value='すべて';
  for (const [name,value] of [['日',1],['週',7],['30日',30]]) scale.add(new Option(name,value));
  scale.value=last-first>120?'30':last-first>28?'7':'1';
  [who,filter,scale].forEach((select,i)=>{
    if([...select.options].some(o=>o.value===previous[i])) select.value=previous[i];
  });
  const count=el('strong',average(leaves)+'%　｜　完了 '+done+' / '+leaves.length+' 件　｜　遅延 '+leaves.filter(late).length+' 件');
  tools.append(count,who,filter,scale);
  const viewport=el('div','','gt-scroll');
  viewport.tabIndex=0;
  viewport.setAttribute('role','region');
  viewport.setAttribute('aria-label','日程表。左右にスクロールできます');
  const key=el('div','上段　予定　　下段　実績　　縦線　今日　　進捗率は末端作業の平均','gt-key');
  root.append(tools,key,viewport);
  function render(){
    viewport.replaceChildren();
    const step=Math.max(Number(scale.value),Math.ceil((last-first+1)/400));
    const ticks=Math.ceil((last-first+1)/step);
    const table=el('table','','gt-table');
    const header=table.createTHead().insertRow();
    for(const s of ['WBS ／ 作業','担当','先行','進捗','日程　'+label(first)+' ～ '+label(last),'予定期間','実績期間','完了条件・実績'])header.append(el('th',s));
    const axis=header.children[4];
    axis.textContent='';
    const line=el('div','','gt-axis');
    line.style.width=Math.max(380,44*ticks)+'px';
    for(let i=0;i<ticks;i++){
      const d=label(first+i*step);
      const mark=el('span',d.slice(5).replace('-','/'));
      mark.title=d;
      line.append(mark);
    }
    axis.append(line);
    const body=table.createTBody();

    const matches=r=>(!who.value || who.value===r.owner) &&
        (filter.value==='すべて'||(filter.value==='未完了'?r.c.percent<100:filter.value==='完了'?r.c.percent===100:late(r)));
    for(const r of rows){
      if(!matches(r) && !r.group?.some(matches))continue;
      const c=r.c;
      const tr=body.insertRow();
      tr.className=r.group?'gt-parent':'';
      const title=tr.insertCell();
      const name=r.title || (r.proposal||'').split(' ／ ')[0] || '未起案';
      title.style.paddingLeft=(8+(r.depth||0)*16)+'px';
      const text=r.item+'　'+name;
      if(edit && !r.group){
        const b=el('button',text);
        b.type='button';
        b.onclick=()=>edit(r);
        title.append(b);
      } else title.textContent=text;
      tr.insertCell().textContent=r.owner;
      tr.insertCell().textContent=c.prior.join(', ')||'—';
      tr.insertCell().textContent=c.percent+'%'+(late(r)?' 遅延':'');
      const track=tr.insertCell();
      track.className='gt-track';
      track.style.backgroundSize=(100/ticks)+'% 100%';
      const pos=d=>100*(num(d)-first)/(ticks*step);
      function bar(start,end,cls){
        if(!start)return;
        const bar=el('i','',cls);
        bar.style.left=pos(start)+'%';
        bar.style.width=Math.max(0,pos(end)-pos(start)+100/(ticks*step))+'%';
        bar.title=start+' ～ '+end;
        track.append(bar);
      }
      bar(c.start,c.end,'gt-plan');
      bar(c.actual,c.finish||today,late(r)?'gt-late':'gt-actual');
      if(pos(today)>=0 && pos(today)<100){
        const marker=el('i','','gt-now');
        marker.style.left=pos(today)+'%';
        track.append(marker);
      }
      tr.insertCell().textContent=c.start?c.start+' ～ '+c.end:'未設定';
      tr.insertCell().textContent=c.actual?c.actual+' ～ '+(c.finish||'進行中'):'—';
      tr.insertCell().textContent=[r.goal || (r.proposal||'').split(' ／ ')[1],c.note].filter(Boolean).join(' ｜ ');
    }
    if(!body.rows.length){
      const empty=table.createCaption();
      empty.textContent='該当する作業はありません。担当者または状態を変更してください。';
    }
    viewport.append(table);
  }
  who.onchange=filter.onchange=scale.onchange=render;
  render();
}
