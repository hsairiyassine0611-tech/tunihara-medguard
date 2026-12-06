"""Track 5 Web3.py + Salted SHA-256 Commitment Client for MedGuardTransferLedger.sol (T08).

Cryptographic scope (exact & honest):
- Builds a hiding + binding salted SHA-256 cryptographic commitment C over canonicalized private inputs
  (pseudonymized CNAM patient hash, medication code, transfer quantity, CNAM quota, 256-bit CSPRNG salt).
- C is a salted hash commitment, NOT a formal zero-knowledge proof (e.g. zk-SNARK/zk-STARK): patient
  eligibility is verified off-chain in Python/MCP, while MedGuardTransferLedger.sol enforces public
  invariants on-chain (quantity > 0, quantity <= maxQuota, and non-duplicate commitment hash).
- Sensitive fields (patient hash, medication code, diagnosis, salt) NEVER leave Python off-chain memory.
"""
import hashlib
import hmac
import json
import os
import re
import secrets
from django.db import transaction
from web3 import Web3

from backend.tunisovereign_core.models import OnChainZKReceipt, TransferOrder
from contracts.deploy_anvil import load_contract_artifact

HEX32_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")


class QuotaPolicyMissingError(ValueError):
    """Raised when no authoritative CNAM transfer quota was provided by the agent/MCP layer."""


class QuotaExceededError(ValueError):
    """Raised when transfer quantity exceeds the authoritative CNAM transfer quota."""


