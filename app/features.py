from datetime import date, datetime

OUT = {'TRANSFER', 'MFS_CASHOUT', 'CARD_TXN', 'BILL_PAY'}
IN = {'SALARY_CREDIT', 'REMITTANCE_IN'}
EV = {
 'LOGIN': 'login|log in', 'DEVICE_CHANGE':'device change', 'SIM_SWAP':'sim swap',
 'PASSWORD_RESET':'password reset', 'BENEFICIARY_ADD':'beneficiary add',
 'TRANSFER':'transfer', 'MFS_CASHOUT':'mfs cash-out|cash-out', 'CARD_TXN':'card payment',
 'BILL_PAY':'bill payment', 'SALARY_CREDIT':'salary credit', 'REMITTANCE_IN':'incoming remittance',
 'ANALYST_VERDICT':'analyst verdict',
}

def path(event, key):
    for k in key.split('.'):
        if not isinstance(event, dict):
            return None
        event = event.get(k)
    return event

def ts(e):
    return datetime.fromisoformat(e['ts'])

def mins(a, b):
    return int((a-b).total_seconds() // 60)

A,C,D,K,P = 'account_id','customer.id','device_id','card_id','counterparty.account_id'
L,T,M,B,S,X = 'LOGIN','TRANSFER','MFS_CASHOUT','BILL_PAY','CARD_TXN','PASSWORD_RESET'
SPECS = {}
def add(name, kinds, key, window=None, op='count', field=None, current=False, filt=None):
    SPECS['f.'+name] = (set(kinds.split()) if isinstance(kinds,str) else kinds,key,window,op,field,current,filt)
failed = lambda e:e.get('success') is False
add('agents_90m', M,A,90,'distinct','agent_id',True)
add('bills_20m',B,A,20)
for name,n in [('card_30m',30),('card_cnt_5m',5),('card_count_10m',10),('card_txn_15m',15)]:
    add(name,S,K,n)
add('card_max_120m',S,K,120,'max','amount',True)
add('card_max_30m',S,K,30,'max','amount')
add('cash_count_60m',M,C,60)
add('cash_max_45m',M,A,45,'max','amount')
add('cashouts_10m',M,A,10)
add('cp_senders_30m',T,P,30,'distinct',A,True)
add('cust_amt_60m',f'{T} {L}',C,60,'sum','amount')
add('dev_big_60m',f'{T} {M}',D,60,filt=lambda e:e.get('amount',0)>=10000)
add('dev_fail_30m',L,D,30,filt=failed)
add('dev_people_60m',f'{L} {T}',D,60,'distinct',C)
add('devices_60m',L,C,60,'distinct',D)
add('failed_25m',L,C,25,filt=failed)
for n in (20,30,45,60): add(f'failed_logins_{n}m',L,C,n,filt=failed)
add('last_memo',T,A,op='last',field='memo')
add('last_out_memo',f'{T} {M}',A,op='last',field='memo')
add('last_reset_method',X,C,op='last',field='method')
add('mins_since_device_change','DEVICE_CHANGE',C,op='since')
add('mins_since_fail',L,C,op='since',filt=failed)
add('mins_since_login',L,C,op='since',filt=lambda e:e.get('success') is True)
add('mins_since_out',OUT,A,op='since')
add('mins_since_reset',X,C,op='since')
add('mins_since_sim_swap','SIM_SWAP',C,op='since')
add('new_device','DEVICE_CHANGE',C,op='last',field='new_device_id')
add('out_cnt_60m',OUT,A,60)
for n in (10,15,20,25,30): add(f'out_count_{n}m',OUT,A,n)
add('out_new_sum_90m',T,A,90,'sum','amount',filt=lambda e:path(e,'counterparty.first_seen') is None)
add('out_sum_30m_inc',OUT,A,30,'sum','amount',True)
for n in (15,30,60,90): add(f'out_sum_{n}m',OUT,A,n,'sum','amount')
add('payers_60m',T,P,60,'distinct',A)
add('senders_15m',T,P,15,'distinct',A,True)
add('senders_to_cp_60m',T,P,60,'distinct',A,True)
add('small_card_10m',S,K,10,filt=lambda e:e['amount']<=100)
add('tr_max_60m',T,A,60,'max','amount')

BUILTINS = set('account.balance txn.hour txn.geo_is_home txn.amount_pct_of_monthly_avg counterparty.is_new counterparty.first_seen_days counterparty.confirmed_fraud counterparty.mins_since_beneficiary_add'.split())
EVENT_KEYS = {'event.'+k for k in '''type amount account_id customer.id customer.segment customer.age_band customer.account_age_days customer.last_active_days customer.avg_monthly_out customer.home_geo geo device_id rail memo counterparty.account_id counterparty.bank counterparty.name counterparty.first_seen agent_id card_id merchant.id merchant.category merchant.country entry_mode biller_category source source_country success old_device_id new_device_id method beneficiary.account_id beneficiary.bank beneficiary.name ref_seq verdict'''.split()}

def get(name, e, sess):
    if name in EVENT_KEYS:
        return path(e,name[6:])
    at = ts(e)
    typ = e['type']
    if typ not in OUT:
        return None
    if name=='account.balance': return sess.balances[e[A]]
    if name=='txn.hour': return at.hour
    if name=='txn.geo_is_home': return e['geo']==path(e,'customer.home_geo') if 'geo' in e else None
    if name=='txn.amount_pct_of_monthly_avg': return 100*e['amount']//max(1,path(e,'customer.avg_monthly_out'))
    if name.startswith('counterparty.'):
        if typ != T: return None
        cp=e['counterparty']
        if name=='counterparty.is_new': return cp['first_seen'] is None
        if name=='counterparty.first_seen_days':
            return (at.date()-date.fromisoformat(cp['first_seen'])).days if cp['first_seen'] else None
        if name=='counterparty.confirmed_fraud': return cp[A] in sess.fraud_payees
        if name=='counterparty.mins_since_beneficiary_add':
            return next((mins(at, t) for t,h in reversed(sess.history) if h['type']=='BENEFICIARY_ADD'
                         and path(h,C)==path(e,C) and path(h,'beneficiary.account_id')==cp[A]),None)
    if name not in SPECS: return None
    kinds,key,window,op,field,current,filt=SPECS[name]
    ident=path(e,key)
    if ident is None: return None
    def rows():
        if current and typ in kinds and (filt is None or filt(e)): yield at,e
        for t,h in reversed(sess.history):
            if window is not None and (at-t).total_seconds()>60*window: break
            if t<=at and h['type'] in kinds and path(h,key)==ident and (filt is None or filt(h)):
                yield t,h
    if op=='last':
        return next((path(h,field) for _,h in rows()),None)
    if op=='since':
        return next((mins(at,t) for t,_ in rows()),None)
    if op=='count': return sum(1 for _ in rows())
    vals=(v for _,h in rows() if (v:=path(h,field)) is not None)
    if op=='sum': return sum(vals)
    if op=='max': return max(vals,default=None)
    if op=='distinct': return len({(type(v),v) for v in vals})
