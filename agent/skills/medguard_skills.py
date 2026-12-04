"""The 3 Track 5 skills required by the spec: domain analysis, fraud check, and ZK settlement."""
import hashlib
import hmac
import secrets
import statistics
from collections import defaultdict

from agent.skills.base import BaseAgentSkill

# Table 2 (Track 5): normal within mu +/- 1.8 sigma of the 14-day average; surge above 3 sigma or runway < 5 days.
Z_MEDIUM, Z_CRITICAL, RUNWAY_CRITICAL_DAYS, BASELINE_DAYS = 1.8, 3.0, 5, 14


class EpidemiologicalSurgeForecasterSkill(BaseAgentSkill):
    """Z-score of today's dispensation against the 14-day baseline, 24h forecast and stock runway."""

    skill_name = "EpidemiologicalSurgeForecasterSkill"

    def execute(self, daily_units: list[float], quantity_on_hand: int) -> dict:
        """daily_units: one total per day, oldest first, the last value being today."""
        if not daily_units:
            raise ValueError("daily_units is empty")
        today, history = daily_units[-1], daily_units[:-1][-BASELINE_DAYS:]
        mean = statistics.fmean(history) if history else today
        std = statistics.pstdev(history) if len(history) > 1 else 0.0
        if std > 0:
            z = (today - mean) / std
        else:
            z = 0.0 if today <= mean else 99.0  # flat history then a jump: maximal surge
        z = round(max(-99.0, min(99.0, z)), 2)
        forecast_24h = round(statistics.fmean(daily_units[-3:]), 1)  # 3-day moving average
        pace = max(forecast_24h, mean)
        runway = round(quantity_on_hand / pace, 1) if pace > 0 else None

        if z > Z_CRITICAL or (runway is not None and runway < RUNWAY_CRITICAL_DAYS):
            severity = "CRITICAL"
        elif z > Z_MEDIUM:
            severity = "MEDIUM"
        else:
            severity = "LOW"
        return {"skill": self.skill_name, "z_score": z, "baseline_mean": round(mean, 1),
                "baseline_std": round(std, 1), "forecast_24h": forecast_24h, "runway_days": runway,
                "severity": severity, "insufficient_history": len(history) < 7}


class DuplicatePrescriptionAnomalySkill(BaseAgentSkill):
    """Same patient, same medication, overlapping prescriptions from different clinics = possible abuse."""

    skill_name = "DuplicatePrescriptionAnomalySkill"

    def execute(self, prescriptions: list[dict]) -> dict:
        """prescriptions: dicts with patient_hash, medication_code, clinic_code, issued_at, valid_until (dates)."""
        by_key = defaultdict(list)
        for p in prescriptions:
            by_key[(p["patient_hash"], p["medication_code"])].append(p)
        duplicates = []
        for (patient, medication), items in by_key.items():
            items.sort(key=lambda p: p["issued_at"])
            clinics = {
                c for a, b in zip(items, items[1:])
                if b["issued_at"] <= a["valid_until"] and a["clinic_code"] != b["clinic_code"]
                for c in (a["clinic_code"], b["clinic_code"])
            }
            if clinics:
                # only the pseudonymous hash leaves the skill: never a name or a diagnosis
                duplicates.append({"patient_hash": patient, "medication_code": medication,
                                   "clinics": sorted(clinics)})
        return {"skill": self.skill_name, "count": len(duplicates), "duplicates": duplicates}


class ZKPatientEligibilityProverSkill(BaseAgentSkill):
    """Salted SHA-256 commitment proving a transfer serves eligible CNAM patients within quota.

    Public: medication, units, quota, number of eligible patients. Private (kept off-chain): the patient
    hashes and the salt. Revealing them later lets an auditor verify the commitment without any diagnosis.
    """

    skill_name = "ZKPatientEligibilityProverSkill"

    @staticmethod
    def _commit(patient_hashes, medication_code, units, max_quota, salt) -> str:
        patients_root = hashlib.sha256("|".join(sorted(patient_hashes)).encode()).hexdigest()
        witness = f"{patients_root}|{medication_code}|{units}|{max_quota}|{salt}"
        return "0x" + hashlib.sha256(witness.encode()).hexdigest()

    def execute(self, eligible_patient_hashes: list[str], medication_code: str, units: int, max_quota: int) -> dict:
        if units <= 0 or units > max_quota:
            raise ValueError(f"units must be in 1..{max_quota} (got {units}): no commitment for a quota breach")
        if not eligible_patient_hashes:
            raise ValueError("no eligible CNAM patient: nothing to prove")
        salt = secrets.token_hex(16)  # fresh per commitment: equal inputs never give equal hashes
        return {"skill": self.skill_name,
                "commitment": self._commit(eligible_patient_hashes, medication_code, units, max_quota, salt),
                "salt": salt,
                "public_inputs": {"medication_code": medication_code, "units": units, "max_quota": max_quota,
                                  "eligible_patients": len(eligible_patient_hashes), "within_quota": True}}

    @classmethod
    def verify(cls, commitment, eligible_patient_hashes, medication_code, units, max_quota, salt) -> bool:
        expected = cls._commit(eligible_patient_hashes, medication_code, units, max_quota, salt)
        return hmac.compare_digest(expected, commitment)
