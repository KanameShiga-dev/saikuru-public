"""One isolated JSON invocation. No host functions are registered."""
import sys,json
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent/'Engine'))
import quickjs

def solve(code,value):
    ctx=quickjs.Context()
    ctx.set_memory_limit(24*1024*1024)
    ctx.set_max_stack_size(512*1024)
    ctx.set_time_limit(0.5)
    ctx.eval('"use strict";\n'+code)
    result=ctx.eval('JSON.stringify(solve(JSON.parse('+json.dumps(json.dumps(value,allow_nan=False))+')))')
    if not isinstance(result,str) or len(result)>65536:raise ValueError('JSON output required')
    return json.loads(result)

if __name__=='__main__':
    root=Path(__file__).parent
    if '--worker' in sys.argv:
        code,values=json.load(sys.stdin)
    else:
        code=(root/'program.js').read_text('utf8')
        values=[json.loads(sys.stdin.read())]
    outputs=[solve(code,v) for v in values]
    print(json.dumps(outputs if '--worker' in sys.argv else outputs[0],allow_nan=False))
