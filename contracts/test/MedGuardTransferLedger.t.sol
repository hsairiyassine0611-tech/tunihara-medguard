// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import "../MedGuardTransferLedger.sol";

interface Vm {
    function expectRevert(bytes calldata revertData) external;
    function expectEmit(bool checkTopic1, bool checkTopic2, bool checkTopic3, bool checkData) external;
    function prank(address msgSender) external;
}

contract MedGuardTransferLedgerTest {
    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    MedGuardTransferLedger private ledger;

    event TransferAnchored(
        bytes32 indexed zkCommitmentHash,
        string governorate,
        string agentThreadId,
        uint256 quantity,
        uint256 maxQuota,
        uint256 timestamp
    );

    function setUp() public {
        ledger = new MedGuardTransferLedger();
    }

    function testAnchorValidTransferStoresRecordAndEmitsEvent() public {
        bytes32 commitment = keccak256("cnam-transfer-witness-001");
        address agentAddr = address(0xA6E47);

        vm.expectEmit(true, false, false, true);
        emit TransferAnchored(commitment, "Kasserine", "anomaly-1-abcd1234", 70, 70, block.timestamp);

        vm.prank(agentAddr);
        ledger.anchorTransfer(commitment, "Kasserine", "anomaly-1-abcd1234", 70, 70);

        require(ledger.isAnchored(commitment), "Commitment should be marked anchored");
        require(ledger.transferCount() == 1, "Transfer count should be 1");
        require(ledger.transferHashes(0) == commitment, "Stored hash mismatch");

        (
            bytes32 storedHash,
            string memory gov,
            string memory threadId,
            uint256 qty,
            uint256 quota,
            uint256 ts,
            address verifier
        ) = ledger.transfers(commitment);

        require(storedHash == commitment, "Struct commitment mismatch");
        require(keccak256(bytes(gov)) == keccak256(bytes("Kasserine")), "Governorate mismatch");
        require(keccak256(bytes(threadId)) == keccak256(bytes("anomaly-1-abcd1234")), "Thread ID mismatch");
        require(qty == 70, "Quantity mismatch");
        require(quota == 70, "Quota mismatch");
        require(ts == block.timestamp && ts > 0, "Timestamp mismatch");
        require(verifier == agentAddr, "Verifier address mismatch");
    }

    function testRevertWhenQuotaExceeded() public {
        bytes32 commitment = keccak256("cnam-transfer-quota-breach");
        vm.expectRevert(bytes("Quota breach rejected by smart contract"));
        ledger.anchorTransfer(commitment, "Kasserine", "thread-breach", 71, 70);
    }

    function testRevertWhenDuplicateCommitmentAnchored() public {
        bytes32 commitment = keccak256("cnam-transfer-duplicate");
        ledger.anchorTransfer(commitment, "Sfax", "thread-first", 40, 70);

        vm.expectRevert(bytes("Commitment already anchored"));
        ledger.anchorTransfer(commitment, "Sfax", "thread-replay", 40, 70);
    }

    function testRevertWhenZeroQuantityOrEmptyCommitment() public {
        vm.expectRevert(bytes("Invalid empty commitment"));
        ledger.anchorTransfer(bytes32(0), "Gafsa", "thread-empty", 10, 70);

        bytes32 commitment = keccak256("cnam-transfer-zero-qty");
        vm.expectRevert(bytes("Quantity must be positive"));
        ledger.anchorTransfer(commitment, "Gafsa", "thread-zero", 0, 70);
    }
}
