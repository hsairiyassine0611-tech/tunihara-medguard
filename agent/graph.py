"""Tunihara-MedGuard agent: a cyclic LangGraph StateGraph with PostgreSQL checkpointing.

intake -> mcp_context -> ml_verification -> plan_transfer -> policy_gate -+-> zk_prover -> propose_order
                                                                ^        |                         |
                                                                +-replan-+                  human_approval (interrupt)
                                     (quota exceeded: cap and re-check)       approved -> smart_contract -> finalize
                                                                              rejected -> finalize

Human gate: the agent only PROPOSES the transfer. The graph pauses on interrupt() and its state stays in
the PostgreSQL checkpoint until a national admin approves or rejects it (resume_agent), possibly hours later.

Every number (stock, quota, surplus, allocation) comes from CNAMQuotaMCP tools; the LLM only picks
among the donor candidates the tools returned and writes the explanation. Without an LLM the agent
still works with deterministic rules.

Entry points:
    run_agent(trigger, anomaly_id=None, execution_id=None) -> AgentLoopExecution   (docs/PLAN.md section 3)
    resume_agent(thread_id, approved, approver) -> AgentLoopExecution            (admin decision)
"""
import asyncio
import operator
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Annotated, TypedDict

from asgiref.sync import sync_to_async
from django.db import connection
from django.db.models import Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from psycopg.conninfo import make_conninfo
from pydantic import BaseModel, Field

from agent.llm import get_llm
from agent.mcp_client import open_mcp
from agent.skills.medguard_skills import (
    DuplicatePrescriptionAnomalySkill,
    EpidemiologicalSurgeForecasterSkill,
    ZKPatientEligibilityProverSkill,
)
from backend.tunisovereign_core.models import (
    AgentLoopExecution,
    AnomalyAndForecastEvent,
    Clinic,
    DispensationEvent,
    Medication,
    Patient,
    Prescription,
    TransferOrder,
)

MAX_REPLANS = 3
HISTORY_DAYS = 15  # 14-day baseline + today


class AgentState(TypedDict, total=False):
    thread_id: str
    trigger: str
    anomaly_id: int | None
    execution_id: int
    darja_text: str
    clinic_code: str
    governorate: str
    medication_code: str
    anomaly_severity: str
    receiver_stock: dict
    quota_policy: dict
    ml: dict
    duplicates: dict
    candidates: list
    donor_code: str
    rationale: str
    allocation: dict
    units: int
    max_quota: int
    quota_check: dict
    replans: int
    zk: dict
    transfer_order_id: int
    receipt: dict
    status: str
    explanation: str
    approval: dict
    mcp_calls: Annotated[list, operator.add]  # each node appends; LangGraph concatenates
    skills: Annotated[list, operator.add]


class DonorChoice(BaseModel):
    clinic_code: str = Field(description="Code of the chosen donor clinic, copied from the candidates")
    rationale: str = Field(description="One sentence in French explaining the choice")


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()


def _detect_medication(text: str) -> str | None:
    """Light Darja/French parsing: match the first word of a DCI name (metformine, insuline...) or a code."""
    words = _normalize(text)
    for med in Medication.objects.all():
        stem = _normalize(med.dci_name.split()[0])[:6]  # 'metfor' matches metformine / metformin
        if stem in words or med.code.lower() in words:
            return med.code
    return None


def _ledger():
    try:
        from contracts.ledger_client import anchor_transfer  # P2 (T08): anchor_transfer(order, commitment, public_inputs)
        return anchor_transfer
    except ImportError:
        return None  # shortcut: T08 not merged yet; the commitment stays in the trace, no fake tx_hash


