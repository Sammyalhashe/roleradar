"""Run a model over the experiment prompts with RoleRadar's own provider layer and save predictions.

Run: uv run --project backend python experiments/dspy_ranking/eval.py --model qwen4-fast \
       --base-url http://localhost:14000/v1 [--splits dev gold]
"""

import argparse
import asyncio
import json
from pathlib import Path

from roleradar.ai.providers import ProviderConfig, build_provider
from roleradar.ranking import coerce_ranking
from roleradar.ranking.prompt import RANKING_SCHEMA


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path.home() / "rr-experiment")
    parser.add_argument("--model", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--type", default="local")
    parser.add_argument("--splits", nargs="+", default=["train", "dev", "gold"])
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()
    out_dir = args.data / "preds"
    out_dir.mkdir(exist_ok=True)
    out = out_dir / f"{args.model}.jsonl"
    done = {json.loads(x)["id"] for x in out.read_text().splitlines()} if out.exists() else set()
    prompts = [json.loads(x) for x in (args.data / "prompts.jsonl").read_text().splitlines()]
    todo = [p for p in prompts if p["split"] in args.splits and p["id"] not in done]
    todo = todo[: args.limit] if args.limit else todo
    provider = build_provider(
        ProviderConfig(
            type=args.type, model=args.model, base_url=args.base_url, timeout_s=600, concurrency=args.concurrency
        )
    )
    print(f"{len(done)} done, {len(todo)} to run with {args.model}")

    async def one(p: dict, sink) -> None:
        try:
            result = coerce_ranking(await provider.complete_json(p["system"], p["user"], RANKING_SCHEMA), context=p["id"])
            row = {"id": p["id"], "verdict": result.verdict.value, "fit_score": result.fit_score}
        except Exception as e:  # noqa: BLE001 - recorded so failures count against the model
            row = {"id": p["id"], "error": f"{type(e).__name__}: {e}"[:300]}
        sink.write(json.dumps(row) + "\n")
        sink.flush()

    with out.open("a") as sink:
        await asyncio.gather(*(one(p, sink) for p in todo))
    print("usage", provider.usage)


if __name__ == "__main__":
    asyncio.run(main())
