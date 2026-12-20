"""Integer polynomial recovery from authorized numeric observations, verified by compilation."""
import csv,hashlib,io,re
from fractions import Fraction

def fit(raw):
    if len(raw)>16384:raise ValueError('sample size')
    rows=csv.reader(io.StringIO(raw.decode('utf-8-sig')),strict=True)
    if next(rows,None)!=['x','y']:raise ValueError('headers')
    samples=[]
    for row in rows:
        if len(row)!=2 or not all(re.fullmatch(r'-?[0-9]{1,19}',k) for k in row):raise ValueError('integer pairs')
        x,y=map(int,row)
        if abs(x)>10**6 or not -(1<<63)<=y<(1<<63):raise ValueError('range')
        samples.append((x,y))
    if not 10<=len(samples)<=64 or len(set(x for x,_ in samples))!=len(samples):raise ValueError('10 to 64 distinct inputs')
    training,holdout=samples[:-4],samples[-4:]
    # Newton interpolation in exact arithmetic. Stop increasing degree once all training points agree.
    coeff=[Fraction(0)]
    basis=[1]
    def calc(x):
        y=0
        for c in reversed(coeff):y=y*x+c
        return y
    for i,(x,y) in enumerate(training[:13]):
        denom=1
        for prev,_ in training[:i]:denom*=x-prev
        scale=Fraction(y-calc(x),denom)
        coeff.extend([Fraction(0)]*(len(basis)-len(coeff)))
        for k,b in enumerate(basis):coeff[k]+=scale*b
        if all(calc(a)==b for a,b in training):break
        next_basis=[0]*(len(basis)+1)
        for k,b in enumerate(basis):next_basis[k]-=x*b;next_basis[k+1]+=b
        basis=next_basis
    else:raise ValueError('insufficient agreement')
    while len(coeff)>1 and not coeff[-1]:coeff.pop()
    if len(coeff)<2 or len(coeff)>len(training)-2 or any(c.denominator!=1 or abs(c)>=2**31 for c in coeff):raise ValueError('degree or coefficient')
    if any(calc(a)!=b for a,b in holdout):raise ValueError('holdout')
    values=list(map(int,coeff))
    tree=['number',abs(values[-1])]
    if values[-1]<0:tree=['-',['number',0],tree]
    for c in values[-2::-1]:
        tree=['*',tree,['arg',0]]
        if c:tree=['+' if c>0 else '-',tree,['number',abs(c)]]
    from autolink import evaluate
    if any(evaluate(tree,[a],abs)!=b for a,b in samples):raise ValueError('overflow')
    return tree,dict(sample_sha256=hashlib.sha256(raw).hexdigest(),training=len(training),holdout=4,coefficients_ascending=values)
