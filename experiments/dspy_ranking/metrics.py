"""Scoring for ranking experiments. Pure stdlib so it runs anywhere."""

import random
from statistics import mean

ORDER = {"Skip": 0, "Stretch / Pivot": 1, "Worth Applying": 2, "Strong Target": 3}
VERDICT_WEIGHT = 0.6
SCORE_WEIGHT = 0.4


def closeness(pred: dict, ref: dict) -> float:
    """0..1: verdict closeness (ordinal) blended with fit_score closeness; verdict only if a score is missing."""
    verdict = 1 - abs(ORDER[pred["verdict"]] - ORDER[ref["verdict"]]) / 3
    if pred.get("fit_score") is None or ref.get("fit_score") is None:
        return verdict
    return VERDICT_WEIGHT * verdict + SCORE_WEIGHT * (1 - abs(pred["fit_score"] - ref["fit_score"]) / 100)


def _ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def spearman(a: list[float], b: list[float]) -> float | None:
    if len(a) < 3:
        return None
    ra, rb = _ranks(a), _ranks(b)
    ma, mb = mean(ra), mean(rb)
    num = sum((x - ma) * (y - mb) for x, y in zip(ra, rb, strict=True))
    den = (sum((x - ma) ** 2 for x in ra) * sum((y - mb) ** 2 for y in rb)) ** 0.5
    return num / den if den else None


def pursue_precision_recall(preds: list[dict], refs: list[dict], min_rank: int) -> tuple[float | None, float | None]:
    """Treat verdict rank >= min_rank as 'pursue' (2 = Worth Applying+, 1 = anything but Skip)."""
    pos_pred = [ORDER[p["verdict"]] >= min_rank for p in preds]
    pos_ref = [ORDER[r["verdict"]] >= min_rank for r in refs]
    hits = sum(1 for p, r in zip(pos_pred, pos_ref, strict=True) if p and r)
    precision = hits / sum(pos_pred) if any(pos_pred) else None
    recall = hits / sum(pos_ref) if any(pos_ref) else None
    return precision, recall


def summarize(preds: list[dict], refs: list[dict]) -> dict:
    scores = [closeness(p, r) for p, r in zip(preds, refs, strict=True)]
    both = [(p["fit_score"], r["fit_score"]) for p, r in zip(preds, refs, strict=True) if p.get("fit_score") is not None and r.get("fit_score") is not None]
    return {
        "n": len(preds),
        "metric": mean(scores) if scores else None,
        "exact": mean(p["verdict"] == r["verdict"] for p, r in zip(preds, refs, strict=True)) if preds else None,
        "spearman": spearman([x for x, _ in both], [y for _, y in both]),
        "worth_prec_rec": pursue_precision_recall(preds, refs, 2),
        "notskip_prec_rec": pursue_precision_recall(preds, refs, 1),
    }


def bootstrap_ci(values: list[float], rounds: int = 2000, seed: int = 3) -> tuple[float, float]:
    rng = random.Random(seed)
    means = sorted(mean(rng.choices(values, k=len(values))) for _ in range(rounds))
    return means[int(0.025 * rounds)], means[int(0.975 * rounds)]
