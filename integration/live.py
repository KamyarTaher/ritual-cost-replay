"""Check stored chain-784 jobs against the public RPC, or replay a random sample. Read only."""

from __future__ import annotations

import argparse
import http.client
import json
import random
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ritual_cost import InvalidEvidence, audit, rpc  # noqa: E402
from ritual_cost.events import CHAIN, EMITTERS, GENESIS, TOPICS, WALLET  # noqa: E402

# Commitment, settlement and delivery hashes of two public test jobs.
JOBS = {
    "live-agent": (
        "0xa0736d07751e430bdacf805b10794e214d15d7131095ee2efde3ee0e347c79fd",
        "0xb5d49283a151b70d07319822ffb0180f95d8114136b52516615e7d7ba127005d",
        "0x6617cd150f5766793800313af99b86da7f35b5087f70ad79aa6f03556fbf4a9f",
    ),
    "live-image": (
        "0x2c23335663882dcf865eef227ed180af75852ec177b639a71826e27f28d6cc5f",
        "0xf4041657043d1b40dc77b53ace4bb8c13042b49c90b213b814b6550fe605397d",
        "0x1ed206c61d5a48a8750dd9fd0f728f655e8862bc84472cb19d5c47be9c99f839",
    ),
}
PLACE = ("blockNumber", "blockHash", "transactionIndex", "transactionHash")
AVAILABLE_BALANCE = "0xa0821be3"  # availableBalance(address)
SPAN = 2000  # The public RPC refuses eth_getLogs over a longer range.
# Windows that hold every job tracked on chain 784 up to block 63,252,000 (29 December 2026).
WINDOWS = range(17_260_000 // SPAN, 63_252_000 // SPAN)

rpc.METHODS |= {"eth_call", "eth_getLogs"}


LOCK = threading.Lock()
next_slot = 0.0


def call(method: str, *params: object) -> object:
    """Send at most two requests per second in all threads together, fewer after a failure."""
    global next_slot
    for wait in (0, 1, 2, 4, 8, 16):
        with LOCK:
            slot = max(next_slot, time.monotonic()) + wait
            next_slot = slot + 0.5
        time.sleep(max(0, slot - time.monotonic()))
        try:
            return rpc.request(method, *params)
        except (OSError, http.client.HTTPException):
            continue
        except InvalidEvidence as e:
            if str(e) != "RPC HTTP 429":
                raise
    raise SystemExit("The RPC did not answer. Try again later.")


def bundle(receipts: list) -> dict:
    return {
        "source": "rpc-export",
        "chainId": hex(CHAIN),
        "genesisHash": GENESIS,
        "receipts": receipts,
    }


def available(account: str, height: int) -> int:
    data = AVAILABLE_BALANCE + account[2:].rjust(64, "0")
    return int(call("eth_call", {"to": WALLET, "data": data}, hex(height)), 16)


def heights(receipts: list) -> tuple[int, int]:
    return int(receipts[0]["blockNumber"], 16), int(receipts[-1]["blockNumber"], 16)


def debit(sponsor: str, first: int, last: int) -> int:
    """How much the sponsor's available balance fell between the block before the job and its last block."""
    return available(sponsor, first - 1) - available(sponsor, last)


def check(name: str, hashes: tuple, write: bool) -> None:
    receipts = []
    for tx in hashes:
        raw = call("eth_getTransactionReceipt", tx)
        logs = [
            {k: x[k] for k in (*PLACE, "address", "data", "topics", "logIndex", "removed")}
            for x in raw["logs"]
        ]
        receipts.append({**{k: raw[k] for k in (*PLACE, "status", "type")}, "logs": logs})
    report = audit(bundle(receipts))
    if report != rpc.read_job(list(hashes), call=call):
        raise SystemExit(f"{name}: the stored fields change the result")
    paid = debit(report["sponsor"], *heights(receipts))
    if report["netCostWei"] != str(paid):
        raise SystemExit(f"{name}: wallet debit {paid} differs from replay {report['netCostWei']}")
    path, text = ROOT / "examples" / f"{name}.json", json.dumps(bundle(receipts), indent=2) + "\n"
    if write:
        path.write_text(text)
    elif path.read_text() != text:
        raise SystemExit(f"{path.name} differs from the chain")
    print(f"{name}: {report['outcome']}, onchain wallet debit = replay = {paid} wei")


def window_jobs(logs: list) -> tuple[list, int, int]:
    """Rebuild receipts from one window's logs. A log implies success, and its events give the type.

    Return the closed jobs, the number that expired and the number cut by an edge of the window.
    """
    receipts, starts, ends, dropped = {}, {}, defaultdict(list), set()
    for log in sorted(logs, key=lambda x: (int(x["blockNumber"], 16), int(x["logIndex"], 16))):
        topics = log["topics"]
        name = TOPICS.get(topics[0])
        receipt = receipts.setdefault(
            log["transactionHash"], {**{k: log[k] for k in PLACE}, "status": "0x1", "logs": []}
        )
        receipt["logs"].append(log)
        if name == "JobAdded":
            receipt["type"] = "0x11"
            starts[topics[2]] = receipt
        elif name == "EscrowSettled":
            receipt["type"] = "0x12"
            ends[topics[1]].append((receipt, int(log["data"][-64:], 16)))
        elif name == "JobRemoved" and int(topics[3], 16) == 0:
            dropped.add(topics[2])
    closed = {
        job: [starts[job], *(receipt for receipt, _ in phases)]
        for job, phases in ends.items()
        if job in starts and phases[-1][1]
    }
    expired = len(dropped & starts.keys() - closed.keys())
    return list(closed.values()), expired, len(starts) - len(closed) - expired


def alone(report: dict, first: int, last: int, logs: list) -> bool:
    """Whether the job's own events are the only ones to touch its sponsor's balance while it runs."""
    sponsor, job = report["sponsor"][2:], report["jobId"]
    return not any(
        log["address"] == WALLET
        and first <= int(log["blockNumber"], 16) <= last
        and any(topic.endswith(sponsor) for topic in log["topics"][1:])
        and job not in log["topics"]
        and job[2:] not in log["data"]
        for log in logs
    )


def window_logs(window: int) -> list:
    span = {"fromBlock": hex(window * SPAN), "toBlock": hex(window * SPAN + SPAN - 1)}
    return call("eth_getLogs", {**span, "address": list(EMITTERS)})


def sample(count: int, seed: int) -> None:
    windows = list(WINDOWS)
    random.Random(seed).shuffle(windows)
    results, isolated, expired, cut = Counter(), defaultdict(list), 0, 0
    with ThreadPoolExecutor(4) as pool:
        for i, logs in enumerate(pool.map(window_logs, windows[:count]), 1):
            closed, *skipped = window_jobs(logs)
            expired, cut = expired + skipped[0], cut + skipped[1]
            for receipts in closed:
                try:
                    report = audit(bundle(receipts))
                except InvalidEvidence as e:
                    results[f"rejected, {e}"] += 1
                    continue
                results[f"{report['family']}, {report['outcome']}"] += 1
                if alone(report, *heights(receipts), logs):
                    cost = int(report["netCostWei"])
                    isolated[report["family"]].append((cost, report["sponsor"], *heights(receipts)))
            settled = sum(results.values())
            print(f"\r{i}/{count} windows, {settled} settled jobs", end="", file=sys.stderr)
        print(file=sys.stderr)
        for label, n in sorted(results.items()):
            print(f"{n:6} {label}")
        print(f"{expired:6} expired and {cut} cut by a window edge, without a cost")
        pick = random.Random(seed)
        jobs = [
            job for _, each in sorted(isolated.items()) for job in pick.sample(each, min(9, len(each)))
        ]
        same = sum(pool.map(lambda job: job[0] == debit(*job[1:]), jobs))
    print(f"{same:6} of {len(jobs)} costs checked onchain equal the drop in the sponsor's balance")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write", action="store_true", help="replace the stored jobs after the balance check"
    )
    parser.add_argument(
        "--sample", type=int, metavar="N", help="replay N random windows of 2,000 blocks instead"
    )
    parser.add_argument("--seed", type=int, default=784)
    args = parser.parse_args()
    if args.sample:
        sample(args.sample, args.seed)
    else:
        for name, hashes in JOBS.items():
            check(name, hashes, args.write)


if __name__ == "__main__":
    main()
