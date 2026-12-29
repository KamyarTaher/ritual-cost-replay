import http.client
import io
import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from ritual_cost import InvalidEvidence, audit
from ritual_cost.__main__ import main
from ritual_cost.events import EMITTERS, GENESIS
from ritual_cost.rpc import LIMIT, check_chain, load_json, read_job, request
from tests.helpers import ROOT, example


class PublicReads(unittest.TestCase):
    def setUp(self):
        self.bundle = example()
        receipts = self.bundle["receipts"]
        self.hashes = [r["transactionHash"] for r in receipts]
        self.headers = {
            r["blockNumber"]: {
                "number": r["blockNumber"],
                "hash": r["blockHash"],
                "transactions": [r["transactionHash"]],
            }
            for r in receipts
        }
        self.headers["0x0"] = {"number": "0x0", "hash": GENESIS}
        self.headers["latest"] = self.headers["0x6e"]
        self.codes = {emitter: "0x6000" for emitter in EMITTERS}
        self.calls = []

    def call(self, method, *params):
        self.calls.append(method)
        if method == "eth_chainId":
            return "0x310"
        if method == "eth_getBlockByNumber":
            self.assertIs(params[1], False)
            return self.headers[params[0]]
        if method == "eth_getCode":
            self.assertEqual(params[1], "0x6e")
            return self.codes[params[0]]
        if method == "eth_getTransactionReceipt":
            return self.bundle["receipts"][self.hashes.index(params[0])]
        self.fail(method)

    def test_known_receipts_use_only_read_methods(self):
        out = read_job(self.hashes, 0, self.call)
        self.assertEqual(out, {**audit(self.bundle, 0), "source": "rpc-export"})
        self.assertEqual(self.calls.count("eth_getTransactionReceipt"), 3)
        self.assertEqual(self.calls.count("eth_getCode"), 4)
        self.assertEqual(self.calls.count("eth_getBlockByNumber"), 5)

    def test_malformed_requests_do_not_contact_rpc(self):
        for args in ([], self.hashes[:1], self.hashes * 2, self.hashes[:1] * 2, ["0x01", "0x02"]):
            with self.subTest(args=args), self.assertRaises(InvalidEvidence):
                read_job(args, call=self.call)
        self.assertEqual(self.calls, [])

    def test_wrong_chain_or_genesis(self):
        with self.assertRaisesRegex(InvalidEvidence, "chain"):
            check_chain(lambda method: "0x1")
        self.headers["0x0"]["hash"] = "0x" + "88" * 32
        with self.assertRaisesRegex(InvalidEvidence, "genesis"):
            check_chain(self.call)

    def test_no_code(self):
        self.codes[EMITTERS[1]] = "0x"
        with self.assertRaisesRegex(InvalidEvidence, "contract"):
            read_job(self.hashes, call=self.call)

    def test_unavailable_receipt(self):
        self.bundle["receipts"][-1] = None
        with self.assertRaisesRegex(InvalidEvidence, "receipt"):
            read_job(self.hashes, call=self.call)

    def test_provider_returned_another_tx(self):
        requested = self.hashes[:]
        requested[0] = "0x" + "cd" * 32
        self.hashes = requested
        with self.assertRaisesRegex(InvalidEvidence, "transaction hash"):
            read_job(requested, call=self.call)

    def test_changed_block(self):
        self.headers["0x66"]["hash"] = "0x" + "15" * 32
        with self.assertRaisesRegex(InvalidEvidence, "block hash"):
            read_job(self.hashes, call=self.call)

    def test_wrong_transaction_position(self):
        for transactions in ([], None, ["0x" + "15" * 32]):
            self.headers["0x64"]["transactions"] = transactions
            with self.subTest(txs=transactions), self.assertRaisesRegex(InvalidEvidence, "index"):
                read_job(self.hashes, call=self.call)

    def test_provider_returned_another_block(self):
        self.headers["0x64"] = {**self.headers["0x64"], "number": "0x63"}
        with self.assertRaisesRegex(InvalidEvidence, "height"):
            read_job(self.hashes, call=self.call)

    @patch("ritual_cost.rpc.http.client.HTTPSConnection")
    def test_method_allowlist(self, connection):
        with self.assertRaises(InvalidEvidence):
            request("eth_sendTransaction")
        connection.assert_not_called()

    @patch("ritual_cost.rpc.http.client.HTTPSConnection")
    def test_transport_validation(self, connection):
        client = connection.return_value
        response = client.getresponse.return_value
        response.status = 200
        expected = {"id": 1, "jsonrpc": "2.0", "result": "0x310"}
        response.read.return_value = json.dumps(expected).encode()
        self.assertEqual(request("eth_chainId"), "0x310")
        client.close.assert_called_once()
        for changes in [{"id": True}, {"id": 2}, {"jsonrpc": "1.0"}, {"error": {}}, {"result": None}]:
            response.read.return_value = json.dumps({**expected, **changes}).encode()
            with self.subTest(changes=changes), self.assertRaises(InvalidEvidence):
                request("eth_chainId")
        response.status = 429
        with self.assertRaisesRegex(InvalidEvidence, "429"):
            request("eth_chainId")
        client.request.side_effect = http.client.HTTPException()
        with self.assertRaises(http.client.HTTPException):
            request("eth_chainId")
        self.assertEqual(client.close.call_count, 8)


