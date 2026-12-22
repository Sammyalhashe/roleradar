"""Write prompt variants for the gold pairs: the production prompt, a rubric rewrite, a taste note, and both.

Run: uv run --project backend python experiments/dspy_ranking/variants.py
"""

import argparse
import json
from pathlib import Path

from roleradar.ranking.prompt import SYSTEM_PROMPT

RUBRIC = {
    "- fit_score": (
        "- fit_score (0-100): how well the skills and experience on THIS resume line up with THIS role's "
        "actual requirements. Use the full range: 80-100 strong alignment on the core requirements, "
        "60-79 solid alignment with some gaps, 40-59 partial alignment or a pivot, below 40 little "
        "alignment. Pay and location do not change fit_score."
    ),
    "- verdict": (
        '- verdict: exactly one of "Strong Target" (fit_score 80+), "Worth Applying" (60-79), '
        '"Stretch / Pivot" (40-59), "Skip" (below 40), before the pay and location adjustment below.'
    ),
    "- Location and pay are hard constraints": (
        "- Pay and location are watchouts, not gates. Lower the verdict by one level only when the posting "
        "clearly states pay far below the baseline, or an on-site or relocation requirement that the "
        "standing context rejects. Unlisted pay or location never lowers it."
    ),
    "- Learned preferences adjust": "- Learned preferences can raise or lower fit_score and the verdict.",
}
TASTE = (
    "Taste note (the user's own words): skims roles for skills alignment first, and rates employers higher "
    "when they are well known, have a good engineering culture, pay well and lead in relevant emerging "
    "tech such as AI. Weigh employer quality positively in fit_score and the verdict.\n\n"
)


def rubric_system(system: str) -> str:
    lines = system.split("\n")
    for prefix, replacement in RUBRIC.items():
        hits = [i for i, line in enumerate(lines) if line.startswith(prefix)]
        assert len(hits) == 1, f"expected one line starting {prefix!r}, found {len(hits)}"
        lines[hits[0]] = replacement
    return "\n".join(lines)


def with_taste(user: str) -> str:
    marker = "\n### Resume text"
    assert user.count(marker) == 1
    return user.replace(marker, "\n" + TASTE.rstrip("\n") + "\n" + marker, 1)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path.home() / "rr-experiment")
    args = parser.parse_args()
    gold = [json.loads(x) for x in (args.data / "prompts.jsonl").read_text().splitlines()]
    gold = [p for p in gold if p["split"] == "gold"]
    assert all(p["system"] == SYSTEM_PROMPT for p in gold), "stored prompts differ from the current production prompt"
    out = args.data / "variants"
    out.mkdir(exist_ok=True)
    builders = {
        "V0": lambda p: (p["system"], p["user"]),
        "V1": lambda p: (rubric_system(p["system"]), p["user"]),
        "V3": lambda p: (p["system"], with_taste(p["user"])),
        "V2": lambda p: (rubric_system(p["system"]), with_taste(p["user"])),
    }
    for name, build in builders.items():
        rows = []
        for p in gold:
            system, user = build(p)
            rows.append(json.dumps({"id": p["id"], "split": p["split"], "system": system, "user": user}))
        (out / f"{name}.jsonl").write_text("\n".join(rows) + "\n")
    (out / "V1_system.txt").write_text(rubric_system(SYSTEM_PROMPT))
    print(f"wrote {len(builders)} variants x {len(gold)} gold prompts")


if __name__ == "__main__":
    main()
