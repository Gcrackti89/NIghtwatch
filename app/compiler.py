"""Compile controlled English to JSON-compatible predicate trees."""
import asyncio
import json
import os
import re
import unicodedata
from functools import lru_cache

from .features import BUILTINS, EVENT_KEYS, SPECS
ALL_KEYS = EVENT_KEYS | BUILTINS | SPECS.keys()
DECISIONS = ('APPROVE','HOLD','DECLINE')
REASONS = {
 'account takeover':'ACCOUNT_TAKEOVER', 'mule activity':'MULE_ACTIVITY',
 'social engineering scam':'SOCIAL_ENGINEERING_SCAM','card testing':'CARD_TESTING',
 'dormant reactivation':'DORMANT_REACTIVATION','no fraud reason':'NONE',
}
OPS={'eq','neq','gt','gte','lt','lte','in','not_in','contains_any','is_missing'}
QUOTED=re.compile(r'"(?:[^"\\]|\\.)*"')
PAREN=re.compile(r'\([^()]*\)')
NUM=r'(?<![\w-])-?\d+(?![\w-])'
class CompileError(ValueError): pass

def protect(s):
    saved=[]
    def subst(m):
        saved.append(m.group()); return f'§{len(saved)-1}§'
    return QUOTED.sub(subst,s),saved
def unprotect(s, saved):
    return re.sub(r'§(\d+)§',lambda m:saved[int(m.group(1))],s)
def normalize(s):
    p, q=protect(s)
    return unprotect(re.sub(r'\s+',' ',p.lower().replace('’',"'").replace('“','"').replace('”','"')).strip(),q)
def has(s, pat): return bool(re.search(pat,s))
def extract_quotes(s):
    vals=[]
    for q in QUOTED.findall(s):
        try: vals.append(json.loads(q))
        except ValueError: vals.append(q[1:-1])
    return vals

