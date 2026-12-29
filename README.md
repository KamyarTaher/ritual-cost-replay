# Ritual Cost Replay

How much did a Ritual Chain job cost its sponsor, and did its callback run successfully?

A settlement transaction can succeed when the application callback reverts. The wallet also credits unused callback gas separately from the escrow close. A dashboard that relies on transaction status or sums only the settlement amounts can get both answers wrong.

Cost Replay reads the raw logs from two or three JSON-RPC receipts. It ties the job to the same sponsor, checks the credits and refunds in integer wei, and returns a JSON report with a process exit code. It uses Python 3.9+ and the standard library. Offline replay needs no node, signer, API key or model.

## Try it locally

Run these commands from the repository root.

```sh
python3 -m ritual_cost audit examples/text.json
python3 -m ritual_cost audit examples/scheduled.json
python3 -m ritual_cost audit examples/image.json --max-net-wei 36000000000000000
python3 -m ritual_cost audit examples/declined.json
```

The last command deliberately exits 1. All three outer receipts in that file have status `0x1`. The contract declined the result. The sponsor recovered the callback value and unused gas and still spent 25,020,612,000,000,000 wei.

| Local EVM case | Net escrow cost in wei | Outcome | Exit |
| --- | ---: | --- | ---: |
| [Text](examples/text.json) | 5000000000000000 | `short_settled` | 0 |
| [Scheduled text](examples/scheduled.json) | 4000000000000000 | `short_settled` | 0 |
| [Image callback](examples/image.json) | 35020014000000000 | `callback_succeeded` | 0 |
| [Declined image callback](examples/declined.json) | 25020612000000000 | `callback_failed` | 1 |

These are controlled test amounts. All four cases execute pinned Ritual contracts locally. RPC headers are synthetic, executor registration is simulated, and no model runs. The numbers are unsuitable for estimating current model prices.

## Use the result in CI

| Exit | Meaning |
| ---: | --- |
| 0 | Escrow reconciled within the optional inclusive limit. Any required callback succeeded. |
| 1 | Escrow reconciled, but the callback failed or the cost exceeded the limit. See `reasons` on stdout. |
| 2 | Evidence was missing, inconsistent or unsupported, or the input or RPC failed. No cost verdict. |

The monetary fields are decimal strings so JavaScript consumers can use `BigInt`. Pass `-` in place of a filename to read stdin. As a Python library, invalid evidence raises `InvalidEvidence`.

```python
import json
from pathlib import Path
from ritual_cost import audit

bundle = json.loads(Path("examples/image.json").read_bytes())
report = audit(bundle, max_net_wei=35_020_013_999_999_999)
assert report["reasons"] == ["budget_exceeded"]  # one wei over
```

## Check a known job

