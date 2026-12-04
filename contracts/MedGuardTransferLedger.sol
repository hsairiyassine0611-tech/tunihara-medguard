// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

/// @title MedGuardTransferLedger — Track 5 (Tunihara-MedGuard) CNAM Inter-Clinic Transfer Ledger
/// @notice Anchors privacy-preserving salted SHA-256 commitments for inter-clinic medication transfers,
///         enforcing public CNAM quota compliance and replay protection without storing medical data on-chain.
contract MedGuardTransferLedger {
    struct VerifiedTransfer {
        bytes32 zkCommitmentHash;
        string governorate;
        string agentThreadId;
        uint256 quantity;
        uint256 maxQuota;
        uint256 timestamp;
        address verifierAgent;
    }

    mapping(bytes32 => VerifiedTransfer) public transfers;
    bytes32[] public transferHashes;

    event TransferAnchored(
        bytes32 indexed zkCommitmentHash,
        string governorate,
        string agentThreadId,
        uint256 quantity,
        uint256 maxQuota,
        uint256 timestamp
    );

    function anchorTransfer(
        bytes32 _zkCommitmentHash,
        string calldata _governorate,
        string calldata _agentThreadId,
        uint256 _quantity,
        uint256 _maxQuota
    ) external {
        require(_zkCommitmentHash != bytes32(0), "Invalid empty commitment");
        require(_quantity > 0, "Quantity must be positive");
        require(_quantity <= _maxQuota, "Quota breach rejected by smart contract");
        require(transfers[_zkCommitmentHash].timestamp == 0, "Commitment already anchored");

        transfers[_zkCommitmentHash] = VerifiedTransfer({
            zkCommitmentHash: _zkCommitmentHash,
            governorate: _governorate,
            agentThreadId: _agentThreadId,
            quantity: _quantity,
            maxQuota: _maxQuota,
            timestamp: block.timestamp,
            verifierAgent: msg.sender
        });
        transferHashes.push(_zkCommitmentHash);

        emit TransferAnchored(
            _zkCommitmentHash,
            _governorate,
            _agentThreadId,
            _quantity,
            _maxQuota,
            block.timestamp
        );
    }

    function isAnchored(bytes32 _zkCommitmentHash) external view returns (bool) {
        return transfers[_zkCommitmentHash].timestamp != 0;
    }

    function transferCount() external view returns (uint256) {
        return transferHashes.length;
    }
}