ALIASES=[
 ('account.balance',r'available balance|spendable balance|could still spend|can still spend'),
 ('txn.hour',r'dhaka (?:clock|hour)|hour (?:in dhaka|of the day)|hour.*(?:clock|happened)'),
 ('txn.geo_is_home',r'geo.*(?:home|usual)|(?:same|matches).*home|at home|from (?:their|the customer.s) usual|customer.s home (?:city|district).*event'),
 ('txn.amount_pct_of_monthly_avg',r'percent.*(?:monthly|average)|(?:monthly|average).*percent'),
 ('counterparty.first_seen_days',r'days (?:ago|since).*first paid|first paid.*days'),
 ('counterparty.confirmed_fraud',r'(?:payee|counterparty).*(?:confirmed|analyst).*fraud|confirmed fraudster'),
 ('counterparty.mins_since_beneficiary_add',r'(?:added|saved) (?:this|the|that) payee|since.*(?:payee|beneficiary).*add'),
 ('event.customer.avg_monthly_out',r'(?:average|avg).*monthly.*(?:outgoing|payments|spending)|monthly.*average'),
 ('event.customer.account_age_days',r'account age|days since.*account.*opened|account.*open.*days'),
 ('event.customer.last_active_days',r'days since.*last active|days.*inactive|last active.*days|days.*last active|dormant for'),
 ('event.customer.age_band',r'age band|age bracket|\baged\b|years old'),
 ('event.customer.segment',r'customer segment|segment|elderly customer|salaried customer|student customer|business customer|expat famil'),
 ('event.customer.home_geo',r'home (?:city|district|geo)|usual (?:city|district)'),
 ('event.counterparty.first_seen',r'first paid.*(?:date|missing|null)|(?:date|first.seen).*first paid'),
 ('event.counterparty.account_id',r'payee.s account|counterparty account'),
 ('event.counterparty.bank',r'payee.s bank|counterparty bank|receiving bank'),
 ('event.counterparty.name',r'payee.s name|counterparty name'),
 ('event.merchant.category',r'merchant category|what (?:the|this) merchant sells'),
 ('event.merchant.country',r'merchant.s country|merchant country'),
 ('event.merchant.id',r'merchant id|merchant identifier'),
 ('event.biller_category',r'biller category|bill category|kind of bill'),
 ('event.source_country',r'source country|country.*remittance|remittance.*from'),
 ('event.source',r'salary.*source|who paid.*salary'),
 ('event.entry_mode',r'entry mode|point of sale|\bpos\b|paid online|online card|card payment (?:was |is )?online'),
 ('event.beneficiary.account_id',r'beneficiary.*account|saved payee.*account'),
 ('event.beneficiary.bank',r'beneficiary.*bank|saved payee.*bank'),
 ('event.beneficiary.name',r'beneficiary.*name|saved payee.*name'),
 ('event.new_device_id',r'new device id|identifier of the new device'),
 ('event.old_device_id',r'old device id|identifier of the old device'),
 ('event.device_id',r'\bdevice id\b|device identifier'),
 ('event.agent_id',r'\bagent id\b|agent identifier'),
 ('event.card_id',r'\bcard id\b|card identifier'),
 ('event.account_id',r'\baccount id\b|customer.s own account'),
 ('event.customer.id',r'\bcustomer id\b|customer identifier'),
 ('event.ref_seq',r'earlier event.s sequence|referenced sequence|reference seq'),
 ('event.verdict',r'\bverdict\b'),
 ('event.method',r'reset method|method.*password.*reset'),
 ('event.success',r'login (?:succeeded|worked|failed|success)|whether.*login.*(?:succeeded|worked)'),
 ('event.memo',r'\bmemo\b|note (?:on|written)|payment note'),
 ('event.rail',r'\brail\b|\b(?:npsb|beftn|rtgs|internal)\b'),
 ('event.geo',r'event (?:geo|location)|where.*(?:made|happened)|\bfrom (?:a place|the city)\b|\bgeo\b'),
 ('event.amount',r'\bamount\b|\btaka\b|payment is numeric'),
]
EV_ALIASES={
 'MFS_CASHOUT':r'mfs cash[- ]out|cash[- ]out', 'CARD_TXN':r'card (?:payment|transaction)',
 'BILL_PAY':r'bill payment|bills? paid', 'TRANSFER':r'\btransfers?\b|\bmoney sent\b',
 'SALARY_CREDIT':r'salary credit', 'REMITTANCE_IN':r'(?:incoming |inbound )?remittance',
 'LOGIN':r'\blogins?\b|\blogged in\b', 'DEVICE_CHANGE':r'device change',
 'SIM_SWAP':r'sim swap', 'PASSWORD_RESET':r'password reset',
 'BENEFICIARY_ADD':r'beneficiary add', 'ANALYST_VERDICT':r'analyst verdict',
}

