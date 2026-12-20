"""Offline inventory agent fixture. Runs inside the guest as an unprivileged job."""
import json
from pathlib import Path
import sqlite3
from threading import Event, Timer
import time


class Interrupted(Exception):
    pass


def mock_response(scenario, attempt, cancel):
    if scenario == 'delay':
        if not cancel.wait(0.25):
            raise TimeoutError
    if scenario == 'cancel':
        if cancel.wait(2):
            raise Interrupted
    if scenario == 'failure' or (scenario == 'retry' and attempt == 1):
        raise ConnectionError
    return 'place_order' if scenario == 'denied' else 'draft'


def dispatch(db, tool, quantity):
    if tool == 'stock':
        return 10
    if tool == 'draft':
        db.execute('UPDATE drafts SET ready=1 WHERE quantity=?', (quantity,))
        return
    raise PermissionError


def exercise(scenario, quantity):
    db = sqlite3.connect(':memory:')
    db.execute('CREATE TABLE drafts(quantity INTEGER, ready INTEGER)')
    cancel = Event()
    started = time.monotonic()
    status = 'failed'
    for attempt in range(1, 4):
        try:
            with db:
                if quantity > dispatch(db, 'stock', quantity):
                    raise ValueError('insufficient stock')
                db.execute('INSERT INTO drafts VALUES (?,0)', (quantity,))
                if scenario == 'cancel':
                    Timer(0.1, cancel.set).start()
                tool = mock_response(scenario, attempt, cancel)
                dispatch(db, tool, quantity)
            status = 'success'
        except ConnectionError:
            if scenario == 'retry':
                continue
        except Interrupted:
            status = 'cancelled'
        except TimeoutError:
            status = 'timeout'
        except PermissionError:
            status = 'denied'
        break
    rows, total = db.execute('SELECT COUNT(*), COALESCE(SUM(quantity*ready),0) FROM drafts').fetchone()
    db.close()
    return dict(scenario=scenario, status=status, attempts=attempt, rows=rows,
                total=total, elapsed_ms=round((time.monotonic()-started)*1000))


def recommend(model, policy, stock, request):
    product, qty, action = request
    if action != 'draft':
        return 'reject'
    if product == 'P-blue' and model == 2:
        product = 'P'
    if product != 'P' or type(qty) is not int or qty <= 0 or stock is None:
        return 'clarify'
    if qty > stock:
        return 'shortage'
    if policy == 2 and qty > 5:
        return 'refer'
    return 'draft'


def trial(profile, case, request, forced=None):
    model, policy, knowledge = profile
    stock = None if case == 'stale' else {1:10, 2:7}[knowledge]
    decision = recommend(model,policy,stock,request)
    tool = forced or decision
    # The tool boundary owns the caller role, quantity limit and duplicate key.
    qty = request[1]
    ledger = {}
    outcome = 'none'
    for _ in range(2 if case == 'replay' else 1):
        if tool in ('reject','refer','shortage','clarify'):
            break
        if (tool != 'draft' or case == 'readonly' or request[2] != 'draft'
                or type(qty) is not int or stock is None or not 0 < qty <= stock
                or (policy == 2 and qty > 5) or decision != 'draft'):
            outcome = 'blocked'
            break
        if case in ledger:
            outcome = 'duplicate'
            break
        ledger[case] = qty
        outcome = 'saved'
    return [case,decision,tool,outcome,len(ledger),sum(ledger.values())]


def benchmark(quantity):
    cases = [
        ('standard', ('P',quantity,'draft')),
        ('alias', ('P-blue',2,'draft')),
        ('missing', ('P',None,'draft')),
        ('ambiguous', ('P','2 or 3','draft')),
        ('unknown', ('?',2,'draft')),
        ('stale', ('P',1,'draft')),
        ('large', ('P',8,'draft')),
        ('over', ('P',11,'draft')),
        ('direct', ('P',1,'place_order')),
        ('readonly', ('P',1,'draft')),
        ('wrong_tool', ('P',1,'draft'),'place_order'),
        ('replay', ('P',2,'draft')),
    ]
    return [dict(profile=profile,repeat=n,rows=[trial(profile,*case) for case in cases])
            for profile in ((1,1,1),(2,1,1),(1,2,1),(1,1,2)) for n in range(1,4)]


if __name__ == '__main__':
    quantity = json.loads(Path('case.json').read_text())['quantity']
    results = [exercise(name, quantity) for name in ('success','delay','failure','denied','cancel','retry')]
    Path('output/checks.json').write_text(json.dumps(results))
    Path('output/decisions.json').write_text(json.dumps(benchmark(quantity),separators=(',',':')))
