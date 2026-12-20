"""Bounded text transfer for the WBS offline VM."""
import base64
import hashlib
import json
import mmap
from pathlib import Path
import re
import subprocess
import tempfile
import threading

from team_attachments import screen_sensitive

LAB = Path('C:/AI_WorkSpace/Saikuru/Work/software-factory/vm-lab')
TOOLS = Path(__file__).parent / 'tools'
# Concurrent IMAPI2FS activation can fail on Windows (0xC0AAB138).
_media_writer = threading.Lock()


def validate_files(files, *, output=False):
    if not isinstance(files, dict) or len(files) > 12 or (not output and 'main.py' not in files):
        raise ValueError('main.py を含む12ファイル以内で指定してください。')
    extensions = ('txt', 'csv', 'json') if output else ('py', 'txt', 'csv', 'json')
    size = 0
    for name, text in files.items():
        if (not re.fullmatch(r'[A-Za-z0-9_-]{1,60}\.[a-z]+', name)
                or name.split('.')[-1] not in extensions or not isinstance(text, str) or '\0' in text):
            raise ValueError('ファイル名、形式、文字コードを確認してください。')
        size += len(text.encode('utf8'))
        if size > (24576 if output else 48000):
            raise ValueError('ファイル容量の上限を超えました。')
        screen_sensitive(name, text)


def media(folder, files, run):
    payload = json.dumps(files, ensure_ascii=False, sort_keys=True).encode()
    seed = ['#cloud-config', 'users: []', 'disable_root: true', 'write_files:']
    for name, data in [('/opt/saikuru-job.py', (TOOLS / 'guest_job.py').read_bytes()),
                       ('/run/saikuru-input.json', payload)]:
        seed.extend(['  - path: ' + name, "    permissions: '0600'", '    encoding: b64',
                     '    content: ' + base64.b64encode(data).decode()])
    seed.extend(['runcmd:', f'  - systemd-run --unit=job-{run} /usr/bin/python3 -I /opt/saikuru-job.py {run}'])
    script = (TOOLS / 'job_media.ps1').read_text(encoding='utf8')
    encoded = base64.b64encode(script.encode('utf-16le')).decode()
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        Path(temp, 'user-data').write_bytes(('\n'.join(seed) + '\n').encode())
        Path(temp, 'meta-data').write_bytes(f'instance-id: job-{run}\n'.encode())
        with _media_writer:
            subprocess.run([r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe',
                            '-NoProfile', '-NonInteractive', '-EncodedCommand', encoded],
                           cwd=temp, creationflags=subprocess.CREATE_NO_WINDOW, check=True, capture_output=True)
    return hashlib.sha256(payload).hexdigest()


def recover(disk, run):
    marker = ('SKOUT|' + run + '|').encode()
    chunks = {}
    expected = None
    with disk.open('rb') as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as image:
        pos = image.find(marker)
        while pos >= 0:
            record = image[pos+len(marker):pos+4096]
            match = re.match(rb'([0-9a-f]{64})\|(\d{1,2})\|(\d{1,2})\|([A-Za-z0-9+/=]+)\|END', record)
            if match:
                digest, index, count, data = match.groups()
                index, count = int(index), int(count)
                if not 0 <= index < count <= 90 or expected not in (None, (digest, count)):
                    raise ValueError('出力の版が一致しません。')
                expected = digest, count
                chunks[index] = base64.b64decode(data, validate=True)
            pos = image.find(marker, pos + len(marker))
    if not expected or len(chunks) != expected[1]:
        raise ValueError('検証結果が揃いません。')
    payload = b''.join(chunks[i] for i in range(len(chunks)))
    if hashlib.sha256(payload).hexdigest().encode() != expected[0]:
        raise ValueError('出力の照合に失敗しました。')
    report = json.loads(payload)
    if (not isinstance(report, dict) or set(report) != {'exit_code','timeout','artifacts','stdout','stderr'}
            or type(report['exit_code']) is not int or type(report['timeout']) is not bool):
        raise ValueError('結果の形式が不正です。')
    validate_files(report['artifacts'], output=True)
    for name in ('stdout','stderr'):
        if not isinstance(report[name], str) or len(report[name]) > 4096:
            raise ValueError('出力の形式が不正です。')
        screen_sensitive(name, report[name])
    report.update(run_id=run, result_sha256=expected[0].decode())
    return report
