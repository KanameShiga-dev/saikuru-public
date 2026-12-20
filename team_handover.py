"""Owner-only offline handover exercises for the shared WBS."""
from contextlib import closing
import json
import sqlite3


def setup(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS handover_events (
          id INTEGER PRIMARY KEY, project TEXT, item TEXT, revision INTEGER, owner TEXT,
          source TEXT, action TEXT, state TEXT, quantity INTEGER, checkpoint INTEGER,
          recovery TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE INDEX IF NOT EXISTS handover_scope ON handover_events(project,item,revision,owner,id);
        CREATE TABLE IF NOT EXISTS handover_drafts (
          source TEXT PRIMARY KEY, quantity INTEGER, created TEXT DEFAULT CURRENT_TIMESTAMP);
    """)


def status(db,scope):
    last = db.execute("""SELECT * FROM handover_events WHERE project=? AND item=? AND revision=?
                         AND owner=? ORDER BY id DESC LIMIT 1""",scope).fetchone()
    report = db.execute("""SELECT rowid,run_id,report FROM vm_reports WHERE project=? AND item=?
                           AND revision=? AND owner=? ORDER BY rowid DESC LIMIT 1""",scope).fetchone()
    if not report:
        return None
    agent = json.loads(report['report']).get('agent',{})
    delay = next((r for r in agent.get('checks',[]) if r['scenario']=='delay'),{})
    verified = (agent.get('passed') and delay.get('status')=='timeout' and delay.get('rows')==0
                and type(delay.get('elapsed_ms')) is int)
    if not last or (last['state'] in ('restored','closed') and verified and report['run_id'] not in (last['source'],last['recovery'])):
        if not verified:
            return None
        return dict(source=report['run_id'],step=0,state='timeout',quantity=agent['quantity'],
                    delay_ms=delay['elapsed_ms'],actions=['take'],history=[],draft=None)
    state = last['state']
    actions = {'manual':['correct','pause','save','close'],'paused':['resume','close'],'saved':['close'],'restored':[],'closed':[]}[state]
    if (state=='saved' and verified and report['rowid']>last['checkpoint']
            and any(r['scenario']=='success' and r['passed'] for r in agent['checks'])):
        actions=['restore']
    history=[dict(r) for r in db.execute("""SELECT action,quantity,created FROM handover_events
                                           WHERE source=? ORDER BY id""",(last['source'],))]
    draft=db.execute('SELECT quantity FROM handover_drafts WHERE source=?',(last['source'],)).fetchone()
    return dict(source=last['source'],step=last['id'],state=state,quantity=last['quantity'],
                actions=actions,history=history,draft=draft[0] if draft else None,
                recovery=report['run_id'] if actions==['restore'] else last['recovery'])


def change(path,project,actor,body):
    item,revision=body.get('item'),body.get('revision')
    if not isinstance(item,str) or type(revision) is not int or type(body.get('step')) is not int:
        raise ValueError('作業と操作番号を確認してください。')
    scope=(project,item,revision,actor)
    with closing(sqlite3.connect(path)) as db,db:
        db.row_factory=sqlite3.Row
        db.execute('BEGIN IMMEDIATE')
        current=db.execute("""SELECT owner,state,revision FROM revisions WHERE project=? AND item=?
                              ORDER BY revision DESC LIMIT 1""",(project,item)).fetchone()
        if not current or tuple(current)!=(actor,'approved',revision):
            raise PermissionError('現行の承認済み作業の担当者だけが引き継げます。')
        view=status(db,scope)
        action=body.get('operation')
        if not view or body.get('source')!=view['source'] or body['step']!=view['step'] or action not in view['actions']:
            raise ValueError('状態が変わりました。再読込して最新の手動対応を確認してください。')
        if action in ('take','save','restore'):
            machine=db.execute('SELECT state FROM vm_bindings WHERE project=? AND item=?',(project,item)).fetchone()
            if machine and machine[0]!='stopped':
                raise ValueError('先に実行予約と環境の停止状態を確認してください。')
        quantity=view['quantity']
        if action=='correct':
            quantity=body.get('quantity')
            if type(quantity) is not int or not 1<=quantity<=9 or quantity==view['quantity']:
                raise ValueError('訂正後の数量を1～9の異なる整数で指定してください。')
        if action=='save':
            if type(body.get('quantity')) is not int or body.get('quantity')!=quantity:
                raise ValueError('数量を訂正してから保存してください。')
            db.execute('INSERT INTO handover_drafts(source,quantity) VALUES (?,?)',(view['source'],quantity))
        if action=='restore' and body.get('recovery')!=view['recovery']:
            raise ValueError('復旧試験の結果が更新されました。')
        state=dict(take='manual',correct='manual',pause='paused',resume='manual',save='saved',restore='restored',close='closed')[action]
        checkpoint=db.execute('SELECT coalesce(max(rowid),0) FROM vm_reports').fetchone()[0]
        db.execute("""INSERT INTO handover_events(project,item,revision,owner,source,action,state,quantity,checkpoint,recovery)
                      VALUES (?,?,?,?,?,?,?,?,?,?)""",
                   (*scope,view['source'],action,state,quantity,checkpoint,view.get('recovery')))
        return status(db,scope)