def build_graph(mcp, llm):
    """Nodes close over the MCP session and the LLM (neither can live in the checkpointed state)."""

    async def read(name: str, uri: str):
        data = await mcp.read(uri)
        return data, {"tool": f"resource:{name}", "args": {"uri": uri}, "result": {}}

    async def call(tool: str, **args):
        data = await mcp.call(tool, **args)
        return data, {"tool": tool, "args": args, "result": data}

    async def intake(state: AgentState) -> dict:
        def load():
            if state.get("anomaly_id"):
                anomaly = AnomalyAndForecastEvent.objects.select_related("clinic", "medication").get(
                    id=state["anomaly_id"])
                execution = AgentLoopExecution.objects.create(
                    thread_id=state["thread_id"], trigger_source=state["trigger"], anomaly=anomaly,
                    final_recommendation="", confidence_score=0.0)
                return {"execution_id": execution.id, "clinic_code": anomaly.clinic.code,
                        "governorate": anomaly.clinic.governorate, "medication_code": anomaly.medication.code,
                        "anomaly_severity": anomaly.severity}
            execution = AgentLoopExecution.objects.get(id=state["execution_id"])
            intent = execution.parsed_intent_json
            update = {"darja_text": execution.darja_transcript, "clinic_code": intent.get("clinic_code")}
            medication = intent.get("medication_code") or _detect_medication(execution.darja_transcript)
            if not update["clinic_code"]:
                return {**update, "status": "NEEDS_CLINIC"}
            if not medication:
                return {**update, "status": "NEEDS_MEDICATION"}
            return {**update, "medication_code": medication,
                    "governorate": Clinic.objects.get(code=update["clinic_code"]).governorate}
        return await sync_to_async(load)()

    async def mcp_context(state: AgentState) -> dict:
        stock, t_stock = await read("clinic-stock", f"cnam://clinic/{state['clinic_code']}/stock")
        policy, t_policy = await read("quota-policy", f"cnam://governorate/{state['governorate']}/quota-policy")
        receiver = next((s for s in stock["stocks"] if s["medication_code"] == state["medication_code"]), None)
        # keep only what the agent used, so the dashboard trace stays readable
        t_stock["result"] = receiver or {"erreur": "médicament non stocké dans cette clinique"}
        t_policy["result"] = policy["alert_rules"]
        if receiver is None:
            return {"status": "MEDICATION_NOT_STOCKED", "mcp_calls": [t_stock, t_policy]}
        return {"receiver_stock": receiver, "quota_policy": policy, "mcp_calls": [t_stock, t_policy]}

    async def ml_verification(state: AgentState) -> dict:
        def load():
            since = timezone.now() - timedelta(days=HISTORY_DAYS - 1)
            per_day = dict(DispensationEvent.objects
                           .filter(clinic__code=state["clinic_code"], medication__code=state["medication_code"],
                                   timestamp__gte=since)
                           .annotate(day=TruncDate("timestamp")).values("day")
                           .annotate(total=Sum("units_dispensed")).values_list("day", "total"))
            today = timezone.localdate()
            series = [float(per_day.get(today - timedelta(days=d), 0)) for d in range(HISTORY_DAYS - 1, -1, -1)]
            prescriptions = [{"patient_hash": p.patient.cnam_id_hash, "medication_code": state["medication_code"],
                              "clinic_code": p.prescriber_clinic.code, "issued_at": p.issued_at,
                              "valid_until": p.valid_until}
                             for p in Prescription.objects.select_related("patient", "prescriber_clinic")
                             .filter(medication__code=state["medication_code"])]
            return series, prescriptions
        series, prescriptions = await sync_to_async(load)()
        ml = EpidemiologicalSurgeForecasterSkill().execute(series, state["receiver_stock"]["quantity_on_hand"])
        duplicates = DuplicatePrescriptionAnomalySkill().execute(prescriptions)
        runway = state["receiver_stock"]["runway_days"]
        needs_transfer = (state["trigger"] == AgentLoopExecution.TriggerSource.DARJA_INTENT
                          or state.get("anomaly_severity") in ("MEDIUM", "CRITICAL")
                          or ml["severity"] != "LOW"
                          or (runway is not None and runway < state["quota_policy"]["alert_rules"]["runway_critical_days"]))
        update = {"ml": ml, "duplicates": duplicates,
                  "skills": [ml["skill"], duplicates["skill"]]}
        return update if needs_transfer else {**update, "status": "NO_ACTION"}

    async def plan_transfer(state: AgentState) -> dict:
        surplus, t_surplus = await call("find_inter_clinic_surplus", medication_code=state["medication_code"],
                                        governorate=state["governorate"], exclude_clinic_code=state["clinic_code"])
        candidates = surplus["candidates"][:3]
        t_surplus["result"] = {"donneurs": surplus["count"],
                               "top_3": {c["clinic_code"]: c["available_units"] for c in candidates}}
        if not candidates:
            return {"candidates": [], "status": "NO_DONOR", "mcp_calls": [t_surplus]}
        donor, rationale = candidates[0]["clinic_code"], "Règle déterministe : donneur le plus proche avec le plus grand surplus."
        if llm is not None:
            try:
                choice = await llm.with_structured_output(DonorChoice).ainvoke(
                    f"Clinique en pénurie : {state['clinic_code']} ({state['governorate']}), médicament "
                    f"{state['medication_code']}. Candidats donneurs (données MCP, ne rien inventer) : {candidates}. "
                    "Choisis le meilleur donneur : même gouvernorat d'abord, puis le plus grand surplus.")
                if choice.clinic_code in {c["clinic_code"] for c in candidates}:  # never trust an invented code
                    donor, rationale = choice.clinic_code, choice.rationale
            except Exception as exc:  # LLM down or rate-limited: keep the deterministic choice
                rationale += f" (LLM indisponible : {type(exc).__name__})"
        allocation, t_alloc = await call("compute_transfer_allocation", medication_code=state["medication_code"],
                                         from_clinic_code=donor, to_clinic_code=state["clinic_code"])
        update = {"candidates": candidates, "donor_code": donor, "rationale": rationale, "allocation": allocation,
                  "units": allocation["recommended_units"], "max_quota": allocation["max_quota_units"],
                  "replans": 0,
                  "mcp_calls": [t_surplus, t_alloc]}
        return update if allocation["recommended_units"] > 0 else {**update, "status": "NOTHING_TO_TRANSFER"}

    async def policy_gate(state: AgentState) -> dict:
        check, t_check = await call("check_cnam_quota", units=state["units"], max_quota=state["max_quota"])
        return {"quota_check": check, "mcp_calls": [t_check]}

    def route_policy(state: AgentState) -> str:
        if state["quota_check"]["within_quota"]:
            return "zk_prover"
        return "replan" if state.get("replans", 0) < MAX_REPLANS else "finalize"

    async def replan(state: AgentState) -> dict:
        # self-correction: cap the quantity at the CNAM quota, then go back to the policy gate
        return {"units": state["max_quota"], "replans": state.get("replans", 0) + 1,
                "rationale": state["rationale"] + f" Quantité plafonnée au quota CNAM ({state['max_quota']})."}

    async def zk_prover(state: AgentState) -> dict:
        def eligible():
            today = timezone.localdate()
            hashes = set(Prescription.objects.filter(
                prescriber_clinic__code=state["clinic_code"], medication__code=state["medication_code"],
                valid_until__gte=today).values_list("patient__cnam_id_hash", flat=True))
            if not hashes:  # fallback: chronic patients of the clinic in the medication's therapeutic class
                medication = Medication.objects.get(code=state["medication_code"])
                hashes = set(Patient.objects.filter(
                    registered_clinic__code=state["clinic_code"],
                    chronic_condition=medication.therapeutic_class).values_list("cnam_id_hash", flat=True))
            return sorted(hashes)
        patients = await sync_to_async(eligible)()
        if not patients:
            return {"status": "NO_ELIGIBLE_PATIENT"}
        zk = ZKPatientEligibilityProverSkill().execute(patients, state["medication_code"],
                                                       state["units"], state["max_quota"])
        return {"zk": zk, "skills": [zk["skill"]]}

    async def propose_order(state: AgentState) -> dict:
        # its own node: on resume LangGraph re-runs only the interrupted node, so the order is created once
        def create():
            order = TransferOrder.objects.create(
                agent_execution_id=state["execution_id"],
                medication=Medication.objects.get(code=state["medication_code"]),
                from_clinic_id=_clinic_id(state["donor_code"]), to_clinic_id=_clinic_id(state["clinic_code"]),
                quantity=state["units"])
            _save_execution(state, "AWAITING_APPROVAL",
                            f"{_transfer_facts(state)} En attente de validation par l'administrateur national.")
            return order.id
        return {"transfer_order_id": await sync_to_async(create)()}

    async def human_approval(state: AgentState) -> dict:
        # pauses the graph; the checkpoint keeps the state until resume_agent() brings the admin's decision
        decision = interrupt({"transfer_order_id": state["transfer_order_id"], "units": state["units"],
                              "max_quota": state["max_quota"], "from": state["donor_code"],
                              "to": state["clinic_code"], "medication": state["medication_code"]})
        return {"approval": decision}

    def route_approval(state: AgentState) -> str:
        return "smart_contract" if state["approval"].get("approved") else "finalize"

    async def smart_contract(state: AgentState) -> dict:
        def settle():
            order = TransferOrder.objects.get(id=state["transfer_order_id"])
            order.status = TransferOrder.Status.APPROVED
            order.save(update_fields=["status"])
            anchor = _ledger()
            if anchor is None:
                return {}, "AWAITING_CHAIN"
            receipt = anchor(order, state["zk"]["commitment"], state["zk"]["public_inputs"])
            order.status = TransferOrder.Status.ANCHORED
            order.save(update_fields=["status"])
            return {"tx_hash": receipt.tx_hash, "block_number": receipt.block_number}, "ANCHORED"
        receipt, status = await sync_to_async(settle)()
        return {"receipt": receipt, "status": status}

    async def finalize(state: AgentState) -> dict:
        approval = state.get("approval") or {}
        if approval and not approval.get("approved"):
            status = "REJECTED"

            def reject():
                TransferOrder.objects.filter(id=state["transfer_order_id"]).update(status=TransferOrder.Status.REJECTED)
            await sync_to_async(reject)()
        else:
            status = state.get("status") or ("QUOTA_BLOCKED" if state.get("quota_check") else "DONE")
        if status in ("AWAITING_CHAIN", "ANCHORED"):
            facts = f"{_transfer_facts(state)} Validé par {approval.get('by', '?')}."
        elif status == "REJECTED":
            facts = f"{_transfer_facts(state)} Refusé par {approval.get('by', '?')} : aucun ancrage on-chain."
        else:
            facts = f"Aucun transfert ({status}) pour {state.get('clinic_code')} / {state.get('medication_code')}."
        explanation = facts
        if llm is not None and status in ("AWAITING_CHAIN", "ANCHORED"):
            try:
                answer = await llm.ainvoke("Résume en 2 phrases, en français, pour un auditeur CNAM, sans ajouter "
                                           f"aucun chiffre ni aucune donnée médicale : {facts}")
                explanation = answer.content.strip() or facts
            except Exception:
                pass  # keep the factual sentence

        if state.get("execution_id"):
            await sync_to_async(_save_execution)(state, status, explanation)
        return {"status": status, "explanation": explanation}

    def stop_or(next_node):
        return lambda state: "finalize" if state.get("status") else next_node

    builder = StateGraph(AgentState)
    for name, node in [("intake", intake), ("mcp_context", mcp_context), ("ml_verification", ml_verification),
                       ("plan_transfer", plan_transfer), ("policy_gate", policy_gate), ("replan", replan),
                       ("zk_prover", zk_prover), ("propose_order", propose_order),
                       ("human_approval", human_approval), ("smart_contract", smart_contract), ("finalize", finalize)]:
        builder.add_node(name, node)
    builder.add_edge(START, "intake")
    builder.add_conditional_edges("intake", stop_or("mcp_context"), ["mcp_context", "finalize"])
    builder.add_conditional_edges("mcp_context", stop_or("ml_verification"), ["ml_verification", "finalize"])
    builder.add_conditional_edges("ml_verification", stop_or("plan_transfer"), ["plan_transfer", "finalize"])
    builder.add_conditional_edges("plan_transfer", stop_or("policy_gate"), ["policy_gate", "finalize"])
    builder.add_conditional_edges("policy_gate", route_policy, ["zk_prover", "replan", "finalize"])
    builder.add_edge("replan", "policy_gate")  # the cycle
    builder.add_conditional_edges("zk_prover", stop_or("propose_order"), ["propose_order", "finalize"])
    builder.add_edge("propose_order", "human_approval")
    builder.add_conditional_edges("human_approval", route_approval, ["smart_contract", "finalize"])  # human gate
    builder.add_edge("smart_contract", "finalize")
    builder.add_edge("finalize", END)
    return builder


