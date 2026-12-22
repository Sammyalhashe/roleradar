"""Sample (resume, job) pairs from the export and split them into train, dev and gold.

Past model verdicts are used only to stratify the sample so it is not ~65% Skip; they are never shown
to labellers.
"""

import argparse
import json
import random
from collections import defaultdict
from pathlib import Path

BUCKET_QUOTAS = {"pursue": 45, "stretch": 45, "skip": 30, "unranked": 30}
SPLIT_CYCLE = ["gold"] * 2 + ["dev"] * 3 + ["train"] * 10
RANK = {"Skip": 0, "Stretch / Pivot": 1, "Worth Applying": 2, "Strong Target": 2}
BUCKET_OF_RANK = {None: "unranked", 0: "skip", 1: "stretch", 2: "pursue"}


def prior_buckets(rankings: list[dict]) -> dict[tuple[int, int], str]:
    best: dict[tuple[int, int], int] = {}
    for r in rankings:
        key = (r["resume_id"], r["job_id"])
        best[key] = max(best.get(key, 0), RANK.get(r["verdict"], 0))
    return {key: BUCKET_OF_RANK[value] for key, value in best.items()}


def sample_resume(rng: random.Random, resume_id: int, job_ids: list[int], buckets: dict, total: int) -> list[int]:
    pools: dict[str, list[int]] = defaultdict(list)
    for job_id in job_ids:
        pools[buckets.get((resume_id, job_id), "unranked")].append(job_id)
    for pool in pools.values():
        rng.shuffle(pool)
    picked = {name: pools[name][:quota] for name, quota in BUCKET_QUOTAS.items()}
    chosen = [job_id for name in BUCKET_QUOTAS for job_id in picked[name]]
    leftovers = [job_id for name in BUCKET_QUOTAS for job_id in pools[name][BUCKET_QUOTAS[name] :]]
    rng.shuffle(leftovers)
    return chosen + leftovers[: max(0, total - len(chosen))]


def assign_splits(
    rng: random.Random, resume_id: int, job_ids: list[int], buckets: dict, only_split: str | None = None
) -> list[dict]:
    ordered: list[tuple[str, int]] = []
    for name in BUCKET_QUOTAS:
        group = [j for j in job_ids if buckets.get((resume_id, j), "unranked") == name]
        rng.shuffle(group)
        ordered += [(name, j) for j in group]
    return [
        {
            "id": f"r{resume_id}-j{job_id}",
            "resume_id": resume_id,
            "job_id": job_id,
            "split": only_split or SPLIT_CYCLE[i % len(SPLIT_CYCLE)],
            "prior_bucket": name,
        }
        for i, (name, job_id) in enumerate(ordered)
    ]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path.home() / "rr-experiment")
    parser.add_argument("--per-resume", type=int, default=150)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--only-split", help="give every pair this split name, e.g. heldout")
    args = parser.parse_args()
    rng = random.Random(args.seed)
    jobs = json.loads((args.data / "jobs.json").read_text())
    resumes = json.loads((args.data / "resumes.json").read_text())
    buckets = prior_buckets(json.loads((args.data / "rankings.json").read_text()))
    all_job_ids = [j["id"] for j in jobs]
    pairs: list[dict] = []
    for resume in resumes:
        chosen = sample_resume(rng, resume["id"], all_job_ids, buckets, args.per_resume)
        pairs += assign_splits(rng, resume["id"], chosen, buckets, args.only_split)
    (args.data / "pairs.jsonl").write_text("".join(json.dumps(p) + "\n" for p in pairs))
    by_split = defaultdict(int)
    for p in pairs:
        by_split[p["split"]] += 1
    print(dict(by_split), "total", len(pairs))
    print("gold by prior bucket:", {b: sum(1 for p in pairs if p["split"] == "gold" and p["prior_bucket"] == b) for b in BUCKET_QUOTAS})


if __name__ == "__main__":
    main()
