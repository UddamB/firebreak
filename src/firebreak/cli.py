"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from firebreak.settings import get_settings


def main() -> None:
    parser = argparse.ArgumentParser(prog="firebreak", description="Multi-agent incident response.")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the web app")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)

    evaluate = sub.add_parser("eval", help="score the graph against ground truth")
    evaluate.add_argument("--seeds", type=int, default=5, help="runs per scenario")
    evaluate.add_argument("--concurrency", type=int, default=4)
    evaluate.add_argument("--rounds", type=int, help="override the investigation round limit")
    evaluate.add_argument("--min-accuracy", type=float, default=0, help="exit 1 below this share")

    export = sub.add_parser("export-demo", help="build the static demo site")
    export.add_argument("--out", type=Path, default=Path("site"))

    args = parser.parse_args()
    settings = get_settings()

    if args.command == "serve":
        import uvicorn

        from firebreak.api import create_app

        uvicorn.run(create_app(settings), host=args.host, port=args.port)
    elif args.command == "eval":
        from firebreak.evals import run_suite, to_markdown
        from firebreak.llm import get_model

        update: dict[str, object] = {"offline_think_time": 0.0}
        if args.rounds:
            update["max_investigation_rounds"] = args.rounds
        settings = settings.model_copy(update=update)
        results = asyncio.run(
            run_suite(get_model(settings), settings, args.seeds, args.concurrency)
        )
        print(f"Model: {settings.model}\n\n{to_markdown(results)}")
        accuracy = sum(r.cause_correct for r in results) / len(results)
        if accuracy < args.min_accuracy:
            raise SystemExit(
                f"\nRoot-cause accuracy {accuracy:.0%} is below {args.min_accuracy:.0%}"
            )
    else:
        from firebreak.export import export_demo, prepare_site

        asyncio.run(export_demo(prepare_site(args.out), settings))
        print(f"Wrote {args.out}/")
