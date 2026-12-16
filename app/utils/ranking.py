"""Display buckets for cohort comparison.

The server owns the displayed position, so the ladders can be revised without a client
release.

- Rungs are spaced by ratio: #9 -> #10 is a real step, while #109 -> #110 is not.
- Values are rounded up, away from the learner, so every claim is true: 3.4% is shown as
  "top 5%", never "top 3%".
- Nothing is shown to the bottom half of a cohort. See docs/FUTURE_PLAN.md.
"""

# "Top N%". No finer rungs near the top: next to an exact place they give away the cohort
# size. "#1, top 9%" can only mean 12 learners.
_PERCENT_RUNGS = (1, 5, 10, 25, 50)

# "Top N". 1-10 are exact places: the app renders them as "#N", so no value up to 10 may ever
# be a bucket. Past 100, only the percent is shown.
_RANK_RUNGS = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 25, 50, 100)

# Below this, no position is displayed at all.
_DISPLAY_CUTOFF_PERCENT = 50.0


def _round_up_to_rung(value: float, rungs: tuple[int, ...]) -> int | None:
    """Return the smallest rung that is >= value, or None if value exceeds every rung."""

    for rung in rungs:
        if value <= rung:
            return rung

    return None


def build_display(rank: int, cohort_size: int) -> dict[str, int | None]:
    """Bucket a raw rank into the values the app is allowed to display.

    Args:
        rank: The learner's 1-indexed competition rank within their cohort.
        cohort_size: Number of learners in the cohort.

    Returns:
        dict: `top_percent` and `top_rank`, either of which may be None. Both None
            means the app displays no position -- score and CEFR band only.
    """

    if cohort_size <= 0 or rank < 1:
        return {"top_percent": None, "top_rank": None}

    top_percent_raw = (rank / cohort_size) * 100

    if top_percent_raw > _DISPLAY_CUTOFF_PERCENT:
        return {"top_percent": None, "top_rank": None}

    return {
        "top_percent": _round_up_to_rung(top_percent_raw, _PERCENT_RUNGS),
        "top_rank": _round_up_to_rung(rank, _RANK_RUNGS),
    }