def feature(s):
    w=re.search(r'(\d+)\s*minutes?\s*(?:before|preceding|prior|leading up)',s)
    if not w: w=re.search(r'(?:last|past|previous|preceding|prior)\s+(\d+)\s*minutes?',s)
    n=int(w[1]) if w else None
    dev=has(s,r'same device|from this device|on this device')
    cust=has(s,r'same customer|this customer|customer has|customer.s|their')
    acct=has(s,r'same account|this account|account has|account already|account.s')
    distinct=has(s,r'different|distinct|unique')
    latest=has(s,r'latest|last|most recent')
    inc=has(s,r'current event (?:also )?counts|including (?:the |this )?(?:current|event)|counts this event|including this one|counting this one|current one.*count')
    # "does not count" must not be mistaken for inclusion.
    if has(s,r'does not count|doesn.t count|excluding'): inc=False
    maximum=has(s,r'largest|highest|max(?:imum)?')
    total=has(s,r'\bsum\b|\btotal\b|combined.*amount')
    outgoing=has(s,r'outgoing (?:payments|transactions)|transfers?,?\s+mfs cash')
    failure=has(s,r'failed (?:to log in|login)|unsuccessful|login failures|success equals false|login.*failed')
    if latest and 'memo' in s:
        return 'f.last_out_memo' if has(s,r'cash[- ]out') else 'f.last_memo'
    if latest and 'method' in s and 'reset' in s: return 'f.last_reset_method'
    if latest and has(s,r'new device (?:id|identifier)|new device.*device change'): return 'f.new_device'
    if n is None and has(s,r'minutes|ago|since'):
        if has(s,r'sim (?:was |had been )?swap|sim card.*replac'): return 'f.mins_since_sim_swap'
        if 'beneficiary' in s or has(s,r'(?:last|latest).*add.*payee'): return 'counterparty.mins_since_beneficiary_add'
        if has(s,r'password.*reset'): return 'f.mins_since_reset'
        if has(s,r'device.*chang'): return 'f.mins_since_device_change'
        if failure: return 'f.mins_since_fail'
        if has(s,r'successful.*(?:login|log in)|(?:login|log in).*success'): return 'f.mins_since_login'
        if outgoing: return 'f.mins_since_out'
    if n is None: return None
    if distinct:
        if has(s,r'\bagents?\b'): return 'f.agents_90m' if n==90 else None
        if dev and has(s,r'\bcustomers?\b|\bpeople\b'): return 'f.dev_people_60m' if n==60 else None
        if has(s,r'\bdevices?\b') and not dev: return 'f.devices_60m' if n==60 else None
        if has(s,r'payee|counterparty|sender|payer'):
            return {15:'f.senders_15m',30:'f.cp_senders_30m',60:'f.senders_to_cp_60m' if inc else 'f.payers_60m'}.get(n)
    if failure:
        if dev: return 'f.dev_fail_30m' if n==30 else None
        return 'f.failed_25m' if n==25 else f'f.failed_logins_{n}m' if n in (20,30,45,60) else None
    if outgoing:
        if total:
            return 'f.out_sum_30m_inc' if inc and n==30 else f'f.out_sum_{n}m' if n in (15,30,60,90) else None
        return 'f.out_cnt_60m' if n==60 else f'f.out_count_{n}m' if n in (10,15,20,25,30) else None
    if total and 'transfer' in s and 'login' in s and n==60: return 'f.cust_amt_60m'
    if total and 'transfer' in s and has(s,r'new|first_seen') and n==90: return 'f.out_new_sum_90m'
    if dev and 'transfer' in s and has(s,r'cash[- ]out') and n==60: return 'f.dev_big_60m'
    if has(s,r'card (?:payment|transaction)|same card'):
        if maximum: return {30:'f.card_max_30m',120:'f.card_max_120m'}.get(n)
        if n==10 and has(s,r'\b100\b|small card'): return 'f.small_card_10m'
        return {5:'f.card_cnt_5m',10:'f.card_count_10m',15:'f.card_txn_15m',30:'f.card_30m'}.get(n)
    if has(s,r'cash[- ]out'):
        if maximum and n==45: return 'f.cash_max_45m'
        return {10:'f.cashouts_10m',60:'f.cash_count_60m'}.get(n)
    if has(s,r'bill payment') and n==20: return 'f.bills_20m'
    if maximum and 'transfer' in s and n==60: return 'f.tr_max_60m'
    return None

def leaf(key, op='eq', val=True):
    return {'fact':key,'op':op,'value':val}
def number_cmp(s,key):
    patterns=[
      ('gte',rf'(?:at least|greater than or equal to)\s+(?:the number\s+)?({NUM})|({NUM})\s*(?:taka|minutes?(?: ago)?|payments?|times?)?\s+or more'),
      ('lte',rf'(?:no more than|at most|less than or equal to)\s+(?:the number\s+)?({NUM})|({NUM})\s*(?:taka|minutes?(?: ago)?|payments?|times?)?\s+or less'),
      ('gt',rf'(?:more than|greater than)\s+(?:the number\s+)?({NUM})'),
      ('lt',rf'less than\s+(?:the number\s+)?({NUM})'),
      ('neq',rf'(?:not equal to|something other than)\s+(?:the number\s+)?({NUM})'),
      ('eq',rf'(?:equal(?:s| to)?|exactly|is the number)\s+(?:the number\s+)?({NUM})')]
    for op,p in patterns:
        m=re.search(p,s)
        if m: return leaf(key,op,int(next(x for x in m.groups() if x is not None)))
    if 'swapped' in s and 'ago' in s:
        nums=re.findall(NUM,s)
        if nums: return leaf(key,'lte',int(nums[0]))
    return None

