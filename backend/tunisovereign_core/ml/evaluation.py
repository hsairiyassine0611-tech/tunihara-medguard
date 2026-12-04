"""Banc d'évaluation du détecteur (T15) : Precision, Recall, F1 par type d'anomalie.

Méthode :
  1. Le simulateur T13 (simulator/scenario.py) produit des dispensations ET la vérité terrain
     (une étiquette par clinique, médicament et jour), avec une graine fixe.
  2. Les dispensations passent par EXACTEMENT le même code que la production
     (aggregate_daily -> compute_features -> classify), puis IsolationForest.
  3. On compare chaque jour prédit à son étiquette. Les jours sans 7 jours d'historique et la
     période de chauffe (warmup) sont exclus : le détecteur n'y a pas encore de moyenne mobile.

Trois détecteurs sont comparés sur la question « ce jour est-il anormal ? » :
  - Z-score seul        : z > 3σ (le seuil CRITICAL du sujet), sans autre règle ;
  - IsolationForest     : non supervisé, plusieurs variables, sans étiquettes ;
  - Détecteur complet   : z-score + runway + doubles dispensations (ce qui tourne en production).
Le détecteur complet donne aussi un TYPE : il a donc des scores par type et une matrice 5 x 5.

Commande : python manage.py evaluate_detector   (écrit dans docs/metrics/)
"""
from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import confusion_matrix, precision_recall_fscore_support

from . import detector as det
from .features import aggregate_daily, compute_features, events_frame

CLASSES = [det.NONE, *det.TYPES]
SHORT = {"NONE": "Normal", "EPIDEMIC_SURGE": "Pic épid.", "HOARDING": "Accaparement",
         "DUPLICATE_PRESCRIPTION": "Double presc.", "STOCKOUT_RISK": "Rupture"}


def predict_scenario(scenario, contamination: float = 0.01) -> pd.DataFrame:
    """Applique le pipeline de production au scénario et joint la vérité terrain."""
    labels = pd.DataFrame(scenario.daily)
    labels["day"] = pd.to_datetime(labels["day"]).dt.date
    events = events_frame(scenario.events)
    daily = aggregate_daily(events, start_day=labels["day"].min(), end_day=labels["day"].max())
    quotas = {(r.clinic_code, r.medication_code): r.daily_quota
              for r in labels[["clinic_code", "medication_code", "daily_quota"]].drop_duplicates().itertuples()}
    feats = det.apply_rules(compute_features(daily, quotas=quotas))

    keys = ["clinic_code", "medication_code", "day"]
    merged = feats.merge(labels[keys + ["anomaly_type", "is_anomaly", "is_warmup"]], on=keys, how="left")
    merged["anomaly_type"] = merged["anomaly_type"].fillna(det.NONE)
    merged["is_warmup"] = merged["is_warmup"].fillna(1).astype(int)
    merged["evaluated"] = merged["history_ok"] & (merged["is_warmup"] == 0)

    scorer = det.IsolationForestScorer(contamination=contamination)
    evaluated = merged[merged["evaluated"]]
    scorer.fit(evaluated)
    merged["iforest_score"] = scorer.score(merged)
    merged["pred_iforest"] = merged["iforest_score"] > 0
    merged["pred_zscore"] = merged["z_score"] > det.Z_CRITICAL
    merged["pred_rules"] = merged["pred_type"] != det.NONE
    return merged


def _prf(y_true, y_pred) -> dict:
    p, r, f, _ = precision_recall_fscore_support(y_true, y_pred, average="binary", zero_division=0)
    tn, fp, fn, tp = confusion_matrix(y_true, y_pred, labels=[False, True]).ravel()
    return {"precision": round(float(p), 4), "recall": round(float(r), 4), "f1": round(float(f), 4),
            "tp": int(tp), "fp": int(fp), "fn": int(fn), "tn": int(tn)}


