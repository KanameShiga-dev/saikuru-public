"""Trusted controller copied to an offline Ubuntu guest. Never import job code."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def collect(output):
    artifacts = {}
    size = 0
    if output.is_symlink() or not output.is_dir():
        raise ValueError
    for path in output.iterdir():
        if (len(artifacts) >= 12 or path.is_symlink() or not path.is_file()
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,60}\.(txt|csv|json)', path.name)
                or path.stat().st_nlink != 1):
            raise ValueError
        size += path.stat().st_size
        if size > 24576:
            raise ValueError
        artifacts[path.name] = path.read_text(encoding='utf8')
    return artifacts


def execute(run):
    if set(os.listdir('/sys/class/net')) != {'lo'}:
        raise ValueError
    with tempfile.TemporaryDirectory(dir='/run') as folder:
        root = Path(folder)
        root.chmod(0o755)
        output = root / 'output'
        output.mkdir()
        os.chown(output, 65534, 65534)
        for filename, text in json.loads(Path('/run/saikuru-input.json').read_bytes()).items():
            (root / filename).write_text(text, encoding='utf8')
        unit = 'saikuru-' + run
        command = ['systemd-run', '--quiet', '--wait', '--pipe', '--unit=' + unit,
                   '--working-directory=' + folder, '--uid=nobody', '--gid=nogroup',
                   '-p', 'PrivateNetwork=yes', '-p', 'PrivateDevices=yes', '-p', 'PrivateTmp=yes',
                   '-p', 'ProtectHome=yes', '-p', 'ProtectSystem=strict', '-p', 'NoNewPrivileges=yes',
                   '-p', 'ReadWritePaths=' + str(output), '-p', 'MemoryMax=512M', '-p', 'TasksMax=32',
                   '-p', 'LimitFSIZE=1048576', '-p', 'RuntimeMaxSec=60', '-p', 'TimeoutStopSec=3',
                   '/usr/bin/python3', '-B', '-X', 'utf8', 'main.py']
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr)
            stdout.seek(0)
            stderr.seek(0)
            status = subprocess.run(['systemctl', 'show', unit, '-p', 'Result', '--value'],
                                    capture_output=True, text=True).stdout.strip()
            return dict(exit_code=result.returncode, timeout=status == 'timeout',
                        stdout=stdout.read(4096).decode('utf8', 'replace'),
                        stderr=stderr.read(4096).decode('utf8', 'replace'),
                        artifacts=collect(output))


def finish(run, report):
    # Each record fits one ext4 block, even when the guest file is fragmented.
    data = json.dumps(report, ensure_ascii=False).encode()
    digest = hashlib.sha256(data).hexdigest()
    parts = [data[i:i+2700] for i in range(0, len(data), 2700)]
    with open('/var/tmp/result-' + run, 'wb') as stream:
        for i, part in enumerate(parts):
            header = f'SKOUT|{run}|{digest}|{i}|{len(parts)}|'.encode()
            stream.write((header + base64.b64encode(part) + b'|END').ljust(4096, b'\0'))
        stream.flush()
        os.fsync(stream.fileno())


if __name__ == '__main__':
    run = sys.argv[1]
    try:
        try:
            report = execute(run)
        except (ValueError, OSError):
            report = dict(exit_code=125, timeout=False, stdout='', stderr='Guest execution or output rejected.', artifacts={})
        finish(run, report)
    finally:
        subprocess.run(['systemctl', 'poweroff'], check=True)
