"""Tests for T08: salted SHA-256 commitments, fail-safe quota enforcement, and live Anvil Web3 anchoring."""
import os

import pytest
from django.core.management import call_command
from web3 import Web3

from backend.tunisovereign_core.models import (
    AgentLoopExecution,
    Clinic,
    Medication,
    OnChainZKReceipt,
    Patient,
    TransferOrder,
)
from contracts.deploy_anvil import deploy_medguard_ledger
from contracts.ledger_client import (
    QuotaExceededError,
    QuotaPolicyMissingError,
    anchor_transfer,
    build_transfer_commitment,
    verify_transfer_commitment,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def seeded_db(monkeypatch):
    monkeypatch.setenv("DEMO_USER_PASSWORD", "test-only-pass")
    monkeypatch.setenv("CNAM_ID_PEPPER", "test-pepper-do-not-expose")
    call_command("seed_medguard")


@pytest.fixture(scope="module")
def deployed_contract_address():
    rpc_url = os.environ.get("WEB3_RPC_URL", "http://localhost:8545")
    if not Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 3})).is_connected():
        pytest.skip(f"Anvil injoignable sur {rpc_url} : lancer le service anvil-blockchain pour ces tests")
    info = deploy_medguard_ledger(rpc_url=rpc_url)
    return info["contract_address"]


def _make_transfer_order(quantity: int = 40, parsed_intent: dict | None = None, mcp_tools: list | None = None):
    execution = AgentLoopExecution.objects.create(
        thread_id=f"test-thread-{os.urandom(4).hex()}",
        trigger_source=AgentLoopExecution.TriggerSource.GRPC_ANOMALY,
        parsed_intent_json=parsed_intent or {},
        mcp_tools_invoked=mcp_tools or [],
        final_recommendation="Test transfer recommendation",
        confidence_score=0.92,
    )
    return TransferOrder.objects.create(
        agent_execution=execution,
        medication=Medication.objects.get(code="INS-GLA"),
        from_clinic=Clinic.objects.get(code="SFX-HR-01"),
        to_clinic=Clinic.objects.get(code="KAS-HR-01"),
        quantity=quantity,
    )


def test_two_identical_commitments_use_random_salt_and_verify():
    patient_hash = Patient.hash_cnam_id("CNAM-998877")
    c1, salt1 = build_transfer_commitment(patient_hash, "INS-GLA", 40, 70)
    c2, salt2 = build_transfer_commitment(patient_hash, "INS-GLA", 40, 70)

    assert c1 != c2
    assert salt1 != salt2
    assert c1.startswith("0x") and len(c1) == 66
    assert len(salt1) == 64

    assert verify_transfer_commitment(c1, patient_hash, "INS-GLA", 40, 70, salt1) is True
    assert verify_transfer_commitment(c1, patient_hash, "INS-GLA", 41, 70, salt1) is False
    assert verify_transfer_commitment(c1, patient_hash, "MET-850", 40, 70, salt1) is False
    assert verify_transfer_commitment(c1, patient_hash, "INS-GLA", 40, 70, salt2) is False


def test_commitment_rejects_quota_exceeded():
    patient_hash = Patient.hash_cnam_id("CNAM-112233")
    with pytest.raises(QuotaExceededError):
        build_transfer_commitment(patient_hash, "INS-GLA", 71, 70)


def test_anchor_transfer_fails_safely_when_authoritative_quota_is_missing(
    seeded_db, deployed_contract_address, monkeypatch
):
    monkeypatch.setenv("CONTRACT_ADDRESS", deployed_contract_address)
    order = _make_transfer_order(quantity=40, parsed_intent={})
    patient_hash = Patient.hash_cnam_id("CNAM-445566")

    with pytest.raises(QuotaPolicyMissingError):
        anchor_transfer(order, patient_hash)

    assert not OnChainZKReceipt.objects.filter(agent_execution=order.agent_execution).exists()