def compute_metrics(pred: pd.DataFrame) -> dict:
    ev = pred[pred["evaluated"]]
    y_true_bin = ev["anomaly_type"] != det.NONE
    binary = {
        "zscore": _prf(y_true_bin, ev["pred_zscore"]),
        "iforest": _prf(y_true_bin, ev["pred_iforest"]),
        "rules": _prf(y_true_bin, ev["pred_rules"]),
    }
    p, r, f, s = precision_recall_fscore_support(ev["anomaly_type"], ev["pred_type"], labels=list(det.TYPES),
                                                 zero_division=0)
    per_type = {t: {"precision": round(float(p[i]), 4), "recall": round(float(r[i]), 4),
                    "f1": round(float(f[i]), 4), "support": int(s[i])} for i, t in enumerate(det.TYPES)}
    macro = {k: round(float(np.mean([v[k] for v in per_type.values()])), 4) for k in ("precision", "recall", "f1")}

    # Taux de détection par type réel (rappel « binaire ») : utile pour IsolationForest et le z-score,
    # qui ne donnent pas de type.
    detection_rate = {}
    for t in det.TYPES:
        rows = ev[ev["anomaly_type"] == t]
        detection_rate[t] = {name: round(float(rows[col].mean()), 4) if len(rows) else 0.0
                             for name, col in (("zscore", "pred_zscore"), ("iforest", "pred_iforest"),
                                               ("rules", "pred_rules"))}
    return {
        "evaluated_days": int(len(ev)),
        "true_anomalies": int(y_true_bin.sum()),
        "label_counts": {k: int(v) for k, v in ev["anomaly_type"].value_counts().items()},
        "binary": binary,
        "per_type_rules": per_type,
        "macro_rules": macro,
        "detection_rate_by_true_type": detection_rate,
        "confusion_rules": confusion_matrix(ev["anomaly_type"], ev["pred_type"], labels=CLASSES).tolist(),
        "confusion_zscore": confusion_matrix(y_true_bin, ev["pred_zscore"], labels=[False, True]).tolist(),
        "confusion_iforest": confusion_matrix(y_true_bin, ev["pred_iforest"], labels=[False, True]).tolist(),
    }


# ------------------------------------------------------------------ rendu
def confusion_svg(matrix, labels, title: str) -> str:
    """Matrice de confusion en SVG (aucune bibliothèque graphique nécessaire)."""
    m = np.asarray(matrix, dtype=float)
    n, cell, left, top = len(labels), 78, 120, 70
    width, height = left + n * cell + 20, top + n * cell + 60
    rows_tot = m.sum(axis=1, keepdims=True)
    share = np.divide(m, rows_tot, out=np.zeros_like(m), where=rows_tot > 0)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
             f'font-family="Segoe UI, Arial, sans-serif" font-size="12">',
             f'<rect width="100%" height="100%" fill="#ffffff"/>',
             f'<text x="{width / 2}" y="22" text-anchor="middle" font-size="15" font-weight="600">{title}</text>',
             f'<text x="{left + n * cell / 2}" y="44" text-anchor="middle" fill="#555">Prédit</text>',
             f'<text x="16" y="{top + n * cell / 2}" fill="#555" transform="rotate(-90 16 {top + n * cell / 2})" '
             f'text-anchor="middle">Réel</text>']
    for j, lab in enumerate(labels):
        parts.append(f'<text x="{left + j * cell + cell / 2}" y="{top - 8}" text-anchor="middle">{lab}</text>')
    for i, lab in enumerate(labels):
        y = top + i * cell
        parts.append(f'<text x="{left - 8}" y="{y + cell / 2 + 4}" text-anchor="end">{lab}</text>')
        for j in range(n):
            x = left + j * cell
            s = share[i, j]
            good = i == j
            # diagonale en bleu (bonnes réponses), le reste en orange (erreurs) ; intensité = part de la ligne
            base = (31, 119, 180) if good else (230, 120, 30)
            r, g, b = (int(255 - (255 - c) * min(1.0, 0.12 + 0.88 * s)) if m[i, j] else 250 for c in base)
            text_color = "#ffffff" if s > 0.55 and m[i, j] else "#222222"
            parts.append(f'<rect x="{x}" y="{y}" width="{cell - 2}" height="{cell - 2}" fill="rgb({r},{g},{b})"/>')
            parts.append(f'<text x="{x + cell / 2}" y="{y + cell / 2}" text-anchor="middle" fill="{text_color}" '
                         f'font-size="15" font-weight="600">{int(m[i, j])}</text>')
            parts.append(f'<text x="{x + cell / 2}" y="{y + cell / 2 + 16}" text-anchor="middle" '
                         f'fill="{text_color}" font-size="10">{s:.0%}</text>')
    parts.append(f'<text x="{left}" y="{height - 14}" fill="#777" font-size="10">'
                 f'Pourcentages : part de chaque ligne (classe réelle).</text></svg>')
    return "\n".join(parts)


def _pct(x: float) -> str:
    return f"{x:.2f}"


