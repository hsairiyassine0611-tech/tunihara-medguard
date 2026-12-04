"""Variables journalières du détecteur (T14). Sans Django : entrée et sortie en pandas.

Unité d'analyse : un couple (clinique, médicament) et un jour (UTC).

Pour chaque jour J :
  baseline_mean, baseline_std   moyenne et écart-type (unités corrigées) des 14 jours PRÉCÉDENTS (J exclu, pour qu'un pic
                                 ne gonfle pas sa propre référence). Il faut au moins 7 jours d'historique.
                                 Référence robuste : un jour déjà CRITICAL (z > 3σ) est remplacé par la moyenne de
                                 l'époque dans la référence des jours suivants ; sinon un pic de 3 jours « s'efface
                                 lui-même » dès le 2e jour.
  z_score                        (unités corrigées du jour - baseline_mean) / écart-type effectif, où l'écart-type
                                 effectif ne descend jamais sous le bruit de comptage √moyenne (loi de Poisson)
  avg_14d                        moyenne mobile des 14 derniers jours, J inclus : c'est la valeur écrite dans
                                 MedicationStock.avg_daily_dispensation_14d
  runway_days                    stock en fin de journée / avg_14d (jours de stock restants)
  weekday_index                  rythme de la semaine estimé sur l'historique (lundi chargé, dimanche faible) :
                                 le z-score est calculé sur les unités corrigées (unités / indice), sinon chaque
                                 lundi déclencherait une alerte. Il faut au moins 28 jours de données, sinon 1.
  dup_pairs                      dispensations identiques (même quantité) à moins de 2 minutes d'écart
  gov_elevated                   nombre de cliniques du même gouvernorat en hausse (z > 1,8) ce jour-là
                                 pour ce médicament : distingue un pic épidémique d'un accaparement
"""
from __future__ import annotations

import numpy as np
import pandas as pd

WINDOW_DAYS = 14
MIN_HISTORY_DAYS = 7
DUPLICATE_WINDOW_SECONDS = 120
MIN_DAYS_FOR_WEEKDAY_INDEX = 28
# Plancher de l'écart-type : des comptages (boîtes dispensées) ont un bruit d'au moins √moyenne (Poisson).
# Sans ce plancher, un écart-type estimé sur 14 jours est parfois petit par hasard et le z-score s'envole.
STD_FLOOR_ABS = 1.0
Z_MEDIUM = 1.8
Z_CRITICAL = 3.0

PAIR = ["clinic_code", "medication_code"]
EVENT_COLUMNS = ["clinic_code", "governorate", "medication_code", "timestamp", "units_dispensed", "stock_after"]


def events_frame(rows) -> pd.DataFrame:
    """Normalise des événements (dicts ou DataFrame) : horodatage UTC et jour UTC."""
    df = pd.DataFrame(rows).copy()
    if "timestamp" not in df and "iso_timestamp" in df:
        df["timestamp"] = df["iso_timestamp"]
    missing = [c for c in EVENT_COLUMNS if c not in df]
    if missing:
        raise ValueError(f"colonnes manquantes : {missing}")
    df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True, format="ISO8601")
    df["day"] = df["timestamp"].dt.date
    return df[EVENT_COLUMNS + ["day"]]


def count_duplicate_pairs(group: pd.DataFrame) -> int:
    """Dispensations consécutives de même quantité à moins de 2 min : une ordonnance servie deux fois."""
    g = group.sort_values("timestamp")
    gap = g["timestamp"].diff().dt.total_seconds()
    same_units = g["units_dispensed"].eq(g["units_dispensed"].shift())
    return int(((gap <= DUPLICATE_WINDOW_SECONDS) & same_units).sum())


def aggregate_daily(events: pd.DataFrame, start_day=None, end_day=None) -> pd.DataFrame:
    """Une ligne par (clinique, médicament, jour), jours sans dispensation inclus (0 unité).

    Le stock de fin de journée est le `stock_after` de la dernière dispensation du jour ;
    un jour sans dispensation reprend le stock de la veille.
    """
    if events.empty:
        return pd.DataFrame(columns=PAIR + ["governorate", "day", "units", "n_events", "dup_pairs", "stock_end"])
    ev = events.sort_values("timestamp")
    grouped = ev.groupby(PAIR + ["day"], sort=True)
    daily = grouped.agg(
        governorate=("governorate", "first"),
        units=("units_dispensed", "sum"),
        n_events=("units_dispensed", "size"),
        stock_end=("stock_after", "last"),
    )
    daily["dup_pairs"] = grouped[["timestamp", "units_dispensed"]].apply(count_duplicate_pairs)
    daily = daily.reset_index()

    first = pd.Timestamp(start_day or daily["day"].min())
    last = pd.Timestamp(end_day or daily["day"].max())
    all_days = pd.date_range(first, last, freq="D").date
    frames = []
    for (clinic, med), part in daily.groupby(PAIR, sort=True):
        part = part.set_index("day").reindex(all_days)
        part.index.name = "day"
        part["clinic_code"], part["medication_code"] = clinic, med
        part["governorate"] = part["governorate"].ffill().bfill()
        part["stock_end"] = part["stock_end"].ffill()
        part[["units", "n_events", "dup_pairs"]] = part[["units", "n_events", "dup_pairs"]].fillna(0)
        frames.append(part.reset_index())
    out = pd.concat(frames, ignore_index=True)
    out[["units", "n_events", "dup_pairs"]] = out[["units", "n_events", "dup_pairs"]].astype(int)
    return out[PAIR + ["governorate", "day", "units", "n_events", "dup_pairs", "stock_end"]]


