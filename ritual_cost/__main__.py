"""Command line interface for Ritual Cost Replay."""

from __future__ import annotations

import argparse
import http.client
import json
import sys

from .events import InvalidEvidence
from .ledger import audit
from .rpc import LIMIT, check_chain, load_json, read_job


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Reconcile a Ritual job's escrow and callback receipts."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    offline = commands.add_parser("audit", help="check local evidence without networking")
    offline.add_argument("file", help="JSON bundle path or - for stdin")
    online = commands.add_parser("read", help="read a known job from the public Ritual RPC")
    online.add_argument(
        "hashes", nargs="+", help="commitment, phase one, optional delivery transaction hashes"
    )
    commands.add_parser(
        "check-chain", help="check the public chain ID, genesis and system code presence"
    )
    for command in (offline, online):
        command.add_argument("--max-net-wei", type=int, help="inclusive job cost limit in wei")
    args = parser.parse_args()
    try:
        if args.command == "check-chain":
            report = check_chain()
        elif args.command == "read":
            report = read_job(args.hashes, args.max_net_wei)
        else:
            if args.file == "-":
                data = sys.stdin.buffer.read(LIMIT + 1)
            else:
                with open(args.file, "rb") as stream:
                    data = stream.read(LIMIT + 1)
            report = audit(load_json(data), args.max_net_wei)
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0 if report.get("accepted", True) else 1
    except InvalidEvidence as e:
        print(json.dumps({"error": str(e)}), file=sys.stderr)
    except (OSError, http.client.HTTPException) as e:
        print(json.dumps({"error": type(e).__name__}), file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
