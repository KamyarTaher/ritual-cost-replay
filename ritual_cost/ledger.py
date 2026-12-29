"""Reconcile a single job's payment trail in protocol log order."""

from __future__ import annotations

from dataclasses import dataclass

from .events import CHAIN, DELIVERY, GENESIS, Event, Receipt, hex_data, parse_receipt, quantity, require

SHORT = {0x0801: "http", 0x0802: "llm", 0x081B: "dkms"}
# Family, phase-two deadline word, first delivery-config word in precompile input.
# AsyncJobTracker._extractPhase2Deadline and _deliveryStartOffset, zero-based.
# The two agent families follow the 13-field AgentAsyncEnvelope that chain 784 settles.
# The public tracker source still reads their earlier request format.
LONG = {
    0x0805: ("long_http", 8, 10),
    0x0806: ("zk", 8, 9),
    0x0807: ("fhe", 12, 13),
    0x080C: ("sovereign_agent", 3, 5),
    0x0818: ("image", 8, 10),
    0x0819: ("audio", 8, 10),
    0x081A: ("video", 8, 10),
    0x0820: ("persistent_agent", 3, 5),
}
AGENTS = (0x080C, 0x0820)
CALLBACK_ENABLED = 4


@dataclass(frozen=True)
class Callback:
    deadline: int
    target: int
    gas_limit: int
    max_fee: int
    value: int


def callback_config(job: Event, settled_block: int) -> Callback:
    _, deadline_at, start = LONG[job["precompile"]]
    require(len(job.payload) >= (start + 6) * 32, "missing callback config")

    def word(index: int) -> int:
        return int.from_bytes(job.payload[32 * index : 32 * (index + 1)], "big")

    if job["precompile"] in AGENTS:
        require(word(CALLBACK_ENABLED) == 1, "agent job without a callback is unsupported")
    offset = word(deadline_at)
    target, selector, limit, max_fee, priority, value = map(word, range(start, start + 6))
    require(1 <= offset <= 70_000, "invalid delivery deadline")
    require(target < 2**160 and selector % 2**224 == 0, "invalid callback ABI")
    require(0 < limit < 2**64 and max(max_fee, priority) < 2**128, "invalid callback gas fields")
    if job["precompile"] == 0x080C:
        require(value == 0, "sovereign agent requires zero callback value")
    return Callback(settled_block + offset, target, limit, max_fee, value)


def trace(bundle: dict) -> list[Receipt]:
    require(isinstance(bundle, dict), "expected an evidence object")
    source = bundle.get("source")
    require(source in ("local-evm", "rpc-export"), "unknown evidence source")
    if source == "rpc-export":
        require(quantity(bundle.get("chainId")) == CHAIN, "wrong chain")
        require(hex_data(bundle.get("genesisHash"), 32) == GENESIS, "wrong genesis")
    raw = bundle.get("receipts")
    require(isinstance(raw, list) and len(raw) in (2, 3), "expected two or three receipts")
    receipts = [parse_receipt(r, 0x12 if i else 0x11) for i, r in enumerate(raw)]
    require(len({r.tx_hash for r in receipts}) == len(receipts), "repeated transaction")
    for prev, cur in zip(receipts, receipts[1:]):
        require((prev.block, prev.index) < (cur.block, cur.index), "receipts out of order")
        require(
            (prev.block == cur.block) == (prev.block_hash == cur.block_hash),
            "inconsistent block hashes",
        )
    return receipts


def events_for(receipt: Receipt, job: int) -> list[Event]:
    # A commitment can also clean up expired jobs. Ignore only unrelated cleanup.
    result = []
    for e in receipt.events:
        if e["job"] != job:
            require(e.name in ("EscrowExpired", "JobRemoved"), f"{e.name} belongs to another job")
        else:
            result.append(e)
    return result


def sequence(events: list[Event], expected: list[str]) -> None:
    require([e.name for e in events] == expected, "expected events in order: " + ", ".join(expected))