def _transfer_facts(state) -> str:
    return (f"Transfert de {state['units']} unités de {state['medication_code']} de {state['donor_code']} "
            f"vers {state['clinic_code']} (quota CNAM {state['max_quota']}, re-planifications : "
            f"{state.get('replans', 0)}). {state['rationale']}")


CONFIDENCE = {"ANCHORED": 0.95, "AWAITING_CHAIN": 0.9, "AWAITING_APPROVAL": 0.9, "REJECTED": 0.9, "NO_ACTION": 0.95}


def _save_execution(state, status: str, explanation: str) -> None:
    execution = AgentLoopExecution.objects.get(id=state["execution_id"])
    execution.parsed_intent_json = {**execution.parsed_intent_json, "status": status,
                                    "clinic_code": state.get("clinic_code"),
                                    "medication_code": state.get("medication_code"),
                                    "governorate": state.get("governorate"),
                                    "donor_code": state.get("donor_code"),
                                    "max_quota": state.get("max_quota"),
                                    "approved_by": (state.get("approval") or {}).get("by"),
                                    "zk_commitment": state.get("zk", {}).get("commitment")}
    execution.mcp_tools_invoked = state.get("mcp_calls", [])
    execution.skills_executed = state.get("skills", [])
    execution.final_recommendation = explanation
    execution.confidence_score = CONFIDENCE.get(status, 0.5)
    execution.save()


