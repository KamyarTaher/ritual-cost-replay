// SPDX-License-Identifier: MIT
pragma solidity 0.8.28;

import {AsyncJobTracker} from "core/async/AsyncJobTracker.sol";
import {AsyncDelivery} from "core/async/AsyncDelivery.sol";
import {Scheduler} from "core/scheduler/Scheduler.sol";
import {RitualWallet} from "core/wallet/RitualWallet.sol";
import {ITEEServiceRegistry} from "core/async/ITEEServiceRegistry.sol";
import {ITEECapabilityPolicy as Policy} from "core/async/ITEECapabilityPolicy.sol";

interface Vm {
    struct Log {
        bytes32[] topics;
        bytes data;
        address emitter;
    }

    function mockCall(address, bytes calldata, bytes calldata) external;
    function clearMockedCalls() external;
    function recordLogs() external;
    function getRecordedLogs() external returns (Log[] memory);
    function etch(address, bytes calldata) external;
    function deal(address, uint256) external;
    function coinbase(address) external;
    function fee(uint256) external;
    function prank(address) external;
    function roll(uint256) external;
    function toString(bytes calldata) external pure returns (string memory);
    function toString(bytes32) external pure returns (string memory);
    function toString(address) external pure returns (string memory);
    function toString(uint256) external pure returns (string memory);
}

contract Receiver {
    function onResult(bytes32, bytes calldata result) external payable {
        require(result[0] == 0x01, "declined");
    }
}

