"""Fabrique d'événements de test : une série journalière connue -> dispensations horodatées."""
from datetime import date, datetime, timedelta, timezone

import pandas as pd

from backend.tunisovereign_core.ml.features import events_frame

START = date(2026, 11, 1)


def make_events(daily_units, clinic="TUN01", gov="Tunis", med="MED01", start=START, stock_start=10_000,
                stock_end_last=None):
    """Une dispensation par jour, à 10h UTC, avec `daily_units[i]` unités le jour i."""
    rows, stock = [], stock_start
    for i, units in enumerate(daily_units):
        if units <= 0:
            continue
        stock = max(0, stock - units)
        if stock_end_last is not None and i == len(daily_units) - 1:
            stock = stock_end_last
        ts = datetime(start.year, start.month, start.day, 10, tzinfo=timezone.utc) + timedelta(days=i)
        rows.append({"clinic_code": clinic, "governorate": gov, "medication_code": med,
                     "timestamp": ts.isoformat(), "units_dispensed": units, "stock_after": stock})
    return rows


def frame(*row_lists):
    return events_frame(pd.DataFrame([r for rows in row_lists for r in rows]))


# 14 jours d'historique : moyenne 20, écart-type 10 (au-dessus du plancher √20 ≈ 4,47)  ->  z = (x - 20) / 10
HISTORY = [10, 30] * 7
