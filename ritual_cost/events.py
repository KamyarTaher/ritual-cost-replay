"""Strict decoding of the four protocol emitters used by Cost Replay."""

from __future__ import annotations

import re
from dataclasses import dataclass

WALLET = "0xf04076756d8129baec46dc0f1c526baec490c393"
TRACKER = "0xf00385449fd961925a0b125f5f30b29b682d4bfb"
DELIVERY = "0x508f57ae70967da28ae0ab6b95532878c4d0f440"
GENESIS = "0x220f7b8da21377ee959d6bf3dc6397ffb5ec0737c37b08974c08247d0822ba93"
SCHEDULER = "0x4e0abee2233d73e66382b45244f7459b34e1490e"
CHAIN = 784
EMITTERS = (WALLET, TRACKER, DELIVERY, SCHEDULER)


class InvalidEvidence(ValueError):
    """The supplied receipts do not establish a closed, consistent escrow."""


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise InvalidEvidence(reason)


def hex_data(value: object, size: int | None = None) -> str:
    require(
        isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]*", value) is not None,
        "expected hex data",
    )
    require(len(value) % 2 == 0 and (size is None or len(value) == 2 + 2 * size), "wrong byte length")
    return value.lower()


def quantity(value: object) -> int:
    require(
        isinstance(value, str)
        and re.fullmatch(r"0x(0|[1-9a-fA-F][0-9a-fA-F]{0,63})", value) is not None,
        "expected canonical RPC quantity",
    )
    return int(value, 16)


# Each entry specifies the emitter, indexed arguments, then ABI data.
# Input bytes are the single dynamic tail in JobAdded, decoded separately.
LAYOUTS = {
    "EscrowReserved": (WALLET, "job sponsor", "amount expiry"),
    "EscrowPaymentCredited": (WALLET, "job recipient", "amount"),
    "EscrowSettled": (WALLET, "job sponsor", "paid refund closed"),
    "EscrowExpired": (WALLET, "job sponsor", "amount"),
    "GasRefund": (WALLET, "sponsor", "amount job"),
    "JobAdded": (
        TRACKER,
        "executor job precompile",
        "commit offset caller origin previousHash previousBlock previousTime ttl created",
    ),
    "JobRemoved": (TRACKER, "executor job completed", ""),
    "ScheduledAsyncInFlight": (SCHEDULER, "schedule run job", ""),
    "ScheduledAsyncCommitted": (TRACKER, "schedule run job", "sponsor caller"),
    "Phase1Settled": (TRACKER, "job executor", "height"),
    "ResultDelivered": (TRACKER, "job target", "success"),
    "Settled": (DELIVERY, "job sponsor", "long"),
    "Delivered": (DELIVERY, "job sponsor target", "success gasUsed gasRefund valueRefund"),
}
ADDRESSES = {"sponsor", "recipient", "executor", "precompile", "caller", "origin", "target"}
FLAGS = {"closed", "completed", "success", "long"}

# Ethereum event topics from cast keccak, independent of Python's SHA3.
TOPICS = {
    # Delivered(bytes32,address,address,bool,uint256,uint256,uint256)
    "0xee99fb15d570dc5b25a5540de357c786d6b45c3c914d70c5d50d8bbeb6509917": "Delivered",
    # EscrowExpired(bytes32,address,uint256)
    "0xfee9d3bc684708fe4e19fee12500eff9ec882d63ae157dff430ddd1a375450bb": "EscrowExpired",
    # EscrowPaymentCredited(bytes32,address,uint256)
    "0xd655d52caf2c6d5ecb2bab8372ba93831952f3d8826373ed44c35206afb58fe9": "EscrowPaymentCredited",
    # EscrowReserved(bytes32,address,uint256,uint64)
    "0x4f3680c00b530ac3a4107684249dd788dfe2ce64e1b66ae29ca559ea56d3dec9": "EscrowReserved",
    # EscrowSettled(bytes32,address,uint256,uint256,bool)
    "0x1fb837702abb74a69847d5a9608d1a5f6fec549fef7eee36388af98921db24ef": "EscrowSettled",
    # GasRefund(address,uint256,uint256)
    "0x17a7497e4195c92967b1784b1f5ac8d70c0fcbde20e57b45a518ebe1902c90ce": "GasRefund",
    # JobAdded(address,bytes32,address,uint256,bytes,address,address,bytes32,uint256,uint256,uint256,uint256)
    "0xd83dc24dbfbb1495338e48098805afe63017833c8ddaf1ab7ccbed92f18b8540": "JobAdded",
    # JobRemoved(address,bytes32,bool)
    "0x59725cef98fe1b85530b2a0a150f88c48a08cca2cafed999590140955f67b540": "JobRemoved",
    # Phase1Settled(bytes32,address,uint256)
    "0x37f71b8eed16673ade1472b9c4d690c8d8cdfb7fd0f55f9cf2c9c9e679f04db4": "Phase1Settled",
    # ResultDelivered(bytes32,address,bool)
    "0x2408d34acb7d6f4dad6457f2ca70bfb06726b96d079e038a75d21b69ec26537c": "ResultDelivered",
    # ScheduledAsyncCommitted(uint256,uint256,bytes32,address,address)
    "0x4bc9856cf042c163510210b12d7497b668ac083d744605f9e9f437486bd9ae41": "ScheduledAsyncCommitted",
    # ScheduledAsyncInFlight(uint256,uint256,bytes32)
    "0xa733b5a6ecafea09fd7ef929aafd81727eb38efc8dbafb6c02cadb56a03312b2": "ScheduledAsyncInFlight",
    # Settled(bytes32,address,bool)
    "0x0ecc014f6beb14ac30493d1e274ad878b6eb46fd7feaee79bb83031f6cca09c2": "Settled",
}


