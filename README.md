# Ritual Cost Replay

[![CI](https://github.com/KamyarTaher/ritual-cost-replay/actions/workflows/ci.yml/badge.svg)](https://github.com/KamyarTaher/ritual-cost-replay/actions/workflows/ci.yml)

What did a Ritual Chain job take from its sponsor's wallet, and did its callback run?

Take [this agent job](https://explorer.ritualfoundation.org/tx/0x6617cd150f5766793800313af99b86da7f35b5087f70ad79aa6f03556fbf4a9f) on chain 784. The `totalAmount` fields of its two settlement receipts add up to 0.100014 RITUAL. The sponsor's balance fell by 18.500015 RITUAL. This includes 18.4 sent with the callback and the net charge after refunds. The balance misleads while a job is running too. For [this image job](https://explorer.ritualfoundation.org/tx/0x1ed206c61d5a48a8750dd9fd0f728f655e8862bc84472cb19d5c47be9c99f839), the wallet set aside 2.2245 RITUAL and the final cost was 0.0515.

Cost Replay reads the two or three system receipts of a job. It matches the events of the wallet, tracker, delivery and scheduler contracts, checks every credit and refund in integer wei, and returns a JSON report with a process exit code. It uses Python 3.9+ and the standard library. Offline replay needs no node, signer, API key or model.

## Try it

```sh
git clone https://github.com/KamyarTaher/ritual-cost-replay
cd ritual-cost-replay
python3 -m ritual_cost audit examples/live-agent.json
python3 -m ritual_cost audit examples/live-image.json --max-net-wei 52000000000000000
python3 -m ritual_cost audit examples/declined.json
```

The last command deliberately exits 1. All three receipts in that file have status `0x1`, yet the contract declined the result. The sponsor recovered the callback value and the unused gas and still paid 25,020,612,000,000,000 wei.

| Case | Source | Net cost in wei | Outcome | Exit |
| --- | --- | ---: | --- | ---: |
| [Persistent agent](examples/live-agent.json) | Chain 784 | 18500015137850078440 | `callback_succeeded` | 0 |
| [Image](examples/live-image.json) | Chain 784 | 51535479700532328 | `callback_succeeded` | 0 |
| [Text](examples/text.json) | Local EVM | 5000000000000000 | `short_settled` | 0 |
| [Scheduled text](examples/scheduled.json) | Local EVM | 4000000000000000 | `short_settled` | 0 |
| [Image callback](examples/image.json) | Local EVM | 35020014000000000 | `callback_succeeded` | 0 |
| [Declined image callback](examples/declined.json) | Local EVM | 25020612000000000 | `callback_failed` | 1 |

The local cases run pinned Ritual contracts in Foundry with amounts chosen for the test. Their RPC headers are synthetic, executor registration is simulated, and no model runs. They say nothing about current prices.

### Reconcile the stored agent job

The receipt totals above show fees at display precision. The [offline input](examples/live-agent.json)
stores event logs. Use the event amounts for an exact check. Phase two already
includes the 18.4 RITUAL transfer. Adding it again would double count it.

| Report field | Wei |
|---|---:|
| `phaseOnePaidWei` | 13968000000000 |
| + `phaseTwoPaidWei` | 18500100189358000000 |
| − `gasRefundWei` | 99019507921560 |
| − `valueRefundWei` | 0 |
| = `netCostWei` | 18500015137850078440 |

Test the inclusive budget locally. The first command exits 0. The second
returns `budget_exceeded` and exits 1. Both read the same stored receipts.

```sh
python3 -m ritual_cost audit examples/live-agent.json --max-net-wei 18500015137850078440
python3 -m ritual_cost audit examples/live-agent.json --max-net-wei 18500015137850078439
```

The result covers job escrow. See [accounting rules](#accounting-rules) for
charges outside it. Expired jobs receive no cost verdict in this version.

## Tested on past jobs

On 29 December 2026, 1,200 random windows of 2,000 blocks held 7,204 settled jobs from nine request families. All of them reconciled. For 73 jobs picked among those that ran alone on their sponsor's account, the replayed cost equals the drop in the sponsor's onchain balance.

Every one of the 2,314 callbacks in that sample succeeded, so `callback_failed` is only tested locally. The sample also excluded 145 jobs cut by window edges and 909 expired jobs. This version gives them no cost, although [one of them](https://explorer.ritualfoundation.org/tx/0x69861507822be866222b849905a2785cf3903c7622c6e44903fd82881bf6c638) had already paid 0.010005 RITUAL for its first phase and never got a result. More than half of the sampled jobs name a traffic generator in their input, so most of this is test traffic.

```sh
python3 integration/live.py                # both stored jobs, under a minute
python3 integration/live.py --sample 1200  # the same random windows, about 20 minutes
```

The first command downloads the receipts again, compares them with the stored files and checks each cost against `availableBalance` before and after the job. Both read the public RPC at two requests per second at most.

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

bundle = json.loads(Path("examples/live-image.json").read_bytes())
report = audit(bundle, max_net_wei=51_535_479_700_532_327)
assert report["reasons"] == ["budget_exceeded"]  # one wei over
```

## Check a known job

`check-chain` and `read` use the [official RPC](https://docs.ritualfoundation.org/#quickstart). Give `read` the hashes of the system transactions in order: commitment, settlement and, for two-phase jobs, delivery.

```sh
python3 -m ritual_cost check-chain
python3 -m ritual_cost read \
  0xa0736d07751e430bdacf805b10794e214d15d7131095ee2efde3ee0e347c79fd \
  0xb5d49283a151b70d07319822ffb0180f95d8114136b52516615e7d7ba127005d \
  0x6617cd150f5766793800313af99b86da7f35b5087f70ad79aa6f03556fbf4a9f
```

A job ID or the user's own transaction hash is not enough. Settlement and delivery receipts name their commitment in `commitmentTx`.

The client checks chain ID 784, the genesis hash, code presence at the four documented addresses, the receipt hashes and their positions in the blocks returned by the same RPC. It uses only `eth_chainId`, `eth_getCode`, `eth_getBlockByNumber` and `eth_getTransactionReceipt`. It prints the report without request payloads. A provider can see the requested hashes.

For offline use, put raw `eth_getTransactionReceipt` result objects into `receipts` in the shape below. Fill the array with the commitment (type `0x11`), settlement (`0x12`) and, for two-phase jobs, delivery (`0x12`). Preserve RPC hex quantities, topics, log indices and block metadata. Empty and incomplete arrays fail. Receipts can carry prompts or application data, so read them before you share them.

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

Net cost includes the value sent with a successful callback, shown in `callback.valueWei`. It excludes user transaction gas, scheduler residency and execution charges, and unrelated transfers. If the sponsor also earns a recipient credit, the escrow cost and total balance change may differ. An ambiguous credit to the delivery contract is rejected. Expired jobs, incomplete phases, mixed-job settlements and agent jobs with callbacks disabled have no supported cost verdict.

The decoder covers the short HTTP, LLM and DKMS families and the long HTTP, ZK, FHE, image, audio, video, sovereign agent and persistent agent families. The sample held no FHE or video job. Their offsets come from the [tracker source](https://github.com/ritual-net/ritual-sc-core/blob/7b0f4399f370f6de87851a552001cefc4c9b8a26/src/async/AsyncJobTracker.sol) and are tested with synthetic input.

Both agent families use the 13-field [`AgentAsyncEnvelope`](https://docs.ritualfoundation.org/#agents). The public tracker source, last updated on 25 October 2026, still reads the agent callback at its earlier positions. Replaying a real agent request against it fails with `phase2 offset too large`. Agent jobs are therefore tested with onchain receipts and have no local EVM case.

## Rebuild the local cases

```sh
python3 -m unittest discover -s tests -v
```

The offline suite covers removal of each required event, mismatched parties and amounts, deadlines, malformed ABI data, invalid RPC responses, budget edges and CLI exit codes.

The Foundry check needs Foundry, curl and Solidity 0.8.28. The tested Forge version is 1.11.0. The following command retrieves checksum-pinned public archives and builds them in a temporary directory. It runs four local EVM tests, compares each Python result to the change in the wallet's available balance, then compares the fixtures byte for byte. It does not connect to a chain.

```sh
python3 integration/rebuild.py
```

For offline regeneration, pass `--archives DIR --solc /path/to/solc`. Supply the three tarballs named `core.tar.gz`, `openzeppelin-contracts.tar.gz` and `openzeppelin-contracts-upgradeable.tar.gz` at the revisions and SHA-256 values listed in [rebuild.py](integration/rebuild.py). Only `--write` replaces fixtures. Compiler, EVM or gas-accounting changes can alter measured callback gas.

[Replay.t.sol](integration/Replay.t.sol) installs the upstream implementation runtime code with its immutable peer addresses in a local Foundry EVM. It uses the genuine wallet, tracker, delivery and scheduler logic. It substitutes a deterministic service registry, a local callback receiver, a transaction-hash response for scheduling, system senders and synthetic model inputs. Type-only placeholders satisfy unused declarations from a private attestation dependency. The adapter constructs JSON-RPC headers around the emitted Solidity logs. A scheduled commitment tests admission and settlement, without claiming the chain executed a due transaction.

## Upstream references and license

- [Ritual Chain execution](https://docs.ritualfoundation.org/#execution-models), [system contracts](https://docs.ritualfoundation.org/#system-contracts) and [testing limits](https://docs.ritualfoundation.org/#testing).
- Ritual core [tracker](https://github.com/ritual-net/ritual-sc-core/blob/7b0f4399f370f6de87851a552001cefc4c9b8a26/src/async/AsyncJobTracker.sol), [delivery](https://github.com/ritual-net/ritual-sc-core/blob/7b0f4399f370f6de87851a552001cefc4c9b8a26/src/async/AsyncDelivery.sol), [wallet](https://github.com/ritual-net/ritual-sc-core/blob/7b0f4399f370f6de87851a552001cefc4c9b8a26/src/wallet/RitualWallet.sol) and [scheduler](https://github.com/ritual-net/ritual-sc-core/blob/7b0f4399f370f6de87851a552001cefc4c9b8a26/src/scheduler/Scheduler.sol).
- The Foundation's [indexer example](https://github.com/ritual-foundation/ritual-dapp-skills/tree/08783915854e1341a873e3d740b85313ef66d77e/examples/backend-indexer) tracks lifecycle events, and its [scheduled job guide](https://github.com/ritual-foundation/ritual-dapp-skills/blob/08783915854e1341a873e3d740b85313ef66d77e/agents/debugger-reference/scheduled-async-rpc-runbook.md) locates commitments. Cost Replay starts from known receipts and reconciles sponsor payments.

Independent project. [MIT](LICENSE) covers this repository. The stored chain-784 receipts are public onchain data. The optional rebuild downloads external sources into temporary storage. Their own licenses apply, including BSD-3-Clause-Clear for Ritual's contracts.
