"""14.5 Offline replay. The independent reference and backup catalog are trusted inputs."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile

import team_factory_backup as backup
from team_factory_vault import Vault, Conflict, checksum, encode, materialize


def require(ok, message):
    if not ok:
        raise Conflict(message)


def reference(vault, seq):
    """Capture the accepted file inventory separately, before the outage."""
    manifest, _ = vault.read(seq)
    return {k:manifest[k] for k in ('environment','project','generation','files','summary','operation')}


def audit(folder, expected):
    directory = Path(folder)
    require(set(expected)=={'environment','project','generation','files','summary','operation'},
            '独立照合記録の項目不足')
    manifest = backup.inspect_copy(directory)
    for key,value in expected.items():
        require(manifest.get(key)==value,'終点照合不一致 '+key)
    with closing(backup.connect(directory/backup.WBS,'ro')) as db:
        running = db.execute("SELECT count(*) FROM vm_queue WHERE state IN ('running','recover')").fetchone()[0]
        running += db.execute("SELECT count(*) FROM vm_queue WHERE state IN ('waiting','ready','conflict')").fetchone()[0]
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='vault_runs'").fetchone():
            running += db.execute("SELECT count(*) FROM vault_runs WHERE state IN ('running','interrupted')").fetchone()[0]
        runs = db.execute("SELECT count(*) FROM vm_reports").fetchone()[0]
        receipts = db.execute("SELECT count(*) FROM release_decisions").fetchone()[0]
    return dict(end=int(manifest['generation']),fingerprint=checksum(encode(expected)),
                approved=manifest['summary']['approved'],versions=manifest['summary']['versions'],
                reports=runs,decisions=receipts,unresolved=running)


def replay(db, catalog, expected, destination, order=None):
    head=db.execute('SELECT * FROM head WHERE id=1').fetchone()
    end=head['seq']
    require(head['frozen'] and end==int(expected['generation']) and
            head['environment']==expected['environment'] and head['project']==expected['project'],
            '凍結終点を確認できません。')
    eligible=[n for n in catalog if 0<n<=end]
    require(eligible,'基準世代がありません。')
    start=max(eligible)
    base=catalog[start]
    original=backup.verify(base)
    require(original['trigger'] in backup.TRIGGERS and original['environment']==head['environment'],
            '基準世代の区分または環境が異なります。')
    files={name:(base/name).read_bytes() for name in original['files']}
    hashes={name:checksum(content) for name,content in files.items()}
    manifest,_=Vault._record(db,start)
    require(hashes=={k:v['sha256'] for k,v in manifest['files'].items()},'基準世代不一致')
    seen=start
    for seq in (range(start+1,end+1) if order is None else order):
        number=seen+1
        error=f'差分第{number}世代'
        require(seq==number and seq<=end,error+' 順序不一致')
        try:
            manifest,delta=Vault._record(db,seq)
        except Conflict as exc:
            raise Conflict(error+' 欠落または破損') from exc
        require(manifest['previous']==seen and manifest['generation']==f'{seq:08d}' and
                manifest['environment']==head['environment'] and manifest['project']==head['project'],
                error+' 前番号または対象不一致')
        for name,(before,after) in delta.items():
            require(hashes.get(name)==before and before!=after,error+' 変更前不一致')
            if after is None:
                del hashes[name]
                del files[name]
            else:
                blob=db.execute('SELECT content FROM objects WHERE digest=?',(after,)).fetchone()
                require(blob and checksum(blob[0])==after,error+' 変更後不一致')
                files[name]=blob[0]
                hashes[name]=after
        require(hashes=={k:v['sha256'] for k,v in manifest['files'].items()},error+' 一覧不一致')
        seen=seq
    require(seen==end,f'差分第{seen+1}世代 欠番')
    require(manifest['generation']==expected['generation'] and manifest['files']==expected['files'],
            '終点完全版と不一致')
    # Independently check durable receipts. Never substitute this read for delta replay.
    require(db.execute('SELECT count(*) FROM generations').fetchone()[0]==end and
            db.execute("SELECT count(*) FROM operations WHERE state='committed'").fetchone()[0]==end,
            '確定件数不一致')
    for n in range(1,end+1):
        record,_=Vault._record(db,n)
        op=db.execute("SELECT * FROM operations WHERE op=? AND state='committed'",(record['operation'],)).fetchone()
        require(op and all(op[k]==record[k] for k in ('actor','request','epoch','attempt','previous'))
                and op['result']==encode(Vault._receipt(n,record)),f'第{n}世代 確定結果不一致')
    require(not destination.exists(),'既存領域には復元できません。')
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        stage=Path(tmp)/manifest['generation']
        materialize(stage,manifest,files)
        result=audit(stage,expected)
        destination.mkdir()
        stage.rename(destination/stage.name)
    return dict(result,base=start,deltas=end-start,epoch=head['epoch'])


def restore(ledger,catalog,expected,destination):
    require(not destination.exists(),'復元先は新規にしてください。')
    with closing(backup.connect(ledger.resolve(),'ro')) as db:
        db.row_factory=sqlite3.Row
        db.execute('BEGIN')
        result=replay(db,catalog,expected,destination)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ('ledger','catalog','reference','destination'):
        parser.add_argument(arg,type=Path)
    args=parser.parse_args()
    bases={int(k):Path(v).resolve() for k,v in json.loads(args.catalog.read_text(encoding='utf8')).items()}
    ref=json.loads(args.reference.read_text(encoding='utf8'))
    print(json.dumps(restore(args.ledger,bases,ref,args.destination.resolve()),ensure_ascii=False))
