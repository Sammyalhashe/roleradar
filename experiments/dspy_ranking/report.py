"""Score every predictions file in ~/rr-experiment/preds against the Claude and user labels."""

import argparse
import json
from pathlib import Path

from metrics import bootstrap_ci, closeness, summarize


def load_jsonl(path: Path) -> dict[str, dict]:
    return {r["id"]: r for r in map(json.loads, path.read_text().splitlines())} if path.exists() else {}


def claude_labels(data: Path) -> dict[str, dict]:
    labels: dict[str, dict] = {}
    for path in sorted((data / "labels").glob("label_*.json")):
        labels.update({x["id"]: x for x in json.loads(path.read_text())})
    return labels


def fmt(x: float | None) -> str:
    return "  - " if x is None else f"{x:.2f}"


def row(name: str, preds: dict[str, dict], refs: dict[str, dict], ids: list[str]) -> str:
    ok = [i for i in ids if i in preds and "verdict" in preds[i] and i in refs]
    errors = sum(1 for i in ids if i in preds and "verdict" not in preds[i])
    if not ok:
        return f"{name:<22} no usable predictions ({errors} errors)"
    s = summarize([preds[i] for i in ok], [refs[i] for i in ok])
    lo, hi = bootstrap_ci([closeness(preds[i], refs[i]) for i in ok])
    wp, wr = s["worth_prec_rec"]
    np_, nr = s["notskip_prec_rec"]
    return (
        f"{name:<22} n={s['n']:<3} metric {s['metric']:.3f} [{lo:.2f},{hi:.2f}]  exact {s['exact']:.2f}  rho {fmt(s['spearman'])}"
        f"  worth P/R {fmt(wp)}/{fmt(wr)}  notskip P/R {fmt(np_)}/{fmt(nr)}  err {errors}"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path.home() / "rr-experiment")
    args = parser.parse_args()
    pairs = [json.loads(x) for x in (args.data / "pairs.jsonl").read_text().splitlines()]
    split_of = {p["id"]: p["split"] for p in pairs}
    claude = claude_labels(args.data)
    user = load_jsonl(args.data / "gold_labels.jsonl")
    for path in sorted((args.data / "preds").glob("*.jsonl")):
        preds = load_jsonl(path)
        print(f"\n== {path.stem}")
        for split in ("train", "dev", "gold", "heldout"):
            ids = [i for i, s in split_of.items() if s == split]
            print(row(f"{split} vs Claude", preds, claude, ids))
        if user:
            print(row("gold vs YOU", preds, user, [i for i in user if split_of.get(i) == "gold"]))
    if user:
        ids = [i for i in user if split_of.get(i) == "gold"]
        print("\n== Claude vs YOU (how well Claude's judgment matches yours)")
        print(row("gold Claude vs you", claude, user, ids))


if __name__ == "__main__":
    main()
