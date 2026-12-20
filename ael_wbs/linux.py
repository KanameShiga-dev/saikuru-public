"""Run the fixed AEL slice inside an isolated Linux development environment."""
from pathlib import Path
import hashlib,json,sys
from .check import evaluate,sources,SCOPES

if __name__=='__main__':
    tool=Path(sys.argv[1]).resolve(strict=True)
    if hashlib.sha256(tool.read_bytes()).hexdigest()!='ff46000f92a5188876b5d4d02f449a98fd42a89a87098cfb3cbc1aa3c8c669f8':
        raise SystemExit('Unexpected AEL binary')
    dest=Path('output')
    dest.mkdir(exist_ok=True)
    root=Path(__file__).resolve().parents[1]
    if '--all' not in sys.argv[2:]:
        single=evaluate(sources(root),str(tool))
        (dest/'result.json').write_text(json.dumps(single,indent=2),encoding='utf8')
        print(single['status'])
        sys.exit(0 if single['status']=='passed' else 1)
    result={key:evaluate(sources(root,key),str(tool),key) for key in SCOPES}
    (dest/'result.json').write_text(json.dumps(result,indent=2),encoding='utf8')
    states={k:v['status'] for k,v in result.items()}
    print(states)
    sys.exit(0 if set(states.values())=={'passed'} else 1)
