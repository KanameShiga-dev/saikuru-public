const acorn=require('./JSReader/node_modules/acorn');
const fs=require('node:fs');
const tree=acorn.parse(fs.readFileSync(0,'utf8'),{ecmaVersion:2022,sourceType:'module'});
function requireShape(cond){if(!cond)throw Error('unsupported service structure')}
function name(n){
  requireShape(n.type==='Identifier' && /^[a-zA-Z_][a-zA-Z_0-9]{0,59}$/.test(n.name) && !/secret|auth|token|pass|__proto__|constructor/i.test(n.name));
  return n.name;
}
const records=tree.body.map(node=>{
  requireShape(node.type==='ExportNamedDeclaration');
  const fn=node.declaration;
  requireShape(fn.type==='FunctionDeclaration'&&!fn.async&&!fn.generator&&fn.params.length===1&&fn.body.body.length===1&&fn.body.body[0].type==='ReturnStatement');
  const input=name(fn.params[0]),paths=[],response=[];
  let val=fn.body.body[0].argument;
  while(val.type==='ObjectExpression'){
    const p=val.properties[0];
    requireShape(val.properties.length===1&&p.type==='Property'&&!p.computed&&p.kind==='init'&&!p.method);
    response.push(name(p.key));val=p.value;
  }
  function parse(expr){
    if(expr.type==='MemberExpression'){
      const path=[];
      while(expr.type==='MemberExpression'){
        requireShape(!expr.computed&&!expr.optional);
        path.unshift(name(expr.property));expr=expr.object;
      }
      requireShape(name(expr)===input);
      let index=paths.findIndex(p=>p.join('.')===path.join('.'));
      if(index<0)index=paths.push(path)-1;
      return ['arg',index];
    }
    if(expr.type==='Literal'&&Number.isInteger(expr.value)&&expr.value>=0&&expr.value<2147483648)return ['number',expr.value];
    requireShape(expr.type==='BinaryExpression'&&['+','-','*'].includes(expr.operator));
    return [expr.operator,parse(expr.left),parse(expr.right)];
  }
  const formula=parse(val);
  requireShape(response.length&&paths.length&&paths.length<=2);
  return {name:name(fn.id),operation:'source',kind:'API',request:paths,response,arity:paths.length,formula,offset:0,number:'safe_integer'};
});
requireShape(records.length>0);
process.stdout.write(JSON.stringify(records));
