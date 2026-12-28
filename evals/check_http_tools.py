"""Bounded HTTP MCP release smoke checks; output identifiers, not passage text."""
import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

TOOLS = {'search_law', 'get_norm', 'list_versions', 'diff_versions', 'resolve_references', 'applicable_law', 'check_citation'}


async def check(url, as_of, previous):
    report = {'timestamp': datetime.now(UTC).isoformat(), 'url': url, 'as_of': as_of, 'tools': {}, 'failures': []}
    async with streamablehttp_client(url) as streams, ClientSession(*streams[:2]) as session:
        await session.initialize()
        found = (await session.list_tools()).tools
        report['discovered'] = sorted(t.name for t in found)
        if set(report['discovered']) != TOOLS or any(not t.description or not t.inputSchema for t in found):
            report['failures'].append('tool_discovery')
        calls = {
            'search_law': ({'question':'Art. 57 BayBO','place_id':'passau','as_of':as_of,'limit':5}, 'results'),
            'get_norm': ({'citation':'Art. 57 BayBO','as_of':as_of}, 'version'),
            'list_versions': ({'citation':'Art. 57 BayBO'}, 'versions'),
            'diff_versions': ({'citation':'Art. 57 BayBO','date_a':previous,'date_b':as_of}, 'diff'),
            'resolve_references': ({'citation':'Art. 57 BayBO','as_of':as_of}, 'references'),
            'applicable_law': ({'topic':'Carport','place_id':'passau','as_of':as_of}, 'results'),
            'check_citation': ({'claim':'Test','citation':'Art. 57 BayBO','as_of':as_of}, 'valid_on_date'),
        }
        for name, (arguments, field) in calls.items():
            try:
                response = await asyncio.wait_for(session.call_tool(name, arguments), 120)
                data = response.structuredContent
                if data is None and response.content:
                    data = json.loads(response.content[0].text)
                if response.isError or not isinstance(data, dict) or 'error' in data or field not in data:
                    raise ValueError('tool error or missing result field')
                value = data[field]
                if name in {'search_law','get_norm','list_versions','diff_versions','applicable_law'} and not value:
                    raise ValueError('expected data absent')
                item = {'ok':True, 'field':field, 'count':len(value) if isinstance(value,list) else None}
                if name == 'search_law':
                    item['provision_ids'] = [r['provision_id'] for r in value]
                    if 'by/baybo/art-57' not in item['provision_ids']:
                        raise ValueError('expected citation absent')
                if name == 'resolve_references' and value:
                    required = {'edge_verified','source_effective_date_verified','target_effective_date_verified'}
                    if not required.issubset(value[0]):
                        raise ValueError('reference provenance absent')
                if name == 'check_citation':
                    item['valid_on_date'] = value
                    item['coverage_status'] = data.get('coverage_status')
                    if data.get('claim_support_assessment') != 'not_assessed':
                        raise ValueError('unexpected claim support assessment')
                report['tools'][name] = item
            except Exception as exc:  # noqa: BLE001 - record each failed tool
                report['tools'][name] = {'ok':False,'error':str(exc)}
                report['failures'].append(name)
    return report


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--url',required=True)
    parser.add_argument('--as-of',default='2026-05-02')
    parser.add_argument('--previous',default='2025-11-01')
    parser.add_argument('--output',required=True)
    args=parser.parse_args()
    report=asyncio.run(check(args.url,args.as_of,args.previous))
    Path(args.output).write_text(json.dumps(report,indent=2,ensure_ascii=False)+'\n',encoding='utf-8')
    if report['failures']:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
