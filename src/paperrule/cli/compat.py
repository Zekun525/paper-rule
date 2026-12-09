"""Compatibility CLI shim forwarding `paperrule-agent` commands to integrated PaperRule."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from paperrule.cli.main import app_server, team_demo


def main(argv: list[str] | None = None) -> None:
    print(
        "Note: `paperrule-agent` is a compatibility alias; use `paperrule app` or `paperrule team-demo`.",
        file=sys.stderr,
    )
    parser = argparse.ArgumentParser(description="PaperRule compatibility launcher")
    commands = parser.add_subparsers(dest="command", required=True)

    serve_cmd = commands.add_parser("serve", help="Serve the integrated local workbench")
    serve_cmd.add_argument("--state", type=Path, default=None)
    serve_cmd.add_argument("--port", type=int, default=8765)

    demo_cmd = commands.add_parser("team-demo", help="Run the offline five-specialist demonstration")
    demo_cmd.add_argument("--output", type=Path, required=True)
    demo_cmd.add_argument("--scenario", choices=["standard", "rework"], default="standard")

    legacy_demo_cmd = commands.add_parser("demo", help="Alias for `team-demo`")
    legacy_demo_cmd.add_argument("--output", type=Path, required=True)

    args = parser.parse_args(argv)
    if args.command == "serve":
        memory = (args.state / "memory") if args.state else None
        if args.state and (args.state / "agent.sqlite3").is_file():
            os.environ.setdefault("PAPERRULE_STUDIO_DB", str(args.state / "studio.sqlite3"))
        app_server(host="127.0.0.1", port=args.port, open_browser=False, memory=memory)
    elif args.command == "team-demo":
        team_demo(output=args.output, scenario=args.scenario)
    else:
        team_demo(output=args.output, scenario="standard")


if __name__ == "__main__":
    main()