def _clinic_id(code: str):
    return Clinic.objects.values_list("id", flat=True).get(code=code)


def _conninfo() -> str:
    db = connection.settings_dict  # the test database during pytest
    return make_conninfo(dbname=db["NAME"], user=db["USER"], password=db["PASSWORD"],
                         host=db["HOST"], port=str(db["PORT"]))


async def arun_agent(trigger: str, anomaly_id: int | None = None, execution_id: int | None = None) -> dict:
    if (anomaly_id is None) == (execution_id is None):
        raise ValueError("give exactly one of anomaly_id or execution_id")
    if execution_id is not None:
        thread_id = await sync_to_async(
            lambda: AgentLoopExecution.objects.values_list("thread_id", flat=True).get(id=execution_id))()
    else:
        thread_id = f"anomaly-{anomaly_id}-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id}}
    async with AsyncPostgresSaver.from_conn_string(_conninfo()) as saver, open_mcp() as mcp:
        await saver.setup()  # creates the checkpoint tables once; no-op afterwards
        graph = build_graph(mcp, get_llm()).compile(checkpointer=saver)
        return await graph.ainvoke({"thread_id": thread_id, "trigger": trigger, "anomaly_id": anomaly_id,
                                    "execution_id": execution_id}, config)


async def aget_checkpoint(thread_id: str) -> dict:
    """Last saved state of a run (what LangGraph persisted in PostgreSQL)."""
    async with AsyncPostgresSaver.from_conn_string(_conninfo()) as saver:
        graph = build_graph(None, None).compile(checkpointer=saver)
        return (await graph.aget_state({"configurable": {"thread_id": thread_id}})).values


