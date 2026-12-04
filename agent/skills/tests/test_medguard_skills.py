from datetime import date

import pytest

from agent.skills.base import BaseAgentSkill
from agent.skills.medguard_skills import (
    DuplicatePrescriptionAnomalySkill,
    EpidemiologicalSurgeForecasterSkill,
    ZKPatientEligibilityProverSkill,
)

STEADY = [20, 22, 19, 21, 20, 18, 22, 21, 20, 19, 21, 20, 22, 19]  # 14-day baseline, mean ~20.3


def test_all_skills_share_the_base_class():
    for skill in (EpidemiologicalSurgeForecasterSkill, DuplicatePrescriptionAnomalySkill,
                  ZKPatientEligibilityProverSkill):
        assert issubclass(skill, BaseAgentSkill) and skill.skill_name == skill.__name__


@pytest.mark.parametrize("today, expected", [(21, "LOW"), (23, "MEDIUM"), (40, "CRITICAL")])
def test_surge_severity_follows_table2_thresholds(today, expected):
    r = EpidemiologicalSurgeForecasterSkill().execute(STEADY + [today], quantity_on_hand=10_000)
    assert r["severity"] == expected, r


def test_low_runway_is_critical_even_without_surge():
    r = EpidemiologicalSurgeForecasterSkill().execute(STEADY + [20], quantity_on_hand=60)
    assert r["runway_days"] < 5 and r["severity"] == "CRITICAL"


def test_flat_history_then_jump_and_short_history():
    assert EpidemiologicalSurgeForecasterSkill().execute([10] * 14 + [30], 10_000)["z_score"] == 99.0
    r = EpidemiologicalSurgeForecasterSkill().execute([10, 12], 10_000)
    assert r["insufficient_history"] is True
    with pytest.raises(ValueError):
        EpidemiologicalSurgeForecasterSkill().execute([], 10)


def test_duplicate_prescriptions_across_clinics_with_overlap():
    rx = [
        {"patient_hash": "p1", "medication_code": "MET-850", "clinic_code": "TUN-CNAM-01",
         "issued_at": date(2026, 11, 1), "valid_until": date(2026, 12, 1)},
        {"patient_hash": "p1", "medication_code": "MET-850", "clinic_code": "ARI-CNAM-01",
         "issued_at": date(2026, 11, 15), "valid_until": date(2026, 12, 15)},  # overlaps, other clinic
        {"patient_hash": "p2", "medication_code": "MET-850", "clinic_code": "TUN-CNAM-01",
         "issued_at": date(2026, 9, 1), "valid_until": date(2026, 10, 1)},
        {"patient_hash": "p2", "medication_code": "MET-850", "clinic_code": "ARI-CNAM-01",
         "issued_at": date(2026, 10, 2), "valid_until": date(2026, 11, 2)},  # renewal, no overlap
    ]
    r = DuplicatePrescriptionAnomalySkill().execute(rx)
    assert r["count"] == 1
    assert r["duplicates"][0] == {"patient_hash": "p1", "medication_code": "MET-850",
                                  "clinics": ["ARI-CNAM-01", "TUN-CNAM-01"]}


def test_zk_commitment_is_salted_verifiable_and_leaks_no_patient():
    skill, patients = ZKPatientEligibilityProverSkill(), ["hashA", "hashB"]
    a, b = skill.execute(patients, "INS-GLA", 70, 70), skill.execute(patients, "INS-GLA", 70, 70)
    assert a["commitment"] != b["commitment"]  # fresh salt each time
    assert len(a["commitment"]) == 66  # 0x + 32 bytes: fits a Solidity bytes32
    assert ZKPatientEligibilityProverSkill.verify(a["commitment"], patients, "INS-GLA", 70, 70, a["salt"])
    assert not ZKPatientEligibilityProverSkill.verify(a["commitment"], patients, "INS-GLA", 71, 70, a["salt"])
    assert "hashA" not in str(a["public_inputs"]) and a["public_inputs"]["eligible_patients"] == 2


def test_zk_refuses_quota_breach_and_empty_patients():
    with pytest.raises(ValueError, match="quota breach"):
        ZKPatientEligibilityProverSkill().execute(["h"], "INS-GLA", 120, 70)
    with pytest.raises(ValueError, match="no eligible"):
        ZKPatientEligibilityProverSkill().execute([], "INS-GLA", 10, 70)
