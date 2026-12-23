"""Measure real SDK stdio MCP requests against an isolated database."""
import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from statistics import median
from time import perf_counter

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def cpu_seconds():
    for line in Path('/sys/fs/cgroup/cpu.stat').read_text().splitlines():
        if line.startswith('usage_usec '):
            return int(line.split()[1])/1e6
    raise ValueError('usage_usec not available')


def memory(name):
    return int(Path('/sys/fs/cgroup', name).read_text().strip())


def stats(rows):
    values=sorted(r['seconds'] for r in rows)
    return {'count':len(rows),'failures':sum(bool(r.get('error')) for r in rows),
            'empty_results':sum(bool(r.get('empty')) for r in rows),
            'p50_seconds':median(values),'p95_seconds':values[(95*len(values)-1)//100], 'max_seconds':max(values)}


async def run(probe_date='2026-04-02'):
    cases=[c for c in json.loads(Path('evals/datasets/v2-draft.json').read_text(encoding='utf-8')) if c['split']=='development']
    env={k:os.environ[k] for k in ('DATABASE_URL','HF_HOME','HF_HUB_OFFLINE','OMP_NUM_THREADS') if k in os.environ}
    params=StdioServerParameters(command=sys.executable,args=['-m','mcp_server.server'],env=env)
    startup=perf_counter()
    async with stdio_client(params) as streams, ClientSession(*streams[:2]) as session:
        await session.initialize()
        discovery=await session.list_tools()
        initialized=perf_counter()-startup
        async def call(name, args):
            start=perf_counter()
            empty = False
            try:
                response=await asyncio.wait_for(session.call_tool(name,args),120)
                data=response.structuredContent
                if data is None and response.content:
                    data = json.loads(response.content[0].text)
                error = 'tool_error' if response.isError or not isinstance(data, dict) or 'error' in data else None
                if error is None:
                    key = {'search_law':'results', 'get_norm':'version', 'list_versions':'versions',
                           'diff_versions':'diff', 'resolve_references':'references',
                           'applicable_law':'results', 'check_citation':'valid_on_date'}[name]
                    if key not in data or (name in ('get_norm','list_versions','diff_versions','applicable_law') and not data[key]):
                        error = 'missing_or_empty_expected_result'
                    elif name == 'search_law' and not data[key]:
                        empty = True
            except Exception as exc:  # noqa: BLE001 - record failures
                error=repr(exc)
            return {'seconds':perf_counter()-start,'error':error,'empty':empty}
        args=lambda c: {'question':c['question'],'place_id':'passau','as_of':c['as_of'],'limit':5}
        first=await call('search_law',args(cases[0]))
        first_total=perf_counter()-startup
        await asyncio.sleep(2)
        idle=memory('memory.current')
        start_cpu=cpu_seconds();start=perf_counter()
        warm=[]
        for c in cases:
            row=await call('search_law',args(c));row['id']=c['id'];warm.append(row)
            print(c['id'],row['error'] or 'ok',flush=True)
        elapsed=perf_counter()-start;used=cpu_seconds()-start_cpu
        exact=[]
        for citation in ('Art. 57 BayBO','Art. 6 BayBO','Art. 12 BayBO','Art. 31 BayBO','Art. 63 BayBO'):
            exact.append(await call('search_law',{'question':citation,'place_id':'passau','as_of':probe_date,'limit':5}))
        requests={'get_norm':{'citation':'Art. 57 BayBO','as_of':probe_date},
                  'list_versions':{'citation':'Art. 57 BayBO'},
                  'diff_versions':{'citation':'Art. 57 BayBO','date_a':'2025-11-01','date_b':probe_date},
                  'resolve_references':{'citation':'Art. 57 BayBO','as_of':probe_date},
                  'applicable_law':{'topic':'Stellplätze','place_id':'passau','as_of':probe_date},
                  'check_citation':{'claim':'Test','citation':'Art. 57 BayBO','as_of':probe_date}}
        other={name:await call(name,arguments) for name,arguments in requests.items()}
        parallel=await asyncio.gather(*(call('search_law',args(c)) for c in cases[1:3]))
        return {'initialization_seconds':initialized,'first_search':first,'time_to_first_result_seconds':first_total,
                'warm':stats(warm),'warm_rows':warm,'exact':stats(exact),'tools':sorted(x.name for x in discovery.tools),
                'other_tools':other,'parallel_two':parallel,'cpu_seconds':used,'cpu_utilization_one_core_percent':100*used/elapsed,
                'warm_elapsed_seconds':elapsed,'steady_cgroup_memory_bytes':idle,'peak_cgroup_memory_bytes':memory('memory.peak')}


def main():
    p=argparse.ArgumentParser();p.add_argument('--output',required=True);p.add_argument('--as-of',default='2026-04-02');args=p.parse_args()
    Path(args.output).write_text(json.dumps(asyncio.run(run(args.as_of)),indent=2,ensure_ascii=False)+'\n',encoding='utf-8')


if __name__ == '__main__':
    main()