contract ReplayTest {
    Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));
    RitualWallet constant wallet = RitualWallet(payable(0xF04076756d8129Baec46Dc0F1c526Baec490C393));
    AsyncJobTracker constant tracker = AsyncJobTracker(0xf00385449fD961925A0B125F5f30b29B682D4bFb);
    AsyncDelivery constant delivery = AsyncDelivery(payable(0x508f57AE70967Da28AE0Ab6b95532878c4D0F440));
    Scheduler constant scheduler = Scheduler(payable(0x4E0abeE2233D73E66382b45244F7459B34E1490E));
    address constant sponsor = address(0x5151);
    address constant target = address(0x6060);
    uint256 constant budget = 1 ether;
    uint256 constant gasLimit = 100_000;
    uint256 constant value = 0.01 ether;
    Policy.Capability capability;

    event log_string(string);

    // Local stand-in for the registry only. No hardware or model is involved.
    function getValidService(address executor)
        external
        view
        returns (ITEEServiceRegistry.TEEServiceContext memory ctx)
    {
        ctx.isValid = true;
        ctx.node.paymentAddress = address(0x7700);
        ctx.node.teeAddress = executor;
        ctx.node.capability = capability;
    }

    function setUp() public {
        // Use each upstream implementation's actual runtime, including its immutable peer addresses.
        vm.etch(
            address(wallet), address(new RitualWallet(address(scheduler), address(delivery), address(tracker))).code
        );
        vm.etch(address(tracker), address(new AsyncJobTracker(address(delivery), address(wallet), address(this))).code);
        vm.etch(address(delivery), address(new AsyncDelivery(address(wallet), address(tracker))).code);
        vm.etch(target, address(new Receiver()).code);
        wallet.initialize(address(this));
        tracker.initialize(address(this));
        delivery.initialize(address(this));
        vm.deal(address(this), budget);
        wallet.depositFor{value: budget}(sponsor);
        vm.coinbase(address(0x9999));
        vm.fee(1 gwei);
    }

    // Emit just the actual EVM log fields. Python adds synthetic RPC headers.
    function dump() internal {
        Vm.Log[] memory entries = vm.getRecordedLogs();
        emit log_string(string.concat("BLOCK ", vm.toString(block.number)));
        for (uint256 i; i < entries.length; ++i) {
            Vm.Log memory entry = entries[i];
            string memory line = string.concat("LOG ", vm.toString(entry.emitter), " ", vm.toString(entry.data));
            for (uint256 j; j < entry.topics.length; ++j) {
                line = string.concat(line, " ", vm.toString(entry.topics[j]));
            }
            emit log_string(line);
        }
    }

    function run(bool twoPhase, bool accept) internal {
        vm.roll(100);
        capability = twoPhase ? Policy.Capability.IMAGE_CALL : Policy.Capability.LLM;
        AsyncJobTracker.AddJobInput memory j;
        j.id = keccak256(abi.encode("local-scenario", twoPhase, accept));
        j.origHash = j.id;
        j.exec = address(0x7171);
        j.caller = sponsor;
        j.txOrigin = sponsor;
        j.commitVal = address(0x8800);
        j.ttl = 30;
        j.prevNum = 99;
        j.precomp = twoPhase ? address(0x818) : address(0x802);
        if (twoPhase) {
            // The tracker reads a block offset and callback config. Other model inputs are placeholders.
            j.input = bytes.concat(
                new bytes(8 * 32),
                abi.encode(
                    uint256(200), uint256(0), target, Receiver.onResult.selector, gasLimit, 3 gwei, 1 gwei, value
                )
            );
        }

        AsyncJobTracker.ReserveConfig memory reserve = AsyncJobTracker.ReserveConfig(sponsor, budget, new bytes32[](0));
        vm.recordLogs();
        vm.prank(address(0xfa8e));
        tracker.addJobAndReserve(j, reserve);
        dump();
        require(wallet.availableBalance(sponsor) == 0, "reserve");
        vm.roll(102);
        vm.recordLogs();
        vm.prank(address(0xfa9e));
        require(delivery.settle(j.id, 0.003 ether, 0.001 ether, 0.001 ether, j.input), "phase 1");
        dump();

        if (twoPhase) {
            require(tracker.isPhase1Settled(j.id), "not pending");
            vm.roll(110);
            bytes memory result = abi.encodePacked(accept);
            vm.recordLogs();
            vm.prank(address(0xfa9e));
            bool ok = delivery.deliver(
                j.id, 0.02 ether, 2 gwei, gasLimit, value, target, Receiver.onResult.selector, j.input, result
            );
            dump();
            require(ok == accept && target.balance == (accept ? value : 0), "callback");
        }
        require(tracker.jobExecutor(j.id) == address(0), "job still tracked");
        require(wallet.escrows(j.id).sponsor == address(0), "escrow still open");
        emit log_string(string.concat("DEBIT ", vm.toString(budget - wallet.availableBalance(sponsor))));
    }

    // Cover scheduler admission and escrow settlement. Residency is paid before our measurement.
    function testScheduled() public {
        vm.roll(98);
        vm.etch(address(scheduler), address(new Scheduler(address(wallet), 30)).code);
        vm.etch(sponsor, address(new Receiver()).code);
        scheduler.initialize(address(this));
        scheduler.setAsyncJobTracker(address(tracker));
        tracker.setScheduler(address(scheduler));
        vm.deal(address(this), budget);
        wallet.depositFor{value: budget}(sponsor);
        bytes32 origin = keccak256("local-scheduled-call");
        vm.mockCall(address(0x830), "", abi.encode(origin));
        vm.prank(sponsor);
        uint256 callId = scheduler.schedule("", 100_000, 2, 2, 5, 2 gwei, 0, 0);
        vm.clearMockedCalls();
        uint256 beforeReserve = wallet.availableBalance(sponsor);
        require(beforeReserve < 2 * budget, "residency was not charged");
        vm.roll(100);
        capability = Policy.Capability.LLM;
        AsyncJobTracker.AddJobInput memory j;
        j.id = keccak256(abi.encodePacked(origin, callId, uint256(0)));
        j.origHash = keccak256("local-scheduled-transaction");
        j.exec = address(0x7171);
        j.caller = sponsor;
        j.commitVal = address(0x8800);
        j.ttl = 30;
        j.prevNum = 99;
        j.precomp = address(0x802);
        vm.recordLogs();
        vm.prank(address(0xfa8e));
        tracker.addScheduledJobAndReserve(
            j,
            AsyncJobTracker.ReserveConfig(sponsor, budget, new bytes32[](0)),
            AsyncJobTracker.ScheduledObligationRef(callId, 0, j.id)
        );
        dump();
        vm.roll(102);
        vm.recordLogs();
        vm.prank(address(0xfa9e));
        require(delivery.settle(j.id, 0.002 ether, 0.001 ether, 0.001 ether, j.input), "scheduled settlement");
        dump();
        require(!scheduler.isExecuted(callId, 0), "settlement consumed schedule");
        require(wallet.escrows(j.id).sponsor == address(0), "escrow open");
        emit log_string(string.concat("DEBIT ", vm.toString(beforeReserve - wallet.availableBalance(sponsor))));
    }

    function testText() public {
        run(false, true);
    }

    function testImage() public {
        run(true, true);
    }

    function testDeclined() public {
        run(true, false);
    }
}
