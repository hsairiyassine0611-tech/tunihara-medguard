"""T13 (v2) — Scénario de dispensations multi-jours, reproductible et étiqueté.

Pourquoi ce module ?
    Le détecteur T14 calcule un z-score sur une moyenne mobile de 14 JOURS. Il lui faut donc
    plusieurs semaines d'historique par couple (clinique, médicament), et des anomalies qui
    ressemblent vraiment à leur type. Ce module produit :
      - des événements (un par dispensation, prêts à partir en gRPC) ;
      - des étiquettes journalières (clinique, médicament, jour) : la vérité terrain de T15.

Reproductibilité : mêmes (seed, start, days, cliniques, médicaments) => exactement les mêmes
données et les mêmes étiquettes. Aucune date ne dépend de l'heure de la machine.

Rythmes modélisés :
    - semaine tunisienne : lundi chargé, vendredi après-midi creux, samedi réduit, dimanche faible ;
    - journée : pic le matin (9h-11h), rebond l'après-midi, décalage vers le soir pendant le ramadan ;
    - saisons : hiver grippal (décembre à février), fort sur les médicaments respiratoires ;
      ramadan (dates réelles 2026 et 2027), où les malades chroniques font des réserves.

Anomalies injectées (jamais pendant les `warmup_days` premiers jours, qui servent d'historique) :
    - EPIDEMIC_SURGE : toutes les cliniques d'un gouvernorat, un médicament, 2 à 4 jours, x2,5 à x4 ;
    - HOARDING : une seule clinique, 1 à 3 jours, x3,5 à x6, avec de grosses quantités par dispensation ;
    - DUPLICATE_PRESCRIPTION : 3 à 5 dispensations recopiées à l'identique 20 s à 110 s plus tard ;
    - STOCKOUT_RISK : le stock tombe sous 5 jours de consommation (livraison manquée).
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone

TUNIS_TZ = timezone(timedelta(hours=1), "Africa/Tunis")   # la Tunisie n'a pas d'heure d'été

ANOMALY_TYPES = ("EPIDEMIC_SURGE", "HOARDING", "DUPLICATE_PRESCRIPTION", "STOCKOUT_RISK")
NONE = "NONE"
SEVERITY_HINT = {
    "EPIDEMIC_SURGE": "CRITICAL",
    "HOARDING": "CRITICAL",
    "STOCKOUT_RISK": "CRITICAL",
    "DUPLICATE_PRESCRIPTION": "MEDIUM",
    NONE: "LOW",
}

# Dates réelles (à un jour près selon l'observation du croissant).
RAMADAN_PERIODS = (
    (date(2026, 2, 18), date(2026, 3, 19)),
    (date(2027, 2, 8), date(2027, 3, 9)),
)
FLU_MONTHS = {12, 1, 2}
DEFAULT_START = date(2026, 1, 5)      # un lundi ; 120 jours couvrent l'hiver grippal ET le ramadan 2026
RUNWAY_CRITICAL_DAYS = 5.0            # sujet DS2, Track 5
RESTOCK_TARGET_DAYS = 30              # chaque lundi, la PCT réapprovisionne à 30 jours de consommation

# Mêmes cliniques et médicaments que la commande seed_medguard (codes réels de la base de démo).
DEFAULT_CLINICS = (
    ("TUN-CNAM-01", "Tunis"), ("TUN-HR-02", "Tunis"), ("ARI-CNAM-01", "Ariana"),
    ("SFX-HR-01", "Sfax"), ("SFX-CNAM-02", "Sfax"), ("SOU-CNAM-01", "Sousse"),
    ("KAS-HR-01", "Kasserine"), ("SBZ-CSB-01", "Sidi_Bouzid"), ("GAF-HR-01", "Gafsa"),
    ("JEN-HR-01", "Jendouba"), ("KAI-CNAM-01", "Kairouan"), ("TAT-HR-01", "Tataouine"),
)
DEFAULT_MEDICATIONS = (
    ("MET-850", "DIABETES"), ("INS-GLA", "DIABETES"), ("AML-5", "HYPERTENSION"),
    ("LOS-50", "HYPERTENSION"), ("ATO-20", "CARDIOLOGY"), ("TAM-20", "ONCOLOGY"),
    ("IMA-400", "ONCOLOGY"), ("SAL-100", "RESPIRATORY"),
)


# ---------------------------------------------------------------- rythmes
def in_ramadan(day: date) -> bool:
    return any(start <= day <= end for start, end in RAMADAN_PERIODS)


def in_flu_season(day: date) -> bool:
    return day.month in FLU_MONTHS


def weekday_factor(day: date) -> float:
    """Rythme hebdomadaire : lundi = rattrapage du week-end, dimanche = presque tout est fermé."""
    return {0: 1.20, 1: 1.05, 2: 1.05, 3: 1.05, 4: 0.90, 5: 0.75, 6: 0.55}[day.weekday()]


def season_factor(day: date, therapeutic_class: str) -> float:
    factor = 1.0
    if in_flu_season(day):
        factor *= 1.45 if therapeutic_class == "RESPIRATORY" else 1.08
    if in_ramadan(day):
        factor *= 1.15    # les patients chroniques renouvellent avant et pendant le mois
    return factor


def _hour_weight(hour: float, ramadan: bool) -> float:
    """Profil intra-journalier (même forme que time_factor() du simulateur T13 d'origine)."""
    weight = 0.65 + 0.45 * math.exp(-((hour - 10.0) ** 2) / 10.0) + 0.20 * math.exp(-((hour - 16.0) ** 2) / 8.0)
    if ramadan:
        weight *= 1.25 if 15.5 <= hour <= 22.5 else 0.65
    return weight


def _sample_time(rng: random.Random, day: date) -> datetime:
    """Tire une heure d'ouverture (7h30-19h, jusqu'à 22h pendant le ramadan), pondérée par le profil."""
    ramadan = in_ramadan(day)
    close = 22.0 if ramadan else 19.0
    while True:   # échantillonnage par rejet : simple et exact
        hour = rng.uniform(7.5, close)
        if rng.random() * 1.35 <= _hour_weight(hour, ramadan):
            break
    if day.weekday() == 4 and 12.0 <= hour <= 14.5 and rng.random() < 0.5:   # prière du vendredi
        hour = rng.uniform(14.5, close)
    seconds = int(hour * 3600)
    return datetime.combine(day, time(0), tzinfo=TUNIS_TZ) + timedelta(seconds=seconds)


def _noisy(rng: random.Random, expected: float) -> int:
    """Bruit de comptage (≈ Poisson) : écart-type = racine de l'espérance."""
    return max(0, int(round(rng.gauss(expected, math.sqrt(max(expected, 1.0))))))


# ---------------------------------------------------------------- configuration
@dataclass
class ScenarioConfig:
    seed: int = 42
    start: date = DEFAULT_START
    days: int = 120
    clinics: tuple = DEFAULT_CLINICS          # (code, gouvernorat)
    medications: tuple = DEFAULT_MEDICATIONS  # (code, classe thérapeutique)
    warmup_days: int = 21                     # historique propre pour la moyenne mobile 14 j
    surge_episodes: int = 5
    hoarding_episodes: int = 10
    duplicate_days: int = 14
    stockout_episodes: int = 10
    base_daily_range: tuple = (8.0, 40.0)     # même plage que seed_medguard
    base_daily: dict = field(default_factory=dict)   # {(clinique, médicament): moyenne/jour} imposée (--from-db)


@dataclass
class Scenario:
    config: ScenarioConfig
    events: list      # dicts : clinic_code, governorate, medication_code, units_dispensed, iso_timestamp, stock_after, ...
    daily: list       # dicts : une ligne par (clinique, médicament, jour), avec l'étiquette


def _plan_anomalies(cfg: ScenarioConfig, rng: random.Random, base: dict) -> dict:
    """Choisit où et quand injecter les anomalies. Retourne {(clinique, médicament, i_jour): (type, param)}."""
    plan: dict = {}
    first, last = cfg.warmup_days, cfg.days - 1
    if first > last:
        return plan
    meds = [m for m, _ in cfg.medications]
    by_gov: dict = {}
    for code, gov in cfg.clinics:
        by_gov.setdefault(gov, []).append(code)
    multi_clinic_govs = sorted(g for g, cs in by_gov.items() if len(cs) >= 2)

    def free(keys):
        # une anomalie par couple et par jour, et 2 jours de calme avant/après pour ne pas les mélanger
        return all((c, m, d + k) not in plan for c, m, d in keys for k in range(-2, 3))

    def place(n_episodes, make_keys, kind, param_fn):
        placed = tries = 0
        while placed < n_episodes and tries < n_episodes * 60:
            tries += 1
            keys = make_keys()
            if keys and all(first <= d <= last for _, _, d in keys) and free(keys):
                param = param_fn()
                for key in keys:
                    plan[key] = (kind, param)
                placed += 1

    if multi_clinic_govs:
        def surge_keys():
            gov, med = rng.choice(multi_clinic_govs), rng.choice(meds)
            start, length = rng.randint(first, last), rng.randint(2, 4)
            return [(c, med, start + k) for c in by_gov[gov] for k in range(length)]
        place(cfg.surge_episodes, surge_keys, "EPIDEMIC_SURGE", lambda: rng.uniform(2.5, 4.0))

    pairs = sorted(base)

    def hoarding_keys():
        clinic, med = rng.choice(pairs)
        start, length = rng.randint(first, last), rng.randint(1, 3)
        return [(clinic, med, start + k) for k in range(length)]
    place(cfg.hoarding_episodes, hoarding_keys, "HOARDING", lambda: rng.uniform(3.5, 6.0))

    def one_day_keys():
        clinic, med = rng.choice(pairs)
        return [(clinic, med, rng.randint(first, last))]
    place(cfg.duplicate_days, one_day_keys, "DUPLICATE_PRESCRIPTION", lambda: rng.randint(3, 5))
    place(cfg.stockout_episodes, one_day_keys, "STOCKOUT_RISK", lambda: rng.uniform(2.0, 4.5))
    return plan


def build_scenario(cfg: ScenarioConfig | None = None) -> Scenario:
    cfg = cfg or ScenarioConfig()
    rng = random.Random(cfg.seed)
    gov_of = dict(cfg.clinics)
    class_of = dict(cfg.medications)

    base = {}
    for clinic, _ in cfg.clinics:
        for med, _ in cfg.medications:
            imposed = cfg.base_daily.get((clinic, med))
            base[(clinic, med)] = float(imposed) if imposed else rng.uniform(*cfg.base_daily_range)

    plan = _plan_anomalies(cfg, rng, base)
    stock = {pair: int(RESTOCK_TARGET_DAYS * b) for pair, b in base.items()}
    events, daily = [], []

    for i in range(cfg.days):
        day = cfg.start + timedelta(days=i)
        for (clinic, med), b in sorted(base.items()):
            kind, param = plan.get((clinic, med, i), (NONE, None))

            # 1) Approvisionnement en début de journée
            if day.weekday() == 0 or stock[(clinic, med)] < RUNWAY_CRITICAL_DAYS * b:
                # livraison du lundi, ou livraison d'urgence après une rupture (la veille)
                stock[(clinic, med)] = max(stock[(clinic, med)], int(RESTOCK_TARGET_DAYS * b))
            if kind == "STOCKOUT_RISK":   # livraison manquée / lot retiré : il ne reste que quelques jours
                stock[(clinic, med)] = min(stock[(clinic, med)], int(param * b))
            stock_start = stock[(clinic, med)]   # stock à l'ouverture, après livraison (synchronisé en démo live)

            # 2) Demande du jour
            expected = b * weekday_factor(day) * season_factor(day, class_of[med])
            if kind in ("EPIDEMIC_SURGE", "HOARDING"):
                expected *= param
            total = _noisy(rng, expected)

            # 3) Découpage en dispensations (1 à 4 boîtes ; 6 à 12 en cas d'accaparement)
            sizes = []
            while sum(sizes) < total:
                size = rng.randint(6, 12) if kind == "HOARDING" else rng.randint(1, 4)
                sizes.append(min(size, total - sum(sizes)))
            day_events = [[_sample_time(rng, day), size] for size in sizes]

            # 4) Doubles prescriptions : la même ordonnance servie une 2e fois une à deux minutes après
            if kind == "DUPLICATE_PRESCRIPTION" and day_events:
                # avec remise : un jour calme (peu de dispensations) peut voir la même ordonnance servie 3 fois
                for original in rng.choices(day_events, k=param):
                    day_events.append([original[0] + timedelta(seconds=rng.randint(20, 110)), original[1]])

            # 5) Écriture chronologique, avec le stock après chaque dispensation (comme le serveur gRPC)
            day_events.sort(key=lambda e: e[0])
            for ts, units in day_events:
                stock[(clinic, med)] = max(0, stock[(clinic, med)] - units)
                events.append({
                    "clinic_code": clinic, "governorate": gov_of[clinic], "medication_code": med,
                    "units_dispensed": units, "iso_timestamp": ts.isoformat(),
                    "stock_after": stock[(clinic, med)], "day": day.isoformat(), "anomaly_type": kind,
                })

            stock_end = stock[(clinic, med)]
            label = kind
            if label == NONE and stock_end < RUNWAY_CRITICAL_DAYS * b:
                label = "STOCKOUT_RISK"   # rupture réelle (conséquence d'un pic ou d'un accaparement)
            daily.append({
                "clinic_code": clinic, "governorate": gov_of[clinic], "medication_code": med,
                "therapeutic_class": class_of[med], "day": day.isoformat(),
                "units": sum(u for _, u in day_events), "n_events": len(day_events),
                "stock_start": stock_start, "stock_end": stock_end, "base_daily": round(b, 3), "daily_quota": int(b * 1.5),
                "anomaly_type": label, "is_anomaly": int(label != NONE),
                "severity_hint": SEVERITY_HINT[label], "is_warmup": int(i < cfg.warmup_days),
                "ramadan": int(in_ramadan(day)), "flu_season": int(in_flu_season(day)),
            })
    return Scenario(cfg, events, daily)


def label_counts(scenario: Scenario) -> dict:
    counts: dict = {}
    for row in scenario.daily:
        counts[row["anomaly_type"]] = counts.get(row["anomaly_type"], 0) + 1
    return counts
