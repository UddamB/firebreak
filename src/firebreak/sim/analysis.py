"""Numeric analysis, done in code so that no model has to eyeball sixty data points."""

from __future__ import annotations

import statistics

from firebreak.models import Series
from firebreak.sim.world import WINDOW_START

BASELINE_MINUTES = 15
MIN_RELATIVE_SHIFT = 0.10
SUSTAINED_POINTS = 3


def find_onset(series: Series) -> float | None:
    """First minute of a sustained departure from baseline, or None if there is none.

    A point departs when it is further from the baseline median than both four robust standard
    deviations and 10%. Three in a row are required, so a single noisy sample never counts.
    """
    base = [v for t, v in series.points if t < WINDOW_START + BASELINE_MINUTES]
    median = statistics.median(base)
    mad = statistics.median(abs(v - median) for v in base) * 1.4826
    limit = max(4 * mad, MIN_RELATIVE_SHIFT * abs(median))
    run = 0
    for i, (_, v) in enumerate(series.points):
        run = run + 1 if abs(v - median) > limit else 0
        if run == SUSTAINED_POINTS:
            return series.points[i - SUSTAINED_POINTS + 1][0]
    return None


def describe(series: Series, onset: float | None) -> str:
    unit = series.unit if series.unit == "%" else f" {series.unit}"
    now, base = f"{series.current:,.4g}{unit}", f"{series.baseline:,.4g}{unit}"
    if onset is None:
        return f"Flat at {now}; no departure from its baseline of {base}."
    ratio = series.current / series.baseline if series.baseline else float("inf")
    change = f"{ratio:.1f}× baseline" if ratio >= 2 else f"{(ratio - 1) * 100:+.0f}% vs baseline"
    return f"{now} against a baseline of {base} ({change}), departing at {minute(onset)}."


def minute(t: float) -> str:
    """Format a relative minute: T-13, T+0, T+15. T is the moment the alert fired."""
    return f"T{'-' if t < 0 else '+'}{abs(round(t))}"
