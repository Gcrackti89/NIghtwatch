import asyncio
from collections import Counter
from dataclasses import dataclass, field
import json
from .compiler import DECISIONS, compile_rules, eval_tree, fact_refs
from .features import BUILTINS, SPECS, IN, OUT, get, ts
from .validation import Bad, validate

DEFAULT={'decision':'APPROVE','reason':'NONE'}
def ack(): return 200, {'decision':'ACK','reason_codes':['NONE'],'matched_rules':[],'actions':[]}
def fail(code, status=400): return status,{'error':code}
def fingerprint(e):
    return json.dumps(e,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False)

@dataclass
class Slot:
    event:dict
    key:str
    future:asyncio.Future
@dataclass
class Session:
    cfg:dict
    balances:dict
    next_seq:int=1
    lock:asyncio.Lock=field(default_factory=asyncio.Lock)
    pending:dict=field(default_factory=dict)
    cached:dict=field(default_factory=dict)
    posted:dict=field(default_factory=dict)
    history:list=field(default_factory=list)
    holds:dict=field(default_factory=dict)
    held_hour:Counter=field(default_factory=Counter)
    frozen:set=field(default_factory=set)
    fraud_payees:set=field(default_factory=set)
    rules:tuple=()
    default:dict=field(default_factory=lambda:DEFAULT.copy())
    feature_keys:tuple=()
    gap_task:object=None
    gap_seq:object=None
    finished:bool=False

