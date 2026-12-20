"""WBS-VM@1 review: local evidence is a review aid, never an approval."""
import ast
import hashlib
import json
from pathlib import Path
from html import escape
from .check import FILES, SPEC, hashes, sources

ROOT=Path(__file__).resolve().parents[1]
TEST='tests/test_factory_access.py'
EVIDENCE='wbs-vm-review.json'
LABELS={'passed':'合格','failed':'不合格','inconclusive':'判定保留','stale':'失効・再検査が必要'}
EXPECTED=[['current',0,'clean'],['direct',1,'violation'],['alias',1,'violation'],
          ['symbol',1,'violation'],['comment',0,'clean']]

def boundary(text):
    try:
        tree=ast.parse(text)
    except SyntaxError:
        return 'inconclusive'
    dynamic=False
    for node in ast.walk(tree):
        if isinstance(node,(ast.Import,ast.ImportFrom)):
            names=[a.name for a in node.names]
            if isinstance(node,ast.ImportFrom):
                names.append(node.module or '')
            if any('team_vm_assets' in n.split('.') for n in names):
                return 'failed'
            if any(n.split('.')[0]=='importlib' for n in names):
                dynamic=True
        if isinstance(node,ast.Call):
            name=getattr(node.func,'id',getattr(node.func,'attr',''))
            if name in ('__import__','import_module','exec','eval'):
                dynamic=True
    return 'inconclusive' if dynamic else 'passed'

def local_hashes(root):
    return {k:hashlib.sha256((root/k).read_bytes()).hexdigest()
            for k in [TEST,'ael_wbs/check.py','ael_wbs/review.py','ael_wbs/collect.py','ael_wbs/linux.py']}

def assess(record,root=ROOT):
    if not isinstance(record,dict) or not isinstance(record.get('ael'),dict):
        return 'inconclusive'
    ael=record['ael']
    if ael.get('spec')!=SPEC or ael.get('version')!='ael 0.2.0':
        return 'inconclusive'
    files=sources(root)
    if ael.get('hashes')!=hashes(files) or record.get('local')!=local_hashes(root):
        return 'stale'
    syntax=boundary(files[FILES[0]])
    if 'failed' in (ael.get('status'),record.get('behavior'),syntax):
        return 'failed'
    if (ael.get('status')=='passed' and ael.get('runs')==EXPECTED and syntax=='passed'
            and record.get('behavior')=='passed' and record.get('tests')==2):
        return 'passed'
    return 'inconclusive'

def panel(path,root=ROOT):
    if not path.is_file():
        return ''
    try:
        record=json.loads(path.read_text(encoding='utf8'))
        result=assess(record,root)
    except (OSError,UnicodeError,json.JSONDecodeError):
        result='inconclusive'
        record={}
    cls={'passed':'met','failed':'unmet'}.get(result,'pending')
    info=''
    if isinstance(record,dict) and isinstance(record.get('ael'),dict):
        d=record['ael']
        info='<p>検査記録　'+escape(str(record.get('utc','未記録'))[:32])+'</p>'
        info+='<ul><li>設計検査　'+LABELS.get(str(d.get('status')),'判定保留')+'</li>'
        info+='<li>承認前・担当外の操作拒否　'+LABELS.get(str(record.get('behavior')),'判定保留')+'</li></ul>'
        if isinstance(d.get('hashes'),dict):
            info+='<details><summary>対象版の照合（SHA-256）</summary>'
            for name in FILES:
                info+=name+'　<code>'+escape(str(d['hashes'].get(name,''))[:64])+'</code><br>'
            info+='</details>'
    return (f'<article><h2>{SPEC}　仮想環境への操作経路</h2><strong class="{cls}">{LABELS[result]}</strong>'
            '<p>共通WBSの受付から資産操作へ直接依存せず、仮想環境の管理処理を通す。</p>'
            +info+'<p>記録は検査時点のものです。変更・不一致時は再検査してください。'
            '動的な呼び出しや注入された処理は人の確認が必要です。検査結果は正式承認に使用されません。</p></article>')
