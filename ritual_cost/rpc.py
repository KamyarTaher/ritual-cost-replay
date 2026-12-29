"""Explicit, read-only access to the published chain-784 endpoint."""

from __future__ import annotations

import http.client
import json
from typing import Callable

from .events import CHAIN, EMITTERS, GENESIS, InvalidEvidence, hex_data, quantity, require
from .ledger import audit, trace

HOST = "rpc.ritualfoundation.org"
LIMIT = 8 * 1024 * 1024
METHODS = {"eth_chainId", "eth_getBlockByNumber", "eth_getCode", "eth_getTransactionReceipt"}


def _object(pairs: list) -> dict:
    out = {}
    for k, v in pairs:
        require(k not in out, "duplicate JSON field")
        out[k] = v
    return out


def _invalid_number(_: str) -> None:
    raise InvalidEvidence("invalid JSON number")


def load_json(raw: bytes) -> object:
    require(len(raw) <= LIMIT, "input exceeds 8 MiB")
    try:
        return json.loads(raw, object_pairs_hook=_object, parse_constant=_invalid_number)
    except InvalidEvidence:
        raise
    except (ValueError, RecursionError) as e:
        raise InvalidEvidence("invalid JSON") from e


def request(method: str, *params: object) -> object:
    require(method in METHODS, "unsupported RPC method")
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    conn = http.client.HTTPSConnection(HOST, timeout=12)
    try:
        conn.request("POST", "/", body, {"Content-Type": "application/json"})
        response = conn.getresponse()
        require(response.status == 200, f"RPC HTTP {response.status}")
        reply = load_json(response.read(LIMIT + 1))
    finally:
        conn.close()
    require(
        isinstance(reply, dict)
        and reply.get("jsonrpc") == "2.0"
        and type(reply.get("id")) is int
        and reply["id"] == 1
        and "error" not in reply
        and reply.get("result") is not None,
        f"{method} returned no usable result",
    )
    return reply["result"]


def block(call: Callable, height: str) -> dict:
    obj = call("eth_getBlockByNumber", height, False)
    require(isinstance(obj, dict), "missing block")
    number = quantity(obj.get("number"))
    require(height == "latest" or height == hex(number), "block height mismatch")
    hex_data(obj.get("hash"), 32)
    return obj


def check_chain(call: Callable = request) -> dict:
    require(quantity(call("eth_chainId")) == CHAIN, "wrong chain")
    require(hex_data(block(call, "0x0")["hash"], 32) == GENESIS, "wrong genesis")
    anchor = block(call, "latest")
    sizes = {}
    for address in EMITTERS:
        code = hex_data(call("eth_getCode", address, anchor["number"]))
        require(code != "0x", "missing system contract")
        sizes[address] = (len(code) - 2) // 2
    return {
        "chainId": hex(CHAIN),
        "genesisHash": GENESIS,
        "blockNumber": anchor["number"],
        "blockHash": anchor["hash"],
        "codeBytes": sizes,
    }


def read_job(hashes: list[str], max_net_wei: int | None = None, call: Callable = request) -> dict:
    require(len(hashes) in (2, 3), "provide commitment, settlement and optional delivery hashes")
    hashes = [hex_data(value, 32) for value in hashes]
    require(len(set(hashes)) == len(hashes), "repeated transaction")
    profile = check_chain(call)
    bundle = {
        "source": "rpc-export",
        "chainId": profile["chainId"],
        "genesisHash": profile["genesisHash"],
        "receipts": [call("eth_getTransactionReceipt", h) for h in hashes],
    }
    for expected, receipt in zip(hashes, trace(bundle)):
        require(receipt.tx_hash == expected, "unexpected transaction hash")
        header = block(call, hex(receipt.block))
        require(hex_data(header["hash"], 32) == receipt.block_hash, "receipt block hash mismatch")
        txs = header.get("transactions")
        require(
            isinstance(txs, list)
            and receipt.index < len(txs)
            and hex_data(txs[receipt.index], 32) == expected,
            "transaction missing at expected index",
        )
    return audit(bundle, max_net_wei)