class Engine:
    def __init__(self): self.sessions={}

    async def decide(self, raw):
        try:
            e=validate(raw)
            key=fingerprint(e)
        except Bad as b:
            return fail(b.code,b.status)
        except (TypeError,ValueError):
            return fail('INVALID_FIELD')
        ident,n=e['session_id'],e['seq']
        s=self.sessions.get(ident)
        if s is None:
            if e['type']!='SESSION_START': return fail('UNKNOWN_SESSION')
            cfg=e['config']
            s=self.sessions[ident]=Session(cfg,{a['account_id']:a['balance'] for a in cfg['accounts']})
        async with s.lock:
            if n in s.cached:
                old,response=s.cached[n]
                return response if old==key else fail('PAYLOAD_MISMATCH',409)
            if n in s.pending:
                slot=s.pending[n]
                if slot.key!=key: return fail('PAYLOAD_MISMATCH',409)
                fut=slot.future
            else:
                if n<s.next_seq: return fail('STALE_SEQ',409)
                if e['type'] in IN|OUT:
                    if e['account_id'] not in s.balances or (
                        e.get('rail')=='INTERNAL' and e['counterparty']['account_id'] not in s.balances):
                        return fail('UNKNOWN_ACCOUNT')
                fut=asyncio.get_running_loop().create_future()
                s.pending[n]=Slot(e,key,fut)
                await self.drain(s)
        return await asyncio.shield(fut)
   
    def arm_gap(self,s):
        # Reset the timeout only when a different position becomes missing.
        target=s.next_seq if s.pending else None
        if s.gap_seq==target and (target is None or s.gap_task is not None):
            return
        if s.gap_task is not None and s.gap_task is not asyncio.current_task():
            s.gap_task.cancel()
        s.gap_task=None
        s.gap_seq=target
        if target is not None:
            s.gap_task=asyncio.create_task(self.gap(s,target))

    async def gap(self,s,target):
        await asyncio.sleep(s.cfg['gap_timeout_ms']/1000)
        async with s.lock:
            if s.next_seq!=target or not s.pending: return
            s.gap_task=None
            s.gap_seq=None
            s.next_seq=min(s.pending)
            await self.drain(s)

    async def drain(self,s):
        while s.next_seq in s.pending:
            n=s.next_seq
            slot=s.pending.pop(n)
            answer=await self.process(s,slot.event)
            s.cached[n]=(slot.key,answer)
            s.posted[n]=slot.event
            s.history.append((ts(slot.event),slot.event))
            s.next_seq+=1
            if not slot.future.done(): slot.future.set_result(answer)
        self.arm_gap(s)

    async def process(self,s,e):
        typ=e['type']
        if typ in ('SESSION_START','RULES_UPDATE'):
            rules=e['config']['rules'] if typ=='SESSION_START' else e['rules']
            if typ=='SESSION_START': s.default=rules.get('default',DEFAULT)
            try:
                compiled,default=await asyncio.wait_for(compile_rules(rules),timeout=4.5)
            except Exception:
                return fail('COMPILATION_FAILED',422)
            s.rules=compiled
            s.default=default
            refs=set().union(*(fact_refs(r['when']) for _,r in s.rules))
            s.feature_keys=tuple(sorted(refs & (BUILTINS | SPECS.keys())))
            return ack()
        if typ=='SESSION_END':
            s.finished=True
            return ack()
        if typ=='ANALYST_VERDICT':
            ref=e['ref_seq']
            fraud=e['verdict']=='FRAUD'
            old=s.posted.get(ref)
            if old and old['type']=='TRANSFER' and fraud:
                s.fraud_payees.add(old['counterparty']['account_id'])
            held=s.holds.pop(ref,None)
            if held:
                source,amount,receiver=held
                if fraud: s.balances[source]+=amount
                elif receiver is not None: s.balances[receiver]+=amount
            return ack()
        if typ not in IN|OUT: return ack()
        return self.money(s,e)

    def money(self,s,e):
        account=e['account_id']
        amt=e['amount']
        typ=e['type']
        matches,reasons,actions=[],[],[]
        facts=None
        if typ in IN:
            decision='APPROVE'; reasons=['NONE']
            s.balances[account]+=amt
            explanation='Credit applied.'
        elif account in s.frozen:
            decision='DECLINE'; reasons=['ACCOUNT_FROZEN']; explanation='Account is frozen.'
        elif s.balances[account]<amt:
            decision='DECLINE'; reasons=['INSUFFICIENT_FUNDS']; explanation='Available balance is too low.'
        else:
            facts={key:get(key,e,s) for key in s.feature_keys}
            lookup=lambda key:facts[key] if key in facts else get(key,e,s)
            outcomes=[]
            for rid,rule in s.rules:
                if eval_tree(rule['when'],lookup):
                    matches.append(rid)
                    outcomes.append(rule)
                    if rule['stop']: break
            # For overlapping continuing rules, keep evidence in evaluation order.
            # The most restrictive match governs; a matching stop ends inspection.
            decision=max((r['decision'] for r in outcomes),key=DECISIONS.index) if outcomes else s.default['decision']
            reasons=list(dict.fromkeys(r['reason'] for r in outcomes)) or [s.default['reason']]
            hour=ts(e).replace(minute=0,second=0,microsecond=0)
            if decision=='HOLD' and s.held_hour[hour]>=s.cfg['hold_capacity_per_hour']:
                decision='APPROVE'; reasons=['HOLD_CAPACITY_EXCEEDED']
            if decision=='DECLINE' and any(r['decision']=='DECLINE' and r['freeze'] for r in outcomes):
                s.frozen.add(account)
                actions=[{'type':'FREEZE','account_id':account}]
            receiver=e['counterparty']['account_id'] if e.get('rail')=='INTERNAL' else None
            if decision in ('APPROVE','HOLD'):
                s.balances[account]-=amt
            if decision=='APPROVE' and receiver is not None:
                s.balances[receiver]+=amt
            if decision=='HOLD':
                s.held_hour[hour]+=1
                s.holds[e['seq']]=(account,amt,receiver)
            explanation=f'{decision}: {", ".join(reasons)}'
            if matches: explanation+=f'; matched {", ".join(matches)}'
            if facts: explanation+='; facts: '+json.dumps(facts,ensure_ascii=False,sort_keys=True)
        body={'decision':decision,'reason_codes':reasons,'matched_rules':matches,'actions':actions,
              'balance_after':s.balances[account],'explanation':explanation}
        if facts is not None: body['facts']=facts
        return 200,body