def test_anchor_transfer_two_arg_contract_signs_real_anvil_tx_and_leaks_zero_medical_data(
    seeded_db, deployed_contract_address, monkeypatch
):
    monkeypatch.setenv("CONTRACT_ADDRESS", deployed_contract_address)
    order = _make_transfer_order(quantity=40, parsed_intent={"max_quota": 70})
    raw_cnam = "CNAM-SECRET-77777"
    patient_hash = Patient.hash_cnam_id(raw_cnam)

    receipt = anchor_transfer(order, patient_hash)
    order.refresh_from_db()

    assert isinstance(receipt, OnChainZKReceipt)
    assert receipt.is_verified_on_chain is True
    assert receipt.block_number >= 1
    assert order.status == TransferOrder.Status.ANCHORED

    # Verify real transaction exists on Anvil EVM and contains zero medical cleartext
    w3 = Web3(Web3.HTTPProvider(os.environ.get("WEB3_RPC_URL", "http://localhost:8545")))
    chain_receipt = w3.eth.get_transaction_receipt(receipt.tx_hash)
    chain_tx = w3.eth.get_transaction(receipt.tx_hash)
    assert chain_receipt["status"] == 1
    assert chain_receipt["blockNumber"] == receipt.block_number
    assert len(chain_receipt["logs"]) == 1

    # Strict privacy checks on public_inputs_json AND raw blockchain calldata
    pub_str = str(receipt.public_inputs_json)
    calldata_hex = chain_tx["input"].hex().lower()
    for forbidden in (raw_cnam, patient_hash, "INS-GLA", "Insuline", "DIABETES", "Diabète", "salt"):
        assert forbidden.lower() not in pub_str.lower()
        assert forbidden.encode("utf-8").hex().lower() not in calldata_hex


def test_anchor_transfer_supports_p4_agent_precomputed_commitment_and_strips_medical_fields(
    seeded_db, deployed_contract_address, monkeypatch
):
    monkeypatch.setenv("CONTRACT_ADDRESS", deployed_contract_address)
    order = _make_transfer_order(quantity=50)
    patient_hash = Patient.hash_cnam_id("CNAM-P4-AGENT-01")
    commitment, _salt = build_transfer_commitment(patient_hash, "INS-GLA", 50, 70)

    # Simulate P4's PR #3 call: anchor_transfer(order, commitment, public_inputs_with_med_code)
    p4_public_inputs = {
        "medication_code": "INS-GLA",
        "units": 50,
        "max_quota": 70,
        "eligible_patients": 3,
        "within_quota": True,
    }
    receipt = anchor_transfer(order, commitment, p4_public_inputs)
    assert receipt.zk_commitment_hash == commitment
    assert receipt.is_verified_on_chain is True
    assert "medication_code" not in receipt.public_inputs_json
    assert "INS-GLA" not in str(receipt.public_inputs_json)


def test_anchor_transfer_rejects_quota_breach_and_duplicate_commitment_on_chain(
    seeded_db, deployed_contract_address, monkeypatch
):
    monkeypatch.setenv("CONTRACT_ADDRESS", deployed_contract_address)
    patient_hash = Patient.hash_cnam_id("CNAM-DUP-01")
    commitment, _ = build_transfer_commitment(patient_hash, "INS-GLA", 30, 70)

    order1 = _make_transfer_order(quantity=30)
    anchor_transfer(order1, commitment, {"units": 30, "max_quota": 70})

    # Replaying the exact same commitment on-chain must fail and not persist a second receipt
    order2 = _make_transfer_order(quantity=30)
    with pytest.raises(Exception):
        anchor_transfer(order2, commitment, {"units": 30, "max_quota": 70})
    assert not OnChainZKReceipt.objects.filter(agent_execution=order2.agent_execution).exists()

    # Quota exceeded must raise QuotaExceededError before/at settlement
    order3 = _make_transfer_order(quantity=80, parsed_intent={"max_quota": 70})
    with pytest.raises(QuotaExceededError):
        anchor_transfer(order3, patient_hash)
