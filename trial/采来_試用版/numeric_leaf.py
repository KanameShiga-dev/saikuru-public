"""Recognize straight-line integer polynomial functions only. No execution of input files."""
from pathlib import Path
import sys

def derive(raw):
    from native_source import fingerprint,rebuild
    sys.path.insert(0,str(Path(__file__).resolve().parent/'ArithmeticReader'))
    from capstone import Cs,CS_ARCH_X86,CS_MODE_64
    from capstone.x86 import X86_OP_REG,X86_OP_IMM,X86_OP_MEM
    _,data=fingerprint(raw,True)
    if len(data)>4096:raise ValueError('section')
    reader=Cs(CS_ARCH_X86,CS_MODE_64)
    reader.detail=True
    ins=[]
    for op in reader.disasm(data,0):
        if op.mnemonic=='ret':
            if op.op_str or not set(data[op.address+op.size:])<={0,204}:raise ValueError('not a single return')
            break
        ins.append(op)
        if len(ins)>64:raise ValueError('too many instructions')
    else:raise ValueError('missing return')
    if [(v.mnemonic,v.op_str) for v in ins[:2]]==[('push','rbp'),('mov','rbp, rsp')]:
        if (ins[-1].mnemonic,ins[-1].op_str)!=('pop','rbp'):raise ValueError('frame')
        ins=ins[2:-1]
    def trim(p):
        while len(p)>1 and not p[-1]:p.pop()
        if len(p)>13 or any(abs(k)>2147483647 for k in p):raise ValueError('out of range')
        return p
    def add(a,b):
        from itertools import zip_longest
        return trim([x+y for x,y in zip_longest(a,b,fillvalue=0)])
    def mul(a,b):
        c=[0]*(len(a)+len(b)-1)
        for i,x in enumerate(a):
            for j,y in enumerate(b):c[i+j]+=x*y
        return trim(c)
    regs={'rcx':[0,1]}
    for op in ins:
        parts=op.operands
        if len(parts) not in (2,3) or parts[0].type!=X86_OP_REG or parts[0].size!=8:raise ValueError('operand')
        out=op.reg_name(parts[0].reg)
        if out not in ('rax','rcx','rdx','r8','r9','r10','r11'):raise ValueError('register')
        def term(x):
            if x.type==X86_OP_REG and x.size==8:return regs[op.reg_name(x.reg)]
            if x.type==X86_OP_IMM:return [x.imm]
            raise ValueError('non arithmetic')
        if op.mnemonic=='lea' and parts[1].type==X86_OP_MEM:
            operand=parts[1].mem
            if operand.segment:raise ValueError('address')
            v=[operand.disp]
            if operand.base:v=add(v,regs[op.reg_name(operand.base)])
            if operand.index:v=add(v,mul([operand.scale],regs[op.reg_name(operand.index)]))
        elif op.mnemonic=='mov':v=term(parts[1])
        elif op.mnemonic=='imul':v=mul(term(parts[-2]),term(parts[-1]))
        elif op.mnemonic in ('add','sub'):v=add(regs[out],mul([1 if op.mnemonic=='add' else -1],term(parts[1])))
        else:raise ValueError('outside integer polynomial subset')
        regs[out]=v
    coeff=regs['rax']
    if len(coeff)<2:raise ValueError('not a function of the input')
    tree=['number',abs(coeff[-1])]
    if coeff[-1]<0:tree=['-',['number',0],tree]
    for k in reversed(coeff[:-1]):
        tree=['*',tree,['arg',0]]
        if k:tree=['+' if k>0 else '-',tree,['number',abs(k)]]
    if rebuild(tree,1,section=True)!=data:raise ValueError('rebuild not identical')
    return tree,dict(coefficients_ascending=coeff,arithmetic_steps=len(ins),section_verified=True)
