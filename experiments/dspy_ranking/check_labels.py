"""Validate the Claude labels and measure their own noise (pass 1 vs the independent gold second pass)."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from metrics import ORDER, closeness, spearman


def load(data: Path, prefix: str) -> dict[str, dict]:
    labels: dict[str, dict] = {}
    for path in sorted((data / "labels").glob(f"{prefix}*.json")):
        for item in json.loads(path.read_text()):
            assert item["id"] not in labels, f"duplicate label {item['id']} in {path.name}"
            assert item["verdict"] in ORDER, f"bad verdict in {path.name}: {item['verdict']}"
            assert isinstance(item["fit_score"], int) and 0 <= item["fit_score"] <= 100, f"bad score in {path.name}"
            labels[item["id"]] = item
    return labels


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path.home() / "rr-experiment")
    args = parser.parse_args()
    pairs = [json.loads(x) for x in (args.data / "pairs.jsonl").read_text().splitlines()]
    first, second = load(args.data, "label_"), load(args.data, "gold2_")
    missing = [p["id"] for p in pairs if p["id"] not in first]
    extra = set(first) - {p["id"] for p in pairs}
    print(f"pairs {len(pairs)}, labelled {len(first)}, missing {len(missing)}, unknown ids {len(extra)}")
    by_split = defaultdict(Counter)
    for p in pairs:
        if p["id"] in first:
            by_split[p["split"]][first[p["id"]]["verdict"]] += 1
    for split, counts in by_split.items():
        print(f"  {split}: {dict(counts)}")
    gold = [p["id"] for p in pairs if p["split"] == "gold" and p["id"] in first and p["id"] in second]
    if gold:
        a, b = [first[i] for i in gold], [second[i] for i in gold]
        print(f"Claude self-agreement on gold ({len(gold)} pairs, two independent passes):")
        print(f"  exact verdict {sum(x['verdict'] == y['verdict'] for x, y in zip(a, b)) / len(gold):.2f}")
        print(f"  within one verdict {sum(abs(ORDER[x['verdict']] - ORDER[y['verdict']]) <= 1 for x, y in zip(a, b)) / len(gold):.2f}")
        print(f"  mean closeness {sum(closeness(x, y) for x, y in zip(a, b)) / len(gold):.3f}")
        print(f"  score spearman {spearman([x['fit_score'] for x in a], [y['fit_score'] for y in b])}")
    odd = [i for i, x in first.items() if (x["verdict"] == "Skip" and x["fit_score"] >= 75) or (x["verdict"] == "Strong Target" and x["fit_score"] < 70)]
    print(f"verdict/score inconsistencies: {len(odd)} {odd[:5]}")


if __name__ == "__main__":
    main()