def build_transfer_commitment(
    patient_hash: str,
    medication_code: str,
    quantity: int,
    max_quota: int,
    salt: str | None = None,
) -> tuple[str, str]:
    """Return (0x-prefixed SHA-256 commitment, hex salt) using unambiguous canonical JSON encoding."""
    if not patient_hash or not isinstance(patient_hash, str):
        raise ValueError("patient_hash must be a non-empty string")
    if not medication_code or not isinstance(medication_code, str):
        raise ValueError("medication_code must be a non-empty string")
    qty = int(quantity)
    quota = int(max_quota)
    if qty <= 0 or quota <= 0:
        raise ValueError(f"quantity ({qty}) and max_quota ({quota}) must be positive integers")
    if qty > quota:
        raise QuotaExceededError(f"Transfer quantity ({qty}) exceeds CNAM max_quota ({quota})")

    salt_hex = salt if salt is not None else secrets.token_hex(32)
    if not salt_hex:
        raise ValueError("salt must not be empty")

    canonical_witness = json.dumps(
        ["tunihara-medguard-v1", patient_hash, medication_code, qty, quota, salt_hex],
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    commitment = "0x" + hashlib.sha256(canonical_witness).hexdigest()
    return commitment, salt_hex


def verify_transfer_commitment(
    commitment: str,
    patient_hash: str,
    medication_code: str,
    quantity: int,
    max_quota: int,
    salt: str,
) -> bool:
    """Deterministically verify an off-chain opening (witness + salt) against an on-chain commitment C."""
    try:
        expected, _ = build_transfer_commitment(
            patient_hash=patient_hash,
            medication_code=medication_code,
            quantity=quantity,
            max_quota=max_quota,
            salt=salt,
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(expected.lower(), (commitment or "").lower())


def _extract_authoritative_quota(order: TransferOrder, public_inputs: dict | None) -> int:
    """Read authoritative CNAM transfer quota from agent/MCP output; fail safely if absent."""
    candidates = []
    if isinstance(public_inputs, dict) and "max_quota" in public_inputs:
        candidates.append(public_inputs["max_quota"])

    execution = order.agent_execution
    intent = execution.parsed_intent_json or {}
    if "max_quota" in intent:
        candidates.append(intent["max_quota"])

    for item in execution.mcp_tools_invoked or []:
        if isinstance(item, dict) and item.get("tool") in ("check_cnam_quota", "compute_transfer_allocation"):
            for container in (item.get("args") or {}, item.get("result") or {}):
                if isinstance(container, dict):
                    if "max_quota" in container:
                        candidates.append(container["max_quota"])
                    elif "max_quota_units" in container:
                        candidates.append(container["max_quota_units"])

    for raw in candidates:
        if raw is not None and int(raw) > 0:
            return int(raw)

    raise QuotaPolicyMissingError(
        "Authoritative CNAM transfer max_quota is missing from public_inputs and AgentLoopExecution "
        "(parsed_intent_json / mcp_tools_invoked). Coordinate with CNAMQuotaMCP rather than assuming a default."
    )


def anchor_transfer(
    order: TransferOrder,
    patient_hash: str,
    public_inputs: dict | None = None,
) -> OnChainZKReceipt:
    """Anchor a CNAM inter-clinic TransferOrder on MedGuardTransferLedger.sol and persist OnChainZKReceipt.

    Supports both:
    - 2-arg contract (docs/PLAN.md): anchor_transfer(order, patient_hash) -> computes fresh salted commitment C
    - 3-arg P4 agent call (agent/graph.py): anchor_transfer(order, precomputed_commitment, public_inputs)
    """
    max_quota = _extract_authoritative_quota(order, public_inputs)
    quantity = int(order.quantity)
    if quantity <= 0:
        raise ValueError("TransferOrder.quantity must be positive")
    if quantity > max_quota:
        raise QuotaExceededError(f"Transfer quantity ({quantity}) exceeds CNAM max_quota ({max_quota})")

    if public_inputs is not None:
        commitment_str = (patient_hash or "").strip()
        if not HEX32_RE.fullmatch(commitment_str) or int(commitment_str, 16) == 0:
            raise ValueError("Precomputed commitment must be a non-zero 0x-prefixed 32-byte hex string")
        commitment_hex = "0x" + commitment_str[2:].lower()
    else:
        commitment_hex, _salt = build_transfer_commitment(
            patient_hash=patient_hash,
            medication_code=order.medication.code,
            quantity=quantity,
            max_quota=max_quota,
        )

    rpc_url = os.environ.get("WEB3_RPC_URL", "http://localhost:8545")
    contract_addr_raw = os.environ.get("CONTRACT_ADDRESS", "")
    private_key = os.environ.get("AGENT_PRIVATE_KEY", "")
    if not contract_addr_raw or not private_key:
        raise RuntimeError("CONTRACT_ADDRESS and AGENT_PRIVATE_KEY must be configured in environment.")

    w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 10}))
    if not w3.is_connected():
        raise ConnectionError(f"Unable to reach blockchain RPC at {rpc_url}")

    contract_address = Web3.to_checksum_address(contract_addr_raw)
    if len(w3.eth.get_code(contract_address)) == 0:
        raise RuntimeError(f"No MedGuardTransferLedger bytecode deployed at {contract_address}")

    artifact = load_contract_artifact()
    contract = w3.eth.contract(address=contract_address, abi=artifact["abi"])
    account = w3.eth.account.from_key(private_key)

    governorate = order.to_clinic.governorate
    thread_id = order.agent_execution.thread_id
    commitment_bytes = bytes.fromhex(commitment_hex[2:])

    tx = contract.functions.anchorTransfer(
        commitment_bytes,
        governorate,
        thread_id,
        quantity,
        max_quota,
    ).build_transaction(
        {
            "from": account.address,
            "nonce": w3.eth.get_transaction_count(account.address),
            "chainId": w3.eth.chain_id,
            "gasPrice": w3.eth.gas_price,
        }
    )
    signed_tx = w3.eth.account.sign_transaction(tx, private_key=private_key)
    raw_tx_hash = w3.eth.send_raw_transaction(signed_tx.raw_transaction)
    tx_receipt = w3.eth.wait_for_transaction_receipt(raw_tx_hash, timeout=30)

    if tx_receipt["status"] != 1:
        raise RuntimeError(f"On-chain anchorTransfer reverted in tx {Web3.to_hex(raw_tx_hash)}")

    events = contract.events.TransferAnchored().process_receipt(tx_receipt)
    if not events or events[0]["args"]["zkCommitmentHash"] != commitment_bytes:
        raise RuntimeError("TransferAnchored event verification failed on transaction receipt")

    chain_id = w3.eth.chain_id
    network_name = "Foundry-Anvil-Local" if chain_id == 31337 else f"EVM-Chain-{chain_id}"
    # to_hex keeps leading zeros; .hex().lstrip("0x") also stripped them (1 hash in 16 stored truncated)
    tx_hash_hex = Web3.to_hex(tx_receipt["transactionHash"])

    # Strictly strip any medical/patient/salt fields before persisting public_inputs_json
    safe_public_inputs = {
        "governorate": governorate,
        "agent_thread_id": thread_id,
        "quantity": quantity,
        "max_quota": max_quota,
        "within_quota": True,
        "contract_address": contract_address,
    }

    with transaction.atomic():
        zk_receipt = OnChainZKReceipt.objects.create(
            agent_execution=order.agent_execution,
            zk_commitment_hash=commitment_hex,
            public_inputs_json=safe_public_inputs,
            tx_hash=tx_hash_hex,
            block_number=tx_receipt["blockNumber"],
            network_name=network_name,
            is_verified_on_chain=True,
        )
        order.status = TransferOrder.Status.ANCHORED
        order.save(update_fields=["status"])

    return zk_receipt
