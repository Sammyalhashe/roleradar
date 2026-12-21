# RoleRadar

RoleRadar is a self-hosted job radar for a homelab. It scrapes a curated list of company career
boards, then asks an AI provider that you configure to find more roles and to rank every job
independently against each resume you upload.

Each resume gets its own tab. The same job can score 90 on your "Low-Latency Trading" resume and 35
on your "Crypto Infra" resume, and the two scores never mix.

- **Curated sources.** Greenhouse, Ashby and Lever JSON APIs, Hacker News "Who is hiring?" (via
  Algolia), BuiltIn search pages, and generic careers pages (JSON, RSS/Atom, JSON-LD, with a headless
  Chromium fallback).
- **Per-resume ranking.** Fit score, verdict, a candid compensation check against your baseline,
  buzzword decoding and watch-outs, cached per resume, job, provider and model. Changing a resume's
  file, label, tags or standing context, or the comp baseline, marks its rankings stale.
- **Bring your own AI.** Local models (Ollama, vLLM, llama.cpp, LM Studio), OpenRouter, Anthropic,
  OpenAI, Venice, or your own Claude or ChatGPT subscription through the Claude Code and Codex CLIs
  installed on the server.
- **Interview prep per job.** Company-tagged LeetCode problems, a concept checklist for the role,
  and interview questions people reported, each with its source link, plus what to focus on given
  this resume's gaps.
- **AI discovery.** An agent with web search and board-probing tools finds open roles and the correct
  board for companies whose board could not be verified.
- **Local-first.** One FastAPI process, one SQLite file, one Svelte SPA. API keys are encrypted at
  rest when you set `ROLERADAR_SECRET_KEY`.
- **Per-tab filters.** Status, work mode, category, minimum score, text and a NYC/remote location
  scope, remembered per resume in the browser.

For the design, data model and internals, see [README.org](README.org).

