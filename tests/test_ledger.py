import copy
import json
import unittest

from ritual_cost import InvalidEvidence, audit
from ritual_cost.events import DELIVERY, GENESIS, LAYOUTS, SCHEDULER, TOPICS, TRACKER, WALLET
from tests.helpers import event, example, retag, update, word


class BalanceTests(unittest.TestCase):
    def test_four_upstream_wallet_deltas(self):
        for case, outcome, expected in [
            ("scheduled", "short_settled", 4000000000000000),
            ("text", "short_settled", 5000000000000000),
            ("image", "callback_succeeded", 35020014000000000),
            ("declined", "callback_failed", 25020612000000000),
        ]:
            with self.subTest(case=case):
                d = example(case)
                result = audit(d)
                self.assertEqual(result["netCostWei"], str(expected))
                self.assertEqual(result["outcome"], outcome)
                self.assertEqual(result["accepted"], case != "declined")
                refunds = sum(
                    int(result[k]) for k in ("gasRefundWei", "valueRefundWei", "escrowRefundWei")
                )
                self.assertEqual(refunds + expected, int(result["reservedWei"]))
                self.assertEqual(d, example(case))

    def test_fee_boundary_is_inclusive(self):
        d = example("image")
        amount = int(audit(d)["netCostWei"])
        self.assertEqual(audit(d, amount - 1)["reasons"], ["budget_exceeded"])
        self.assertTrue(audit(d, amount)["accepted"])
        self.assertTrue(audit(d, amount + 1)["accepted"])

    def test_negative_float_boolean_and_overflow_caps(self):
        for invalid in (-1, 1.2, False, 2**256, "0"):
            with self.subTest(cap=invalid), self.assertRaises(InvalidEvidence):
                audit(example(), invalid)

    def test_paid_failure_can_also_exceed_budget(self):
        d = example("declined")
        self.assertTrue(all(r["status"] == "0x1" for r in d["receipts"]))
        out = audit(d, 0)
        self.assertEqual(out["reasons"], ["callback_failed", "budget_exceeded"])
        self.assertEqual(out["valueRefundWei"], "10000000000000000")

    def test_big_integers_remain_exact(self):
        d = example("text")
        amount = 2**250 + 11
        update(event(d, 0, "EscrowReserved"), 0, amount)
        update(event(d, 1, "EscrowSettled"), 1, amount - 5000000000000000)
        self.assertEqual(audit(d)["reservedWei"], str(amount))

    def test_zero_fee_short_job_emits_no_credits(self):
        d = example("text")
        s = event(d, 1, "EscrowSettled")
        update(s, 0, 0)
        update(s, 1, 10**18)
        del d["receipts"][1]["logs"][:3]
        self.assertEqual(audit(d, 0)["netCostWei"], "0")

    def test_full_gas_no_refund(self):
        d = example()
        log = event(d, 2, "Delivered")
        update(log, 1, 100000)
        update(log, 2, 0)
        d["receipts"][2]["logs"].remove(event(d, 2, "GasRefund"))
        self.assertEqual(audit(d)["netCostWei"], "35200000000000000")

    def test_zero_value_and_zero_gas_price(self):
        d = example()
        update(event(d, 0, "JobAdded"), 10 + 15, 0)
        update(event(d, 2, "Delivered"), 2, 0)
        d["receipts"][2]["logs"].remove(event(d, 2, "GasRefund"))
        d["receipts"][2]["logs"].remove(event(d, 2, "EscrowPaymentCredited", 1))
        update(event(d, 2, "EscrowSettled"), 0, 2 * 10**16)
        update(event(d, 2, "EscrowSettled"), 1, 975 * 10**15)
        self.assertEqual(audit(d)["netCostWei"], "25000000000000000")

    def test_scheduled_reference(self):
        d = example("scheduled")
        self.assertEqual(audit(d)["schedule"], {"callId": "0", "executionIndex": "0"})
        update(event(d, 0, "ScheduledAsyncCommitted"), 0, 1)
        with self.assertRaisesRegex(InvalidEvidence, "scheduled"):
            audit(d)

    def test_scheduler_and_tracker_must_agree(self):
        d = example("scheduled")
        event(d, 0, "ScheduledAsyncInFlight")["topics"][2] = "0x" + word(1)
        with self.assertRaisesRegex(InvalidEvidence, "disagree"):
            audit(d)

    def test_short_family_topics(self):
        for number, name in [(0x801, "http"), (0x802, "llm"), (0x81B, "dkms")]:
            with self.subTest(number=number):
                d = example("text")
                event(d, 0, "JobAdded")["topics"][3] = "0x" + word(number)
                self.assertEqual(audit(d)["family"], name)

    def test_jobs_settled_on_chain_784(self):
        # Each cost equals the sponsor's onchain balance change, read by integration/live.py.
        for case, family, net, value in [
            ("live-agent", "persistent_agent", 18500015137850078440, 184 * 10**17),
            ("live-image", "image", 51535479700532328, 0),
        ]:
            with self.subTest(case=case):
                out = audit(example(case))
                self.assertEqual((out["family"], out["netCostWei"]), (family, str(net)))
                self.assertEqual(out["callback"]["valueWei"], str(value))
                self.assertEqual(out["outcome"], "callback_succeeded")

    def test_agent_job_without_callback_is_unsupported(self):
        for code in (0x80C, 0x820):
            d = example("live-agent")
            event(d, 0, "JobAdded")["topics"][3] = "0x" + word(code)
            update(event(d, 0, "JobAdded"), 10 + 4, 0)
            with self.subTest(code=code), self.assertRaisesRegex(InvalidEvidence, "without a callback"):
                audit(d)

    def test_callback_layouts(self):
        # Exercise each field offset independently of the implementation's lookup table.
        for code, deadline, start in [
            (0x805, 8, 10),
            (0x806, 8, 9),
            (0x807, 12, 13),
            (0x80C, 3, 5),
            (0x818, 8, 10),
            (0x819, 8, 10),
            (0x81A, 8, 10),
            (0x820, 3, 5),
        ]:
            with self.subTest(code=code):
                d = example()
                added = event(d, 0, "JobAdded")
                added["topics"][3] = "0x" + word(code)
                fields = [0] * start + [0x6060, 1 << 224, 100000, 3000000000, 10**9, 10**16]
                if code in (0x80C, 0x820):
                    fields[4] = 1
                fields[deadline] = 200
                if code == 0x80C:
                    fields[-1] = 0
                    update(event(d, 2, "EscrowPaymentCredited", 1), 0, 2 * 10**14)
                    update(event(d, 2, "EscrowSettled"), 0, 202 * 10**14)
                    update(event(d, 2, "EscrowSettled"), 1, 9748 * 10**14)
                added["data"] = (
                    added["data"][: 2 + 9 * 64] + word(32 * len(fields)) + "".join(map(word, fields))
                )
                self.assertEqual(audit(d)["callback"]["deadlineBlock"], 302)

    def test_input_contents_stay_out_of_report(self):
        d = example()
        marker = int.from_bytes(b"example model payload", "big")
        update(event(d, 0, "JobAdded"), 10, marker)
        self.assertNotIn(word(marker), json.dumps(audit(d)))

    def test_unrelated_log_and_cleanup_do_not_change_cost(self):
        d = example("text")
        expected = audit(d)
        extra = copy.deepcopy(event(d, 1, "JobRemoved"))
        extra["topics"][2] = "0x" + word(71)
        extra["logIndex"] = "0x6"
        d["receipts"][1]["logs"].extend([extra, dict(extra, address="0x" + "17" * 20, logIndex="0x7")])
        self.assertEqual(audit(d), expected)