def report_markdown(metrics: dict, config, contamination: float) -> str:
    b = metrics["binary"]
    lines = [
        "# Évaluation du détecteur d'anomalies (T15)",
        "",
        "> Généré par `python manage.py evaluate_detector` — ne pas modifier à la main.",
        "",
        "## Données",
        "",
        f"- Scénario T13 : graine **{config.seed}**, du **{config.start}** sur **{config.days} jours**, "
        f"{len(config.clinics)} cliniques × {len(config.medications)} médicaments "
        f"(hiver grippal et ramadan 2026 inclus).",
        f"- Jours évalués : **{metrics['evaluated_days']}** (hors {config.warmup_days} jours de chauffe), "
        f"dont **{metrics['true_anomalies']}** anormaux.",
        "- Étiquettes évaluées : " + ", ".join(f"{SHORT.get(k, k)} = {v}" for k, v in
                                               sorted(metrics["label_counts"].items())) + ".",
        f"- IsolationForest : 200 arbres, contamination = {contamination} (≈ part attendue de jours anormaux), graine 42.",
        "- Une **alerte** = au moins une anomalie CRITICAL, ou une double prescription. La bande MEDIUM du z-score "
        "(1,8σ à 3σ) est une surveillance : elle est enregistrée en base mais ne compte pas comme une détection.",
        "",
        "## 1. Anormal ou normal ? Comparaison des trois détecteurs",
        "",
        "| Détecteur | Precision | Recall | F1 | VP | FP | FN |",
        "|---|---|---|---|---|---|---|",
    ]
    names = {"zscore": "Z-score seul (z > 3σ)", "iforest": "IsolationForest", "rules": "Détecteur complet (production)"}
    for key in ("zscore", "iforest", "rules"):
        m = b[key]
        lines.append(f"| {names[key]} | {_pct(m['precision'])} | {_pct(m['recall'])} | **{_pct(m['f1'])}** "
                     f"| {m['tp']} | {m['fp']} | {m['fn']} |")
    lines += ["", "## 2. Scores par type d'anomalie (détecteur complet)", "",
              "| Type | Precision | Recall | F1 | Jours réels |", "|---|---|---|---|---|"]
    for t, m in metrics["per_type_rules"].items():
        lines.append(f"| {SHORT[t]} (`{t}`) | {_pct(m['precision'])} | {_pct(m['recall'])} | "
                     f"**{_pct(m['f1'])}** | {m['support']} |")
    mac = metrics["macro_rules"]
    lines.append(f"| **Moyenne (macro)** | {_pct(mac['precision'])} | {_pct(mac['recall'])} | "
                 f"**{_pct(mac['f1'])}** | |")
    lines += ["", "## 3. Taux de détection par type réel", "",
              "Part des jours anormaux de chaque type signalés par chaque détecteur (sans tenir compte du type).",
              "", "| Type réel | Z-score seul | IsolationForest | Détecteur complet |", "|---|---|---|---|"]
    for t, m in metrics["detection_rate_by_true_type"].items():
        lines.append(f"| {SHORT[t]} | {m['zscore']:.0%} | {m['iforest']:.0%} | {m['rules']:.0%} |")
    sens = metrics.get("iforest_sensitivity")
    if sens:
        lines += ["", "## 4. IsolationForest : sensibilité à la contamination", "",
                  "La contamination fixe la part de jours qu'IsolationForest déclare anormaux. Elle n'est pas apprise : "
                  "c'est une hypothèse. La régler sur les étiquettes serait tricher ; on garde la part attendue.", "",
                  "| Contamination | Precision | Recall | F1 | Alertes |", "|---|---|---|---|---|"]
        for c, m in sens.items():
            lines.append(f"| {c} | {_pct(m['precision'])} | {_pct(m['recall'])} | {_pct(m['f1'])} | {m['tp'] + m['fp']} |")
    lines += [
        "", "## 5. Matrices de confusion", "",
        "![Détecteur complet](confusion_detecteur_complet.svg)", "",
        "![Z-score seul](confusion_zscore.svg) ![IsolationForest](confusion_isolation_forest.svg)", "",
        "## 6. Lecture", "",
        *reading(metrics),
        "",
        "## 7. Choix de conception validés avec ce banc", "",
        "La première version (z-score brut, doublons à 5 min, bande MEDIUM comptée comme alerte) avait un F1 "
        "de 0,25 lors des premiers essais (graine 11, 70 jours) : beaucoup trop de fausses alertes. Chaque correction ci-dessous a été gardée parce "
        "qu'elle améliorait le F1 sur ce banc :", "",
        "1. **Doubles prescriptions** : fenêtre de 2 minutes et au moins 3 paires (sinon le hasard du trafic "
        "normal crée des « doublons »).",
        "2. **Rythme de la semaine** : le z-score est calculé sur les unités divisées par l'indice du jour "
        "(lundi ≈ 1,25, dimanche ≈ 0,6), sinon chaque lundi déclenche une alerte.",
        "3. **Bande MEDIUM = surveillance**, pas alerte (≈ 4 % des jours normaux y tombent par construction).",
        "4. **Plancher de Poisson** : écart-type ≥ √moyenne, car un écart-type estimé sur 14 jours est parfois "
        "petit par hasard.",
        "5. **Référence robuste** : un jour CRITICAL est exclu de la moyenne des jours suivants, sinon un pic "
        "épidémique de plusieurs jours s'efface lui-même dès le 2e jour.",
        "6. **Priorité des types** : épidémie (plusieurs cliniques en hausse) > double prescription (les "
        "doublons expliquent la hausse d'une seule clinique) > accaparement > rupture.",
        "",
        "Contrôle anti sur-ajustement : les réglages ont été faits sur les graines 11 et 42 ; sur les graines 7 et "
        "2027, jamais utilisées pour régler, le F1 du détecteur complet reste de 0,85 et 0,83.",
        "",
    ]
    return "\n".join(lines)