def condition_leaf(src):
    raw, qs=protect(src)
    s=PAREN.sub(' ',raw)
    s=re.sub(r'\s+',' ',s).strip(" ,;.:-")
    if not s: raise CompileError('empty leaf')
    if has(s,r'new payee|never paid before|never paid|payee.*new') and not has(s,r'\bsum\b|\btotal\b|minutes before this'):
        v=leaf('counterparty.is_new')
        if has(s,r'\bnumber 1\b|\bnumber 0\b'): v['value']=int(re.search(r'number ([01])',s)[1])
        elif has(s,r'\bis false\b|\bequals false\b'): v['value']=False
        elif has(s,r'\bis not equal\b'): v['op']='neq'
        return v
    # Keep the parenthetical four outgoing types for semantic mapping.
    semantic=raw
    key=feature(semantic)
    if key is None:
        for k,p in ALIASES:
            if has(s,p):
                key=k
                break
    event_values=[k for k,p in EV_ALIASES.items() if has(s,p)]
    if key is None and event_values and not has(s,r'\bcount\b|\bnumber of\b|\bminutes\b'):
        key='event.type'
    if key is None:
        key='__unknown__'
        if not has(s,r'unknown|risk score|minutes|missing|number|amount|ratio|value|count|score'):
            raise CompileError('unclear phrase')
    if has(s,r'\bmissing or null\b|\bis missing\b|\bis null\b'): return leaf(key,'is_missing',None)
    q=extract_quotes(src)
    tokens=re.findall(r'\b(?:npsb|beftn|rtgs|internal|online|pos|fraud|legit|student|salaried|business|elderly|general)\b',s)
    enum_vals = [x.upper() for x in tokens] if key in ('event.rail','event.entry_mode','event.customer.segment','event.verdict') else []
    if key=='event.entry_mode' and 'point of sale' in s: enum_vals=['POS']
    if key=='event.customer.segment' and 'expat famil' in s: enum_vals=['EXPAT_FAMILY']
    if key=='event.customer.age_band' and not q:
        y=re.search(r'\b(18-25|26-35|36-45|46-59|60\+)\b',s)
        if y: enum_vals=[y[1]]
        elif has(s,r'60 or more|60 years or older'): enum_vals=['60+']
    vals=q or enum_vals or (event_values if key=='event.type' else [])
    if has(s,r'empty list'): vals=[]
    elif has(s,r'\b(?:one of|none of)\b'):
        suffix=re.split(r'\b(?:one of|none of)\b',s,maxsplit=1)[1]
        matches=re.finditer(r'§(\d+)§|(?<![\w.-])-?\d+(?![\w.-])|\b(?:true|false|null)\b',suffix)
        typed=[]
        for m in matches:
            token=m[0]
            if m[1] is not None:
                index=int(m[1]); typed.append(q[index])
            elif token in ('true','false','null'):
                typed.append({'true':True,'false':False,'null':None}[token])
            else: typed.append(int(token))
        if typed: vals=typed
    if has(s,r'contains any'): return leaf(key,'contains_any',vals)
    if has(s,r'\bnone of\b'): return leaf(key,'not_in',vals)
    if has(s,r'\bone of\b'): return leaf(key,'in',vals)
    if vals:
        return leaf(key,'neq' if has(s,r'not equal|something other than') else 'eq',vals[0])
    # Comparisons can appear inside the phrase identifying a filtered feature;
    # prefer the main predicate after the explicit lookback window.
    main=s
    if key.startswith('f.'):
        window=re.search(r'(?:\d+\s*minutes?\s*(?:(?:that\s+)?(?:before|preceding|prior to|leading up to)\s+(?:this|the)(?:\s+(?:event|one))?)|(?:last|past|previous|preceding)\s+\d+\s*minutes?)',s)
        if window:
            tail=s[window.end():]
            val=number_cmp(tail,key)
            if val: return val
            if has(tail,r'\b(?:true|false)\b'): main=tail
    if has(main,r'\b(?:false|true)\b') and not (key.startswith('f.') and number_cmp(s,key)):
        token=re.findall(r'\b(?:true|false)\b',main)[-1]
        return leaf(key,'neq' if has(main,r'not equal|something other than') else 'eq',token=='true')
    val=number_cmp(s,key)
    if val: return val
    if key in ('txn.geo_is_home','counterparty.confirmed_fraud','event.success'):
        return leaf(key,'eq',not has(s,r'not|failed|different'))
    raise CompileError(f'no comparison for {key}')

