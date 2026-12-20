"""Run from a trusted development tree: python -m ael_wbs.collect REPORT DIRECTORY."""
from datetime import datetime,timezone
from pathlib import Path
import sys,json,unittest,tempfile
from .review import ROOT,assess,local_hashes,EVIDENCE
from .check import hashes,sources

def collect(ael):
    before=hashes(sources(ROOT)),local_hashes(ROOT)
    suite=unittest.defaultTestLoader.discover(str(ROOT/'tests'),pattern='test_factory_access.py')
    if not suite.countTestCases():
        raise RuntimeError('対象試験がありません')
    selected=unittest.defaultTestLoader.loadTestsFromNames([
        'test_factory_access.AccessTests.test_guest_boundary',
        'test_factory_access.AccessTests.test_vm_permissions_lifecycle_and_retry'])
    result=unittest.TestResult()
    selected.run(result)
    behavior='failed' if result.failures else ('inconclusive' if result.errors or result.skipped or result.testsRun!=2 else 'passed')
    record=dict(ael=ael,local=before[1],behavior=behavior,tests=result.testsRun,utc=datetime.now(timezone.utc).isoformat())
    if before!=(hashes(sources(ROOT)),local_hashes(ROOT)):
        raise RuntimeError('検査中に対象が変更されました')
    return record

if __name__=='__main__':
    raw,directory=map(Path,sys.argv[1:])
    record=collect(json.loads(raw.read_text(encoding='utf8')))
    status=assess(record)
    directory.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        path=Path(tmp)/EVIDENCE
        path.write_text(json.dumps(record,indent=2),encoding='utf8')
        path.replace(directory/EVIDENCE)
    print(status,record['tests'],record['behavior'])
    sys.exit(0 if status=='passed' else 1)
