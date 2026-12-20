"""Project-local calendar plans and separately reported work progress."""
from datetime import date
import json
from contextlib import closing
import sqlite3
from team_attachments import screen_sensitive


def setup(db):
    db.execute("""CREATE TABLE IF NOT EXISTS wbs_calendar (
        project TEXT, item TEXT, revision INTEGER, serial INTEGER, info TEXT, actor TEXT,
        created TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(project,item,revision,serial))""")


def load(db, project):
    return {item:dict(json.loads(info),serial=serial) for item,serial,info in db.execute("""
        SELECT c.item,c.serial,c.info FROM wbs_calendar c WHERE c.project=? AND
        c.revision=(SELECT max(revision) FROM revisions WHERE project=c.project AND item=c.item)
        AND c.serial=(SELECT max(serial) FROM wbs_calendar WHERE project=c.project
                    AND item=c.item AND revision=c.revision)""",(project,))}


def day(value):
    if not isinstance(value,str) or len(value)!=10 or date.fromisoformat(value).isoformat()!=value:
        raise ValueError('日付を年月日で指定してください。')
    return value


def update(path, project, actor, manager, body):
    item = body.get('item')
    if not isinstance(item,str):
        raise ValueError('作業を選んでください。')
    with closing(sqlite3.connect(path)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        assignments = {k:(owner,rev,state) for k,owner,rev,state in db.execute("""
            SELECT item,owner,revision,state FROM revisions r WHERE project=? AND revision=(
            SELECT max(revision) FROM revisions WHERE project=r.project AND item=r.item)""",(project,))}
        calendar = load(db,project)
        info = calendar.get(item,dict(serial=0,percent=0,actual='',finish='',note=''))
        serial = info.pop('serial')
        if item not in assignments or assignments[item][1]!=body.get('revision') or serial!=body.get('serial'):
            raise ValueError('作業版または日程が変わりました。再読込してください。')
        owner,rev,state = assignments[item]
        if body['action']=='calendar_plan':
            if not manager:
                raise PermissionError('案件責任者だけが予定を変更できます。')
            start,end = day(body.get('start')),day(body.get('end'))
            prior = body.get('prior')
            if (end<start or not isinstance(prior,list) or any(not isinstance(k,str) or k not in assignments for k in prior)
                    or len(set(prior))!=len(prior)):
                raise ValueError('予定期間と先行作業を確認してください。')
            seen,stack = set(),prior.copy()
            while stack:
                key = stack.pop()
                if key==item:
                    raise ValueError('先行作業が循環しています。')
                if key not in seen:
                    seen.add(key)
                    stack.extend(calendar.get(key,{}).get('prior',[]))
            info.update(start=start,end=end,prior=prior)
        else:
            if actor!=owner or state!='approved':
                raise PermissionError('承認済みの現担当者だけが実績を入力できます。')
            if 'start' not in info:
                raise ValueError('先に予定を登録してください。')
            percent,note = body.get('percent'),body.get('note')
            if type(percent) is not int or not 0<=percent<=100 or not isinstance(note,str) or len(note)>200:
                raise ValueError('進捗率は0～100、実績メモは200文字以内です。')
            actual = day(body.get('actual')) if percent else ''
            finish = day(body.get('finish')) if percent==100 else ''
            if finish and (finish<actual or not note.strip()):
                raise ValueError('実績期間と完了の根拠を確認してください。')
            screen_sensitive('progress',note)
            info.update(percent=percent,actual=actual,finish=finish,note=note.strip())
        db.execute('INSERT INTO wbs_calendar(project,item,revision,serial,info,actor) VALUES(?,?,?,?,?,?)',
                   (project,item,rev,serial+1,json.dumps(info),actor))
        return dict(serial=serial+1)
