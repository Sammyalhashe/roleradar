"""Label the gold pairs yourself in the terminal. Shows the resume label and the job; no AI output.

Run: python3 -I experiments/dspy_ranking/label_gold.py   (progress is saved after every answer)
"""

import argparse
import json
import random
import re
import textwrap
from pathlib import Path

VERDICTS = {"1": "Strong Target", "2": "Worth Applying", "3": "Stretch / Pivot", "4": "Skip"}
TAG = re.compile(r"<[^>]+>")
PREVIEW_CHARS = 2200


def plain(description: str) -> str:
    text = TAG.sub(" ", description or "")
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n\n", text)).strip()


def salary(job: dict) -> str:
    if job["salary_text"]:
        return job["salary_text"]
    if job["salary_min"] or job["salary_max"]:
        return f"{job['salary_min'] or '?'} - {job['salary_max'] or '?'}"
    return "not listed"


def show(job: dict, resume: dict, standing: str, baseline: int, full: bool) -> None:
    print("\n" + "=" * 78)
    print(f"RESUME: {resume['label']}   |   cash baseline ${baseline:,}")
    if standing:
        print(textwrap.fill(f"Standing context: {standing}", 78))
    print("-" * 78)
    print(f"{job['title']}  @  {job['company_name']}")
    print(f"Location: {job['location'] or 'not listed'}   Mode: {job['work_mode']}   Salary: {salary(job)}")
    body = plain(job["description"])
    print(body if full else body[:PREVIEW_CHARS] + ("\n...[d = full text]" if len(body) > PREVIEW_CHARS else ""))
    print("-" * 78)
    print("1 Strong Target  2 Worth Applying  3 Stretch / Pivot  4 Skip   (r = resume text, d = full job, s = skip, q = quit)")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path.home() / "rr-experiment")
    args = parser.parse_args()
    pairs = [json.loads(x) for x in (args.data / "pairs.jsonl").read_text().splitlines()]
    gold = [p for p in pairs if p["split"] == "gold"]
    random.Random(5).shuffle(gold)
    jobs = {j["id"]: j for j in json.loads((args.data / "jobs.json").read_text())}
    resumes = {r["id"]: r for r in json.loads((args.data / "resumes.json").read_text())}
    baseline = int(json.loads(json.loads((args.data / "user.json").read_text())[0]["settings"])["comp_baseline"])
    out = args.data / "gold_labels.jsonl"
    done = {json.loads(x)["id"] for x in out.read_text().splitlines()} if out.exists() else set()
    todo = [p for p in gold if p["id"] not in done]
    print(f"{len(done)} of {len(gold)} gold pairs labelled; {len(todo)} to go.")
    for n, pair in enumerate(todo, start=len(done) + 1):
        job, resume = jobs[pair["job_id"]], resumes[pair["resume_id"]]
        full = False
        while True:
            show(job, resume, resume["standing_context"] or "", baseline, full)
            answer = input(f"[{n}/{len(gold)}] verdict> ").strip().lower()
            if answer == "q":
                return
            if answer == "s":
                break
            if answer == "d":
                full = True
            elif answer == "r":
                print("\n" + resume["extracted_text"])
            elif answer in VERDICTS:
                raw = input("fit score 0-100 (Enter to skip)> ").strip()
                score = int(raw) if raw.isdigit() and 0 <= int(raw) <= 100 else None
                with out.open("a") as f:
                    f.write(json.dumps({"id": pair["id"], "verdict": VERDICTS[answer], "fit_score": score, "labeller": "user"}) + "\n")
                break
    print("All gold pairs labelled.")


if __name__ == "__main__":
    main()
