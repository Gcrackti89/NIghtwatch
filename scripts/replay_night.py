"""Replay the organizer's JSON fixture privately, against HTTP."""
import argparse
import asyncio
from pathlib import Path
import json
import httpx

async def replay(url, data):
    rows=data['deliveries']
    orders=iter(data.get('waves',[]))
    actual={}
    async with httpx.AsyncClient(base_url=url.rstrip('/'),timeout=8.0,trust_env=False) as client:
        response=await client.get('/health')
        assert response.status_code==200 and response.json()=={'status':'ok'},response.text
        async def send(i,x):
            response=await client.post('/decide',json=x['event'])
            actual[i]=(response.status_code,response.json())
        i=0
        while i<len(rows):
            x=rows[i]
            if x.get('wave','seq')=='seq':
                await send(i,x);i+=1;continue
            block=x.get('block')
            group=[]
            while i<len(rows) and rows[i].get('wave','seq')!='seq' and rows[i].get('block')==block:
                group.append((i,rows[i]));i+=1
            spec=next(orders,{})
            order=spec.get('order',[])
            if order:
                ranks={n:j for j,n in enumerate(order)}
                group.sort(key=lambda pair:ranks.get(pair[1]['event']['seq'],len(ranks)))
            tasks=[]
            for j,pair in enumerate(group):
                if j: await asyncio.sleep(.025)
                tasks.append(asyncio.create_task(send(*pair)))
            await asyncio.gather(*tasks)
    errors=[]
    for i,x in enumerate(rows):
        st,got=actual[i]
        want=x['body']
        # Explanation wording is not graded, but is mandatory for money.
        expected={k:v for k,v in want.items() if k!='explanation'}
        for k in set(expected)|set(got)-{'explanation'}:
            if got.get(k)!=expected.get(k):
                errors.append(f'Seq {x["event"]["seq"]}: {k}: expected {expected.get(k)!r}, got {got.get(k)!r}')
        if x['status']!=st: errors.append(f'Seq {x["event"]["seq"]}: status expected {x["status"]}, got {st}')
        if 'explanation' in want and not isinstance(got.get('explanation'),str):
            errors.append(f'Seq {x["event"]["seq"]}: missing explanation')
    return errors,len(rows)

def main():
    p=argparse.ArgumentParser()
    p.add_argument('fixture',type=Path,help='Path to your organizer fixture; not included')
    p.add_argument('--base-url',default='http://127.0.0.1:8000')
    a=p.parse_args()
    errors,n=asyncio.run(replay(a.base_url,json.loads(a.fixture.read_text(encoding='utf-8-sig'))))
    for err in errors:print(err)
    if errors: raise SystemExit(f'{len(errors)} failed comparisons across {n} deliveries')
    print(f'PASS: {n} deliveries matched status and graded response fields.')
if __name__=='__main__': main()