`check-chain` and `read` explicitly use the [official RPC](https://docs.ritualfoundation.org/#quickstart). Use the **system transaction hashes** in order. A job ID or the original user's transaction hash alone is insufficient.

```sh
python3 -m ritual_cost check-chain
python3 -m ritual_cost read "$COMMITMENT_TX" "$SETTLEMENT_TX"
python3 -m ritual_cost read "$COMMITMENT_TX" "$SETTLEMENT_TX" "$DELIVERY_TX"
```

The client checks chain ID 784, the genesis hash, code presence at the four documented addresses, the receipt hashes and their positions in the blocks returned by the same RPC. It uses only `eth_chainId`, `eth_getCode`, `eth_getBlockByNumber` and `eth_getTransactionReceipt`. It prints the report without request payloads. A provider can see the requested hashes.

For offline use, put raw `eth_getTransactionReceipt` result objects into `receipts` in the shape below. Fill the array with the commitment (type `0x11`), settlement (`0x12`) and, for two-phase jobs, delivery (`0x12`). Preserve RPC hex quantities, topics, log indices and block metadata. Empty and incomplete arrays fail. Keep raw exports private when they contain prompts or application data.

```json
{
  "source": "rpc-export",
  "chainId": "0x310",
  "genesisHash": "0x220f7b8da21377ee959d6bf3dc6397ffb5ec0737c37b08974c08247d0822ba93",
  "receipts": []
}
```

The `local-evm` label identifies fixtures with synthetic headers. An offline label is a declaration by the exporter. The tool checks internal consistency. It cannot certify an export's provenance, RPC honesty, finality, bytecode equivalence, TEE attestation, a ZK proof or the quality of an answer. `short_settled` covers settlement only. Check the application's own output separately.

## Accounting rules

1. Match `EscrowReserved` to `JobAdded`. Validate the commitment height and TTL. For a scheduled job, require the scheduler's `ScheduledAsyncInFlight` and the tracker's `ScheduledAsyncCommitted` to agree on call, run and job.
2. In each payment phase, sum the nonzero `EscrowPaymentCredited` entries and match `EscrowSettled.paid`. A short job closes here. A long job must leave escrow open and record `Phase1Settled`.
3. Read the callback target, gas cap, fee ceiling, value and relative deadline from the family-specific input offsets. Reconstruct the effective gas price from the delivery credit less the forwarded value, divided exactly by the gas cap. Check the refund against unused gas. Reconcile the callback result across `ResultDelivered`, `JobRemoved` and `Delivered`.
4. Check that the initial reserve equals all payments plus the closing escrow refund. The separate wallet `GasRefund` equals unused gas plus returned callback value and must be counted only once.

```text
netCostWei = phaseOnePaidWei + phaseTwoPaidWei - gasRefundWei - valueRefundWei
           = reservedWei - escrowRefundWei - gasRefundWei - valueRefundWei
```

Net cost includes any value successfully forwarded. It excludes user transaction gas, scheduler residency and execution charges, and unrelated transfers. If the sponsor also earns a recipient credit, the escrow cost and total balance change may differ. An ambiguous credit to the delivery contract is rejected. Expired jobs, incomplete phases and mixed-job settlements have no supported cost verdict.

The decoder covers the short HTTP, LLM and DKMS families and the long HTTP, ZK, FHE, sovereign agent, image, audio, video and persistent agent layouts in the pinned tracker. The tests cover all offset families. Only the LLM and image routes have full local EVM fixtures. This release has no live settled-job fixture.

## Reproduce the evidence

```sh
python3 -m unittest discover -s tests -v
```

The offline suite includes removal of each required event, mismatched parties and amounts, deadlines, malformed ABI data, invalid RPC responses, budget edges and CLI exit codes.

The independent balance check requires Foundry, curl and Solidity 0.8.28. The tested Forge version is 1.11.0. The following command retrieves checksum-pinned public archives, builds in a temporary directory, runs four local EVM tests, compares each Python result to the wallet's actual available-balance delta, then compares the fixtures byte for byte. It does not connect to a chain.

```sh
python3 integration/rebuild.py
```

For offline regeneration, pass `--archives DIR --solc /path/to/solc`. Supply the three tarballs named `core.tar.gz`, `openzeppelin-contracts.tar.gz` and `openzeppelin-contracts-upgradeable.tar.gz` at the revisions and SHA-256 values listed in [rebuild.py](integration/rebuild.py). Only `--write` replaces fixtures. Compiler, EVM or gas-accounting changes can alter measured callback gas.

[Replay.t.sol](integration/Replay.t.sol) installs the upstream implementation runtime code with its immutable peer addresses in a local Foundry EVM. It uses the genuine wallet, tracker, delivery and scheduler logic. It substitutes a deterministic service registry, a local callback receiver, a transaction-hash response for scheduling, system senders and synthetic model inputs. Type-only placeholders satisfy unused declarations from a private attestation dependency. The adapter constructs JSON-RPC headers around the emitted Solidity logs. A scheduled commitment tests admission and settlement, without claiming the chain executed a due transaction.

## Upstream references and license

- [Ritual Chain execution](https://docs.ritualfoundation.org/#execution-models), [system contracts](https://docs.ritualfoundation.org/#system-contracts) and [testing limits](https://docs.ritualfoundation.org/#testing).
- Ritual core [tracker](https://github.com/ritual-net/ritual-sc-core/blob/7b0f4399f370f6de87851a552001cefc4c9b8a26/src/async/AsyncJobTracker.sol), [delivery](https://github.com/ritual-net/ritual-sc-core/blob/7b0f4399f370f6de87851a552001cefc4c9b8a26/src/async/AsyncDelivery.sol), [wallet](https://github.com/ritual-net/ritual-sc-core/blob/7b0f4399f370f6de87851a552001cefc4c9b8a26/src/wallet/RitualWallet.sol) and [scheduler](https://github.com/ritual-net/ritual-sc-core/blob/7b0f4399f370f6de87851a552001cefc4c9b8a26/src/scheduler/Scheduler.sol).
- The Foundation's [indexer example](https://github.com/ritual-foundation/ritual-dapp-skills/tree/08783915854e1341a873e3d740b85313ef66d77e/examples/backend-indexer) tracks lifecycle events, and its [scheduled job guide](https://github.com/ritual-foundation/ritual-dapp-skills/blob/08783915854e1341a873e3d740b85313ef66d77e/agents/debugger-reference/scheduled-async-rpc-runbook.md) locates commitments. Cost Replay starts from known receipts and reconciles sponsor payments.

Independent project. [MIT](LICENSE) covers this repository. The optional rebuild downloads external sources into temporary storage. Their own licenses apply, including BSD-3-Clause-Clear for Ritual's contracts.