def normalize_tree(c):
    if not isinstance(c,dict): raise CompileError('non-object condition')
    if 'fact' in c:
        k=c.get('fact'); op=c.get('op')
        if not isinstance(k,str) or op not in OPS: raise CompileError('invalid predicate')
        v=c.get('value')
        if op in {'gt','gte','lt','lte'} and type(v) is not int: raise CompileError('invalid numeric threshold')
        if op in {'in','not_in','contains_any'} and not isinstance(v,list): raise CompileError('invalid list')
        if op=='contains_any' and any(type(x) is not str for x in v): raise CompileError('invalid substring')
        return leaf(k,op,v)
    if len(c)!=1: raise CompileError('ambiguous condition')
    k,v=next(iter(c.items()))
    if k in ('all','any') and isinstance(v,list): return {k:[normalize_tree(x) for x in v]}
    if k=='not': return {'not':normalize_tree(v)}
    raise CompileError('invalid group')

def tree(src, depth=0):
    if depth>12: raise CompileError('excess nesting')
    s=src.strip(" ,;.:-")
    if not s: raise CompileError('empty condition')
    plain,saved=protect(s)
    # Parentheses in event type aliases are descriptive, not group delimiters.
    masked=PAREN.sub(lambda m:'~'*len(m.group()),plain)
    if has(masked,r'^all of an empty list'): return {'all':[]}
    if has(masked,r'^any (?:one )?of an empty list'): return {'any':[]}
    if masked.startswith('it is not the case that '): return {'not':tree(s[len('it is not the case that '):],depth+1)}
    if masked.startswith('not (') and plain.endswith(')'): return {'not':tree(unprotect(plain[5:-1],saved),depth+1)}
    typ=None
    for prefix,k in [(r'^(?:all of these|(?:three|four|two) things(?: come together)?):\s*','all'),(r'^any one of these:\s*','any')]:
        m=re.match(prefix,masked)
        if m:
            typ=k; plain=plain[m.end():];masked=masked[m.end():];break
    # Prioritize explicit nested either/both; it consumes the rest of this group.
    masked=re.sub(r'\band on top of both of those\s+',lambda m:'and ' + '~'*(len(m.group())-4),masked)
    marker=re.search(r'\b(?:either|both)\b',masked)
    kind='any' if masked.startswith('either ') else 'all' if masked.startswith('both ') else None
    if kind:
        cut=7 if kind=='any' else 5; plain=plain[cut:]; masked=masked[cut:]
    typ=kind or typ
    if masked.startswith('~'):
        q=re.match(r'^~+\s*',masked)[0];plain=plain[len(q):]; masked=masked[len(q):]
    if typ is None and has(masked,r'\b(?:one of|none of|contains any of)\b') and not has(masked,r'\b(?:both|either|all of these|any one of these)\b'):
        return condition_leaf(unprotect(plain,saved))
    chunks=[]; last=0; chosen=typ
    for m in re.finditer(r'[,;]\s*|\s+\band\b\s+|\s+\bor\b\s+',masked):
        word=m.group().strip()
        pre=masked[:m.start()].rstrip(); post=masked[m.end():].lstrip('~ ,')
        if not post: continue
        if word in (',',';') and has(pre,r'\b(?:contains any of|one of|none of)\b') and (
            has(post,r'^(?:ignoring case|§\d+§|-?\d+|true\b|false\b|null\b)')
            or has(pre,r'ignoring case$')
        ):
            continue
        if word=='or' and (has(post,r'^(?:less|more|null)\b') or has(pre,r'\bmissing$')): continue
        if word=='and' and (has(post,r'^(?:freeze|don.t check|keep checking)\b') or has(pre,r'\bgreater than$|\bless than$')): continue
        if has(pre,r'\b(?:either|both|all of these|any one of these)\b') and last>0:
            sub=masked[last:m.start()]
            if has(sub,r'\b(?:either|both|all of these|any one of these)\b'): break
        if word=='or' and chosen=='all': continue
        if word=='and' and chosen=='any': continue
        left=plain[last:m.start()].strip(' ,;')
        if not left: last=m.end();continue
        if word=='or' and not chosen:
            # Plain any is used only if the phrase contains two independent comparisons.
            if not has(post,r'^(?:either|both)|\b(?:is|was|at least|ago|equals|more than|less than)\b'): continue
            chosen='any'
        elif word=='and' and not chosen: chosen='all'
        elif m.group().startswith((',', ';')) and not chosen: chosen='all'
        chunks.append(left); last=m.end()
    if chunks:
        chunks.append(plain[last:].strip(' ,;'))
        fixed=[]
        for x in chunks:
            x=re.sub(r'^(?:and|or)\s+','',x)
            x=re.sub(r'^on top of both of those\s+','',x)
            if x.strip(): fixed.append(tree(unprotect(x,saved),depth+1))
        if len(fixed)==1: return fixed[0]
        return {chosen or 'all':fixed}
    return condition_leaf(unprotect(plain,saved))