> **Warning:** RoleRadar has no built-in authentication. Do not expose port 8420 to the internet. See
> [Remote access](#remote-access-cloudflare-tunnel-and-cloudflare-access).

## Contents

- [Quick start](#quick-start)
- [Scripts](#scripts)
- [Configuration](#configuration)
- [Configuring AI providers](#configuring-ai-providers)
- [Costs](#costs)
- [Interview prep](#interview-prep)
- [Phone app (PWA) and notifications](#phone-app-pwa-and-notifications)
- [Adding target companies](#adding-target-companies)
- [MCP server](#mcp-server)
- [Deployment](#deployment)
- [Backups](#backups)
- [Debugging](#debugging)
- [Testing](#testing)

## Quick start

Requirements: [Nix](https://nixos.org/download/), [devenv](https://devenv.sh/getting-started/), and
optionally [direnv](https://direnv.net/).

```sh
cd job-tracker
direnv allow        # once; loads the dev shell whenever you enter the directory
devenv up           # starts api, scheduler and frontend
```

Without direnv, enter the shell by hand:

```sh
devenv shell
devenv up
```

The first shell does the following:

- Runs `uv sync` for the backend (Python 3.12).
- Runs `npm install` in `frontend/` if `node_modules` is missing.
- **On macOS only:** installs Playwright Chromium into `.devenv/state/playwright`. On Linux the shell
  uses the browsers from Nix.

`devenv up` starts three processes:

| Process     | What it runs                                         | Address                 |
|-------------|------------------------------------------------------|-------------------------|
| `api`       | `uvicorn roleradar.main:app --reload`                | <http://localhost:8420> |
| `scheduler` | `python -m roleradar.scheduler`                      | none                    |
| `frontend`  | Vite dev server, proxies `/api` to `127.0.0.1:8420`  | <http://localhost:5173> |

Open <http://localhost:5173>. Interactive API docs are at <http://localhost:8420/docs>.

> **Note:** The Vite proxy target is fixed at port 8420. If you change `PORT` in development, the
> frontend dev server still proxies to 8420.

### First run

1. **Add an AI provider.** Click **AI Settings**, choose a type, fill in the model, click **Test
   Connection**, then **Save**. See [Configuring AI providers](#configuring-ai-providers).
2. **Add a resume.** Click **+ Upload Resume** and give it a label. Then either choose a `.pdf`,
   `.tex`, `.md` or `.txt` file (10 MiB maximum), or switch to **URL** and paste a link. A link to a
   PDF imports that file. A link to a web page imports every PDF the page embeds or links, each as
   its own resume, or the page's own text if it links none. URL resumes are fetched again on every
   sync and on **Refresh from URL** in the edit dialog; a change marks their rankings stale. Repeat
   for each track you want ranked separately.
3. **Click Sync & Rank.** The sync scrapes sources, applies the title prefilter, runs AI discovery
   and ranks new jobs for every resume.

Scraping works without an AI provider. Discovery and ranking are skipped, and the sync log says so,
until you configure one.

On first boot the app inserts a watchlist of 45 companies (proprietary trading, AI and data
infrastructure, crypto infrastructure, plus Hacker News and BuiltIn searches) and verifies their
boards in the background. The seeding happens once. Companies you delete stay deleted. The list
reflects the author's search. Edit it in **Watchlist**, or start empty with
`ROLERADAR_SEED_WATCHLIST=false`.

> **Note:** The defaults for the standing context (per resume), the compensation baseline and the
> title prefilter also describe the author's profile. Change them with the pencil (**Edit resume**) button on a
> resume tab and under **AI Settings** before you trust the scores.

## Scripts

Run these inside the dev shell.

| Script          | What it does                                                                            |
|-----------------|-----------------------------------------------------------------------------------------|
| `dev-test`      | Backend `pytest backend/tests`, then `tsc --noEmit` and `vitest run` for the frontend.  |
| `dev-e2e`       | Playwright end-to-end tests in `e2e/` against mock ATS and LLM servers.                 |
| `dev-lint`      | `ruff check backend e2e`, then `eslint` and `svelte-check` for the frontend.            |
| `dev-gen-types` | Exports the OpenAPI schema to `frontend/openapi.json` and regenerates `schema.d.ts`.    |
| `build-prod`    | `npm ci && npm run build` in `frontend/`, producing `frontend/dist`.                    |

`dev-test` and `dev-e2e` pass extra arguments to pytest, for example `dev-test -k ranking`.

Run `dev-gen-types` after you change a response model in `backend/src/roleradar/schemas.py`.

## Configuration

The backend reads `ROLERADAR_*` variables from the environment and from a `.env` file in the working
directory. Every variable is optional.

| Variable                          | Default                          | Description |
|-----------------------------------|----------------------------------|-------------|
| `ROLERADAR_DATA_DIR`              | `./data`                         | Directory for `roleradar.db` (SQLite, WAL mode) and `resumes/`. Created on start. |
| `ROLERADAR_SECRET_KEY`            | unset                            | Fernet key used to encrypt provider API keys in the database. Unset means keys are stored in plaintext and a warning is logged. |
| `ROLERADAR_CLI_PROVIDERS`         | empty                            | Comma-separated list of CLI providers to allow: `claude`, `codex`. |
| `ROLERADAR_CLI_SANDBOX`           | `none`                           | `bwrap` runs every CLI call inside bubblewrap and opens the CLI types to non-admin users. `none` keeps them admin-only. |
| `ROLERADAR_CLAUDE_BIN`            | unset                            | Binary name or path for the `claude` CLI. Unset means look up `claude` on `PATH`. |
| `ROLERADAR_CODEX_BIN`             | unset                            | Binary name or path for the `codex` CLI. Unset means look up `codex` on `PATH`. |
| `ROLERADAR_ALLOWED_HOSTS`         | `*`                              | Comma-separated `Host` header values the API accepts. Any other host gets `400`. See [Restrict allowed hosts](#restrict-allowed-hosts). |
| `ROLERADAR_MCP_TOKEN`             | unset                            | When set, `/mcp` requires `Authorization: Bearer <token>` and answers `401` otherwise. See [MCP server](#mcp-server). |
| `ROLERADAR_FETCH_ALLOWED_HOSTS`   | empty                            | Comma-separated `host:port` pairs that resume URLs may fetch even though they resolve to private addresses, e.g. `cv.lan:443`. Everything else must be public. |
| `ROLERADAR_VAPID_SUBJECT`         | `https://github.com`             | Contact the push services see with each notification: a `mailto:` address or an `https://` URL with no path. Set `mailto:you@example.com` for a real contact. |
| `ROLERADAR_LOG_LEVEL`             | `INFO`                           | Level of the `roleradar` logger (`DEBUG`, `INFO`, `WARNING`, `ERROR`). See [Debugging](#debugging). |
| `ROLERADAR_SYNC_INTERVAL_MINUTES` | `0`                              | Scheduler interval. Non-zero overrides the interval set in AI Settings. `0` defers to AI Settings. |
| `ROLERADAR_API_BASE_FOR_SCHEDULER`| `http://127.0.0.1:8420`          | Base URL the scheduler process calls. |
| `ROLERADAR_SEED_WATCHLIST`        | `true`                           | Seed the starting watchlist on the first start only. See the note below. |
| `ROLERADAR_SKIP_SEED_VERIFICATION`| `false`                          | Skip the background board verification that runs after seeding. |
| `ROLERADAR_GREENHOUSE_BASE`       | `https://boards-api.greenhouse.io` | Greenhouse API base URL. Override for tests or a proxy. |
| `ROLERADAR_ASHBY_BASE`            | `https://api.ashbyhq.com`        | Ashby API base URL. |
| `ROLERADAR_LEVER_BASE`            | `https://api.lever.co`           | Lever API base URL. |
| `ROLERADAR_HN_ALGOLIA_BASE`       | `https://hn.algolia.com`         | Hacker News Algolia base URL. |
| `ROLERADAR_BUILTIN_BASE`          | `https://builtin.com`            | BuiltIn base URL. |
| `ROLERADAR_LEETCODE_LIQUIDSLR_BASE` | raw GitHub URL of `liquidslr/leetcode-company-wise-problems` (`main`) | Base URL for the first LeetCode company dataset. |
| `ROLERADAR_LEETCODE_SNEHASISHROY_BASE` | raw GitHub URL of `snehasishroy/leetcode-companywise-interview-questions` (`master`) | Base URL for the second LeetCode company dataset. |
| `ROLERADAR_FRONTEND_DIST`         | `<repo>/frontend/dist`           | Directory with the built SPA. The API serves it when `index.html` exists. Read directly from the environment, not from `.env`. |
| `ROLERADAR_DISABLE_PLAYWRIGHT`    | unset                            | Set to `1` to disable the headless Chromium fallback for `custom` boards. Read directly from the environment, not from `.env`. |
| `PORT`                            | `8420`                           | Port for uvicorn in the Docker image, the Nix package, `roleradar.service` and `devenv`. |
| `HOST`                            | `0.0.0.0`                        | Bind address. Read only by the Nix `roleradar` wrapper. |

Booleans accept `true`/`false` and `1`/`0`.

> **Note:** The watchlist is seeded once. The app records that in its settings table
> (`watchlist_seeded`), so seed companies you delete do not come back. With
> `ROLERADAR_SEED_WATCHLIST=false` on the first start, nothing is seeded or recorded.

Settings stored in the database and edited under **AI Settings**:

| Setting                        | Description |
|--------------------------------|-------------|
| SearXNG URL                    | Adds a `searxng_search` tool to the discovery agent. |
| Comp baseline (USD)            | Your current all-cash comp. The ranking prompt compares each job against it. Changing it re-ranks on the next sync. |
| Sync interval (minutes)        | Scheduler interval. `0` disables scheduled syncs. |
| Max jobs ranked per sync       | Upper bound per resume per sync. Default `200`. See [How jobs are picked for ranking](#how-jobs-are-picked-for-ranking). |
| Minimum AI credit (USD)        | A sync that ranks or discovers is refused when the provider balance is below this. Default `0.50`. See [Costs](#costs). |
| Title prefilter                | Excludes titles that match the exclude patterns (interns, recruiters, sales and so on). |
| Require engineering role       | Excludes titles that do not look like engineering roles. |
| AI company discovery           | Turns the discovery phase on or off. |
| AI discovery at most every (hours) | Skips discovery when it last succeeded more recently than this. Default `24`. `0` runs it on every sync. |

### How jobs are picked for ranking

- **Priority order.** Watchlist companies come first, then AI-discovered companies, then aggregator
  postings (Hacker News, BuiltIn). Within a tier the newest jobs go first. The per-sync cap cuts off
  the tail, so the watchlist is never starved by a large aggregator.
- **Round-robin.** Resumes are ranked in rounds of 25 jobs each (resume A, then B, then A again), so a
  cancelled or interrupted sync leaves every resume partly ranked.
- **Empty postings are skipped.** A job with fewer than 200 characters of description is not sent to the
  model and shows no ranking. BuiltIn detail pages are fetched during the scrape to fill descriptions.
  Once a later scrape fills one in, the job is ranked on the next sync.
- **Comp-viability cap.** When the model reports a `comp_viability` below 0.3, a "Strong Target" or
  "Worth Applying" verdict is lowered to "Stretch / Pivot" and the score is capped at 65, even if the
  model ignored the prompt rule that pay and location constrain the verdict.

## Configuring AI providers

Open **AI Settings** to add providers. One provider is active at a time. It runs ranking and
discovery.

| Type          | Default base URL                | API key  | Web search mechanism |
|---------------|---------------------------------|----------|----------------------|
| `local`       | `http://localhost:11434/v1`     | optional | None. Use [SearXNG](#give-local-models-web-search-with-searxng). |
| `openrouter`  | `https://openrouter.ai/api/v1`  | required | `:online` model suffix, or the web plugin. |
| `anthropic`   | `https://api.anthropic.com/v1`  | required | Native `web_search` server tool. |
| `openai`      | `https://api.openai.com/v1`     | required | `web_search` tool of the Responses API. |
| `venice`      | `https://api.venice.ai/api/v1`  | required | `venice_parameters.enable_web_search`. |
| `claude_cli`  | none                            | none     | The CLI's own `WebSearch` and `WebFetch` tools. |
| `codex_cli`   | none                            | none     | The CLI's live web search. |

Common fields:

| Field         | Default | Description |
|---------------|---------|-------------|
| Model         | none    | Model ID as the provider names it. |
| Web search    | off     | Turns on the provider's native web search. See each type below. |
| Timeout (s)   | `120`   | Per-request timeout, 5 to 1800. |
| Concurrency   | `4`     | Parallel LLM calls, 1 to 64. Lower it for a single local GPU. |

Web search is used only by discovery and by the interview-questions agent. Ranking, the concept
checklist and the focus plan never search, even when the box is ticked. See [Costs](#costs).

### Test Connection, key masking and encryption

**Test Connection** checks the provider before you save it. It does not call the model.

| Type                  | What the test does |
|-----------------------|--------------------|
| `local`, `venice`     | `GET {base_url}/models`. Passes if the model ID is in the list. |
| `openrouter`          | `GET /models`, then `GET /key` to check the API key. |
| `anthropic`, `openai` | `GET /models/{model}`. A 404 means the model is not available to this key. |
| `claude_cli`, `codex_cli` | Runs `claude auth status` or `codex login status`. A provider that is not signed in fails with `Not signed in`. |

The result shows `Connected (OK)` or `Failed` with the error message and latency.

The API never returns a stored key. Responses carry a masked value such as `sk-…7890`. When you edit
a provider, leave the key field blank to keep the stored key. Send an empty string through the API to
clear it.

If a provider has a stored key, changing its base URL requires you to enter the key again. The API
answers `400` otherwise. This stops RoleRadar from sending a stored key to a new host.

To encrypt keys at rest, generate a [Fernet](https://cryptography.io/en/latest/fernet/) key and set
`ROLERADAR_SECRET_KEY` before you add providers:

```sh
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

> **Warning:** Back up the secret key separately from the database. If the key is missing or
> different, stored API keys cannot be decrypted and the provider list shows `‹undecryptable›`. Keys
> saved before you set the secret key stay in plaintext until you save them again.

### `local`: Ollama, vLLM, llama.cpp, LM Studio

Point the base URL at any OpenAI-compatible server and include the `/v1` suffix.

| Server    | Base URL                         |
|-----------|----------------------------------|
| Ollama    | `http://host:11434/v1`           |
| LM Studio | `http://host:1234/v1`            |
| vLLM      | `http://host:8000/v1`            |
| llama.cpp | `http://host:8080/v1`            |

The model must be one the server lists at `/v1/models`, for example `qwen3:32b` in Ollama. The API key
is optional. RoleRadar sends `Authorization: Bearer <key>` only when you set one.

Local servers have no native web search. Set a SearXNG URL to give the discovery agent web search.
Discovery uses tool calling, so choose a model that supports it. Ranking needs JSON output only.

### `openrouter`

Set the model to an OpenRouter model slug (`vendor/model`). With **Web search** on, the
**Web search mode** field picks how search is enabled:

| `extra.web_mode`    | Behaviour |
|---------------------|-----------|
| `suffix` (default)  | Appends `:online` to the model ID. |
| `plugin`            | Sends `plugins: [{"id": "web"}]` with each request. |

### `anthropic`

Uses the Messages API. With **Web search** on, the discovery agent gets Anthropic's native
`web_search_20250305` server tool with `max_uses` set to 5. Ranking uses a forced `emit_json` tool call
and does not use web search.

### `openai`

Uses the Responses API by default. With **Web search** on, the discovery agent gets the built-in
`web_search` tool. To use Chat Completions instead, for example with an OpenAI-compatible gateway
that lacks `/responses`, set `extra.api_mode` to `chat` (**OpenAI API** field). In `chat` mode there
is no native web search.

### `venice`

Sends `venice_parameters.enable_web_search` as `"on"` when **Web search** is enabled and `"off"`
otherwise, on every request.

### Advanced `extra` keys

The UI exposes only `web_mode` and `api_mode`. Set the rest through `POST /api/providers` or
`PATCH /api/providers/{id}`.

| Key           | Types                                           | Values |
|---------------|-------------------------------------------------|--------|
| `web_mode`    | `openrouter`                                    | `suffix` (default), `plugin` |
| `api_mode`    | `openai`                                        | `responses` (default), `chat` |
| `json_mode`   | `local`, `openrouter`, `venice`, `openai` (chat)| `json_object` (default; `json_schema` for `openai`), `json_schema`, or any other value to send no `response_format` |
| `referer`     | `openrouter`                                    | Value for the `HTTP-Referer` header |
| `max_tokens`  | `anthropic`                                     | Integer, default `4096` |

### `claude_cli` and `codex_cli`

These types let each user sign in with their own Claude or ChatGPT subscription instead of an API
key. RoleRadar drives the official Claude Code and Codex CLIs, and each provider keeps its own
sign-in, so every run uses that user's plan. Neither vendor offers subscription sign-in to other
apps, so the CLIs must be installed on the server.

Enable them on the server:

1. Install the CLIs and put them on the `PATH` of the RoleRadar service.
2. Enable the types in the server environment:

   ```sh
   ROLERADAR_CLI_PROVIDERS=claude,codex
   ROLERADAR_CLI_SANDBOX=bwrap     # requires bubblewrap; lets non-admin users use them
   ```

3. Restart RoleRadar. The types are now selectable in **AI Settings** as **Claude subscription
   (Claude Code)** and **ChatGPT subscription (Codex)**. Until then the API rejects them with `400`
   and the UI shows why.

Each user then signs in from the browser:

1. In **AI Settings**, add the provider, set the model (or `default` for the CLI's own default) and
   click **Save**.
2. Click **Sign in**.
   - **ChatGPT:** open the link, enter the one-time code and approve. The dialog switches to
     `Signed in` by itself.
   - **Claude:** open the link, sign in, copy the code claude.ai shows, paste it into the field and
     click **Submit**.
3. Click **Test Connection**. It runs `claude auth status` or `codex login status`.

A pending sign-in is cancelled after 15 minutes. **Sign out** deletes the provider's sign-in folder,
and so does deleting the provider. The pending sign-ins are held in memory, so RoleRadar must run as
a single process (one `uvicorn` worker, which is how every shipped unit and image starts it).

**Where the sign-in lives.** Each provider has its own folder, `<data dir>/cli-accounts/<provider id>/`,
with mode `0700`. The CLI runs with `HOME`, `CLAUDE_CONFIG_DIR` and `CODEX_HOME` pointing at it and
without any `ROLERADAR_*` variable, so it never sees the secret key. Both CLIs refresh their own
tokens.

**Sandbox.** With `ROLERADAR_CLI_SANDBOX=bwrap`, every CLI call, sign-in included, runs inside
[bubblewrap](https://github.com/containers/bubblewrap):

- All namespaces unshared except the network; the process dies with its parent; the environment
  is cleared and only `HOME`, `PATH`, the CLI config variables and the CA bundle are set.
- Read-only: `/nix/store`, the CA certificates, `/etc/resolv.conf`, `/etc/hosts` and
  `/etc/nsswitch.conf`. Writable: only that provider's own folder, plus a private `/tmp`.
- The CLI cannot see the database, resumes or other users' sign-in folders.
- Codex runs with `--sandbox read-only` and Claude with no file or shell tools, so a prompt-injected
  command can neither write files nor reach the network.

The sandbox needs unprivileged user namespaces and a `/nix/store`, so it targets NixOS. Without it
(`ROLERADAR_CLI_SANDBOX=none`, the default) the CLI types stay admin-only, because the CLI then runs
as the service user. `local` is admin-only in every mode.

Requirements:

- To use a binary elsewhere, set `ROLERADAR_CLAUDE_BIN` or `ROLERADAR_CODEX_BIN` in the server
  environment. There is no per-provider setting, so a UI user cannot point the server at an
  arbitrary executable.
- Backend tools (`probe_ats_board`, `fetch_page`, `query_hn_jobs`, `searxng_search`) are not
  available to the CLIs. Discovery relies on the CLI's own web search, so turn on **Web search**.

How RoleRadar invokes them (prompt text omitted, working directory is a temporary directory, stdin is
closed):

```sh
claude -p <prompt> --output-format json --no-session-persistence \
  [--model <model>] --tools WebSearch,WebFetch --allowedTools WebSearch,WebFetch   # Web search on
claude -p <prompt> --output-format json --no-session-persistence [--model <model>] --tools ""

codex exec --json --skip-git-repo-check --ephemeral --sandbox read-only \
  [--model <model>] [-c 'web_search="live"'] <prompt>
```

**NixOS:** set `services.roleradar.cliProviders` and put the packages on the service path with
`services.roleradar.extraPath`. The module turns the sandbox on whenever `cliProviders` is not empty
(`services.roleradar.cliSandbox`) and adds `bubblewrap` to the path.

**Docker:** the image contains neither CLI nor `bwrap`, so the types stay admin-only. Mount the
binary into the `api` container and set `ROLERADAR_CLI_PROVIDERS` in `.env`. Both `claude` and
`codex` are third-party binaries; check that yours runs on Debian (the image is `python:3.12-slim`).
Sign in from **AI Settings** as an admin. This sketch is untested:

```yaml
# deploy/docker-compose.override.yml
services:
  api:
    volumes:
      - /usr/local/bin/claude:/usr/local/bin/claude:ro
```

### Give local models web search with SearXNG

A [SearXNG](https://docs.searxng.org/) instance gives any provider a `searxng_search` tool in the
discovery agent. It is the way to get web search with `local` models.

1. Run SearXNG and enable the JSON output format in its `settings.yml` under `search.formats`.
   RoleRadar calls `GET {url}/search?q=...&format=json`.
2. In **AI Settings**, set **SearXNG URL**, for example `http://localhost:8080`.

The agent's `fetch_page` tool refuses URLs that resolve to private or loopback addresses. The
configured SearXNG host and port are exempt, so SearXNG can live on your LAN.

## Costs

What spends AI credits:

- **Ranking** is one model call per job and resume pair, capped by **Max jobs ranked per sync** (default
  `200` per resume). Each result is cached, so a job is paid for once until the resume, the comp baseline
  or the posting changes. Ranking never uses web search.
- **Discovery** is a web-search agent run once per resume. It is the most expensive call, so a sync skips
  it when it last succeeded less than **AI discovery at most every (hours)** ago (default `24`; `0` runs
  it every sync). The sync log then says `AI discovery skipped (last ran 3h ago)`.
- **Interview prep** makes one call for the concept checklist, one search agent for reported questions
  (and one plain call to tidy its notes) and one for the focus plan. Only the question agent searches.

When a sync ends, in any status, its log ends with one line and `stats.ai_usage` holds the same numbers:

```text
AI usage: 412 calls (3 with web search), 3.1M input / 0.4M output tokens
```

The token counts are what the provider reported. There is no price table, because prices change per
model. A call counts as "with web search" when it was sent with search switched on.

Before a sync that ranks or discovers, RoleRadar checks the active provider's credit and refuses to start
when it is short. The UI button, the scheduler and the API all go through this check, and `POST /api/sync`
answers `402` with the reason, for example `Venice balance is $0.12, below the $0.50 minimum. Add credits or
run a scrape-only sync.` Scrape-only syncs skip the check, and the scheduler retries a refused sync as
scrape-only. The minimum is **Minimum AI credit (USD)** in AI Settings.

| Provider | How the check works |
|----------|---------------------|
| `openrouter` | `GET /credits`: total credits minus usage. |
| `venice` | `GET /api_keys/rate_limits`, reading `data.balances.USD`. Any other response shape falls back to the connection probe. |
| `anthropic`, `openai`, `local`, CLIs | The Test Connection probe: a rejected key or no credit refuses, but no balance is known. |

If the provider rejects the key, reports no credit (HTTP 401, 402 or 403) or fails 10 calls in a row,
the sync stops starting new calls and ends as `failed`. HTTP 429 responses are retried up to three times
after the wait the provider asks for.

## Interview prep

Open a job and click **Prepare interview pack**. The pack belongs to the job, so every resume tab
sees the same one. It builds in the background, usually in under a minute; web research can take a
couple of minutes. You can close the drawer while it works.

| Section | Source | Needs |
|---------|--------|-------|
| **For this resume** | The active provider, from this resume's ranking watch-outs and the concept list | A ranking of this job for this resume. Click **Tailor to this resume** if it is missing. |
| **Concepts to study** | The active provider, from the job description | An active provider |
| **Reported questions** | The active provider's web search: interview reports on LeetCode Discuss, Blind, Reddit, Glassdoor and GeeksforGeeks | Web search on the provider, or a SearXNG URL for `local` |
| **LeetCode (company-tagged)** | Two public GitHub datasets, merged, top 25 by frequency | Nothing. It works without a provider. |

Questions without a source URL are dropped. When the provider returns citations, a question whose
link is not among them is kept but tagged **unverified**. Check sources before you rely on them.

Each section fails on its own: a missing provider or web search shows a note instead of the section.
The pack is cached until you click **Regenerate**. It is flagged when the posting changes, and the
focus section is flagged when the resume changes.

LeetCode lists are looked up by company name, with corporate suffixes and parentheticals stripped
and a few aliases (for example Hudson River Trading is `hrt`). A company in neither dataset gets a
note. The datasets have no license, so RoleRadar stores only titles, links, difficulty, frequency
and topics, and links to LeetCode for the problems.

## Phone app (PWA) and notifications

RoleRadar is an installable web app. It needs HTTPS (or `localhost`), so use your tunnel or reverse
proxy address rather than a plain `http://` LAN address.

- **iOS (16.4 or later):** open the site in Safari, tap Share, then **Add to Home Screen**. Open
  RoleRadar from the new icon. Notifications only work from the installed app, and the card says so
  until you do.
- **Android:** open the site in Chrome and choose **Install app**.

Then open **AI Settings**, and under **Notifications** tap **Enable on this device** and allow the
prompt. **Send test** confirms it works. Each device enables notifications on its own.

After every sync, one summary notification lists the newly ranked jobs with a fit score at or above
**Notify at fit** (default 80, empty turns it off). Each job notifies once, and only rankings made by
that sync count, so turning notifications on does not announce your backlog. Tapping the notification
opens the app.

The first push generates a VAPID keypair and stores it in the database. The private half is
encrypted when `ROLERADAR_SECRET_KEY` is set. Set `ROLERADAR_VAPID_SUBJECT` to a `mailto:` address if
you want push services to be able to reach you.

If the site sits behind Cloudflare Access, the manifest link uses `crossorigin="use-credentials"` so
the manifest request carries the Access cookie; without it Access redirects the request and the app
cannot be installed. When the Access session expires, the app reloads itself so you land on the login
page instead of seeing failed requests. The service worker has no fetch handler and caches nothing.

## Adding target companies

A company is one source to scrape: a board on an ATS, a careers page, or an aggregator search.

### In the UI

Click **Watchlist**, then **+ Add company**. Fill in name, category, ATS type, and the slug or careers
URL for that type. Use **Verify all** to check every enabled source.

### With the API

```sh
curl -X POST http://localhost:8420/api/companies \
  -H 'Content-Type: application/json' \
  -d '{"name": "Anthropic", "category": "AI", "ats_type": "greenhouse", "slug": "anthropic"}'
```

Response (`201 Created`):

```json
{
  "id": 1,
  "name": "Anthropic",
  "category": "AI",
  "ats_type": "greenhouse",
  "slug": "anthropic",
  "careers_url": null,
  "enabled": true,
  "verify_status": "unverified",
  "verify_note": null,
  "last_verified_at": null,
  "last_scraped_at": null,
  "job_count": 0
}
```

Fields:

| Field         | Required | Description |
|---------------|----------|-------------|
| `name`        | yes      | Display name. Also used to link Hacker News and BuiltIn postings to this company. |
| `category`    | yes      | Free-text group, shown as a section in the watchlist and as a job filter. |
| `ats_type`    | yes      | `greenhouse`, `ashby`, `lever`, `custom`, `hn` or `builtin`. |
| `slug`        | by type  | Board token for `greenhouse`, `ashby` and `lever`. Keywords for `hn`. |
| `careers_url` | by type  | Page URL for `custom`. Search URL for `builtin`. |
| `enabled`     | no       | Defaults to `true`. |

A `(ats_type, slug)` pair must be unique.

### Find a Greenhouse, Ashby or Lever slug

Open the company's careers page, click a job, and read the job's URL. The first path segment on the
ATS host is the slug.

| ATS        | Public board URL                                                                    | API URL RoleRadar calls |
|------------|-------------------------------------------------------------------------------------|-------------------------|
| Greenhouse | `https://boards.greenhouse.io/<slug>` or `https://job-boards.greenhouse.io/<slug>`  | `https://boards-api.greenhouse.io/v1/boards/<slug>/jobs?content=true` |
| Ashby      | `https://jobs.ashbyhq.com/<slug>`                                                   | `https://api.ashbyhq.com/posting-api/job-board/<slug>?includeCompensation=true` |
| Lever      | `https://jobs.lever.co/<slug>`                                                      | `https://api.lever.co/v0/postings/<slug>?mode=json` |

Check a slug before you add it. A wrong slug returns HTTP 404.

```sh
curl -s https://boards-api.greenhouse.io/v1/boards/anthropic/jobs | jq '.jobs | length'
curl -s https://api.ashbyhq.com/posting-api/job-board/openai | jq '.jobs | length'
curl -s 'https://api.lever.co/v0/postings/wintermute-trading?mode=json' | jq 'length'
```

### Other source types

**`custom`:** set `careers_url` to a careers page, a JSON endpoint or an RSS/Atom feed.

```sh
curl -X POST http://localhost:8420/api/companies \
  -H 'Content-Type: application/json' \
  -d '{"name": "Example Co", "category": "Trading", "ats_type": "custom",
       "careers_url": "https://example.com/careers"}'
```

RoleRadar tries these in order and stops at the first that returns postings:

1. A JSON response (content type or body starts with `{` or `[`), searched for job-like lists.
2. An RSS or Atom feed.
3. `JobPosting` JSON-LD in the static HTML.
4. Render the page in headless Chromium, then JSON-LD again, then job-looking links. Disable this
   step with `ROLERADAR_DISABLE_PLAYWRIGHT=1`.

**`hn`:** scrapes the latest "Ask HN: Who is hiring?" thread through the Algolia API. Put
comma-separated keywords in `slug`. A post is kept when any keyword matches as a whole word,
case-insensitively. An empty `slug` keeps every post.

```sh
curl -X POST http://localhost:8420/api/companies \
  -H 'Content-Type: application/json' \
  -d '{"name": "HN Who is Hiring", "category": "Boards", "ats_type": "hn",
       "slug": "c++,rust,low latency"}'
```

**`builtin`:** set `careers_url` to a BuiltIn search results URL. Copy it from your browser after you
set the filters. RoleRadar reads JSON-LD from the page, or falls back to the job cards.

```sh
curl -X POST http://localhost:8420/api/companies \
  -H 'Content-Type: application/json' \
  -d '{"name": "BuiltInNYC (Go)", "category": "Boards", "ats_type": "builtin",
       "careers_url": "https://builtin.com/jobs/dev-engineering/senior?city=New+York&state=New+York&country=USA&search=go"}'
```

Postings from `hn` and `builtin` are linked to a watchlist company when the company name in the
posting matches a company `name`, ignoring case.

### Verify status

Verification probes a source without scraping it into the database. It runs automatically after the
first-boot seeding, when you click **Verify all**, and through the API:

```sh
curl -X POST http://localhost:8420/api/companies/verify \
  -H 'Content-Type: application/json' -d 'null'
```

Send `null` to verify every enabled company, or a JSON array of company IDs. The response counts
each outcome:

```json
{"ok": 1, "needs_discovery": 0, "failed": 0}
```

| Status            | Meaning | Scraped by a sync? |
|-------------------|---------|--------------------|
| `unverified`      | New or edited. Not checked yet. | yes |
| `ok`              | The probe found jobs. `verify_note` shows the count. | yes |
| `needs_discovery` | The board returned 404 or was empty, or a `custom`, `hn` or `builtin` source yielded no postings. Verification does not use Chromium, so pages that need JavaScript land here. | yes |
| `failed`          | The probe raised an error, such as a network failure or an HTTP error other than 404. `verify_note` has the error. | **no** |

A sync scrapes every enabled company that is not `failed`. Editing a company's `slug`, `ats_type` or
`careers_url` resets it to `unverified`.

### Let AI discovery fix `needs_discovery` boards

During the discovery phase of a sync, the agent receives the list of `needs_discovery` companies for
each active resume. It probes candidate slugs, reads careers pages, and returns corrected boards. The
sync applies them:

- A new company is added as `unverified`.
- A matching `needs_discovery` or `failed` company is updated and reset to `unverified`. Its note
  becomes `Updated by AI discovery`.

Only `greenhouse`, `ashby`, `lever` and `custom` boards are applied. Run **Verify all** afterwards to
confirm them. Discovery also adds up to 15 roles per resume that have a real posting URL, with source
`ai_discovery`. Turn the phase off with **AI company discovery** in AI Settings.

## MCP server

RoleRadar serves an [MCP](https://modelcontextprotocol.io) endpoint at `/mcp` (streamable HTTP, stateless)
from inside the app, so Claude sessions can query and manage it. It runs in the API process because the
running sync lives in memory.

| Tool | What it does |
|------|--------------|
| `sync_status`, `sync_log`, `ranking_failures` | Latest run with AI usage, the run log plus recent app warnings and errors, and the jobs that failed to rank. |
| `list_resumes`, `list_providers`, `list_watchlists` | Resumes, providers (API keys masked) and watchlist companies by category. |
| `job_detail`, `top_matches`, `get_matches_based_on_criteria` | One job, the best ranked jobs, and a filtered search (fit, verdict, work mode, location, company, recency, status). |
| `dismiss_job`, `set_job_status` | Dismiss a job for one or all resumes, or set any status. Reversible. |
| `add_job`, `add_to_watchlist` | Add a job from a URL with JSON-LD or from fields, and add a company and verify its board. |
| `start_sync`, `cancel_sync` | Start a sync, which runs the [credit check](#costs) unless `force=true`, and cancel the running one. |

Every `resume` argument takes an id or a label. Long text is truncated unless `full=true`.
`add_job` with `rank_now`, and `start_sync` with `rank` or `discover`, spend AI credit.

Every write is logged:

```text
INFO roleradar.mcp: write tool=dismiss_job args={'job_id': 7, 'reason': 'stale posting'} result={"job_id":7,...}
```

Set up access:

1. Put the app behind Cloudflare Access and create a service token. Add a Service Auth policy for it on the
   RoleRadar application.
2. Set `ROLERADAR_MCP_TOKEN` to a long random value. With it set, `/mcp` also requires the bearer token, so
   the write tools stay protected if Access is ever misconfigured.
3. Add the server to Claude Code:

   ```sh
   claude mcp add --transport http roleradar https://roleradar.salh.xyz/mcp \
     --header "CF-Access-Client-Id: ..." --header "CF-Access-Client-Secret: ..." \
     --header "Authorization: Bearer ..."
   ```

Without `ROLERADAR_MCP_TOKEN` the endpoint is open to anything that can reach the app. The endpoint
honours `ROLERADAR_ALLOWED_HOSTS`.

## Deployment

All deployments run two processes: the API (which also serves the built SPA) and, optionally, the
scheduler that triggers a sync every N minutes. The scheduler only calls `POST /api/sync` on the API.

> **Note:** Run a single API worker. Sync state lives in process memory, and SQLite allows one
> writer.

> **Note:** There is no migration tool. The schema is created with `create_all`, which does not alter
> existing tables. Back up `data/` before you upgrade.

### NixOS (flake)

Add the flake as an input and import its module.

```nix
{
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
  inputs.roleradar.url = "github:Sammyalhashe/roleradar";

  outputs = { nixpkgs, roleradar, ... }: {
    nixosConfigurations.homelab = nixpkgs.lib.nixosSystem {
      system = "x86_64-linux";
      modules = [
        roleradar.nixosModules.default
        ./roleradar.nix
      ];
    };
  };
}
```

The flake builds for `x86_64-linux`, `aarch64-linux` and `aarch64-darwin`. It exposes
`packages.<system>.default` (binaries `roleradar` and `roleradar-scheduler`) and
`nixosModules.default`.

Module options under `services.roleradar`:

| Option                | Type                                  | Default                          | Description |
|-----------------------|---------------------------------------|----------------------------------|-------------|
| `enable`              | bool                                  | `false`                          | Enable RoleRadar. |
| `package`             | package                               | `roleradar.packages.${system}.default` | Package providing `roleradar` and `roleradar-scheduler`. |
| `port`                | port                                  | `8420`                           | TCP port the API listens on. |
| `host`                | string                                | `"0.0.0.0"`                      | Address the API binds to. |
| `dataDir`             | string                                | `"/var/lib/roleradar"`           | State directory. Must be under `/var/lib` (an assertion enforces it). |
| `openFirewall`        | bool                                  | `false`                          | Open `port` in the firewall. |
| `environmentFile`     | null or path                          | `null`                           | Environment file, typically providing `ROLERADAR_SECRET_KEY`. |
| `cliProviders`        | list of `"claude"` or `"codex"`       | `[ ]`                            | Sets `ROLERADAR_CLI_PROVIDERS`. |
| `cliSandbox`          | bool                                  | `cliProviders != [ ]`            | Sets `ROLERADAR_CLI_SANDBOX=bwrap` and adds `bubblewrap` to the service `PATH`. Do not set `RestrictNamespaces` or `PrivateUsers` on the unit. |
| `extraPath`           | list of packages                      | `[ ]`                            | Packages added to the API service `PATH`, for the provider CLIs. |
| `syncIntervalMinutes` | unsigned int                          | `0`                              | Sets `ROLERADAR_SYNC_INTERVAL_MINUTES`. `0` defers to AI Settings. |
| `allowedHosts`        | list of strings                       | `[ "*" ]`                        | Sets `ROLERADAR_ALLOWED_HOSTS`. See [Restrict allowed hosts](#restrict-allowed-hosts). |
| `scheduler.enable`    | bool                                  | `true`                           | Run the `roleradar-scheduler` service. |

The module creates two systemd units, `roleradar` and `roleradar-scheduler`. Both run as a dynamic
user with `ProtectSystem=strict`, `ProtectHome` and `NoNewPrivileges`. The state directory has mode
`0700`.

Keep the secret key out of the Nix store with [sops-nix](https://github.com/Mic92/sops-nix). This
renders a dotenv file at activation time and passes it to systemd:

```nix
# roleradar.nix
{ config, pkgs, ... }:
{
  sops.secrets."roleradar/secret_key" = { };
  sops.templates."roleradar.env".content = ''
    ROLERADAR_SECRET_KEY=${config.sops.placeholder."roleradar/secret_key"}
  '';

  services.roleradar = {
    enable = true;
    host = "127.0.0.1";          # reachable only through a reverse proxy or tunnel
    syncIntervalMinutes = 360;
    environmentFile = config.sops.templates."roleradar.env".path;
  };
}
```

Generate the value for `roleradar/secret_key` with the Fernet command in
[Test Connection, key masking and encryption](#test-connection-key-masking-and-encryption).

To enable the CLI providers:

```nix
services.roleradar = {
  cliProviders = [ "claude" "codex" ];
  extraPath = [ pkgs.claude-code pkgs.codex ];
};
```

Check the services:

```sh
systemctl status roleradar roleradar-scheduler
journalctl -u roleradar -f
```

### Docker Compose

`deploy/docker-compose.yml` runs two containers from one image: `api` and `scheduler`. The image builds
the frontend, installs the backend with `uv`, and includes Chromium for the `custom` fallback.

```sh
echo "ROLERADAR_SECRET_KEY=<your Fernet key>" > .env
mkdir -p deploy/data
docker compose -f deploy/docker-compose.yml up -d --build
```

- **Data.** The compose file mounts `./data` (relative to the compose file, so `deploy/data`) at
  `/data`.
- **Permissions.** The container runs as UID 10001. On Linux, make the directory writable:
  `sudo chown 10001 deploy/data`.
- **Environment.** Each service reads `.env` from the repository root. The file is optional.
- **Port.** The host port comes from `PORT` in your shell and defaults to `8420`. The container always
  listens on 8420.

  ```sh
  PORT=9000 docker compose -f deploy/docker-compose.yml up -d
  ```

  Do not put `PORT` in `.env`. The file is also passed into the container and would change the port
  the app listens on, which breaks the port mapping.
- **Exposure.** The port is published on all host interfaces. To restrict it to the host, change the
  mapping in the compose file to `"127.0.0.1:8420:8420"`.
- **Health.** The `api` container has a health check. The `scheduler` starts after `api` is healthy
  and reaches it at `http://api:8420`.

### Plain systemd with uv

`deploy/roleradar.service` runs the API from `/opt/roleradar` as the `roleradar` user.

```sh
sudo useradd --system --home-dir /var/lib/roleradar --shell /usr/sbin/nologin roleradar
sudo git clone <repository-url> /opt/roleradar
sudo chown -R "$USER" /opt/roleradar
(cd /opt/roleradar/frontend && npm ci && npm run build)
(cd /opt/roleradar/backend && uv sync --frozen --no-dev)
sudo cp /opt/roleradar/deploy/roleradar.service /etc/systemd/system/
echo "ROLERADAR_SECRET_KEY=<your Fernet key>" | sudo tee /etc/roleradar.env
sudo chmod 600 /etc/roleradar.env
sudo systemctl enable --now roleradar
```

The unit expects `uv` at `/usr/local/bin/uv`, data in `/var/lib/roleradar` (via `StateDirectory`),
and an optional `/etc/roleradar.env`. It binds `0.0.0.0`. Change `--host` in `ExecStart` to
`127.0.0.1` when you front it with a proxy on the same machine.

The repository ships no scheduler unit. Create `/etc/systemd/system/roleradar-scheduler.service` as a
copy of the API unit with these changes, then enable it:

```ini
After=roleradar.service
Wants=roleradar.service
Environment=ROLERADAR_API_BASE_FOR_SCHEDULER=http://127.0.0.1:8420
ExecStart=/usr/local/bin/uv run --no-sync python -m roleradar.scheduler
```

Alternatively, skip the scheduler and run
`curl -fsS -X POST http://127.0.0.1:8420/api/sync -H 'Content-Type: application/json' -d '{}'` from a
systemd timer or cron.

For `custom` pages that need JavaScript, install Chromium where the service user can read it and
point the service at it:

```sh
sudo mkdir -p /opt/playwright
sudo PLAYWRIGHT_BROWSERS_PATH=/opt/playwright /opt/roleradar/backend/.venv/bin/playwright install --with-deps chromium
```

Then add `Environment=PLAYWRIGHT_BROWSERS_PATH=/opt/playwright` to the unit. Without Chromium, scrapes
of such pages fail and count as `scrape_errors`.

### Health check

```sh
curl -fsS http://127.0.0.1:8420/api/health
```

```json
{"status":"ok","version":"0.1.0"}
```

> **Note:** Any unknown path, including a mistyped `/api/...` path, returns the SPA's `index.html`
> with status `200`. Check the JSON body, not just the status.

### Reverse proxy

Terminate TLS at a proxy and forward to `127.0.0.1:8420`. `deploy/Caddyfile.example`:

```caddyfile
roleradar.example.com {
	reverse_proxy 127.0.0.1:8420
}
```

The equivalent nginx `location`:

```nginx
location / {
    proxy_pass http://127.0.0.1:8420;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 300s;
}
```

Keep the long read timeout. **Re-score** and some provider tests block until the model answers.

A proxy does not add authentication. Add it yourself, or use the tunnel below.

### Restrict allowed hosts

By default the API accepts any `Host` header. That leaves a browser on your network open to DNS
rebinding: a hostile web page can point its own domain at your server's address and then call the
API from your browser. Set `ROLERADAR_ALLOWED_HOSTS` to the names you actually use. The API checks
the `Host` header with Starlette's `TrustedHostMiddleware` and returns `400` for anything else.

```sh
ROLERADAR_ALLOWED_HOSTS=roleradar.example.com,localhost,127.0.0.1
```

On NixOS:

```nix
services.roleradar.allowedHosts = [ "roleradar.example.com" "localhost" "127.0.0.1" ];
```

The list is comma-separated, matches the host without the port, and accepts a leading wildcard such
as `*.example.com`. Include every name that reaches the API:

- The public hostname that your proxy or tunnel forwards.
- `127.0.0.1` and `localhost`, for health checks and for the scheduler (it calls
  `ROLERADAR_API_BASE_FOR_SCHEDULER`, `http://127.0.0.1:8420` by default).
- In Docker Compose, `api`, because the scheduler calls `http://api:8420`.
- Your LAN hostname or IP if you also open the app directly.
- In development, `localhost`, because the Vite proxy forwards the browser's host.

### Remote access: Cloudflare Tunnel and Cloudflare Access

RoleRadar has no login. Anyone who can reach the port can read your resumes, change providers, start
syncs and spend your AI quota. **Do not expose port 8420 to the internet**, and do not forward it
from your router.

To reach it from outside your network, put it behind a
[Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/)
and require a login with
[Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/policies/access/).

1. Bind RoleRadar to loopback: `host = "127.0.0.1"` on NixOS, or `127.0.0.1:8420:8420` in the
   Compose port mapping.
2. Create a tunnel on the server and route a hostname to it:

   ```sh
   cloudflared tunnel login
   cloudflared tunnel create roleradar
   cloudflared tunnel route dns roleradar roleradar.example.com
   ```

3. Point the tunnel at the app in `~/.cloudflared/config.yml`:

   ```yaml
   tunnel: roleradar
   credentials-file: /home/<user>/.cloudflared/<tunnel-id>.json
   ingress:
     - hostname: roleradar.example.com
       service: http://127.0.0.1:8420
     - service: http_status:404
   ```

4. Run it with `cloudflared tunnel run roleradar`, or install it as a service.
5. In Cloudflare Zero Trust, go to **Access > Applications**, add a **Self-hosted** application for
   `roleradar.example.com`, and add a policy that allows only your identity, such as your email address.

The scheduler calls the API over loopback or the Compose network, so Access does not block it.

## Backups

All state lives in `ROLERADAR_DATA_DIR`:

| Path                          | Contents |
|-------------------------------|----------|
| `roleradar.db`                | SQLite database: companies, jobs, rankings, providers, settings, sync history, and the extracted text of every resume. |
| `roleradar.db-wal`, `-shm`    | SQLite write-ahead log. Do not copy these by hand. |
| `resumes/`                    | The uploaded resume files. |

Ranking reads the extracted text stored in the database, so `resumes/` holds the originals for your
records.

Do not copy `roleradar.db` while the app runs. Use the SQLite online backup, which gives a consistent
snapshot including the WAL:

```sh
mkdir -p backup
sqlite3 data/roleradar.db ".backup 'backup/roleradar-$(date +%F).db'"
cp -a data/resumes backup/resumes
```

To restore, stop the service, replace `roleradar.db` with the backup, delete any leftover
`roleradar.db-wal` and `roleradar.db-shm`, restore `resumes/`, and start the service.

Back up `ROLERADAR_SECRET_KEY` separately. Without it, restored API keys cannot be decrypted.

## Debugging

Application logs go to stderr, so under systemd they are in the journal: `journalctl -u roleradar -f`.
Set `ROLERADAR_LOG_LEVEL=DEBUG` for more. Secrets, API keys and resume text are never logged. The lines
worth knowing:

```text
INFO roleradar.sync.orchestrator: sync 12 phase scraping -> ranking after 84.2s
INFO roleradar.sync.orchestrator: sync 12: rank selection resume=2 "Trading & Low-Latency": 412 eligible, 180 already ranked, 37 skipped (no description), 195 selected (tier0=150 tier1=20 tier2=25) provider=venice model=deepseek-v4-1-flash
INFO roleradar.ranking: verdict capped job=88 resume=2: Worth Applying/80 -> Stretch / Pivot/65 (comp_viability=0.12)
WARNING roleradar.ranking: ranking failed resume_id=2 job_id=91 company='Acme' title='Staff Engineer' provider=venice model=deepseek-v4-1-flash: RankingError: ...
WARNING roleradar.scrapers.builtin: builtin detail page failed url=https://builtin.com/job/... : 404
INFO roleradar.scrapers.builtin: builtin BuiltInNYC (C++): 40 cards, 37 descriptions fetched, 3 failed
INFO roleradar.sync.orchestrator: sync 12 finished status=succeeded stats={'ranked': 195, ...}
INFO roleradar.sync.orchestrator: sync 12: AI usage: 412 calls (3 with web search), 3.1M input / 0.4M output tokens
ERROR roleradar.sync.orchestrator: sync 13 failed: Ranking stopped: Venice: HTTP 402 insufficient balance (add credits at the provider) stats={...}
```

`Ranking stopped` means the provider returned 401, 402 or 403, or 10 jobs in a row failed. There is one
ERROR line and no traceback; rankings finished before the stop are kept. Top up or fix the key, then
sync again.

Failure messages are cut to 300 characters. The same sync log is also stored on the run and shown in
the UI.

## Testing

```sh
dev-test        # backend, frontend type check, frontend unit tests
dev-e2e         # browser end-to-end tests
dev-lint
```

- **Unit and contract tests** (`backend/tests`). They run against real HTTP, not patched clients.
  - `tests/mock_llm/server.py` is a mock LLM vendor server. Tests queue scripted responses per
    method and path and then assert on the recorded requests.
  - The CLI providers run against fake `claude` and `codex` executables placed on an isolated
    `PATH`. The real binaries never run.
  - Scrapers run against saved ATS responses in `tests/fixtures/ats/`.
  - Frontend tests use Vitest and Testing Library.
- **End-to-end tests** (`e2e/`). `e2e/mock_server.py` serves mock Greenhouse, Ashby, Lever, Hacker
  News, BuiltIn and LLM endpoints. The tests start the real app against it with the `ROLERADAR_*_BASE`
  variables, drive Chromium with Playwright, and make no external network calls. They cover two
  resumes ranking the same jobs differently, state that survives a reload, and AI discovery. The run
  takes roughly 15 seconds. Screenshots go to `e2e/artifacts/`. The tests rebuild `frontend/dist`
  when it is out of date.

## Architecture

See [README.org](README.org) for the component diagram, data model, sync pipeline, AI layer,
security model and roadmap.
