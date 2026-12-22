"""Render labelling batches and an eval prompt file using RoleRadar's own prompt builders.

Run with: uv run --project backend python experiments/dspy_ranking/render_prompts.py
"""

import argparse
import json
import random
from pathlib import Path

from roleradar.models import Job, Resume
from roleradar.ranking.prompt import SYSTEM_PROMPT, build_user_prompt

JOB_MARKER = "\n## Job\n"
BATCH_SIZE = 25
LABEL_INSTRUCTIONS = """\
# Labelling task

You are the ranking model described in the system prompt below. Score each job in this file
independently against the one resume given, exactly as the system prompt says.

Output: write a JSON array to the output path you were given, one object per job:
{{"id": "<pair id>", "fit_score": <integer 0-100>, "verdict": "<one of the four verdicts>"}}
Only these three fields. No other text in the file. Do not read any other file for context.

# System prompt

{system}

# Resume and standing context (the same for every job below)

{resume_block}
"""


def load_models(data: Path) -> tuple[dict[int, Resume], dict[int, Job], int]:
    resumes = {
        r["id"]: Resume(
            label=r["label"],
            track_tags=json.loads(r["track_tags"] or "[]"),
            standing_context=r["standing_context"] or "",
            learned_preferences=r["learned_preferences"] or "",
            extracted_text=r["extracted_text"],
        )
        for r in json.loads((data / "resumes.json").read_text())
    }
    jobs = {
        j["id"]: Job(**{k: j[k] for k in j if k not in ("id", "work_mode")}, work_mode=j["work_mode"] or "unknown")
        for j in json.loads((data / "jobs.json").read_text())
    }
    settings = json.loads(json.loads((data / "user.json").read_text())[0]["settings"])
    return resumes, jobs, int(settings["comp_baseline"])


def split_prompt(resume: Resume, job: Job, baseline: int) -> tuple[str, str]:
    full = build_user_prompt(resume, job, baseline)
    head, marker, tail = full.partition(JOB_MARKER)
    assert marker, "user prompt no longer contains the job marker"
    resume_block, job_block = head, marker.lstrip("\n") + tail
    assert resume_block + "\n" + job_block == full, "split must be lossless"
    return resume_block, job_block


def write_batches(
    data: Path, pairs: list[dict], resumes, jobs, baseline: int, rng: random.Random, batch_size: int = BATCH_SIZE
) -> int:
    batches_dir = data / "batches"
    batches_dir.mkdir(exist_ok=True)
    count = 0

    def emit(name: str, resume_id: int, items: list[dict]) -> None:
        nonlocal count
        resume_block = split_prompt(resumes[resume_id], jobs[items[0]["job_id"]], baseline)[0]
        body = LABEL_INSTRUCTIONS.format(system=SYSTEM_PROMPT, resume_block=resume_block)
        for item in items:
            job_block = split_prompt(resumes[resume_id], jobs[item["job_id"]], baseline)[1]
            body += f"\n\n=== PAIR {item['id']} ===\n{job_block}"
        (batches_dir / f"{name}.md").write_text(body)
        count += 1

    for resume_id in resumes:
        mine = [p for p in pairs if p["resume_id"] == resume_id]
        rng.shuffle(mine)
        for i in range(0, len(mine), batch_size):
            emit(f"label_r{resume_id}_{i // batch_size:02d}", resume_id, mine[i : i + batch_size])
        gold = [p for p in mine if p["split"] == "gold"]
        rng.shuffle(gold)
        if gold:
            emit(f"gold2_r{resume_id}", resume_id, gold)
    return count


def write_eval_prompts(data: Path, pairs: list[dict], resumes, jobs, baseline: int) -> None:
    lines = []
    for p in pairs:
        lines.append(
            json.dumps(
                {
                    "id": p["id"],
                    "split": p["split"],
                    "system": SYSTEM_PROMPT,
                    "user": build_user_prompt(resumes[p["resume_id"]], jobs[p["job_id"]], baseline),
                }
            )
        )
    (data / "prompts.jsonl").write_text("\n".join(lines) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path.home() / "rr-experiment")
    parser.add_argument("--batch-size", type=int, default=BATCH_SIZE)
    args = parser.parse_args()
    pairs = [json.loads(line) for line in (args.data / "pairs.jsonl").read_text().splitlines()]
    resumes, jobs, baseline = load_models(args.data)
    batches = write_batches(args.data, pairs, resumes, jobs, baseline, random.Random(11), args.batch_size)
    write_eval_prompts(args.data, pairs, resumes, jobs, baseline)
    print(f"{batches} batch files, {len(pairs)} eval prompts, comp baseline {baseline}")


if __name__ == "__main__":
    main()
