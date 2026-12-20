'use strict';
// 共通ヘッダーの「その他」メニュー（2026-10-03 UI改善）。処理はメニュー内の各ボタンが持つ既存のIDに任せる。
(()=>{
  const routes=[['/','作業ボード'],['/ledger','プロジェクト台帳'],['/history','プロジェクト履歴'],
    ['/shared-wbs','共通WBS'],['/spec-reviews','仕様レビュー'],['/skills','スキル一覧'],['/context-optimization','画像化設定']];
  for(const nav of document.querySelectorAll('.app-tabs')){
    const debug=nav.querySelector('.debug-tab');
    for(const [href,label] of routes){
      const link=nav.querySelector('a[href="'+href+'"]')||document.createElement('a');
      link.href=href;
      link.textContent=label;
      if(location.pathname===href)link.setAttribute('aria-current','page');
      nav.insertBefore(link,debug);
    }
    const current=nav.querySelector('[aria-current="page"]');
    if(current)nav.scrollLeft=Math.max(0,current.offsetLeft-nav.offsetLeft-20);
  }
  const skip=document.createElement('a');
  skip.href='#content';skip.className='skip-link';skip.textContent='本文へ移動';
  document.body.prepend(skip);
  for(const menu of document.querySelectorAll('.app-menu')){
    const toggle=menu.querySelector('.app-menu-button'),list=menu.querySelector('.app-menu-list');
    if(!toggle||!list)continue;
    const close=(focus)=>{list.hidden=true;toggle.setAttribute('aria-expanded','false');if(focus)toggle.focus();};
    toggle.addEventListener('click',()=>{const open=list.hidden;list.hidden=!open;toggle.setAttribute('aria-expanded',String(open));if(open)list.querySelector('button:not([disabled])')?.focus();});
    list.addEventListener('click',e=>{if(e.target.closest('button'))close(false);});
    document.addEventListener('click',e=>{if(!menu.contains(e.target))close(false);});
    document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!list.hidden)close(true);});
  }
})();