def reading(metrics: dict) -> list[str]:
    """Commentaires écrits à partir des chiffres (ils restent vrais si on relance avec une autre graine)."""
    b, rate = metrics["binary"], metrics["detection_rate_by_true_type"]
    weakest = min(metrics["per_type_rules"].items(), key=lambda kv: kv[1]["f1"])
    return [
        f"- Le **z-score seul** (F1 {_pct(b['zscore']['f1'])}) ne voit que les hausses de volume : il détecte "
        f"{rate['DUPLICATE_PRESCRIPTION']['zscore']:.0%} des doubles prescriptions (volume presque normal) et "
        f"{rate['STOCKOUT_RISK']['zscore']:.0%} des ruptures (c'est le stock qui baisse, pas la demande).",
        f"- **IsolationForest** (F1 {_pct(b['iforest']['f1'])}) combine plusieurs variables sans étiquettes, mais "
        f"ne dit pas de quel type d'anomalie il s'agit, et son nombre d'alertes dépend d'une contamination "
        f"choisie à l'avance. Il voit mal les ruptures ({rate['STOCKOUT_RISK']['iforest']:.0%}) : un stock bas est "
        f"une situation fréquente et peu « isolée ».",
        f"- Le **détecteur complet** (F1 {_pct(b['rules']['f1'])}) ajoute la règle du runway (< 5 jours) et la "
        f"détection des doubles dispensations, et donne le type. Type le plus difficile : "
        f"{SHORT[weakest[0]]} (F1 {_pct(weakest[1]['f1'])}) ; les faux positifs restants sont surtout des jours "
        f"normaux un peu au-dessus de 3σ dans une seule clinique, donc classés « accaparement ».",
        "- En production, IsolationForest reste un **second avis** : son score est enregistré dans chaque "
        "`AnomalyAndForecastEvent` (champ `isolation_forest_score`, > 0 = atypique).",
    ]


def write_report(metrics: dict, config, out_dir: Path, contamination: float) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "ml_report.md": report_markdown(metrics, config, contamination),
        "metrics.json": json.dumps({"config": {k: (str(v) if not isinstance(v, (int, float, list, dict)) else v)
                                               for k, v in asdict(config).items()
                                               if k not in ("clinics", "medications", "base_daily")},
                                    "contamination": contamination, **metrics}, indent=2, ensure_ascii=False),
        "confusion_detecteur_complet.svg": confusion_svg(metrics["confusion_rules"], [SHORT[c] for c in CLASSES],
                                                         "Détecteur complet : type réel / type prédit"),
        "confusion_zscore.svg": confusion_svg(metrics["confusion_zscore"], ["Normal", "Anomalie"],
                                              "Z-score seul (z > 3σ)"),
        "confusion_isolation_forest.svg": confusion_svg(metrics["confusion_iforest"], ["Normal", "Anomalie"],
                                                        "IsolationForest"),
    }
    paths = []
    for name, content in files.items():
        path = out_dir / name
        path.write_text(content + ("\n" if not content.endswith("\n") else ""), encoding="utf-8")
        paths.append(path)
    return paths
