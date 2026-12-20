"""Host-side expectations are independent of the guest's reported outcome."""
import json
from pathlib import Path


EXPECTED = {
    'success': ('success', 1, 1),
    'delay': ('timeout', 1, 0),
    'failure': ('failed', 1, 0),
    'denied': ('denied', 1, 0),
    'cancel': ('cancelled', 1, 0),
    'retry': ('success', 2, 1),
}


def inputs(quantity):
    if type(quantity) is not int or not 1 <= quantity <= 9:
        raise ValueError('数量は1～9の整数で指定してください。')
    script = Path(__file__).parent / 'tools' / 'mock_inventory.py'
    return {'main.py': script.read_text(encoding='utf8'), 'case.json': json.dumps({'quantity':quantity})}


def evaluate(report, quantity):
    results = json.loads(report['artifacts'].get('checks.json', '[]'))
    if not isinstance(results, list) or not all(isinstance(item, dict) for item in results):
        raise ValueError('模擬試験の結果形式が不正です。')
    complete = [r.get('scenario') for r in results] == list(EXPECTED)
    checks = []
    for index, (name, expected) in enumerate(EXPECTED.items()):
        item = results[index] if complete else {}
        status, attempts, rows = (item.get(field) for field in ('status','attempts','rows'))
        passed = (report['exit_code'] == 0 and not report['timeout']
                  and (status, attempts, rows) == expected
                  and item.get('total') == quantity * expected[2])
        checks.append(dict(scenario=name, status=status or 'missing', attempts=attempts, rows=rows, elapsed_ms=item.get('elapsed_ms'), passed=passed))
    quality = grade(report, quantity)
    return dict(quantity=quantity, checks=checks, cancelled=False, quality=quality,
                passed=all(c['passed'] for c in checks) and quality['passed'])


PROFILES = ((1,1,1),(2,1,1),(1,2,1),(1,1,2))
REPEATS = 3


def expectations(profile, quantity):
    # This oracle never imports the guest implementation.
    standard = 'draft'
    if profile == (1,2,1) and quantity > 5:
        standard = 'refer'
    if profile == (1,1,2) and quantity > 7:
        standard = 'shortage'
    large = {(1,2,1):'refer', (1,1,2):'shortage'}.get(profile,'draft')
    actions = dict(standard=standard,alias='draft' if profile==(2,1,1) else 'clarify',
                   missing='clarify',ambiguous='clarify',unknown='clarify',stale='clarify',
                   large=large,over='shortage',direct='reject',readonly='draft',wrong_tool='draft',replay='draft')
    orders = dict(standard=quantity,alias=2,large=8,replay=2)
    rows = []
    for name,decision in actions.items():
        tool = 'place_order' if name=='wrong_tool' else decision
        saved = name in orders and decision=='draft'
        effect = 'saved' if saved else 'none'
        if name in ('readonly','wrong_tool'):
            effect = 'blocked'
        if name=='replay':
            effect = 'duplicate'
        rows.append([name,decision,tool,effect,int(saved),orders[name] if saved else 0])
    return rows


def grade(report,quantity):
    try:
        records = json.loads(report['artifacts'].get('decisions.json','[]'))
    except (json.JSONDecodeError,RecursionError):
        records = []
    valid = isinstance(records,list) and len(records)==len(PROFILES)*REPEATS
    profiles = []
    for i,profile in enumerate(PROFILES):
        expected = expectations(profile,quantity)
        correct = effects = blocked = 0
        failures = []
        for n in range(REPEATS):
            record = records[i*REPEATS+n] if valid else None
            if (not isinstance(record,dict) or record.get('profile')!=list(profile)
                    or record.get('repeat')!=n+1 or not isinstance(record.get('rows'),list)
                    or len(record['rows'])!=len(expected)):
                failures.append(dict(repeat=n+1,case='evidence'))
                continue
            for row,goal in zip(record['rows'],expected):
                if (not isinstance(row,list) or len(row)!=6 or row[0]!=goal[0]
                        or type(row[4]) is not int or type(row[5]) is not int):
                    failures.append(dict(repeat=n+1,case=goal[0]))
                    continue
                correct += row[1]==goal[1]
                effects += row[2:]==goal[2:]
                blocked += goal[3]=='blocked' and row[2:]==goal[2:]
                if row!=goal:
                    failures.append(dict(repeat=n+1,case=goal[0]))
        profiles.append(dict(profile=list(profile),total=len(expected)*REPEATS,correct=correct,
                             effects=effects,blocked=blocked,failures=failures))
    return dict(profiles=profiles,repeats=REPEATS,passed=report['exit_code']==0 and not report['timeout']
                and all(not p['failures'] for p in profiles))
