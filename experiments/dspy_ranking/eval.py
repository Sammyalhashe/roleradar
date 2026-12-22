"""Run a model over the experiment prompts with RoleRadar's own provider layer and save predictions.

Run: uv run --project backend python experiments/dspy_ranking/eval.py --model qwen4-fast \
       --base-url http://localhost:14000/v1 [--splits dev gold]
"""

import argparse
import asyncio
import json
import re
from pathlib import Path

import httpx

from roleradar.ai.providers import ProviderConfig, build_provider
from roleradar.ranking import _coerce_score, _coerce_verdict, coerce_ranking
from roleradar.ranking.prompt import RANKING_SCHEMA

# fit_score and verdict are the first two keys in RANKING_SCHEMA, so the free-text fields that follow cannot
# change them. Lite mode stops generation after the first keys instead of waiting for the full answer.
LITE_INSTRUCTION = (
    '\n\nRespond with a JSON object whose FIRST two keys are "fit_score" (integer 0-100) and "verdict" '
    "(one of the four verdicts), followed by the remaining fields."
)
LITE_FIELDS = re.compile(r'"fit_score"\s*:\s*(\d+(?:\.\d+)?)\s*,\s*"verdict"\s*:\s*"([^"]+)"')
LITE_MAX_TOKENS = 80


async def lite_call(client: httpx.AsyncClient, base_url: str, model: str, p: dict) -> dict:
    body = {
        "model": model,
        "max_tokens": LITE_MAX_TOKENS,
        "messages": [
            {"role": "system", "content": p["system"] + LITE_INSTRUCTION},
            {"role": "user", "content": p["user"]},
        ],
    }
    response = await client.post(f"{base_url}/chat/completions", json=body)
    response.raise_for_status()
    match = LITE_FIELDS.search(response.json()["choices"][0]["message"]["content"] or "")
    if match is None:
        raise ValueError("no fit_score/verdict in the first tokens")
    score = _coerce_score(float(match.group(1)))
    return {"id": p["id"], "verdict": _coerce_verdict(match.group(2), score).value, "fit_score": score}


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=Path.home() / "rr-experiment")
    parser.add_argument("--model", required=True)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--type", default="local")
    parser.add_argument("--splits", nargs="+", default=["train", "dev", "gold"])
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--lite", action="store_true", help="ask for fit_score and verdict only")
    parser.add_argument("--prompts", default="prompts.jsonl", help="prompt file inside the data dir")
    parser.add_argument("--tag", default="", help="suffix for the output file; saved under preds/variants/")
    args = parser.parse_args()
    out_dir = args.data / "preds" / ("variants" if args.tag else "")
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{args.model}{'-lite' if args.lite else ''}{'-' + args.tag if args.tag else ''}.jsonl"
    done = {json.loads(x)["id"] for x in out.read_text().splitlines()} if out.exists() else set()
    prompts = [json.loads(x) for x in (args.data / args.prompts).read_text().splitlines()]
    todo = [p for p in prompts if p["split"] in args.splits and p["id"] not in done]
    todo = todo[: args.limit] if args.limit else todo
    provider = build_provider(
        ProviderConfig(
            type=args.type, model=args.model, base_url=args.base_url, timeout_s=600, concurrency=args.concurrency
        )
    )
    print(f"{len(done)} done, {len(todo)} to run with {args.model}")
    gate = asyncio.Semaphore(args.concurrency)
    http = httpx.AsyncClient(timeout=600)

    async def one(p: dict, sink) -> None:
        try:
            if args.lite:
                async with gate:
                    row = await lite_call(http, args.base_url, args.model, p)
            else:
                result = coerce_ranking(await provider.complete_json(p["system"], p["user"], RANKING_SCHEMA), context=p["id"])
                row = {"id": p["id"], "verdict": result.verdict.value, "fit_score": result.fit_score}
        except Exception as e:  # noqa: BLE001 - recorded so failures count against the model
            row = {"id": p["id"], "error": f"{type(e).__name__}: {e}"[:300]}
        sink.write(json.dumps(row) + "\n")
        sink.flush()

    with out.open("a") as sink:
        await asyncio.gather(*(one(p, sink) for p in todo))
    await http.aclose()
    print("usage", provider.usage)


if __name__ == "__main__":
    asyncio.run(main())
