"""CEFR banding for production output. This file owns the rule: never derive labels elsewhere.

    A1   [0, 1.55)    A2   [1.55, 2.40)    A2+  [2.40, 2.75)    B1   [2.75, ...)

Scores are floored into a band, not rounded to the nearest one: 2.39 is A2, not A2+.

The rule belongs to the current model and will change with it, together with
docs/FRONTEND.md. This model does not predict A1+ or B1+ reliably, and the app never tells a
learner that they are below A1.

The inference container's own labels use the research banding over the full scale, and are
ignored here. The scores are never changed.
"""

# (upper bound, label); the top band is open-ended. The cuts come from the app owner's
# many-facet analysis of the study data (2026-08-11).
_FINE_BANDS = ((1.55, "A1"), (2.40, "A2"), (2.75, "A2+"))

# The same rule with A2 and A2+ merged.
_COARSE_BANDS = ((1.55, "A1"), (2.75, "A2"))

_TOP = "B1"


def _band(score: float, bands: tuple[tuple[float, str], ...]) -> str:
    for upper, name in bands:
        if float(score) < upper:
            return name
    return _TOP


def label_fine(score: float) -> str:
    """Production CEFR label including the plus level: A1, A2, A2+ or B1."""

    return _band(score, _FINE_BANDS)


def label(score: float) -> str:
    """Production CEFR label without the plus level: A1, A2 or B1."""

    return _band(score, _COARSE_BANDS)


def labels(score: float) -> dict[str, str]:
    """Both labels for one score, in the shape the API returns per dimension."""

    return {"label": label(score), "label_fine": label_fine(score)}
