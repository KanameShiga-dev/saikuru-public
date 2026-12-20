import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from team_sandbox import evaluate, review


def fixture(name, instructions):
    # One exported (i32, i32) -> i32 function. All fixture lengths fit one byte.
    header = bytes.fromhex('0061736d01000000 01070160027f7f017f 03020100')
    export = bytes([1, len(name)]) + name + bytes([0, 0])
    body = b'\x00' + bytes.fromhex(instructions) + b'\x0b'
    return header + bytes([7, len(export)]) + export + bytes([10, len(body)+2, 1, len(body)]) + body


class SandboxTests(unittest.TestCase):
    def test_baseline_cli(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            module = root / 'policy.wasm'
            module.write_bytes(fixture(b'decide', '2000 2001 6c'))
            baseline = root / 'baseline.json'
            source = root / 'review.json'
            spec = dict(spec='R@2', kind='agent', required=['deny', 'allow'])
            baseline.write_text(json.dumps(spec))
            allow = dict(criterion='allow', inputs=[7, 1], expected=7)
            deny = dict(criterion='deny', inputs=[7, 0], expected=0)
            plan = dict(spec, cases=[allow, deny])
            for content, code in [
                (json.dumps(dict(plan, required=['allow'], cases=[allow])), 2),
                (json.dumps(dict(plan, spec='R@1')), 2),
                ('{"required":["deny"],' + json.dumps(plan)[1:], 2),
                (json.dumps(plan), 0),
            ]:
                with self.subTest(content=content):
                    source.write_text(content)
                    result = subprocess.run(
                        [sys.executable, 'manage.py', 'sandbox-review', str(module), str(source),
                         '--baseline', str(baseline)], cwd=Path(__file__).resolve().parents[1],
                        capture_output=True, timeout=15)
                    self.assertEqual(result.returncode, code)
                    if code:
                        self.assertFalse(result.stdout)
                    else:
                        self.assertEqual(json.loads(result.stdout)['scope'], 'baseline')

    def test_spec_review_cli(self):
        plan = dict(spec='R-1@2', kind='agent', required=['deny', 'allow'], cases=[
            dict(criterion='deny', inputs=[7, 0], expected=0),
            dict(criterion='deny', inputs=[9, 0], expected=0),
            dict(criterion='allow', inputs=[7, 1], expected=7)])
        with tempfile.TemporaryDirectory() as folder:
            module = Path(folder) / 'policy.wasm'
            source = Path(folder) / 'review.json'
            module.write_bytes(fixture(b'decide', '2000 2001 6c'))
            for status, code in [('met', 0), ('pending', 2), ('unmet', 1)]:
                with self.subTest(status=status):
                    source.write_text(json.dumps(plan), encoding='utf8')
                    result = subprocess.run(
                        [sys.executable, 'manage.py', 'sandbox-review', str(module), str(source)],
                        cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=15)
                    self.assertEqual(result.returncode, code)
                    report = json.loads(result.stdout)
                    self.assertEqual(report['status'], status)
                    self.assertEqual(len(report['criteria']), 2)
                    self.assertEqual(len(report['criteria'][0]['results']), 2)
                if status == 'met':
                    plan['cases'].pop()
                else:
                    plan['cases'][1]['expected'] = 9

    @patch('team_sandbox.evaluate')
    def test_invalid_plan_never_starts(self, execute):
        plan = dict(spec='R@1', kind='app', required=['G'], cases=[
            dict(criterion='G', inputs=[1, 2], expected=3),
            dict(criterion='G', inputs=[True, 2], expected=3)])
        with self.assertRaises(ValueError):
            review(b'', plan)
        execute.assert_not_called()

    def test_entrypoint(self):
        for kind, name, code, expected, status in [
            ('app', b'run', '2000 2001 6a', 7, 'met'),
            ('agent', b'decide', '2000 2001 6c', 0, 'met'),
            ('agent', b'decide', '2000', 0, 'unmet'),
        ]:
            with self.subTest(kind=kind, status=status), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'case.wasm'
                path.write_bytes(fixture(name, code))
                command = [sys.executable, 'manage.py', 'sandbox-check', str(path),
                           '--kind', kind, '--spec', 'R-01@1', '--criterion', 'G-01',
                           '--inputs', '7', '0', '--expected', str(expected)]
                result = subprocess.run(command, capture_output=True, timeout=12,
                                        cwd=Path(__file__).resolve().parents[1])
                self.assertEqual(result.returncode, int(status == 'unmet'), result.stdout)
                self.assertEqual(json.loads(result.stdout)['status'], status)

    def test_blocked_results(self):
        imported = bytes.fromhex('0061736d01000000 010401600000 020701016101620000')
        float_result = bytearray(fixture(b'run', '4300000000'))
        float_result[16] = 0x7d  # f32 zero would also compare equal to integer zero in JS.
        for module, reason in [(imported, 'imports_denied'), (b'bad', 'execution_failed'),
                               (float_result, 'execution_failed'),
                               (fixture(b'run', '0340 0c00 0b 4100'), 'timeout')]:
            with self.subTest(reason=reason):
                report = evaluate(module, 'R@1', 'G', 'app', [0, 0], 0, timeout=1)
                self.assertEqual(report['status'], 'pending')
                self.assertEqual(report['reason'], reason)

    @patch('team_sandbox.shutil.which', return_value=None)
    def test_no_runtime(self, _which):
        report = evaluate(b'', 'R@1', 'G', 'app', [0, 0], 0)
        self.assertEqual(report['reason'], 'runtime_unavailable')
