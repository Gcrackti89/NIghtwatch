import re
from datetime import date, datetime

class Bad(Exception):
    def __init__(self, code, status=400):
        self.code, self.status=code,status

STAMP=re.compile(r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+06:00$')
DAY=re.compile(r'^\d{4}-\d\d-\d\d$')
def format_ok(x, rx, parser):
    if not isinstance(x,str) or not rx.fullmatch(x): return False
    try: parser(x); return True
    except ValueError: return False
time=lambda x:format_ok(x,STAMP,datetime.fromisoformat)
day=lambda x:format_ok(x,DAY,date.fromisoformat)
nat=lambda x:type(x) is int and x>=0
pos=lambda x:type(x) is int and x>0
opt=lambda check: ('optional',check)
nullable=lambda check: ('nullable',check)
arr=lambda check: ('array',check)
def enum(s):
    return lambda x:isinstance(x,str) and x in s.split()
cust={'id':str,'segment':enum('STUDENT SALARIED BUSINESS ELDERLY EXPAT_FAMILY GENERAL'),
      'age_band':enum('18-25 26-35 36-45 46-59 60+'),'account_age_days':nat,'last_active_days':nat,
      'avg_monthly_out':nat,'home_geo':str}
party={'account_id':str,'bank':str,'name':str}
money={'customer':cust,'account_id':str,'amount':pos}
types={
 'SESSION_START':{'config':{'night_start':time,'night_end':time,'hold_capacity_per_hour':nat,
                           'gap_timeout_ms':pos,'accounts':arr({'account_id':str,'customer_id':str,'balance':nat}),
                           'rules':dict}},
 'SESSION_END':{},'RULES_UPDATE':{'rules':dict},'SIM_SWAP':{'customer':cust},
 'LOGIN':{'customer':cust,'device_id':str,'geo':str,'success':bool},
 'DEVICE_CHANGE':{'customer':cust,'old_device_id':str,'new_device_id':str},
 'PASSWORD_RESET':{'customer':cust,'device_id':str,'method':str},
 'BENEFICIARY_ADD':{'customer':cust,'beneficiary':party},
 'ANALYST_VERDICT':{'ref_seq':pos,'verdict':enum('FRAUD LEGIT')},
 'TRANSFER':{**money,'rail':enum('NPSB BEFTN RTGS INTERNAL'),'device_id':str,'geo':str,
             'counterparty':{**party,'first_seen':nullable(day)},'memo':opt(str)},
 'MFS_CASHOUT':{**money,'agent_id':str,'geo':str,'memo':opt(str)},
 'CARD_TXN':{**money,'card_id':str,'merchant':{'id':str,'category':str,'country':str},
             'entry_mode':enum('ONLINE POS')},
 'BILL_PAY':{**money,'biller_category':str},'SALARY_CREDIT':{**money,'source':str},
 'REMITTANCE_IN':{**money,'source_country':str},
}
def check(v, spec):
    if isinstance(spec,tuple):
        mode,shape=spec
        if mode in ('optional','nullable'):
            return None if v is None else check(v,shape)
        if not isinstance(v,list): raise Bad('INVALID_FIELD')
        return [check(x,shape) for x in v]
    if isinstance(spec,dict):
        if not isinstance(v,dict): raise Bad('INVALID_FIELD')
        out={}
        for key, typ in spec.items():
            optkey=isinstance(typ,tuple) and typ[0]=='optional'
            cannull=isinstance(typ,tuple) and typ[0] in ('optional','nullable')
            if key not in v:
                if optkey: continue
                raise Bad('MISSING_FIELD')
            if v[key] is None and not cannull: raise Bad('MISSING_FIELD')
            out[key]=check(v[key],typ)
        return out
    if not (type(v) is spec if isinstance(spec,type) else spec(v)): raise Bad('INVALID_FIELD')
    return v

def validate(raw):
    if not isinstance(raw,dict): raise Bad('MALFORMED_JSON')
    e=check(raw,{'session_id':str,'seq':pos,'ts':time,'received_at':time,'type':str})
    t=e['type']
    if t not in types: raise Bad('UNKNOWN_TYPE')
    if e['received_at']<e['ts'] or ((e['seq']==1)!=(t=='SESSION_START')):
        raise Bad('INVALID_FIELD')
    return {**e,**check(raw,types[t])}
