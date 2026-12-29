"""Rebuild the local EVM evidence in a temporary directory. No wallet or node."""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = {
    "core": (
        "ritual-net/ritual-sc-core",
        "7b0f4399f370f6de87851a552001cefc4c9b8a26",
        "b969292b7da893fb3713ed9e26e1425810475902bb9f54e8318758060885df25",
    ),
    "openzeppelin-contracts": (
        "OpenZeppelin/openzeppelin-contracts",
        "e4f70216d759d8e6a64144a9e1f7bbeed78e7079",
        "49c41e34c683c6593932aa6c5485e621e61ec55d2b9c7c74b5e1aed99c9715a5",
    ),
    "openzeppelin-contracts-upgradeable": (
        "OpenZeppelin/openzeppelin-contracts-upgradeable",
        "da12828d5d0fbd8a556e118756eedef9fb042ffc",
        "69c708c2a883f7bce8d104506c600a15957a36f4bbcdc971fb03e805765431c3",
    ),
}
# Only type names in unused declarations in ITEECapabilityPolicy refer to
# the private submodule. The tested contracts and capability enum are unchanged.
TYPES = {
    "flashtestations/interfaces/IBasePolicy.sol": "interface IBasePolicy {}",
    "flashtestations/interfaces/IPolicyCommon.sol": "interface IPolicyCommon {} type WorkloadId is bytes32;",
    "flashtestations/interfaces/IFlashtestationRegistry.sol": "interface IFlashtestationRegistry { struct RegisteredTEE { bytes unused; } }",
    "automata-dcap-attestation/contracts/types/TDXStruct.sol": "struct TD10ReportBody { bytes unused; }",
}
FOUNDRY = """[profile.default]
solc_version = '0.8.28'
evm_version = 'cancun'
via_ir = true
optimizer = true
optimizer_runs = 200
auto_detect_remappings = false
remappings = [
  'core/=lib/core/',
  '@openzeppelin/contracts/=lib/openzeppelin-contracts/',
  '@openzeppelin/contracts-upgradeable/=lib/openzeppelin-contracts-upgradeable/',
  'flashtestations/=lib/flashtestations/',
  'automata-dcap-attestation/=lib/automata-dcap-attestation/',
]
"""


def prepare(work: Path, archives: Path | None) -> None:
    (work / "foundry.toml").write_text(FOUNDRY)
    (work / "test").mkdir()
    shutil.copy(ROOT / "integration/Replay.t.sol", work / "test")
    for filename, content in TYPES.items():
        out = work / "lib" / filename
        out.parent.mkdir(exist_ok=True, parents=True)
        out.write_text("// SPDX-License-Identifier: MIT\npragma solidity 0.8.28;\n" + content)
    for name, (repo, rev, expected) in SOURCES.items():
        if archives:
            data = (archives / (name + ".tar.gz")).read_bytes()
        else:
            data = subprocess.check_output(
                [
                    "curl",
                    "-fsS",
                    "--max-time",
                    "60",
                    "--max-filesize",
                    "12000000",
                    f"https://codeload.github.com/{repo}/tar.gz/{rev}",
                ]
            )
        if hashlib.sha256(data).hexdigest() != expected:
            raise SystemExit(f"Unexpected source archive for {repo} at {rev}")
        folder = "src" if name == "core" else "contracts"
        prefix = f"{repo.split('/')[-1]}-{rev}/{folder}/"
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            for item in tar:
                if (
                    not item.isfile()
                    or not item.name.startswith(prefix)
                    or not item.name.endswith(".sol")
                ):
                    continue
                rel = Path(item.name[len(prefix) :])
                if rel.is_absolute() or ".." in rel.parts:
                    raise SystemExit("Invalid archive path")
                out = work / "lib" / name / rel
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(tar.extractfile(item).read())


def fixtures(lines: list[str], scenario: str) -> tuple[dict, int]:
    def label(s: str) -> str:
        return "0x" + hashlib.sha256(s.encode()).hexdigest()

    receipts = []
    debit = None
    for line in lines:
        kind, *fields = line.split()
        if kind == "BLOCK":
            number = fields[0]
            meta = {
                "blockNumber": hex(int(number)),
                "blockHash": label("test-block-" + number),
                "transactionIndex": "0x0",
                "transactionHash": label(scenario + number),
            }
            receipts.append(
                {**meta, "status": "0x1", "type": "0x12" if receipts else "0x11", "logs": []}
            )
        elif kind == "LOG":
            emitter, data, *topics = fields
            logs = receipts[-1]["logs"]
            logs.append(
                {
                    **meta,
                    "address": emitter.lower(),
                    "data": data,
                    "topics": topics,
                    "logIndex": hex(len(logs)),
                    "removed": False,
                }
            )
        elif kind == "DEBIT":
            debit = int(fields[0])
    if not receipts or debit is None:
        raise SystemExit(f"Missing Foundry trace for {scenario}")
    return {"source": "local-evm", "receipts": receipts}, debit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archives", type=Path, help="use pre-downloaded pinned archives")
    parser.add_argument("--solc", type=Path, help="local solc 0.8.28 executable")
    parser.add_argument("--write", action="store_true", help="replace examples after the balance check")
    args = parser.parse_args()
    cmd = ["forge", "test", "--json", "-vv"]
    if args.solc:
        cmd.extend(["--offline", "--use", str(args.solc.resolve())])
    with tempfile.TemporaryDirectory(prefix="cost-replay-") as tmp:
        work = Path(tmp)
        prepare(work, args.archives)
        result = subprocess.run(cmd, check=False, cwd=work, capture_output=True, text=True)
        if result.returncode:
            raise SystemExit(result.stderr + result.stdout[:4000])
        (suite,) = json.loads(result.stdout).values()
    sys.path.insert(0, str(ROOT))
    from ritual_cost import audit

    expected = {
        "scheduled": "short_settled",
        "text": "short_settled",
        "image": "callback_succeeded",
        "declined": "callback_failed",
    }
    tests = suite["test_results"]
    if set(tests) != {f"test{name.title()}()" for name in expected}:
        raise SystemExit("Expected exactly the four replay scenarios")
    outputs = {}
    for name, test in tests.items():
        if test["status"] != "Success":
            raise SystemExit(f"Foundry failed: {name}")
        scenario = name[4:-2].lower()
        bundle, debit = fixtures(test["decoded_logs"], scenario)
        report = audit(bundle)
        if report["netCostWei"] != str(debit) or report["outcome"] != expected[scenario]:
            raise SystemExit(f"Wallet balance or callback disagrees for {scenario}")
        outputs[ROOT / "examples" / (scenario + ".json")] = json.dumps(bundle, indent=2) + "\n"
        print(f"{scenario}: {report['outcome']}, wallet debit = replay = {debit} wei")
    for path, data in outputs.items():
        if args.write:
            path.write_text(data)
        elif path.read_text() != data:
            raise SystemExit(f"{path.name} differs from the recorded EVM logs")
    print("All four fixture files " + ("rebuilt" if args.write else "match byte for byte"))


if __name__ == "__main__":
    main()
