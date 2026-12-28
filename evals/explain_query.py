"""Print retrieval decisions without returning database text or changing MCP."""

import argparse
import json

from store.queries import search_law_hybrid_detailed

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--question", required=True)
    parser.add_argument("--as-of", required=True)
    parser.add_argument("--place", default="de-by-passau")
    parser.add_argument("--limit", type=int, default=5)
    args = parser.parse_args()
    trace = {}
    details = search_law_hybrid_detailed(
        args.question, args.as_of, args.place, limit=args.limit, trace=trace
    )
    print(json.dumps(dict(trace, status=details["dense_status"]), indent=2, ensure_ascii=False))
