"""Human-readable and JSON CLI for trusted local operation."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from typing import Any

from .demo import body, run_demo
from .kernel import Harness, Store


def main() -> int:
    parser = argparse.ArgumentParser(description="WS00–WS05 local reference")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in (
        "demo",
        "start",
        "record",
        "resume",
        "history",
        "receipts",
        "impact",
        "gate",
        "capture",
        "refresh",
        "load-domain",
    ):
        sub = commands.add_parser(name)
        sub.add_argument("--db", required=True)
        if name == "demo":
            sub.add_argument("--out", default="outputs/demo")
        if name in {"start", "resume", "capture", "refresh", "load-domain"}:
            sub.add_argument("--work", required=True)
        if name in {"capture", "refresh", "load-domain"}:
            sub.add_argument("--read-root", action="append", required=True)
            sub.add_argument("--out", required=True)
        if name in {"capture", "load-domain"}:
            sub.add_argument("--source-id", required=True)
        if name == "capture":
            sub.add_argument("--path", required=True)
        if name == "start":
            sub.add_argument("--title", required=True)
            sub.add_argument("--outcome", required=True)
        if name == "record":
            sub.add_argument("--input", required=True)
            sub.add_argument("--expected", type=int, required=True)
            sub.add_argument("--key", required=True)
        if name in {"impact", "gate"}:
            sub.add_argument("--target", required=True)
        if name == "gate":
            sub.add_argument("--use", required=True)
            sub.add_argument("--context", default="{}", help="JSON applicability conditions")
    args = parser.parse_args()
    store = None
    try:
        result: Any
        if args.command == "demo":
            result = run_demo(args.db, args.out)
        else:
            if args.command not in {"start", "record"} and not Path(args.db).is_file():
                raise ValueError("Database does not exist; use start or demo first")
            store = Store(args.db)
            harness = Harness(store)
            if args.command in {"capture", "refresh", "load-domain"}:
                from .grounding import Grounding

                adapter = Grounding(
                    store,
                    read_roots=tuple(Path(p) for p in args.read_root),
                    output_root=Path(args.out),
                )
                if args.command == "capture":
                    result = adapter.capture(
                        args.work, args.source_id, Path(args.path)
                    ).as_dict()
                elif args.command == "refresh":
                    result = {
                        "sources": [r.ref.as_dict() for r in adapter.refresh(args.work)],
                        "capsule": harness.capsule(args.work),
                    }
                else:
                    result = adapter.load_domain(args.work, store.get(args.source_id)).as_dict()
            elif args.command == "start":
                value = body(
                    args.work,
                    "work",
                    work=args.work,
                    status="grounded",
                    title=args.title,
                    outcome=args.outcome,
                    operative_interpretation=args.outcome,
                    domain_adequacy="unknown",
                )
                value["provenance"] = ["operator:local-cli"]
                value["scope"] = [args.work]
                result = store.commit(value, expected=0, key=f"start:{args.work}").as_dict()
            elif args.command == "record":
                value = json.loads(Path(args.input).read_text())
                result = store.commit(value, expected=args.expected, key=args.key).as_dict()
            elif args.command == "resume":
                result = harness.capsule(args.work)
            elif args.command == "history":
                result = [record.as_dict() for record in store.history()]
            elif args.command == "receipts":
                result = list(store.receipts())
            elif args.command == "impact":
                result = {"potential_impact_surface": list(store.impact(args.target))}
            elif args.command == "gate":
                context = json.loads(args.context)
                if not isinstance(context, dict):
                    raise ValueError("Context must be a JSON object")
                gate = harness.gate(store.get(args.target).ref, args.use, context=context)
                print(json.dumps(gate.as_dict(), indent=2))
                return 0 if gate.allowed else 2
        print(json.dumps(result, indent=2))
        return 0
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as error:
        print(json.dumps({"error": str(error)}), file=sys.stderr)
        return 1
    finally:
        if store is not None:
            store.close()


if __name__ == "__main__":
    raise SystemExit(main())
