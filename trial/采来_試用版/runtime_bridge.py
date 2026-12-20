"""Typed numeric integrations. No DLL names or query text from application inputs."""
from pathlib import Path
import hashlib,os,ctypes as ct,sys
ROOT=Path(__file__).resolve().parent
LIB='libcrypto-3-x64-10b9271230570736068cdd420e066e58.dll'
SHA='10b9271230570736068cdd420e066e58939cb016c4393d7a8d040bd96f36ef4b'

def absolute(value):
    # The bundled OpenSSL BIGNUM conversion exports the unsigned magnitude.
    path=ROOT/'driver'/'psycopg_binary.libs'/LIB
    if hashlib.sha256(path.read_bytes()).hexdigest()!=SHA:raise ValueError('DLL integrity')
    lib=ct.CDLL(str(path),winmode=0x800)
    parse=lib.BN_dec2bn
    parse.argtypes=[ct.POINTER(ct.c_void_p),ct.c_char_p];parse.restype=ct.c_int
    export=lib.BN_bn2binpad
    export.argtypes=[ct.c_void_p,ct.c_void_p,ct.c_int];export.restype=ct.c_int
    release=lib.BN_free
    release.argtypes=[ct.c_void_p];release.restype=None
    number=ct.c_void_p()
    raw=str(value).encode('ascii')
    try:
        if parse(ct.byref(number),raw)!=len(raw) or not number.value:raise ValueError('number')
        out=ct.create_string_buffer(8)
        if export(number,out,8)!=8:raise ValueError('number range')
        return int.from_bytes(out.raw,'big')
    finally:
        if number.value:release(number)

def postgres(expr,values):
    from autolink import validate
    from batch_sql import arithmetic
    validate(expr,len(values))
    sys.path.insert(0,str(ROOT/'driver'))
    import psycopg
    settings={k.lower():os.environ['SAI_CALC_'+k] for k in ('HOST','PORT','USER','PASSWORD','DBNAME')}
    options='-c default_transaction_read_only=on -c statement_timeout=3000 -c search_path=pg_catalog'
    sql=arithmetic(expr,['v'+str(i) for i in range(len(values))])
    params=','.join('CAST(%s AS bigint) AS v'+str(i) for i in range(len(values)))
    try:
        with psycopg.connect(**settings,options=options,sslmode='disable' if settings['host']=='127.0.0.1' else 'verify-full',connect_timeout=4) as db:
            return db.execute('SELECT '+sql+' FROM (SELECT '+params+') AS inputs',values).fetchone()[0]
    except psycopg.Error as exc:raise ValueError('calculation service unavailable') from exc

def invoke(expr,kind,values):
    import autolink
    autolink.validate(expr,len(values))
    if kind=='DLL':return autolink.evaluate(expr,values,absolute)
    if kind!='API':raise ValueError('protocol')
    if any(k.startswith('SAI_CALC_') for k in os.environ):return postgres(expr,values)
    return autolink.invoke(expr,kind,values)