@lru_cache(maxsize=2048)
def parse_local(text):
    x=normalize(text)
    if not x: raise CompileError('empty rule')
    safe, quotes=protect(x)
    m=re.search(r'\b(approve|hold|decline)\s+it\b',safe)
    if not m: raise CompileError('outcome not found')
    decision=m[1].upper()
    reason=next((v for k,v in REASONS.items() if k in safe),None)
    if reason is None: raise CompileError('reason not found')
    freeze=bool(re.search(r'\bfreeze the account\b',safe))
    stop=bool(re.search(r"don.t check any further rules",safe))
    if not stop and 'keep checking the rest' not in safe: raise CompileError('stop vocabulary not found')
    if m.start()>0 and (safe.startswith('if ') or safe.startswith('when ')):
        cond=re.sub(r'^(?:if|when)\s+','',safe[:m.start()]).strip(' ,;')
        cond=re.sub(r'\bthen\s*$','',cond).strip(' ,;')
    else:
        mark=re.search(r'\b(?:when|if)\s+',safe[m.end():])
        if not mark: raise CompileError('condition not found')
        cond=safe[m.end()+mark.end():]
        cond=re.split(r"(?:[.;]\s*once that matches|\band\s+(?:don.t check|keep checking)|[.;]\s*don.t check)",cond,maxsplit=1)[0]
    cond=re.sub(r'^\s*(?:the )?(?:following )?(?:three|two|four) things come together:\s*','all of these: ',cond)
    return {'when':normalize_tree(tree(unprotect(cond,quotes))), 'decision':decision,'reason':reason,'freeze':freeze,'stop':stop}

def normalize_rule(rule):
    if not isinstance(rule,dict): raise CompileError('invalid compiled rule')
    then=rule.get('then',rule)
    if not isinstance(then,dict) or then.get('decision') not in DECISIONS or then.get('reason') not in REASONS.values() or type(rule.get('stop')) is not bool:
        raise CompileError('invalid outcome')
    freeze=then.get('freeze',False)
    if type(freeze) is not bool or (freeze and then['decision']!='DECLINE'): raise CompileError('invalid freeze')
    return {'when':normalize_tree(rule['when']),'decision':then['decision'],'reason':then['reason'],'freeze':freeze,'stop':rule['stop']}

