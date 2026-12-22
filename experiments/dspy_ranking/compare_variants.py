"""Score each prompt variant against the user's own gold labels, averaging repeated runs."""

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

import report
from metrics import summarize


def location_neutral_ids(data: Path) -> set[str]:
    """Pairs whose job is remote or in New York: your labels ignored location, so these are unconfounded."""
    jobs = {j["id"]: j for j in json.loads((data / "jobs.json").read_text())}
    pairs = [json.loads(x) for x in (data / "pairs.jsonl").read_text().splitlines()]
    neutral = set()
    for pair in pairs:
        job = jobs[pair["job_id"]]
        place = (job["location"] or "").lower()
        if job["work_mode"] == "remote" or "new york" in place or place.endswith(", ny") or "nyc" in place:
            neutral.add(pair["id"])
    return neutral


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path.home() / "rr-experiment")
    parser.add_argument("--model", default="qwen4-fast-lite")
    args = parser.parse_args()
    user = report.load_jsonl(args.data / "gold_labels.jsonl")
    neutral = location_neutral_ids(args.data)
    print(f"{len(user)} labelled pairs, {sum(i in neutral for i in user)} are remote or NYC\n")
    runs: dict[str, list[dict]] = defaultdict(list)
    for path in sorted((args.data / "preds" / "variants").glob(f"{args.model}-*.jsonl")):
        name = path.stem.removeprefix(f"{args.model}-").rsplit("-", 1)[0]
        preds = report.load_jsonl(path)
        ids = [i for i in user if i in preds and "verdict" in preds[i]]
        if len(ids) < len(user):
            print(f"note: {path.stem} has {len(ids)}/{len(user)} usable predictions")
        s = summarize([preds[i] for i in ids], [user[i] for i in ids])
        s["bias"] = mean(preds[i]["fit_score"] - user[i]["fit_score"] for i in ids)
        s["worth_rec"] = s["worth_prec_rec"][1]
        s["notskip_rec"] = s["notskip_prec_rec"][1]
        flat = [i for i in ids if i in neutral]
        s["exact_nyc"] = mean(preds[i]["verdict"] == user[i]["verdict"] for i in flat)
        s["metric_nyc"] = summarize([preds[i] for i in flat], [user[i] for i in flat])["metric"]
        runs[name].append(s)
    print(f"{'variant':<8}{'runs':>5}{'exact':>8}{'metric':>8}{'rho':>7}{'score bias':>12}{'worth rec':>11}{'not-skip rec':>14}{'exact NYC/remote':>18}{'metric NYC/remote':>19}")
    for name in sorted(runs):
        r = runs[name]
        avg = lambda k: mean(x[k] for x in r if x[k] is not None)  # noqa: E731
        print(f"{name:<8}{len(r):>5}{avg('exact'):>8.2f}{avg('metric'):>8.3f}{avg('spearman'):>7.2f}{avg('bias'):>+12.1f}{avg('worth_rec'):>11.2f}{avg('notskip_rec'):>14.2f}{avg('exact_nyc'):>18.2f}{avg('metric_nyc'):>19.3f}")


if __name__ == "__main__":
    main()
