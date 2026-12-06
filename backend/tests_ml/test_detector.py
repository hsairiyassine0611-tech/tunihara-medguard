"""T14 — Règles du détecteur, sans base de données."""
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from backend.tunisovereign_core.ml import detector as det
from backend.tunisovereign_core.ml.features import aggregate_daily, compute_features, count_duplicate_pairs

from .helpers import HISTORY, START, frame, make_events


def last_day(feats):
    return feats.sort_values("day").iloc[-1]


# ---------------------------------------------------------------- les 3 seuils du sujet
@pytest.mark.parametrize("z, expected", [
    (0.0, "LOW"), (1.8, "LOW"),              # ≤ 1,8σ : normal
    (1.81, "MEDIUM"), (3.0, "MEDIUM"),       # 1,8σ < z ≤ 3σ : surveillance
    (3.01, "CRITICAL"), (8.0, "CRITICAL"),   # > 3σ : critique
    (-5.0, "LOW"),                           # une baisse ne menace pas le stock
])
def test_severity_thresholds(z, expected):
    assert det.severity_from_z(z) == expected


@pytest.mark.parametrize("today, expected_z, expected", [
    (35, 1.5, "LOW"),        # 1,5σ
    (38, 1.8, "LOW"),        # exactement 1,8σ : encore LOW
    (45, 2.5, "MEDIUM"),
    (50, 3.0, "MEDIUM"),     # exactement 3σ : encore MEDIUM
    (51, 3.1, "CRITICAL"),
    (70, 5.0, "CRITICAL"),
])
def test_zscore_on_14_day_moving_average(today, expected_z, expected):
    feats = compute_features(aggregate_daily(frame(make_events(HISTORY + [today]))))
    row = last_day(feats)
    assert row["baseline_mean"] == pytest.approx(20.0)
    assert row["baseline_std"] == pytest.approx(10.0)
    assert row["z_score"] == pytest.approx(expected_z)
    findings = det.classify_row(row)
    assert (findings[0].severity if findings else "LOW") == expected


def test_baseline_excludes_the_day_itself_and_needs_7_days():
    feats = compute_features(aggregate_daily(frame(make_events([20] * 5 + [200]))))
    assert not last_day(feats)["history_ok"]          # 5 jours d'historique : pas de z-score
    assert last_day(feats)["z_score"] == 0.0
    feats = compute_features(aggregate_daily(frame(make_events([20] * 7 + [200]))))
    assert last_day(feats)["history_ok"] and last_day(feats)["baseline_mean"] == 20.0


def test_poisson_floor_avoids_huge_z_on_flat_series():
    feats = compute_features(aggregate_daily(frame(make_events([20] * 14 + [23]))))
    # écart-type réel 0 -> plancher √20 ≈ 4,47 (bruit de comptage) -> z ≈ 0,67 (et pas l'infini)
    assert last_day(feats)["z_score"] == pytest.approx(3 / 20 ** 0.5, abs=1e-3)


def test_multi_day_spike_does_not_hide_itself():
    """Référence robuste : un jour CRITICAL n'entre pas dans la moyenne des jours suivants."""
    feats = compute_features(aggregate_daily(frame(make_events(HISTORY + [70, 70, 70]))))
    tail = feats.sort_values("day").tail(3)
    assert list(tail["z_score"]) == pytest.approx([5.0, 5.0, 5.0], abs=0.5)
    assert all(det.classify_row(r)[0].severity == "CRITICAL" for _, r in tail.iterrows())


def test_weekday_rhythm_is_removed_before_the_zscore():
    """Avec ≥ 28 jours, le lundi de rattrapage (x2 ici) n'est plus une anomalie."""
    series = [40 if (START.weekday() + i) % 7 == 0 else 20 for i in range(42)]
    feats = compute_features(aggregate_daily(frame(make_events(series))))
    assert feats["weekday_index"].max() > 1.5          # l'indice du lundi a été appris
    mondays = feats[[d.weekday() == 0 for d in feats["day"]]]
    assert (mondays.loc[mondays["history_ok"], "z_score"].abs() < 1.8).all()
    # sans cette correction (moins de 28 jours de données), le même lundi serait CRITICAL
    short = compute_features(aggregate_daily(frame(make_events(series[:21]))))
    assert short["weekday_index"].eq(1.0).all()


def test_days_without_dispensation_count_as_zero():
    daily = aggregate_daily(frame(make_events([10, 0, 0, 10])))
    assert list(daily["units"]) == [10, 0, 0, 10]
    assert list(daily["stock_end"]) == [9990, 9990, 9990, 9980]   # le stock de la veille est repris


# ---------------------------------------------------------------- runway < 5 j
def test_runway_below_5_days_is_critical_stockout():
    feats = compute_features(aggregate_daily(frame(make_events(HISTORY + [20], stock_end_last=60))))
    row = last_day(feats)
    assert row["avg_14d"] == pytest.approx(290 / 14, abs=0.01)        # 14 derniers jours, J inclus
    assert row["runway_days"] == pytest.approx(60 / (290 / 14), abs=0.01)   # ≈ 2,9 jours
    assert det.classify_row(row) == [det.Finding("STOCKOUT_RISK", "CRITICAL")]


