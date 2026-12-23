"""Compare actual MCP search modes on the same development questions and dates."""
import argparse
import asyncio
import json
import math
import os
import sys
from pathlib import Path
from statistics import mean, median
from time import perf_counter

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def summarize(rows):
    measures=[]
    for row in rows:
        relevant=set(row['targets']); hits=row.get('provision_ids',[])
        seen=set(); ranks=[]
        for i,pid in enumerate(hits,1):
            if pid in relevant and pid not in seen:ranks.append(i)
            seen.add(pid)
        first=ranks[0] if ranks else None
        measures.append({'hit1':float(first==1),'recall5':len(set(hits[:5]) & relevant)/len(relevant),
                         'recall10':len(set(hits[:10]) & relevant)/len(relevant),'mrr':1/first if first else 0,
                         'ndcg10':sum(1/math.log2(i+1) for i in ranks if i<=10)/sum(1/math.log2(i+1) for i in range(1,min(10,len(relevant))+1)),
                         'complete5':float(relevant.issubset(hits[:5])), 'complete10':float(relevant.issubset(hits[:10]))})
    times=sorted(r['seconds'] for r in rows)
    return {**{k:mean(m[k] for m in measures) for k in measures[0]},'p50_seconds':median(times),
            'p95_seconds':times[(95*len(times)-1)//100], 'errors':sum(bool(r.get('error')) for r in rows),
            'empty':sum(not r.get('provision_ids') and not r.get('error') for r in rows)}


async def run(cases):
    env={k:os.environ[k] for k in ('DATABASE_URL','HF_HOME','HF_HUB_OFFLINE','OMP_NUM_THREADS') if k in os.environ}
    params=StdioServerParameters(command=sys.executable,args=['-m','mcp_server.server'],env=env)
    rows=[]
    async with stdio_client(params) as streams, ClientSession(*streams[:2]) as session:
        await session.initialize()
        async def call(case,mode,limit):
            start=perf_counter();row={'id':case['id'],'mode':mode,'limit':limit,'targets':sorted(set().union(*map(set,case['required_evidence'])))}
            try:
                args={'question':case['question'],'place_id':case['place'],'as_of':case['as_of'],'limit':limit,'retrieval_mode':mode}
                result=await asyncio.wait_for(session.call_tool('search_law',args),120)
                data=result.structuredContent
                if result.isError or not isinstance(data,dict) or 'error' in data:raise ValueError('tool error')
                row.update(provision_ids=[r['provision_id'] for r in data['results']],retrieval_status=data['retrieval_status'],notice=data['notice'])
            except Exception as exc:  # noqa: BLE001 - every failure remains in the denominator
                row['error']=repr(exc)
            row['seconds']=perf_counter()-start
            return row
        await call(cases[0],'default',5)
        await call(cases[0],'hybrid',5)
        for index,case in enumerate(cases):
            modes=('default','hybrid') if index % 2 == 0 else ('hybrid','default')
            for limit in (5,10):
                for mode in modes:rows.append(await call(case,mode,limit))
            print(case['id'],flush=True)
    return rows


def main():
    p=argparse.ArgumentParser();p.add_argument('--dataset',required=True);p.add_argument('--output',required=True);args=p.parse_args()
    cases=[c for c in json.loads(Path(args.dataset).read_text(encoding='utf-8')) if c['split']=='development']
    if not cases:raise ValueError('No development cases')
    rows=asyncio.run(run(cases));metrics={}
    for limit in (5,10):
        for mode in ('default','hybrid'):
            metrics[f'{mode}@{limit}']=summarize([r for r in rows if r['mode']==mode and r['limit']==limit])
    Path(args.output).write_text(json.dumps({'dataset':args.dataset,'cases':cases,'rows':rows,'metrics':metrics},indent=2,ensure_ascii=False)+'\n',encoding='utf-8')


if __name__ == '__main__':main()