class CommandTests(unittest.TestCase):
    def run_cli(self, *args, data=b""):
        return subprocess.run(
            [sys.executable, "-B", "-m", "ritual_cost", *args],
            cwd=ROOT,
            input=data,
            capture_output=True,
            check=False,
            timeout=10,
        )

    def test_offline_result_is_deterministic(self):
        first = self.run_cli("audit", "examples/image.json")
        self.assertEqual(first.returncode, 0, first.stderr)
        second = self.run_cli("audit", "-", data=json.dumps(example()).encode())
        self.assertEqual((first.returncode, first.stdout), (second.returncode, second.stdout))
        self.assertEqual(json.loads(first.stdout), audit(example()))

    def test_exit_one_reports_a_consistent_failure(self):
        failed = self.run_cli("audit", "examples/declined.json")
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertEqual(json.loads(failed.stdout)["reasons"], ["callback_failed"])
        expensive = self.run_cli("audit", "examples/text.json", "--max-net-wei", "4999999999999999")
        self.assertEqual(expensive.returncode, 1, expensive.stderr)
        self.assertEqual(json.loads(expensive.stdout)["reasons"], ["budget_exceeded"])

    def test_exit_two_reports_invalid_input_without_echo(self):
        for args in [("audit", "-"), ("audit", "no-such-file"), ("read", "invalid", "invalid")]:
            with self.subTest(args=args):
                bad = self.run_cli(*args, data=b'{"private data":')
                self.assertEqual(bad.returncode, 2)
                self.assertEqual(bad.stdout, b"")
                self.assertIn("error", json.loads(bad.stderr))
                self.assertNotIn(b"private data", bad.stderr)

    def test_no_duplicate_keys_invalid_numbers_or_oversized_json(self):
        for raw in (b'{"a":1,"a":2}', b"NaN", b"Infinity", b"\xff", b"[" * 3000, b" " * (LIMIT + 1)):
            with self.subTest(size=len(raw)), self.assertRaises(InvalidEvidence):
                load_json(raw)


class CommandDispatch(unittest.TestCase):
    def invoke(self, *args, stdin=b""):
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(sys, "argv", ["ritual-cost", *args]),
            patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin))),
            patch.object(sys, "stdout", out),
            patch.object(sys, "stderr", err),
        ):
            status = main()
        return status, out.getvalue(), err.getvalue()

    def test_offline_modes_never_open_https(self):
        with patch("ritual_cost.rpc.http.client.HTTPSConnection") as connection:
            expected = audit(example("text"), 1)
            for path in ("-", str(ROOT / "examples/text.json")):
                code, out, err = self.invoke(
                    "audit", path, "--max-net-wei", "1", stdin=json.dumps(example("text")).encode()
                )
                self.assertEqual((code, json.loads(out), err), (1, expected, ""))
            self.assertEqual(self.invoke("audit", "-", stdin=b"null")[0], 2)
            connection.assert_not_called()

    def test_read_passes_exact_budget_and_hashes(self):
        hashes = [r["transactionHash"] for r in example()["receipts"]]
        with patch("ritual_cost.__main__.read_job", return_value=audit(example())) as reader:
            code, out, err = self.invoke("read", *hashes, "--max-net-wei", "40000000000000000")
            reader.assert_called_once_with(hashes, 40000000000000000)
            self.assertEqual((code, json.loads(out), err), (0, audit(example()), ""))

    def test_check_chain_and_transport_failure_do_not_print_private_inputs(self):
        with patch("ritual_cost.__main__.check_chain", return_value={"chainId": "0x310"}) as checker:
            code, out, err = self.invoke("check-chain")
            self.assertEqual((code, json.loads(out), err), (0, {"chainId": "0x310"}, ""))
            checker.side_effect = OSError("private input")
            code, out, err = self.invoke("check-chain")
            self.assertEqual((code, out, json.loads(err)), (2, "", {"error": "OSError"}))