def commitment(receipt: Receipt) -> tuple[Event, Event, dict | None]:
    added = [event for event in receipt.events if event.name == "JobAdded"]
    require(len(added) == 1, "expected one JobAdded")
    job = added[0]
    events = events_for(receipt, job["job"])
    scheduled = any(e.name == "ScheduledAsyncCommitted" for e in events)
    sequence(
        events,
        ["EscrowReserved", "JobAdded"]
        + (["ScheduledAsyncInFlight", "ScheduledAsyncCommitted"] if scheduled else []),
    )
    reserve = events[0]
    require(job["precompile"] in SHORT or job["precompile"] in LONG, "unsupported precompile")
    require(
        job["commit"] == receipt.block and 1 <= job["ttl"] <= 500, "invalid commitment height or TTL"
    )
    require(reserve["expiry"] == receipt.block + job["ttl"] < 2**64, "inconsistent reservation expiry")
    require(reserve["sponsor"] != 0 and job["executor"] != 0, "missing sponsor or executor")
    schedule = None
    if scheduled:
        admission, reference = events[-2:]
        require(
            admission["schedule"] == reference["schedule"] and admission["run"] == reference["run"],
            "scheduler and tracker disagree",
        )
        require(
            reference["sponsor"] == reserve["sponsor"]
            and reference["caller"] == job["caller"]
            and job["origin"] == 0,
            "inconsistent scheduled job",
        )
        schedule = {"callId": str(reference["schedule"]), "executionIndex": str(reference["run"])}
    return job, reserve, schedule


def payment(
    events: list[Event], sponsor: int, closing: bool, max_credits: int
) -> tuple[Event, list[Event], list[Event]]:
    credits = [e for e in events if e.name == "EscrowPaymentCredited"]
    require(
        len(credits) <= max_credits and all(e["amount"] > 0 for e in credits),
        "invalid credit count or value",
    )
    prefix = ["EscrowPaymentCredited"] * len(credits) + ["EscrowSettled"]
    sequence(events[: len(prefix)], prefix)
    settlement = events[len(credits)]
    require(settlement["sponsor"] == sponsor, "wrong settlement sponsor")
    require(settlement["closed"] == closing, "wrong escrow close flag")
    require(sum(c["amount"] for c in credits) == settlement["paid"], "credits differ from paid amount")
    return settlement, credits, events[len(prefix) :]


def phase_one(receipt: Receipt, job: Event, reserve: Event, long: bool) -> Event:
    require(receipt.block <= reserve["expiry"], "phase one after expiry")
    paid, _, tail = payment(events_for(receipt, job["job"]), reserve["sponsor"], not long, 3)
    sequence(tail, ["Phase1Settled" if long else "JobRemoved", "Settled"])
    tracker, delivery = tail
    require(
        delivery["sponsor"] == reserve["sponsor"] and delivery["long"] == long, "inconsistent Settled"
    )
    require(tracker["executor"] == job["executor"], "wrong executor")
    if long:
        require(
            tracker["height"] == receipt.block and paid["refund"] == 0, "invalid phase-one settlement"
        )
    else:
        require(tracker["completed"] == 1, "short job did not complete")
    return paid


