"""Offline acceptance checks. Only the controller sees paths and expected results."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


def evaluate(module, spec, criterion, kind, inputs, expected, timeout=5):
    report = dict(spec=spec, criterion=criterion, kind=kind, status='pending',
                  module_sha256=hashlib.sha256(module).hexdigest(),
                  case_sha256=hashlib.sha256(json.dumps([inputs, expected]).encode()).hexdigest())
    node = shutil.which('node')
    if not node:
        return dict(report, reason='runtime_unavailable')
    command = [node, '--max-old-space-size=64', '--wasm-max-mem-pages=256',
               '--wasm-max-table-size=4096', '--no-wasm-tier-up',
               str(Path(__file__).with_name('sandbox_runner.cjs').resolve()), kind, *map(str, inputs)]
    environment = {key: os.environ[key] for key in ('SystemRoot', 'WINDIR') if key in os.environ}
    try:
        with tempfile.TemporaryDirectory() as work:
            result = subprocess.run(command, input=module, cwd=work, env=environment,
                                    capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return dict(report, reason='timeout')
    except OSError:
        return dict(report, reason='runtime_unavailable')
    if result.returncode == 20:
        return dict(report, reason='imports_denied')
    if result.returncode or not re.fullmatch(rb'-?[0-9]+', result.stdout):
        return dict(report, reason='execution_failed')
    actual = int(result.stdout)
    return dict(report, status='met' if actual == expected else 'unmet', actual=actual, expected=expected)


def int32(value):
    number = int(value)
    if not -(2**31) <= number < 2**31:
        raise argparse.ArgumentTypeError('32-bit integer required')
    return number


def read_module(path, parser):
    with path.open('rb') as stream:
        module = stream.read(1048577)
    if len(module) > 1048576:
        parser.error('module exceeds 1 MiB')
    return module


def validate_plan(plan, baseline=None):
    if not isinstance(plan, dict) or set(plan) != {'spec', 'kind', 'required', 'cases'}:
        raise ValueError('expected spec, kind, required and cases')
    spec, kind = plan['spec'], plan['kind']
    if not isinstance(spec, str) or not re.fullmatch(r'[\w.-]+@[\w.-]+', spec):
        raise ValueError('versioned spec ID required')
    if kind not in ('app', 'agent'):
        raise ValueError('expected app or agent')
    required, cases = plan['required'], plan['cases']
    if not isinstance(required, list) or not required or not isinstance(cases, list):
        raise ValueError('required must be a nonempty list and cases must be a list')
    if any(not isinstance(key, str) or not re.fullmatch(r'[\w.-]+', key) for key in required):
        raise ValueError('invalid criterion ID')
    groups = {key: [] for key in required}
    if len(groups) != len(required):
        raise ValueError('duplicate criterion ID')
    for case in cases:
        if not isinstance(case, dict) or set(case) != {'criterion', 'inputs', 'expected'}:
            raise ValueError('expected criterion, inputs and expected')
        key, inputs = case['criterion'], case['inputs']
        if not isinstance(key, str) or key not in groups:
            raise ValueError('undeclared criterion')
        if not isinstance(inputs, list) or len(inputs) != 2:
            raise ValueError('two inputs required')
        if any(type(n) is not int or not -(2**31) <= n < 2**31 for n in [*inputs, case['expected']]):
            raise ValueError('32-bit integers required')
        if kind == 'agent' and inputs[1] not in (0, 1):
            raise ValueError('approval must be 0 or 1')
        groups[key].append(case)

    if baseline is not None:
        if not isinstance(baseline, dict) or set(baseline) != {'spec', 'kind', 'required'}:
            raise ValueError('expected baseline spec, kind and required')
        if baseline['spec'] != spec or baseline['kind'] != kind:
            raise ValueError('baseline version or kind mismatch')
        keys = baseline['required']
        if not isinstance(keys, list) or not keys or any(not isinstance(k, str) for k in keys):
            raise ValueError('invalid baseline criteria')
        if len(keys) != len(groups) or set(keys) != set(groups):
            raise ValueError('baseline criteria mismatch')
    return groups


def review(module, plan, baseline=None):
    groups = validate_plan(plan, baseline)
    spec, kind = plan['spec'], plan['kind']
    criteria = []
    for key, checks in groups.items():
        results = [evaluate(module, spec, key, kind, case['inputs'], case['expected'])
                   for case in checks]
        criteria.append(dict(criterion=key, status=aggregate(results), results=results))
    encoded = json.dumps(plan, sort_keys=True, separators=(',', ':')).encode()
    return dict(spec=spec, kind=kind, status=aggregate(criteria), criteria=criteria,
                scope='baseline' if baseline is not None else 'plan',
                plan_sha256=hashlib.sha256(encoded).hexdigest(),
                module_sha256=hashlib.sha256(module).hexdigest())


def aggregate(rows):
    states = {row['status'] for row in rows}
    if 'unmet' in states:
        return 'unmet'
    return 'met' if states == {'met'} else 'pending'


def unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError('duplicate JSON field')
        fields[key] = value
    return fields


def read_object(path):
    value = json.loads(path.read_text(encoding='utf-8-sig'), object_pairs_hook=unique_fields)
    if not isinstance(value, dict):
        raise ValueError('expected JSON object')
    return value


def review_main(argv):
    parser = argparse.ArgumentParser(prog='manage.py sandbox-review')
    parser.add_argument('module', type=Path)
    parser.add_argument('plan', type=Path, help='JSON: spec, kind, required, cases')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--baseline', type=Path, help='independent specification: spec, kind, required')
    source.add_argument('--approved', action='store_true', help='require the current approved plan and record results')
    args = parser.parse_args(argv)
    try:
        module = read_module(args.module, parser)
        plan = read_object(args.plan)
        if args.approved:
            from team_spec_registry import approved_review
            report = approved_review(module, plan)
        else:
            baseline = read_object(args.baseline) if args.baseline else None
            report = review(module, plan, baseline)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report))
    return {'met': 0, 'unmet': 1, 'pending': 2}[report['status']]


def main(argv):
    parser = argparse.ArgumentParser(prog='manage.py sandbox-check')
    parser.add_argument('module', type=Path)
    parser.add_argument('--kind', choices=('app', 'agent'), required=True)
    parser.add_argument('--spec', required=True, help='versioned ID, e.g. R-01@1')
    parser.add_argument('--criterion', required=True)
    parser.add_argument('--inputs', type=int32, nargs=2, required=True,
                        help='two synthetic integers; agent uses proposed action and approval flag')
    parser.add_argument('--expected', type=int32, required=True)
    args = parser.parse_args(argv)
    if not re.fullmatch(r'[\w.-]+@[\w.-]+', args.spec) or not re.fullmatch(r'[\w.-]+', args.criterion):
        parser.error('expected versioned specification ID and criterion ID')
    if args.kind == 'agent' and args.inputs[1] not in (0, 1):
        parser.error('approval must be 0 or 1')
    module = read_module(args.module, parser)
    report = evaluate(module, args.spec, args.criterion, args.kind, args.inputs, args.expected)
    print(json.dumps(report))
    return {'met': 0, 'unmet': 1, 'pending': 2}[report['status']]