async def aresume_agent(thread_id: str, approved: bool, approver: str) -> dict:
    """Brings the admin's decision to a graph paused on human_approval (raises LookupError if none is)."""
    config = {"configurable": {"thread_id": thread_id}}
    async with AsyncPostgresSaver.from_conn_string(_conninfo()) as saver:
        await saver.setup()
        graph = build_graph(None, get_llm()).compile(checkpointer=saver)  # the remaining nodes need no MCP
        pending = (await graph.aget_state(config)).next or ()
        if approved and "smart_contract" in pending:  # approved earlier but the chain was down: retry the anchoring
            return await graph.ainvoke(None, config)
        if "human_approval" not in pending:
            raise LookupError(f"aucun transfert en attente d'approbation dans le fil {thread_id}")
        return await graph.ainvoke(Command(resume={"approved": approved, "by": approver}), config)


def resume_agent(thread_id: str, approved: bool, approver: str) -> AgentLoopExecution:
    """Synchronous wrapper used by the approve / reject API (same thread trick as run_agent)."""
    with ThreadPoolExecutor(max_workers=1) as pool:
        final = pool.submit(asyncio.run, aresume_agent(thread_id, approved, approver)).result()
    return AgentLoopExecution.objects.get(id=final["execution_id"])


def run_agent(trigger: str, anomaly_id: int | None = None, execution_id: int | None = None) -> AgentLoopExecution:
    """Synchronous entry point for Django views and the gRPC servicer.

    The agent runs its own event loop in a fresh thread: inside a Django request the current thread is
    the one sync_to_async would hand ORM calls back to, so running the loop here would deadlock.
    """
    with ThreadPoolExecutor(max_workers=1) as pool:
        final = pool.submit(asyncio.run, arun_agent(trigger, anomaly_id, execution_id)).result()
    return AgentLoopExecution.objects.get(id=final["execution_id"])
