"""Compile typed rules to native, table-local SQL with generated identifiers."""
def compile_rules(t,name,external):
    checks=[];statements=[]
    def col(n):
        if type(n)!=int or not 0<=n<len(t['fields']):raise ValueError('column')
        return 'c'+str(n)
    for j,r in enumerate(t.get('rules',[])):
        if r[0] in ('check','reject'):
            k,op,value=r[-3:]
            if op not in ('>=','<=','<>','!=','=','>','<') or type(value)!=int:raise ValueError('comparison')
            if r[0]=='check':
                checks.append(f'CHECK ({col(k)} {op} {value})')
                continue
            cond=f'NEW.{col(k)} {op} {value}'
            body=f"IF {cond} THEN RAISE EXCEPTION 'validation' USING ERRCODE='23514'; END IF;"
            lite=f"WHEN {cond} BEGIN SELECT RAISE(ABORT,'validation'); END"
            timing='BEFORE'
        elif r[0]=='calc':
            _,_,o,l,op,h=r
            if op not in ('*','+','-'):raise ValueError('operator')
            formula=f'NEW.{col(l)} {op} NEW.{col(h)}'
            body=f'NEW.{col(o)} := {formula};'
            lite=f'BEGIN UPDATE {name} SET {col(o)}={formula} WHERE id=NEW.id; END'
            timing='AFTER'
        else:raise ValueError('rule')
        event=r[1]
        if event not in ('INSERT','UPDATE'):raise ValueError('event')
        target=name+'_r'+str(j)
        if external:
            statements.extend([f'CREATE OR REPLACE FUNCTION {target}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN {body} RETURN NEW; END; $$',
                               f'CREATE OR REPLACE TRIGGER {target} BEFORE {event} ON {name} FOR EACH ROW EXECUTE FUNCTION {target}()'])
        else:statements.append(f'CREATE TRIGGER IF NOT EXISTS {target} {timing} {event} ON {name} FOR EACH ROW {lite}')
    return checks,statements
