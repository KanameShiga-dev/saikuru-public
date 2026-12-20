"""Check business outputs against WBS-linked expectations outside the VM."""
import json
import re

from team_attachments import screen_sensitive


def indexed(rows, key):
    if not isinstance(rows,list):
        raise ValueError('配列ではありません')
    result = {}
    for row in rows:
        if not isinstance(row,dict) or type(row.get(key)) not in (str,int) or row[key]=='':
            raise ValueError('識別列が不正です')
        if row[key] in result:
            raise ValueError('二重登録')
        result[row[key]] = json.dumps(row,sort_keys=True,allow_nan=False)
    return result


def plan(db, project, active, tickets, additional):
    saved = db.execute('SELECT scenario FROM integration_versions WHERE project=? AND version=?',
                       (project,active)).fetchone()
    previous = json.loads(saved[0]) if saved else {}
    specs = set(previous.get('specs',[]))
    for ticket in tickets:
        row = db.execute("""SELECT d.specs FROM vm_queue q JOIN row_details d
            USING(project,item,revision) WHERE q.project=? AND q.ticket=?""",(project,ticket)).fetchone()
        if row:
            specs.update(json.loads(row[0]))
    if len({s.partition('@')[0] for s in specs}) != len(specs):
        raise ValueError('同じ仕様の複数の版は統合できません。')
    checks = previous.get('checks',[])
    if not isinstance(additional,list) or len(additional)+len(checks)>12:
        raise ValueError('横断試験は合計12件までの配列で指定してください。')
    for check in additional:
        if (not isinstance(check,dict) or set(check)!={'file','key','expected'}
                or not isinstance(check['file'],str) or not re.fullmatch(r'[\w-]{1,60}\.json',check['file'],re.ASCII)
                or not isinstance(check['key'],str) or not re.fullmatch(r'[\w.-]{1,64}',check['key'])):
            raise ValueError('横断試験の file・key・expected を確認してください。')
        if any(c['file']==check['file'] for c in checks):
            raise ValueError('既存の回帰試験と同じファイルを重複指定できません。')
        indexed(check['expected'],check['key'])
        screen_sensitive(check['file'],json.dumps(check,ensure_ascii=False))
        checks.append(check)
    if len(specs)>=2 and not checks:
        raise ValueError('複数仕様の統合には業務シナリオの期待結果が必要です。')
    if checks and len(specs)<2:
        raise ValueError('横断試験には異なる仕様を2件以上関連付けてください。')
    return dict(specs=sorted(specs),checks=checks)


def evaluate(plan, artifacts):
    results = []
    for check in plan['checks']:
        name,key = check['file'],check['key']
        expected = indexed(check['expected'],key)
        reason = '一致'
        if name not in artifacts:
            reason = '成果物なし'
        else:
            try:
                actual = indexed(json.loads(artifacts[name]),key)
            except (json.JSONDecodeError,RecursionError):
                reason = 'JSON形式不正'
            except ValueError as exc:
                reason = str(exc) if str(exc) in ('二重登録','識別列が不正です','配列ではありません') else '値が不正です'
            else:
                if expected.keys()!=actual.keys():
                    reason = '登録の不足または余分な登録'
                elif expected!=actual:
                    reason = '登録内容の不一致'
        results.append(dict(file=name,key=key,passed=reason=='一致',reason=reason))
    return dict(specs=plan['specs'],results=results)
