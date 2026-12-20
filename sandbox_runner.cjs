'use strict';

// No WASI, JS callbacks, shared memory or other host capabilities.
const bytes = require('node:fs').readFileSync(0);
const [kind, first, second] = process.argv.slice(2);
const moduleCode = new WebAssembly.Module(bytes);
if (WebAssembly.Module.imports(moduleCode).length) {
    process.exit(20);
}
const instance = new WebAssembly.Instance(moduleCode);
const check = instance.exports[kind === 'agent' ? 'decide' : 'run'];
// The linker checks the exact signature, including the result type.
// (module (import "case" "check" (func (param i32 i32) (result i32))))
const signature = new WebAssembly.Module(Buffer.from(
    '0061736d01000000' + '01070160027f7f017f' + '020e01046361736505636865636b0000', 'hex'));
new WebAssembly.Instance(signature, {case: {check}});
const result = check(Number(first), Number(second));
process.stdout.write(String(result));