def test_runway_of_5_days_or_more_is_not_an_anomaly():
    feats = compute_features(aggregate_daily(frame(make_events(HISTORY + [20], stock_end_last=120))))
    assert det.classify_row(last_day(feats)) == []


def test_runway_unknown_when_no_consumption():
    assert not det.runway_is_critical(None)
    assert not det.runway_is_critical(float("nan"))
    assert det.runway_is_critical(4.99)
    assert not det.runway_is_critical(5.0)


# ---------------------------------------------------------------- type : épidémie / accaparement / doublon
def test_spike_in_two_clinics_of_same_governorate_is_epidemic_surge():
    a = make_events(HISTORY + [70], clinic="TUN01")
    b = make_events(HISTORY + [70], clinic="TUN02")
    feats = compute_features(aggregate_daily(frame(a, b)))
    for clinic in ("TUN01", "TUN02"):
        row = last_day(feats[feats["clinic_code"] == clinic])
        assert row["gov_elevated"] == 2
        assert det.classify_row(row)[0] == det.Finding("EPIDEMIC_SURGE", "CRITICAL")


def test_spike_in_a_single_clinic_is_hoarding():
    a = make_events(HISTORY + [70], clinic="TUN01")
    b = make_events(HISTORY + [20], clinic="TUN02")
    feats = compute_features(aggregate_daily(frame(a, b)))
    row = last_day(feats[feats["clinic_code"] == "TUN01"])
    assert det.classify_row(row)[0] == det.Finding("HOARDING", "CRITICAL")


def test_duplicate_dispensations_within_5_minutes():
    ts = pd.to_datetime(["2026-11-01T09:00:00Z", "2026-11-01T09:01:30Z", "2026-11-01T11:00:00Z",
                         "2026-11-01T11:02:00Z", "2026-11-01T11:05:00Z"], utc=True)
    group = pd.DataFrame({"timestamp": ts, "units_dispensed": [2, 2, 3, 3, 3]})
    assert count_duplicate_pairs(group) == 2      # 90 s et 120 s : doublons ; 11:05 est 3 min après : non
    group["units_dispensed"] = [2, 1, 3, 4, 3]
    assert count_duplicate_pairs(group) == 0      # quantités différentes : pas un doublon


def test_three_duplicate_pairs_give_medium_duplicate_prescription():
    assert det.classify(0.5, 30.0, 3, 0) == [det.Finding("DUPLICATE_PRESCRIPTION", "MEDIUM")]
    assert det.classify(0.5, 30.0, 2, 0) == []    # 2 paires : peut arriver par hasard


def test_medium_zscore_band_is_watch_not_alert():
    assert not det.is_alert(det.classify(2.5, 30.0, 0, 0))     # surveillance (MEDIUM), pas une alerte
    assert det.is_alert(det.classify(3.5, 30.0, 0, 0))
    assert det.is_alert(det.classify(0.0, 30.0, 3, 0))         # double prescription : alerte


def test_several_findings_main_one_first():
    findings = det.classify(4.0, 2.0, 0, 1)
    assert [f.anomaly_type for f in findings] == ["HOARDING", "STOCKOUT_RISK"]
    assert all(f.severity == "CRITICAL" for f in findings)


def test_duplicates_explain_a_volume_spike():
    """Une hausse > 3σ causée par des ordonnances servies deux fois n'est pas un accaparement."""
    findings = det.classify(4.0, 30.0, 3, 1)
    assert findings == [det.Finding("DUPLICATE_PRESCRIPTION", "CRITICAL")]
    # mais si plusieurs cliniques du gouvernorat sont en hausse, c'est une épidémie (affluence -> doublons fortuits)
    assert det.classify(4.0, 30.0, 3, 2)[0] == det.Finding("EPIDEMIC_SURGE", "CRITICAL")


# ---------------------------------------------------------------- IsolationForest
def test_isolation_forest_flags_injected_spike_and_scores_positive():
    rng = np.random.default_rng(0)
    series = [int(x) for x in rng.normal(20, 2, 60)]
    series[45] = 80
    feats = compute_features(aggregate_daily(frame(make_events(series))))
    feats = feats[feats["history_ok"]].reset_index(drop=True)
    scorer = det.IsolationForestScorer(contamination=0.05).fit(feats)
    scores = scorer.score(feats)
    spike = feats.index[feats["day"] == START + timedelta(days=45)][0]
    assert scores[spike] > 0                       # convention : > 0 = anormal
    assert scores[spike] == scores.max()


def test_unfitted_isolation_forest_scores_zero():
    feats = compute_features(aggregate_daily(frame(make_events(HISTORY))))
    assert not det.IsolationForestScorer().score(feats).any()
