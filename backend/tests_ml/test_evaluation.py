"""T15 — Banc d'évaluation : métriques, matrices et fichiers du rapport."""
import json

import pytest

from backend.tunisovereign_core.ml.evaluation import CLASSES, compute_metrics, predict_scenario, write_report
from simulator.scenario import ScenarioConfig, build_scenario


@pytest.fixture(scope="module")
def evaluated():
    cfg = ScenarioConfig(seed=11, days=70)
    pred = predict_scenario(build_scenario(cfg))
    return cfg, pred, compute_metrics(pred)


def test_metrics_structure_and_bounds(evaluated):
    _, _, m = evaluated
    assert set(m["binary"]) == {"zscore", "iforest", "rules"}
    for scores in [*m["binary"].values(), *m["per_type_rules"].values()]:
        for k in ("precision", "recall", "f1"):
            assert 0.0 <= scores[k] <= 1.0
    assert set(m["per_type_rules"]) == set(CLASSES[1:])
    assert m["evaluated_days"] == sum(sum(r) for r in m["confusion_rules"])


def test_warmup_days_are_not_evaluated(evaluated):
    _, pred, _ = evaluated
    assert not pred.loc[pred["is_warmup"] == 1, "evaluated"].any()


def test_full_detector_is_useful(evaluated):
    """Garde-fou : le détecteur complet doit rester nettement meilleur que le hasard."""
    _, _, m = evaluated
    assert m["binary"]["rules"]["f1"] >= 0.7
    assert m["binary"]["rules"]["f1"] >= m["binary"]["zscore"]["f1"]
    assert m["binary"]["rules"]["recall"] >= 0.85


def test_report_files_are_written(evaluated, tmp_path):
    cfg, _, m = evaluated
    paths = write_report(m, cfg, tmp_path, 0.01)
    names = {p.name for p in paths}
    assert {"ml_report.md", "metrics.json", "confusion_detecteur_complet.svg"} <= names
    assert json.loads((tmp_path / "metrics.json").read_text(encoding="utf-8"))["binary"]["rules"]["f1"] == \
        m["binary"]["rules"]["f1"]
    assert (tmp_path / "confusion_zscore.svg").read_text(encoding="utf-8").startswith("<svg")


def test_report_is_reproducible(evaluated):
    cfg, _, m = evaluated
    again = compute_metrics(predict_scenario(build_scenario(cfg)))
    assert again == m
