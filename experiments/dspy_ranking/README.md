# Ranking-tuning experiment (concluded 2026-12-22)

Question: can DSPy tune RoleRadar's ranking prompt so a cheap local model (`qwen4-fast`) ranks jobs the way the user would?

**Answer: not with this data, and DSPy was never run.** The experiment stopped when it showed that the labels, not the optimizer, are the bottleneck.

## What was built
- `export_dataset.sh` (read-only export on the server), `build_dataset.py` (stratified sample and split), `render_prompts.py` (renders prompts with RoleRadar's own builders), `redact.py` (strips name, email, phone and links), `label_gold.py` (terminal labelling tool), `check_labels.py`, `eval.py` (runs any model through the provider layer; `--lite` stops generation after the first two fields), `metrics.py`, `report.py`, `variants.py`, `compare_variants.py`.
- Data lived outside the repo in `~/rr-experiment/` and was deleted at the end.
- DSPy 3.5.1 installs in this folder's own environment: `env -u UV_PROJECT -u UV_PROJECT_ENVIRONMENT uv --no-config sync`.

## Findings
1. **Claude Opus labels are stable but are not the user's taste.** Two Claude passes agree 90% on verdicts, but Claude agrees with the user on 23%. The user rated ~21 points higher on average (55 vs 33) and gave 21 of 47 pairs "Worth Applying" or better against Claude's 5.
2. **The user labelled by skimming for skills alignment,** favouring well-known employers with good culture and pay and leading AI work, and ignoring location. So their labels are a taste signal, not a rubric.
3. **qwen4-fast under the production prompt** matches the user on 17% of verdicts, the same as answering "Skip" every time. Against Claude's labels it beats "always Skip" by about 8 points on the user's resumes and 5 on a second person's.
4. **Prompt wording does not move it.** Four variants (today's prompt, a rewritten rubric, a taste note, both) each ran twice: all stayed ~25 points below the user and within noise of each other. Rank correlation with the user stays near 0.5 (qwen 0.43-0.53, Opus 0.53).
5. **Re-fitting score thresholds** (leave-one-out) only reaches about the "most common class" guess (38% exact). The taste-note variant got 47%, a hint that is not significant at n=47.
6. **Company priority** adds little: priority "high" companies average 59 in the user's ratings vs 47.5, and adding a bonus raises rank correlation by 0.02-0.04.

## Operational notes
- The model server runs one request at a time (`parallel = 1`); a full ranking answer takes ~25 s because the model writes every field. `fit_score` and `verdict` come first, so stopping after ~80 tokens gives the same decision in ~3 s.
- Held-out check: a second person's resume (redacted) can only be scored against Claude's labels, which are too harsh to trust. It needs that person's own labels.

## If this is revisited
Collect real ratings first (the app's thumbs up/down feed the learned-preferences note, and only 4 existed). Hundreds of consistent labels, plus a measure of the labeller's own consistency (re-label a sample after a break), are the prerequisite; the optimizer is the easy part.