@dataclass(frozen=True)
class Event:
    name: str
    fields: dict[str, int]
    payload: bytes = b""

    def __getitem__(self, key: str) -> int:
        return self.fields[key]


@dataclass(frozen=True)
class Receipt:
    block: int
    index: int
    block_hash: str
    tx_hash: str
    events: tuple[Event, ...]


def decode(emitter: str, topics: list[str], data: str) -> Event | None:
    if not topics or topics[0] not in TOPICS:
        return None
    name = TOPICS[topics[0]]
    expected, indexed, body = LAYOUTS[name]
    require(emitter == expected, f"{name} came from the wrong protocol contract")
    keys = indexed.split()
    head = body.split()
    require(len(topics) == 1 + len(keys), f"{name} topic count")
    raw = bytes.fromhex(data[2:])
    size = len(head) * 32
    require(len(raw) >= size, f"{name} missing words")
    fields = {k: int(v, 16) for k, v in zip(keys, topics[1:])}
    for i, key in enumerate(head):
        fields[key] = int.from_bytes(raw[i * 32 : (i + 1) * 32], "big")
    for key, value in fields.items():
        if key in ADDRESSES:
            require(value < 2**160, f"{name} invalid address")
        if key in FLAGS:
            require(value in (0, 1), f"{name} invalid boolean")
    payload = b""
    if name == "JobAdded":
        require(fields["offset"] == size and len(raw) >= size + 32, "invalid input offset")
        length = int.from_bytes(raw[size : size + 32], "big")
        tail = raw[size + 32 :]
        require(length <= 10240 and len(tail) == (length + 31) // 32 * 32, "invalid input length")
        require(not any(tail[length:]), "nonzero input padding")
        payload = tail[:length]
    else:
        require(len(raw) == size, f"{name} trailing data")
    return Event(name, fields, payload)


def parse_receipt(obj: dict, expected_type: int) -> Receipt:
    require(isinstance(obj, dict), "missing receipt")
    require(quantity(obj.get("type")) == expected_type, "unexpected transaction type")
    require(quantity(obj.get("status")) == 1, "outer transaction failed")
    tx = hex_data(obj.get("transactionHash"), 32)
    block_hash = hex_data(obj.get("blockHash"), 32)
    block = quantity(obj.get("blockNumber"))
    index = quantity(obj.get("transactionIndex"))
    logs = obj.get("logs")
    require(isinstance(logs, list) and 0 < len(logs) <= 4096, "invalid receipt logs")
    last = -1
    events = []
    for log in logs:
        require(
            isinstance(log, dict) and log.get("removed", False) is False, "removed or malformed log"
        )
        require(
            hex_data(log.get("transactionHash"), 32) == tx
            and hex_data(log.get("blockHash"), 32) == block_hash
            and quantity(log.get("blockNumber")) == block
            and quantity(log.get("transactionIndex")) == index,
            "log does not belong to receipt",
        )
        position = quantity(log.get("logIndex"))
        require(position > last, "repeated or unordered log index")
        last = position
        address = hex_data(log.get("address"), 20)
        if address not in EMITTERS:
            continue
        topics = log.get("topics")
        require(isinstance(topics, list) and len(topics) <= 4, "invalid topics")
        event = decode(address, [hex_data(t, 32) for t in topics], hex_data(log.get("data")))
        if event is not None:
            events.append(event)
    return Receipt(block, index, block_hash, tx, tuple(events))
