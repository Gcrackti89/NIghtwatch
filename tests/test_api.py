import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
import unittest
import httpx
from app.main import create_app
from app.compiler import eval_tree,parse_local

START=datetime.fromisoformat('2026-12-10T22:30:00+06:00')
CUSTOMER={'id':'C-1','segment':'GENERAL','age_band':'26-35','account_age_days':99,'last_active_days':0,'avg_monthly_out':0,'home_geo':'Dhaka'}
DEFAULT={'decision':'APPROVE','reason':'NONE'}
def make(seq,kind,s='test1',advance=None,**kwargs):
    t=(START+timedelta(seconds=advance if advance is not None else seq)).isoformat()
    return {'session_id':s,'seq':seq,'ts':t,'received_at':t,'type':kind,**kwargs}
def start(s='test1',balance=120,capacity=1,gap=1500,rules=()):
    return make(1,'SESSION_START',s,config={'night_start':START.isoformat(),'night_end':(START+timedelta(hours=6)).isoformat(),
      'hold_capacity_per_hour':capacity,'gap_timeout_ms':gap,
      'accounts':[{'account_id':'A-1','customer_id':'C-1','balance':balance},{'account_id':'A-2','customer_id':'C-2','balance':10}],
      'rules':{'version':'v1','default':DEFAULT,'rules':list(rules)}})
def rule(text,id='r',priority=1,enabled=True):
    return {'id':id,'priority':priority,'enabled':enabled,'text':text}
def debit(seq,amt,s='test1',internal=False,advance=None):
    return make(seq,'TRANSFER',s,advance=advance,customer=CUSTOMER,account_id='A-1',amount=amt,
      rail='INTERNAL' if internal else 'NPSB',device_id='D-1',geo='Dhaka',
      counterparty={'account_id':'A-2' if internal else 'X-1','bank':'Toy Bank','name':'Test','first_seen':None})

class API(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.c=httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app()),base_url='http://test')
    async def asyncTearDown(self): await self.c.aclose()
    async def post(self,data):
        r=await self.c.post('/decide',json=data)
        return r.status_code,r.json()
    async def test_health_and_errors(self):
        self.assertEqual((await self.c.get('/health')).json(),{'status':'ok'})
        self.assertEqual((await self.c.post('/decide',content='{')).json(),{'error':'MALFORMED_JSON'})
        self.assertEqual(await self.post(debit(2,50)),(400,{'error':'UNKNOWN_SESSION'}))
        await self.post(start())
        self.assertEqual(await self.post(debit(2,True)),(400,{'error':'INVALID_FIELD'}))
        bad=debit(2,30);del bad['counterparty']['first_seen']
        self.assertEqual(await self.post(bad),(400,{'error':'MISSING_FIELD'}))
        e=debit(2,30);e['account_id']='A-0'
        self.assertEqual(await self.post(e),(400,{'error':'UNKNOWN_ACCOUNT'}))
        self.assertEqual((await self.post(debit(2,20)))[1]['balance_after'],100)
    async def test_out_of_order_double_spend_and_retry(self):
        await self.post(start())
        t3=asyncio.create_task(self.post(debit(3,90)))
        await asyncio.sleep(.015)
        t2a,t2b=await asyncio.gather(self.post(debit(2,80)),self.post(debit(2,80)))
        self.assertEqual(t2a,t2b)
        self.assertEqual(t2a[1]['balance_after'],40)
        self.assertEqual((await t3)[1]['reason_codes'],['INSUFFICIENT_FUNDS'])
        self.assertEqual(await self.post(debit(2,81)),(409,{'error':'PAYLOAD_MISMATCH'}))
    async def test_late_gap_and_isolation(self):
        await self.post(start('a',51,gap=25))
        await self.post(start('b',91,gap=25))
        a,b=await asyncio.gather(self.post(debit(3,15,'a')),self.post(debit(2,15,'b')))
        self.assertEqual((a[1]['balance_after'],b[1]['balance_after']),(36,76))
        self.assertEqual(await self.post(debit(2,2,'a')),(409,{'error':'STALE_SEQ'}))
    async def test_hold_capacity_ledger_and_legit(self):
        holds=[rule('Hold it for the analysts as an account takeover when the amount is at least 1 Taka, and keep checking the rest.')]
        await self.post(start(rules=holds))
        a=await self.post(debit(2,35,internal=True))
        self.assertEqual((a[1]['decision'],a[1]['balance_after']),('HOLD',85))
        await self.post(make(3,'ANALYST_VERDICT',ref_seq=2,verdict='LEGIT'))
        await self.post(make(4,'ANALYST_VERDICT',ref_seq=2,verdict='LEGIT'))
        b=await self.post(debit(5,15))
        self.assertEqual((b[1]['balance_after'],b[1]['reason_codes']),(70,['HOLD_CAPACITY_EXCEEDED']))
        e=debit(6,10);e['account_id']='A-2';e['customer']={**CUSTOMER,'id':'C-2'}
        self.assertEqual((await self.post(e))[1]['balance_after'],35)
    async def test_freeze_and_incoming_credit(self):
        rules=[rule("If the amount is 30 Taka or more, then decline it as mule activity, freeze the account, and don't check any further rules.")]
        await self.post(start(rules=rules))
        ans=(await self.post(debit(2,30)))[1]
        self.assertEqual(ans['actions'],[{'type':'FREEZE','account_id':'A-1'}])
        credit=make(3,'SALARY_CREDIT',customer=CUSTOMER,account_id='A-1',amount=40,source='Test')
        self.assertEqual((await self.post(credit))[1]['balance_after'],160)
        self.assertEqual((await self.post(debit(4,3)))[1]['reason_codes'],['ACCOUNT_FROZEN'])
    async def test_update_consumes_seq_caches_error(self):
        await self.post(start())
        bad=make(2,'RULES_UPDATE',rules={'version':'x','default':DEFAULT,'rules':[rule('not a desk rule')]})
        self.assertEqual(await self.post(bad),(422,{'error':'COMPILATION_FAILED'}))
        self.assertEqual(await self.post(deepcopy(bad)),(422,{'error':'COMPILATION_FAILED'}))
        self.assertEqual((await self.post(debit(3,5)))[1]['balance_after'],115)
    async def test_lookback_survives_update(self):
        await self.post(start())
        await self.post(make(2,'LOGIN',customer=CUSTOMER,device_id='D-1',geo='Dhaka',success=False))
        update=make(3,'RULES_UPDATE',rules={'version':'updated','default':DEFAULT,'rules':[rule(
         'If the customer has failed to log in at least 1 time in the 45 minutes before this event, hold it for the analysts as an account takeover and keep checking the rest.')]})
        self.assertEqual((await self.post(update))[0],200)
        got=(await self.post(debit(4,10)))[1]
        self.assertEqual(got['facts'],{'f.failed_logins_45m':1})
        self.assertEqual(got['decision'],'HOLD')
    def test_exact_types_and_unicode(self):
        leaf={'fact':'test','op':'neq','value':0}
        self.assertFalse(eval_tree(leaf,lambda k:False))
        self.assertFalse(eval_tree(leaf,lambda k:None))
        self.assertTrue(eval_tree({'not':leaf},lambda k:None))
        self.assertTrue(eval_tree({'fact':'test','op':'contains_any','value':['CAFÉ']},lambda k:'Cafe\u0301'))
        self.assertEqual(parse_local('Decline it as card testing when the amount is less than 75 Taka, and keep checking the rest.')['when']['value'],75)

if __name__=='__main__': unittest.main()
