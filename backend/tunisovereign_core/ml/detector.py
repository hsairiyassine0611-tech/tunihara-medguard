"""Règles du détecteur (T14) et score IsolationForest. Sans Django.

Seuils du sujet DS2 (tableau 2, Track 5) :
    z ≤ 1,8σ                 LOW       (normal, rien n'est enregistré)
    1,8σ < z ≤ 3σ            MEDIUM    (surveillance)
    z > 3σ                   CRITICAL  (pic : épidémie ou accaparement)
    runway < 5 jours         CRITICAL  (risque de rupture)
Seules les HAUSSES comptent : une baisse de consommation ne menace pas le stock.

Type d'anomalie (le principal d'abord) :
    z > 3σ et ≥ 2 cliniques du gouvernorat en hausse  -> EPIDEMIC_SURGE (l'affluence crée des doublons par hasard)
    ≥ 3 paires de dispensations identiques < 2 min    -> DUPLICATE_PRESCRIPTION (MEDIUM, CRITICAL si z > 3σ :
                                                         les doublons expliquent alors la hausse de volume)
    z > 3σ dans une seule clinique                    -> HOARDING
    runway < 5 j                                      -> STOCKOUT_RISK
    1,8σ < z ≤ 3σ                                     -> EPIDEMIC_SURGE ou HOARDING (MEDIUM)

IsolationForest (non supervisé) : il reçoit plusieurs variables à la fois et repère les jours
« isolés » du reste. Son score est enregistré dans chaque événement (positif = anormal) et sert
de second avis ; la comparaison avec le z-score est faite par T15.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

from .features import Z_CRITICAL, Z_MEDIUM

RUNWAY_CRITICAL_DAYS = 5.0
MIN_DUPLICATE_PAIRS = 3
MIN_GOV_CLINICS_FOR_SURGE = 2

LOW, MEDIUM, CRITICAL = "LOW", "MEDIUM", "CRITICAL"
SEVERITY_RANK = {LOW: 0, MEDIUM: 1, CRITICAL: 2}
NONE = "NONE"
TYPES = ("EPIDEMIC_SURGE", "HOARDING", "DUPLICATE_PRESCRIPTION", "STOCKOUT_RISK")


@dataclass(frozen=True)
class Finding:
    anomaly_type: str
    severity: str


def severity_from_z(z: float) -> str:
    """Les 3 seuils du sujet. Bornes : 1,8 est LOW, 3,0 est MEDIUM (inégalités strictes)."""
    if z > Z_CRITICAL:
        return CRITICAL
    if z > Z_MEDIUM:
        return MEDIUM
    return LOW


def runway_is_critical(runway_days) -> bool:
    return runway_days is not None and not pd.isna(runway_days) and float(runway_days) < RUNWAY_CRITICAL_DAYS


def surge_type(gov_elevated: int) -> str:
    """Plusieurs cliniques d'un même gouvernorat en hausse = épidémie ; une seule = accaparement."""
    return "EPIDEMIC_SURGE" if gov_elevated >= MIN_GOV_CLINICS_FOR_SURGE else "HOARDING"


def classify(z_score: float, runway_days, dup_pairs: int, gov_elevated: int) -> list[Finding]:
    """Toutes les anomalies d'un jour, la principale en premier. Liste vide = jour normal."""
    findings: list[Finding] = []
    z_sev = severity_from_z(z_score)
    duplicates = dup_pairs >= MIN_DUPLICATE_PAIRS
    if z_sev == CRITICAL and surge_type(gov_elevated) == "EPIDEMIC_SURGE":
        # plusieurs cliniques en hausse : épidémie, même si l'affluence crée quelques doublons par hasard
        duplicates = False
    if duplicates:
        # Les ordonnances servies deux fois expliquent la hausse de volume du jour : c'est le type principal.
        findings.append(Finding("DUPLICATE_PRESCRIPTION", CRITICAL if z_sev == CRITICAL else MEDIUM))
    if z_sev == CRITICAL and not duplicates:
        findings.append(Finding(surge_type(gov_elevated), CRITICAL))
    if runway_is_critical(runway_days):
        findings.append(Finding("STOCKOUT_RISK", CRITICAL))
    if z_sev == MEDIUM and not duplicates:
        findings.append(Finding(surge_type(gov_elevated), MEDIUM))
    return findings


def classify_row(row) -> list[Finding]:
    return classify(float(row["z_score"]), row["runway_days"], int(row["dup_pairs"]), int(row["gov_elevated"]))


def is_alert(findings: list[Finding]) -> bool:
    """Alerte = au moins une anomalie CRITICAL, ou une double prescription.

    La bande MEDIUM du z-score (1,8σ à 3σ) est une SURVEILLANCE : par construction, environ 4 % des
    jours normaux y tombent. Elle est enregistrée en base (liste de surveillance du dashboard),
    mais ne compte pas comme une détection d'anomalie dans l'évaluation T15.
    """
    return any(f.severity == CRITICAL or f.anomaly_type == "DUPLICATE_PRESCRIPTION" for f in findings)


def apply_rules(features: pd.DataFrame) -> pd.DataFrame:
    """Ajoute `pred_type` (type principal si alerte, sinon NONE), `pred_severity`, `watch_only`, `n_findings`."""
    out = features.copy()
    results = [classify_row(r) for _, r in out.iterrows()]
    alerts = [is_alert(f) for f in results]
    out["pred_type"] = [f[0].anomaly_type if a else NONE for f, a in zip(results, alerts)]
    out["pred_severity"] = [f[0].severity if f else LOW for f in results]
    out["watch_only"] = [bool(f) and not a for f, a in zip(results, alerts)]
    out["n_findings"] = [len(f) for f in results]
    return out


# ------------------------------------------------------------------ IsolationForest
IFOREST_FEATURES = ["z_score", "ratio_to_mean", "quota_ratio", "dup_pairs",
                    "runway_risk", "gov_elevated_share", "units_per_event"]


def iforest_matrix(features: pd.DataFrame) -> np.ndarray:
    df = features.copy()
    # runway_risk : 0 si ≥ 30 jours de stock, 1 si stock nul ; inconnu -> 0
    runway = df["runway_days"].astype(float)
    df["runway_risk"] = (1.0 - runway.clip(lower=0, upper=30) / 30.0).fillna(0.0)
    df["ratio_to_mean"] = np.log1p(df["ratio_to_mean"].astype(float).clip(lower=0))
    return df[IFOREST_FEATURES].astype(float).fillna(0.0).to_numpy()


class IsolationForestScorer:
    """Enveloppe d'IsolationForest : score > 0 = jour anormal (convention inverse de scikit-learn)."""

    def __init__(self, contamination: float | str = 0.01, n_estimators: int = 200, random_state: int = 42):
        self.model = IsolationForest(n_estimators=n_estimators, contamination=contamination,
                                     random_state=random_state)
        self.fitted = False

    def fit(self, features: pd.DataFrame) -> "IsolationForestScorer":
        self.model.fit(iforest_matrix(features))
        self.fitted = True
        return self

    def score(self, features: pd.DataFrame) -> np.ndarray:
        if not self.fitted or features.empty:
            return np.zeros(len(features))
        # decision_function < 0 pour un point anormal ; on inverse pour que « grand = anormal »
        return -self.model.decision_function(iforest_matrix(features))

    def predict(self, features: pd.DataFrame) -> np.ndarray:
        return self.score(features) > 0
