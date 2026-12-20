import base64
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from team_vm_assets import validate_files, recover
from team_vm import execute_job


class AssetTests(unittest.TestCase):
    def test_input(self):
        validate_files({'main.py': 'print(42)', 'sample.json': '[11,31]'})
        for files in [{}, {'main.py': 'あ'*16001}, {'main.py': 'x', '../x.txt': 'x'},
                      {'main.py': 'x', '.env': ''}, {'main.py': 'a\0b'},
                      {'main.py': '', **{f'{i}.py': '' for i in range(12)}}]:
            with self.assertRaises(ValueError):
                validate_files(files)
        with patch('team_vm_assets.screen_sensitive', side_effect=ValueError):
            with self.assertRaises(ValueError):
                validate_files({'main.py': 'synthetic'})

    def test_recovery(self):
        with tempfile.TemporaryDirectory() as folder:
            disk = Path(folder) / 'fixture'
            report = dict(exit_code=0,timeout=False,stdout='ok',stderr='',artifacts={'a.txt':'日本語'*800})
            data = json.dumps(report,ensure_ascii=False).encode()
            digest = hashlib.sha256(data).hexdigest()
            def record(i):
                frame = f'SKOUT|test|{digest}|{i}|3|'.encode()
                return frame + base64.b64encode(data[i*2700:(i+1)*2700]) + b'|END'
            disk.write_bytes(record(2) + record(0) + record(1))
            self.assertEqual(recover(disk,'test')['artifacts'],report['artifacts'])
            with self.assertRaises(ValueError):
                recover(disk,'stale')
            disk.write_bytes(record(0) + record(2))
            with self.assertRaises(ValueError):
                recover(disk,'test')
            disk.write_bytes((record(2)+record(0)+record(1)).replace(digest.encode(),b'0'*64))
            with self.assertRaises(ValueError):
                recover(disk,'test')

    def test_output_limits(self):
        for name, text in [('bad.py',''), ('../bad.txt',''), ('bad.txt','A'*24577)]:
            with self.assertRaises(ValueError):
                validate_files({name:text}, output=True)

    def test_cancel_removes_media(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            folder = root / ('Saikuru-WBS-' + 'a'*32)
            folder.mkdir()
            def make_media(folder, files, run):
                (folder/'job.iso').touch()
            with patch('team_vm.assets.LAB',root), patch('team_vm.assets.media',side_effect=make_media), \
                    patch('team_vm.run_hyperv',return_value='cancelled'):
                self.assertEqual(execute_job('a'*32, {'main.py':''}), ('cancelled',None))
            self.assertFalse((folder/'job.iso').exists())
