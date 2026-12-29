import json
from pathlib import Path

from ritual_cost.events import TOPICS

ROOT = Path(__file__).resolve().parents[1]
SIGNATURE = {name: sig for sig, name in TOPICS.items()}


def example(scenario="image"):
    return json.loads((ROOT / "examples" / f"{scenario}.json").read_bytes())


def event(bundle, phase, name, index=0):
    return [log for log in bundle["receipts"][phase]["logs"] if log["topics"][0] == SIGNATURE[name]][
        index
    ]


def word(n):
    return f"{n:064x}"


def update(log, index, n):
    start = 2 + 64 * index
    assert len(log["data"]) >= start + 64
    log["data"] = log["data"][:start] + word(n) + log["data"][start + 64 :]


def retag(receipt, **meta):
    receipt.update(meta)
    for log in receipt["logs"]:
        log.update(meta)