def phase_two(receipt: Receipt, job: Event, sponsor: int, config: Callback) -> tuple[Event, Event]:
    require(receipt.block <= config.deadline, "delivery after deadline")
    paid, credits, tail = payment(events_for(receipt, job["job"]), sponsor, True, 2)
    refunded = bool(tail) and tail[0].name == "GasRefund"
    sequence(tail, (["GasRefund"] if refunded else []) + ["ResultDelivered", "JobRemoved", "Delivered"])
    result, removed, delivered = tail[-3:]
    require(
        delivered["sponsor"] == sponsor and removed["executor"] == job["executor"],
        "wrong delivery parties",
    )
    require(result["target"] == delivered["target"] == config.target, "wrong callback target")
    success = delivered["success"]
    require(result["success"] == removed["completed"] == success, "conflicting callback outcomes")
    require(delivered["valueRefund"] == (0 if success else config.value), "wrong callback value refund")

    # AsyncDelivery pays its own gas+value budget as the last nonzero credit.
    # The budget minus value recovers the actual gas price, even for a full-gas callback.
    budgets = [c for c in credits if c["recipient"] == int(DELIVERY, 16)]
    require(
        len(budgets) <= 1 and (not budgets or credits[-1] is budgets[0]), "ambiguous callback credit"
    )
    require(len(credits) - len(budgets) <= 1, "extra executor credit")
    budget = budgets[0]["amount"] if budgets else 0
    price, remainder = divmod(budget - config.value, config.gas_limit)
    require(remainder == 0 and 0 <= price <= config.max_fee, "callback budget conflicts with gas terms")
    unused = config.gas_limit - delivered["gasUsed"]
    require(unused >= 0 and delivered["gasRefund"] == unused * price, "wrong unused gas refund")
    refund = delivered["gasRefund"] + delivered["valueRefund"]
    require(refunded == (refund > 0), "missing or extra wallet refund")
    if refunded:
        require(tail[0]["sponsor"] == sponsor and tail[0]["amount"] == refund, "wallet refund mismatch")
    return paid, delivered


def audit(bundle: dict, max_net_wei: int | None = None) -> dict:
    """Return a deterministic, payload-free report. Monetary fields are decimal strings."""
    require(
        max_net_wei is None or (type(max_net_wei) is int and 0 <= max_net_wei < 2**256),
        "invalid budget",
    )
    receipts = trace(bundle)
    job, reserve, schedule = commitment(receipts[0])
    precompile = job["precompile"]
    long = precompile in LONG
    require(len(receipts) == (3 if long else 2), "job needs a different number of receipts")
    first = phase_one(receipts[1], job, reserve, long)
    final = first
    second_paid = gas_refund = value_refund = 0
    outcome = "short_settled"
    callback = None
    if long:
        config = callback_config(job, receipts[1].block)
        final, delivered = phase_two(receipts[2], job, reserve["sponsor"], config)
        second_paid = final["paid"]
        gas_refund, value_refund = delivered["gasRefund"], delivered["valueRefund"]
        outcome = "callback_succeeded" if delivered["success"] else "callback_failed"
        callback = {
            "target": f"0x{config.target:040x}",
            "deadlineBlock": config.deadline,
            "gasConsumed": delivered["gasUsed"],
            "valueWei": str(config.value),
        }
    gross = first["paid"] + second_paid
    require(gross + final["refund"] == reserve["amount"], "reserve does not reconcile")
    net = gross - gas_refund - value_refund
    reasons = ["callback_failed"] if outcome == "callback_failed" else []
    if max_net_wei is not None and net > max_net_wei:
        reasons.append("budget_exceeded")
    return {
        "source": bundle["source"],
        "jobId": f"0x{job['job']:064x}",
        "sponsor": f"0x{reserve['sponsor']:040x}",
        "precompile": f"0x{precompile:04x}",
        "family": LONG[precompile][0] if long else SHORT[precompile],
        "schedule": schedule,
        "outcome": outcome,
        "callback": callback,
        "transactions": [r.tx_hash for r in receipts],
        "reservedWei": str(reserve["amount"]),
        "phaseOnePaidWei": str(first["paid"]),
        "phaseTwoPaidWei": str(second_paid),
        "escrowRefundWei": str(final["refund"]),
        "gasRefundWei": str(gas_refund),
        "valueRefundWei": str(value_refund),
        "netCostWei": str(net),
        "maxNetWei": None if max_net_wei is None else str(max_net_wei),
        "accepted": not reasons,
        "reasons": reasons,
    }
