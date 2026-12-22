"""Run the existing local-source loader, graph builder and embedding steps."""

import argparse
import os
import subprocess
import sys

from store.queries import database_conninfo


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    env = os.environ.copy()
    env["DATABASE_URL"] = database_conninfo()
    flag = "--apply" if args.apply else "--dry-run"
    for module, extra in (
        ("ingest.load_all", []),
        ("graph.build_graph", ["--review-unresolved"]),
        ("store.embed_provisions", []),
    ):
        print(f"Running {module} {flag}", flush=True)
        subprocess.run([sys.executable, "-m", module, flag, *extra], check=True, env=env)
    print("Review unresolved references and date coverage with python -m store.coverage.")


if __name__ == "__main__":
    main()