async def parse_external(text, reference=''):
    # Opt-in only. No transaction payload, memo, balance or account history is sent.
    import httpx
    url=os.getenv('NIGHT_WATCH_COMPILER_URL')
    model=os.getenv('NIGHT_WATCH_COMPILER_MODEL')
    key=os.getenv('NIGHT_WATCH_COMPILER_KEY')
    if not url or not model: raise CompileError('external compiler is not configured')
    system=("Translate only this fictional fraud desk rule to one JSON object."
      ' Shape: {"when":{"all":[{"fact":"keyword","op":"gte","value":2}]},"decision":"HOLD","reason":"ACCOUNT_TAKEOVER","freeze":false,"stop":false}.'
      ' Condition groups all/any/not. Map described features exactly, no invented logic or keywords. Unknown facts use __unknown__.'
      ' Quote literals faithfully. Ops: ' + ','.join(sorted(OPS)) +
      '. Outcome reason codes: '+','.join(REASONS.values())+'. Facts: '+', '.join(sorted(ALL_KEYS))+
      '. Feature key and aggregation definitions: '+reference)
    async with httpx.AsyncClient(timeout=3.8) as client:
        resp=await client.post(url,
          headers={'Authorization':f'Bearer {key}'} if key else {},
          json={'model':model,'temperature':0,'response_format':{'type':'json_object'},
                'messages':[{'role':'system','content':system},{'role':'user','content':json.dumps({'rule_text':text},ensure_ascii=False)}]})
        resp.raise_for_status()
        return normalize_rule(json.loads(resp.json()['choices'][0]['message']['content']))

async def compile_rules(value):
    types=[r for r in value['rules'] if r['enabled']]
    external=os.environ.get('NIGHT_WATCH_COMPILER_URL')
    async def parse_one(r):
        if external:
            try:
                desc='; '.join(f'{k}: events {",".join(sorted(v[0]))}, same {v[1]}, {v[2]} minutes, operation {v[3]}, field {v[4]}, include current {v[5]}' for k,v in sorted(SPECS.items()))
                return r['id'],await parse_external(r['text'],desc)
            except Exception:
                pass
        return r['id'],parse_local(r['text'])
    compiled = await asyncio.gather(*(parse_one(r) for r in sorted(types,key=lambda r:(r['priority'],r['id']))))
    return tuple(compiled),value['default']

def fact_refs(c):
    if 'fact' in c: return {c['fact']}
    if 'not' in c: return fact_refs(c['not'])
    return set().union(*(fact_refs(x) for x in c.get('all',c.get('any',[]))))

def eval_tree(c, lookup):
    if 'not' in c: return not eval_tree(c['not'],lookup)
    if 'all' in c: return all(eval_tree(x,lookup) for x in c['all'])
    if 'any' in c: return any(eval_tree(x,lookup) for x in c['any'])
    fact=lookup(c['fact']); op=c['op']; val=c['value']
    if op=='is_missing': return fact is None
    if fact is None: return False
    def eq(a,b): return type(a) is type(b) and a==b
    if op in ('eq','neq'):
        if type(fact) is not type(val): return False
        return eq(fact,val) if op=='eq' else not eq(fact,val)
    if op in ('in','not_in'):
        found=any(eq(fact,x) for x in val)
        return found if op=='in' else not found
    if op=='contains_any':
        norm=lambda x:unicodedata.normalize('NFC',x).lower()
        return isinstance(fact,str) and any(norm(x) in norm(fact) for x in val)
    if type(fact) is not int or type(val) is not int: return False
    if op=='gt': return fact>val
    if op=='gte': return fact>=val
    if op=='lt': return fact<val
    if op=='lte': return fact<=val
    return False