class RejectionTests(unittest.TestCase):
    def test_topics_cover_layouts(self):
        self.assertEqual(set(TOPICS.values()), set(LAYOUTS))
        self.assertEqual(len(TOPICS), len(LAYOUTS))
        self.assertEqual(set(v[0] for v in LAYOUTS.values()), {TRACKER, WALLET, DELIVERY, SCHEDULER})

    def test_every_required_event_matters(self):
        for case in ("text", "image", "declined", "scheduled", "live-agent", "live-image"):
            for phase, receipt in enumerate(example(case)["receipts"]):
                for i, log in enumerate(receipt["logs"]):
                    name = TOPICS.get(log["topics"][0])
                    if not name:
                        continue
                    with self.subTest(case=case, phase=phase, name=name, i=i):
                        d = example(case)
                        del d["receipts"][phase]["logs"][i]
                        with self.assertRaises(InvalidEvidence):
                            audit(d)

    def test_missing_delivery_cannot_be_a_success(self):
        d = example()
        d["receipts"].pop()
        with self.assertRaisesRegex(InvalidEvidence, "different number"):
            audit(d)

    def test_short_job_with_unexpected_delivery(self):
        d = example("text")
        d["receipts"].append(example()["receipts"][2])
        with self.assertRaises(InvalidEvidence):
            audit(d)

    def test_bad_source_and_network(self):
        d = dict(example(), source="rpc-export", chainId="0x310", genesisHash=GENESIS)
        self.assertTrue(audit(d)["accepted"])
        for wrong in ({"source": "unverified"}, {"chainId": "0x1"}, {"genesisHash": "0x" + "ab" * 32}):
            with self.subTest(wrong=wrong), self.assertRaises(InvalidEvidence):
                audit({**d, **wrong})

    def test_receipt_conflicts(self):
        for change in (
            {"type": "0x11"},
            {"status": "0x0"},
            {"status": "0x01"},
            {"transactionIndex": 4},
            {"transactionHash": "0x123"},
            {"logs": None},
            {"logs": []},
            {"logs": ["0x"]},
            {"blockHash": None},
        ):
            with self.subTest(change=change):
                d = example()
                d["receipts"][1].update(change)
                with self.assertRaises(InvalidEvidence):
                    audit(d)

    def test_removed_repeated_or_misbound_log(self):
        for field, value in (
            ("removed", True),
            ("removed", 0),
            ("blockNumber", "0x1"),
            ("logIndex", "0x0"),
            ("transactionIndex", "0x9"),
            ("transactionHash", "0x" + "00" * 32),
            ("blockHash", "0x" + "99" * 32),
            ("address", TRACKER),
            ("address", "0x" + "cc" * 20),
        ):
            with self.subTest(field=field):
                d = example()
                event(d, 2, "Delivered")[field] = value
                with self.assertRaises(InvalidEvidence):
                    audit(d)

    def test_wrong_job_party_and_outcome(self):
        for phase, name, idx, value in [
            (0, "JobAdded", 3, 0x899),
            (0, "JobAdded", 1, 2**160),
            (0, "EscrowReserved", 2, 22),
            (1, "EscrowPaymentCredited", 1, 9),
            (1, "Phase1Settled", 2, 2),
            (1, "Settled", 2, 0),
            (2, "JobRemoved", 3, 0),
            (2, "JobRemoved", 3, 2),
            (2, "JobRemoved", 1, 7),
            (2, "ResultDelivered", 2, 700),
            (2, "Delivered", 2, 12),
            (2, "GasRefund", 1, 3),
            (2, "EscrowSettled", 2, 0),
        ]:
            with self.subTest(name=name, idx=idx, value=value):
                d = example()
                event(d, phase, name)["topics"][idx] = "0x" + word(value)
                with self.assertRaises(InvalidEvidence):
                    audit(d)

    def test_corrupted_abi_data(self):
        for name, phase, key, bad in [
            ("JobAdded", 0, "data", "0x"),
            ("JobAdded", 0, "data", "0x" + word(9 * 32) * 9),
            ("Settled", 1, "data", "0x"),
            ("Settled", 1, "data", "0x" + "0" * 63),
            ("Settled", 1, "data", "0x" + "zz" * 32),
            ("Delivered", 2, "data", "0x01"),
            ("Settled", 1, "topics", None),
            ("JobRemoved", 2, "data", "0x" + word(0)),
            ("JobAdded", 0, "topics", ["0x12"]),
        ]:
            d = example()
            event(d, phase, name)[key] = bad
            with self.subTest(name=name), self.assertRaises(InvalidEvidence):
                audit(d)

    def test_corrupted_log_words(self):
        for phase, name, index, value in [
            (0, "EscrowReserved", 0, 123),
            (0, "EscrowReserved", 1, 99),
            (0, "JobAdded", 1, 320),
            (0, "JobAdded", 7, 501),
            (0, "JobAdded", 9, 511),
            (0, "JobAdded", 9, 10241),
            (0, "JobAdded", 18, 1),
            (0, "JobAdded", 18, 70001),
            (0, "JobAdded", 20, 77),
            (0, "JobAdded", 21, 1),
            (0, "JobAdded", 22, 0),
            (0, "JobAdded", 23, 3),
            (1, "EscrowSettled", 1, 5),
            (1, "EscrowSettled", 2, 1),
            (1, "EscrowPaymentCredited", 0, 5),
            (1, "Phase1Settled", 0, 100),
            (1, "Settled", 0, 0),
            (2, "Delivered", 0, 0),
            (2, "Delivered", 1, 100001),
            (2, "Delivered", 2, 7),
            (2, "Delivered", 3, 1),
            (2, "GasRefund", 0, 90),
            (2, "GasRefund", 1, 42),
            (2, "EscrowSettled", 2, 0),
        ]:
            d = example()
            update(event(d, phase, name), index, value)
            with self.subTest(name=name, index=index, value=value), self.assertRaises(InvalidEvidence):
                audit(d)

    def test_consistent_forgeries_hit_their_own_rule(self):
        # Each edit keeps the other fields coherent, so one specific check has to catch it.
        def words(phase, name, *pairs, index=0):
            return lambda d: [update(event(d, phase, name, index), i, n) for i, n in pairs]

        def topic(phase, name, i, n, index=0):
            return lambda d: event(d, phase, name, index)["topics"].__setitem__(i, "0x" + word(n))

        def both(*edits):
            return lambda d: [edit(d) for edit in edits]

        def foreign_credit(d):
            log = copy.deepcopy(event(d, 1, "EscrowPaymentCredited"))
            log["topics"][1] = "0x" + word(71)
            d["receipts"][1]["logs"].append(dict(log, logIndex="0x9"))

        def extra_credit(d):
            logs = d["receipts"][2]["logs"]
            logs.insert(0, copy.deepcopy(logs[0]))
            for i, log in enumerate(logs):
                log["logIndex"] = hex(i)

        gas = int(audit(example())["gasRefundWei"])
        failed_gas = int(audit(example("declined"))["gasRefundWei"])
        credit = "EscrowPaymentCredited"
        for case, edit, message in [
            ("image", lambda d: d.update(receipts=d["receipts"][:1]), "two or three receipts"),
            ("image", lambda d: retag(d["receipts"][2], blockNumber="0x65"), "out of order"),
            ("image", words(0, "JobAdded", (0, 99)), "commitment height"),
            ("text", both(words(0, "JobAdded", (7, 501)), words(0, "EscrowReserved", (1, 601))), "TTL"),
            ("text", words(0, "EscrowReserved", (1, 131)), "reservation expiry"),
            ("text", topic(0, "EscrowReserved", 2, 0), "missing sponsor"),
            ("text", topic(0, "JobAdded", 1, 0), "missing sponsor or executor"),
            ("text", topic(0, "JobAdded", 3, 0x803), "unsupported precompile"),
            ("text", topic(0, "JobAdded", 1, 2**160), "invalid address"),
            ("text", topic(1, "JobRemoved", 3, 2), "invalid boolean"),
            ("text", lambda d: event(d, 1, "JobRemoved")["topics"].pop(), "topic count"),
            ("text", foreign_credit, "belongs to another job"),
            (
                "text",
                both(words(1, credit, (0, 4 * 10**15)), words(1, credit, (0, 0), index=1)),
                "credit count or value",
            ),
            ("image", extra_credit, "credit count or value"),
            ("image", topic(2, credit, 2, int(DELIVERY, 16)), "ambiguous callback credit"),
            (
                "image",
                both(topic(2, credit, 2, int(DELIVERY, 16)), topic(2, credit, 2, 9, index=1)),
                "ambiguous callback credit",
            ),
            ("image", topic(2, credit, 2, 9, index=1), "extra executor credit"),
            (
                "image",
                both(
                    words(2, credit, (0, 2 * 10**16 - 1)),
                    words(2, credit, (0, 10**16 + 2 * 10**14 + 1), index=1),
                ),
                "conflicts with gas terms",
            ),
            (
                "image",
                both(words(2, "GasRefund", (0, gas + 1)), words(2, "Delivered", (2, gas + 1))),
                "wrong unused gas refund",
            ),
            (
                "declined",
                both(words(2, "GasRefund", (0, failed_gas)), words(2, "Delivered", (3, 0))),
                "wrong callback value refund",
            ),
            ("image", words(0, "JobAdded", (20, 2**160)), "invalid callback ABI"),
            ("image", words(0, "JobAdded", (24, 2**128)), "invalid callback gas"),
            ("live-agent", topic(0, "JobAdded", 3, 0x80C), "requires zero callback value"),
            ("scheduled", topic(0, "ScheduledAsyncInFlight", 1, 1), "disagree"),
            ("scheduled", words(0, "ScheduledAsyncCommitted", (1, 7)), "inconsistent scheduled job"),
            ("scheduled", words(0, "JobAdded", (3, 5)), "inconsistent scheduled job"),
        ]:
            with self.subTest(case=case, message=message):
                d = example(case)
                edit(d)
                with self.assertRaisesRegex(InvalidEvidence, message):
                    audit(d)

    def test_malformed_job_input(self):
        def replace(d, length, tail):
            log = event(d, 0, "JobAdded")
            log["data"] = log["data"][: 2 + 9 * 64] + word(length) + tail

        for length, tail, message in [
            (10272, word(0) * 321, "invalid input length"),
            (64, word(0), "invalid input length"),
            (31, word(1), "nonzero input padding"),
            (15 * 32, word(0) * 15, "missing callback config"),
        ]:
            with self.subTest(length=length, message=message):
                d = example()
                replace(d, length, tail)
                with self.assertRaisesRegex(InvalidEvidence, message):
                    audit(d)
        with self.assertRaisesRegex(InvalidEvidence, "evidence object"):
            audit([])

    def test_short_removed_incomplete(self):
        d = example("text")
        event(d, 1, "JobRemoved")["topics"][3] = "0x" + word(0)
        with self.assertRaisesRegex(InvalidEvidence, "did not complete"):
            audit(d)

    def test_repeated_transaction_or_block_mismatch(self):
        for key in ("transactionHash", "blockHash", "blockNumber"):
            d = example()
            retag(d["receipts"][2], **{key: d["receipts"][1][key]})
            with self.subTest(key=key), self.assertRaises(InvalidEvidence):
                audit(d)

    def test_expiry_is_inclusive(self):
        d = example()
        retag(d["receipts"][2], blockNumber=hex(302))
        self.assertTrue(audit(d)["accepted"])
        retag(d["receipts"][2], blockNumber=hex(303))
        with self.assertRaisesRegex(InvalidEvidence, "deadline"):
            audit(d)
        d = example("text")
        retag(d["receipts"][1], blockNumber=hex(131))
        with self.assertRaisesRegex(InvalidEvidence, "expiry"):
            audit(d)

    def test_same_block_conflicting_fork(self):
        d = example()
        first, second = d["receipts"][1:]
        retag(second, blockNumber=first["blockNumber"], transactionIndex="0x1")
        with self.assertRaisesRegex(InvalidEvidence, "block hashes"):
            audit(d)
