"""T13 — Le scénario du simulateur est reproductible, réaliste et correctement étiqueté."""
from collections import Counter
from datetime import date, datetime

import pytest

from simulator import scenario as sc
from simulator.realistic_simulator import build_dataset

SMALL = dict(days=60, warmup_days=21)


@pytest.fixture(scope="module")
def scenario():
    return sc.build_scenario(sc.ScenarioConfig(seed=7, **SMALL))


def test_same_seed_same_data_and_labels():
    a = sc.build_scenario(sc.ScenarioConfig(seed=7, **SMALL))
    b = sc.build_scenario(sc.ScenarioConfig(seed=7, **SMALL))
    assert a.events == b.events and a.daily == b.daily


def test_other_seed_other_data():
    a = sc.build_scenario(sc.ScenarioConfig(seed=7, **SMALL))
    b = sc.build_scenario(sc.ScenarioConfig(seed=8, **SMALL))
    assert a.events != b.events


def test_event_mode_is_now_reproducible_too():
    """Bug corrigé : le mode « events » partait de datetime.now()."""
    args = dict(clinics=["A"], meds=["M"], count=50, anomaly_rate=0.2, bad=0, seed=3)
    assert build_dataset(**args) == build_dataset(**args)


def test_all_four_anomaly_types_are_injected_after_warmup(scenario):
    counts = Counter(r["anomaly_type"] for r in scenario.daily)
    for kind in sc.ANOMALY_TYPES:
        assert counts[kind] > 0, kind
    assert all(r["anomaly_type"] == "NONE" for r in scenario.daily if r["is_warmup"])


def test_epidemic_surge_hits_every_clinic_of_the_governorate(scenario):
    surge = [r for r in scenario.daily if r["anomaly_type"] == "EPIDEMIC_SURGE"]
    by_day_med_gov = Counter((r["day"], r["medication_code"], r["governorate"]) for r in surge)
    clinics_per_gov = Counter(gov for _, gov in sc.DEFAULT_CLINICS)
    for (_, _, gov), n in by_day_med_gov.items():
        assert n == clinics_per_gov[gov] >= 2


def test_daily_labels_match_events(scenario):
    totals = Counter()
    for e in scenario.events:
        totals[(e["clinic_code"], e["medication_code"], e["day"])] += e["units_dispensed"]
    for r in scenario.daily:
        assert totals[(r["clinic_code"], r["medication_code"], r["day"])] == r["units"]


def test_stockout_label_means_less_than_5_days_of_stock(scenario):
    for r in scenario.daily:
        if r["anomaly_type"] == "STOCKOUT_RISK":
            assert r["stock_end"] < sc.RUNWAY_CRITICAL_DAYS * r["base_daily"]


def test_duplicates_are_identical_dispensations_minutes_apart(scenario):
    dup_days = {(r["clinic_code"], r["medication_code"], r["day"]) for r in scenario.daily
                if r["anomaly_type"] == "DUPLICATE_PRESCRIPTION"}
    key = sorted(dup_days)[0]
    evs = sorted((datetime.fromisoformat(e["iso_timestamp"]), e["units_dispensed"]) for e in scenario.events
                 if (e["clinic_code"], e["medication_code"], e["day"]) == key)
    close_pairs = sum(1 for (t1, u1), (t2, u2) in zip(evs, evs[1:]) if u1 == u2 and (t2 - t1).total_seconds() <= 120)
    assert close_pairs >= 3


def test_weekly_rhythm_sunday_below_monday(scenario):
    by_weekday = Counter()
    for r in scenario.daily:
        if r["anomaly_type"] == "NONE":
            by_weekday[date.fromisoformat(r["day"]).weekday()] += r["units"]
    assert by_weekday[6] < 0.7 * by_weekday[0]


def test_calendar_ramadan_and_flu_season():
    assert sc.in_ramadan(date(2026, 3, 1)) and not sc.in_ramadan(date(2026, 4, 1))
    assert sc.in_flu_season(date(2026, 1, 15)) and not sc.in_flu_season(date(2026, 6, 15))
    assert sc.season_factor(date(2026, 1, 15), "RESPIRATORY") > sc.season_factor(date(2026, 6, 15), "RESPIRATORY")


def test_ramadan_shifts_dispensations_to_the_evening():
    cfg = sc.ScenarioConfig(seed=1, start=date(2026, 2, 20), days=14, warmup_days=14)
    hours = [datetime.fromisoformat(e["iso_timestamp"]).hour for e in sc.build_scenario(cfg).events]
    assert max(hours) >= 19                          # ouvert le soir pendant le ramadan
    normal = sc.build_scenario(sc.ScenarioConfig(seed=1, start=date(2026, 5, 4), days=14, warmup_days=14))
    assert max(datetime.fromisoformat(e["iso_timestamp"]).hour for e in normal.events) < 19


def test_stock_start_matches_the_day_events(scenario):
    """stock d'ouverture - dispensations du jour = stock de fermeture (base de la synchronisation en démo live)."""
    for r in scenario.daily:
        assert r["stock_end"] == max(0, r["stock_start"] - r["units"])


def test_live_demo_streams_one_day_at_a_time_after_stock_sync(scenario):
    from types import SimpleNamespace

    from simulator.realistic_simulator import stream_day_by_day

    log = []

    def fake_sync(rows):
        log.append(("sync", rows[0]["day"], len(rows)))

    def fake_send(rows, target, bad=0):
        log.append(("send", rows[0]["day"], len(rows), bad))
        return SimpleNamespace(accepted_count=len(rows), rejected_count=0, anomaly_triggered=False,
                               agent_thread_id="", message="")

    acks = stream_day_by_day(scenario, "x", bad=2, send_fn=fake_send, sync_fn=fake_sync)
    days = sorted({r["day"] for r in scenario.daily})
    assert [d for d, _ in acks] == days
    assert sum(a.accepted_count for _, a in acks) == len(scenario.events)
    # chaque jour : synchronisation du stock puis envoi ; signatures fausses seulement dans le 1er flux
    assert [e[0] for e in log] == ["sync", "send"] * len(days)
    assert [e[3] for e in log if e[0] == "send"] == [2] + [0] * (len(days) - 1)
    assert all(e[2] == len(sc.DEFAULT_CLINICS) * len(sc.DEFAULT_MEDICATIONS) for e in log if e[0] == "sync")