def effective_std(mean: float, std: float, weekday_idx: float = 1.0) -> float:
    """Écart-type utilisé dans le z-score.

    - jamais sous max(1 unité, √moyenne) : bruit de comptage minimal (loi de Poisson) ;
    - divisé par √indice du jour de semaine : un jour creux (dimanche) compte moins de dispensations,
      donc, une fois corrigé, il est relativement plus bruité.
    """
    floor = max(STD_FLOOR_ABS, float(np.sqrt(max(mean, 0.0))))
    return max(float(std), floor) / float(np.sqrt(weekday_idx))


def rolling_zscores(units_adj: np.ndarray, weekday_idx: np.ndarray):
    """Pour une série (un couple clinique/médicament, un jour par case) : moyenne, écart-type et z-score
    sur les 14 jours précédents. Les jours CRITICAL ne polluent pas la référence des jours suivants."""
    n = len(units_adj)
    mean, std, z = np.full(n, np.nan), np.full(n, np.nan), np.zeros(n)
    reference = units_adj.astype(float).copy()
    for i in range(n):
        history = reference[max(0, i - WINDOW_DAYS):i]
        if len(history) < MIN_HISTORY_DAYS:
            continue
        mean[i], std[i] = history.mean(), history.std(ddof=0)
        z[i] = (units_adj[i] - mean[i]) / effective_std(mean[i], std[i], weekday_idx[i])
        if z[i] > Z_CRITICAL:
            reference[i] = mean[i]
    return mean, std, z


def weekday_index(daily: pd.DataFrame) -> dict:
    """Poids moyen de chaque jour de semaine (1,0 = jour moyen), toutes cliniques confondues.

    Chaque série est d'abord divisée par sa propre moyenne, pour qu'un gros hôpital ne pèse pas plus
    qu'un centre de santé de base. Sans 28 jours de données, aucun ajustement (tous les poids à 1).
    """
    neutral = {w: 1.0 for w in range(7)}
    if daily.empty or daily["day"].nunique() < MIN_DAYS_FOR_WEEKDAY_INDEX:
        return neutral
    pair_mean = daily.groupby(PAIR)["units"].transform("mean")
    rel = daily["units"] / pair_mean.where(pair_mean > 0)
    weekday = pd.to_datetime(daily["day"]).dt.day_of_week
    index = rel.groupby(weekday).mean()
    if len(index) < 7 or not index.mean() > 0:
        return neutral
    index = (index / index.mean()).clip(lower=0.3, upper=3.0)
    return {int(w): float(v) for w, v in index.items()}


def compute_features(daily: pd.DataFrame, quotas: dict | None = None) -> pd.DataFrame:
    """Ajoute les variables du détecteur. `quotas` : {(clinique, médicament): quota CNAM journalier}."""
    df = daily.sort_values(PAIR + ["day"]).reset_index(drop=True).copy()
    wd_index = weekday_index(df)
    df["weekday_index"] = pd.to_datetime(df["day"]).dt.day_of_week.map(wd_index).astype(float)
    df["units_adj"] = df["units"] / df["weekday_index"]
    units = df.groupby(PAIR, sort=False)["units"]
    df["baseline_mean"], df["baseline_std"], df["z_score"] = np.nan, np.nan, 0.0
    for _, rows in df.groupby(PAIR, sort=False).groups.items():
        mean, std, z = rolling_zscores(df.loc[rows, "units_adj"].to_numpy(), df.loc[rows, "weekday_index"].to_numpy())
        df.loc[rows, "baseline_mean"], df.loc[rows, "baseline_std"], df.loc[rows, "z_score"] = mean, std, z
    df["z_score"] = df["z_score"].astype(float).round(4)
    df["history_ok"] = df["baseline_mean"].notna()
    df["avg_14d"] = units.rolling(WINDOW_DAYS, min_periods=1).mean().reset_index(level=[0, 1], drop=True)
    ratio = df["units_adj"] / df["baseline_mean"].where(df["baseline_mean"] > 0)
    df["ratio_to_mean"] = ratio.where(df["history_ok"], 1.0).fillna(1.0)

    runway = df["stock_end"] / df["avg_14d"].where(df["avg_14d"] > 0)
    df["runway_days"] = runway.where(df["stock_end"].notna())

    df["units_per_event"] = (df["units"] / df["n_events"].where(df["n_events"] > 0)).fillna(0.0)
    if quotas:
        q = pd.Series([quotas.get((c, m)) for c, m in zip(df["clinic_code"], df["medication_code"])],
                      index=df.index, dtype=float)
        df["quota_ratio"] = (df["units"] / q.where(q > 0)).fillna(0.0)
    else:
        df["quota_ratio"] = 0.0

    elevated = (df["z_score"] > Z_MEDIUM).astype(int)
    by_gov = [df["governorate"], df["medication_code"], df["day"]]
    df["gov_elevated"] = elevated.groupby(by_gov).transform("sum").astype(int)
    df["gov_clinics"] = df.groupby(by_gov)["clinic_code"].transform("nunique").astype(int)
    df["gov_elevated_share"] = df["gov_elevated"] / df["gov_clinics"]
    return df


def forecast_next_24h(units_today: float, avg_14d: float) -> float:
    """Prévision simple : moitié tendance du jour, moitié moyenne 14 j (s'adapte vite à un pic)."""
    return 0.5 * float(units_today) + 0.5 * float(avg_14d)
