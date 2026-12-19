# Value per token: six stories (ideas, checked against this repo)

Source: ideas from an outside chat about measuring "value per token" instead of raw token counts, for this fleet and later for n-swarm.
Treat it as ideas only. Its numbers, ticket ids and code (TypeScript, other providers' prices, a Postgres events table) are not used.
Only what is in this repository counts. Checked against `main` on 2026-12-18.

Rules for every story below: this repo is public (no secrets, IPs or host names in code, tests, PRs or evidence); no GitHub Actions (tests run on the local fleet);
tests ship with each story; no new database (the orchestrator's task rows are the store); data that does not exist is shown as "no data", never as zero;
a model without a verified price has cost NULL, never a guess.

## What already exists (do not rebuild)

| Item | Where | State |
|---|---|---|
| Per-row `project`, `sprint`, `story`, `role`, `agent`, `model`, `tokens_in/out/total`, `tokens_cache_read/write`, `cost_usd`, `llm`, `started_at`, `finished_at` | `shared/tracking.py` `TRACK_COLUMNS`, both orchestrator back ends | built (DI-059 acceptance, tested) |
| Grouping by agent, machine, project, sprint, role, day, type, story, and a coverage object (LLM tasks with usage) | `shared/tracking.py` `summarise`, `GET /scrum/usage` | built |
| Claude usage and cost | `agents/claude_agent.py`: cache read/write and `total_cost_usd` from the CLI's own JSON (the CLI's estimate; a subscription is not billed per token) | built |
| DeepSeek cost from a price file, peak and off-peak, `verified` flag, unverified or missing model gives NULL and `cost_basis: unpriced` | `config/llm_prices.yaml`, `agents/deepseek_agent.py` | built, DeepSeek only |
| Codex and Antigravity usage | one total only (`codex`), input, output and a total that includes thinking (`agy`); no cost | partial |
| Local models | tokens from the server, `cost_usd` 0.0; time only as `started_at`/`finished_at` | partial |
| Opus blocked fleet-wide; one role may use it under a monthly cap with a fallback | `agents/claude_agent.py`, `config/roles.yaml` (`allow_opus`, `monthly_cost_cap_usd`, `warn_at`, `cap_fallback`) | built |
| A per-run `--max-budget-usd` flag | only inside the experiment harness (`scripts/llm_experiment.py`, DI-061); DI-058 step 3 (a per-run cap by role) is not started | not in normal runs |
| Routing classes and failover lists | `config/routing.yaml`, `agents/router.py`, `agents/failover.py` | built, no tier labels |
| Measured facts | DI-058: 98.8% of tokens are input, context re-read on every turn of a file-editing run is the main cost; DI-061: `lean` flags cut cost 52% on one fixture | recorded |

Not built: attempt number, rework flag, pricing version, cache savings, tier labels, per-story caps, a documented read shape, a stated baseline.
DI-059 is built and tested but still shows "in progress" on the board; DI-058 stays the umbrella (steps 3 and 7 are partly covered by stories 4 and 5 below).
DI-076 to DI-078 are about why DeepSeek backend and integrator runs fail or hang; story 1 only reads their outcomes (failed, stalled, applied nothing), it does not diagnose them.

## Order and dependencies

1 story cost, then 2 prices, then 3 tiers and 6 baseline (6 needs the verified prices of 2), then 4 budget guard (needs 1 and 2), then 5 read API (needs 1 to 4 for its fields; a field whose story has not landed is null).

## 1. Story cost: attempts and rework

Gap: rows already carry story, project, sprint and role. They do not say which attempt a row is, or whether it was rework.

- New nullable columns on the task row: `task_key` (the plan's key, for example `t1`, `integrate:t1`, `validate`, `review`), `attempt` (integer), `is_rework` (0 or 1), `rework_reason` (`review_rejected`, `tests_failed`, `stalled`, `failed`). The plan runner in `shared/scrum_flow.py` sets them in the payload; `shared/tracking.py` stores them; both back ends get the same columns.
- `attempt` is 1 for the first row of a (story, task_key) and one more for each later row of the same pair. A row is rework when it follows a rejected review, failed validation or tests, a stalled or timed-out run, or a failed run of the same story. A first attempt is never rework.
- Rows written before this change keep `attempt`, `is_rework` NULL and show as "no data", never 0.
- A function (and the usage summary) returns cost per story: total over all attempts including rework, the rework part, row count, and the number of rows with no cost. When every row has no cost the total is "no data".
- Tests: attempt numbering across three runs of one task; each rework reason; first attempt not rework; old rows NULL; story cost with a rework row and with an unpriced row; same behaviour on both back ends.

## 2. Prices: verified, versioned, with cache savings

Gap: only DeepSeek has a price table. Claude's cost is the CLI's estimate; Codex and Antigravity have none.

- `config/llm_prices.yaml` gets sections for Claude, Codex and Antigravity models the fleet uses, each entry `verified: true` only after reading the provider's official price page, with the page address and the date read in a comment. A model whose price cannot be verified (a subscription CLI with no published per-token price) stays unlisted: cost NULL, `cost_basis: unpriced`. No guessed price anywhere.
- Local models: `cost_usd` 0.0 with `cost_basis: local`, and the model's own time (total and generation seconds) recorded on the row. No money is shown as saved from a local model.
- Each row is stamped with `pricing_version` (a version string kept in the price file; bump it on every price change). Rows written before are NULL: "no data".
- `cache_savings_usd` = `tokens_cache_read` x (fresh rate - cache-hit rate) / 1,000,000, NULL when the model is unpriced or either rate is missing. A cache-write premium, when the file lists a write rate, is shown as its own line and is not netted into the saving.
- Where the CLI's own cost and our computed cost both exist, the row keeps the CLI's `cost_usd` and the report states the basis (`cli_estimate` or `table`).
- Tests: each verified model prices a known token mix to a hand-computed number; unverified gives NULL; version stamp present; savings number for a known cache-read count; local model 0.0 with time; peak and off-peak DeepSeek still correct (existing tests stay green).

## 3. Tiers: economy, balanced, reasoning

Gap: `config/routing.yaml` names models but has no tier.

- A `tiers:` map in `config/routing.yaml` gives every model named in `classes`, `fallbacks`, `local.models` and `config/roles.yaml` one of `economy`, `balanced`, `reasoning`. A model with no tier reports as `untiered`; a test fails when a model is added to the routing or roles files without a tier.
- `GET /scrum/usage` accepts the grouping `tier` and returns, per tier, the share of calls and the share of spend. Spend share counts only priced rows and says how many calls were left out; with no priced rows it is "no data".
- No target mix is set. The first real report (calls and spend per tier over the last 30 days, with the input-token share beside it) is the story's evidence: DI-058 found 98.8% of tokens are input, so the report must show whether tier choice moves cost at all. Before reporting, settle what `tokens_in` means per provider (see story 5): the 98.8% figure may mix cached and uncached input.
- Tests: every routed model has a tier; shares add up to 100% of the counted rows; unpriced rows excluded and counted; a row with no model is `untiered`.

## 4. Budget guard per story

Gap: nothing caps a story. The only caps are the monthly Opus role cap and, in experiments, a per-run flag.

- Config per project in `config/scrum_projects.yaml`: `budget: {soft_usd, hard_usd, sprint_usd}`. Absent means off (default off); `sprint_usd` is optional and informational (a sprint total to report against; nothing stops at it). Tests prove nothing changes when it is absent.
- Soft cap crossed: the story is flagged on the usage summary and the board digest; nothing stops.
- At 80% of the hard cap: no more retries or reruns for the story (a new row with `attempt` above 1 is refused), the story's open tasks go to `needs_human`, and a note of at most 600 characters is attached: which task keys failed, the last error line of each, the attempts, the cost so far. The note is redacted of anything that looks like a secret. The backlog row is not edited; the story shows as needs_human in the usage summary.
- At 100% of the hard cap no new task for the story starts.
- Cost is read from rows as story 1 defines it. Rows with no cost do not count as zero: the guard works on known cost and marks the story "cost incomplete".
- `budget_exceeded` is set on rows written after the cap.
- Guard events are recorded, not only acted on: a small table in the orchestrator's existing database (no new database) with `story`, `sprint`, `project`, `at`, `kind` (`soft_flag`, `stop_80`, `block_100`, `strike_escalation`), and `cost_usd_at_event` (null when cost is incomplete). No free text and nothing redacted needs storing; the 600-character note stays on the story. Test: each kind writes one event, once.
- Tests: off by default; soft flag; 80% stops retries and writes the note; 100% blocks; incomplete cost marked; redaction.
- Reading of the request to check: the 80% trigger is on the hard cap, the soft cap only warns.

### Two-strike rule (proposal only, not built by this story)

After two failed attempts of the same task key, the third attempt goes to a stronger model with a condensed error trace. Check against the existing cost policy:

- Conflict: Opus is blocked fleet-wide and only the product-owner role may use it under its monthly cap. "Stronger" can therefore never mean Opus for a developer role. In practice it means Sonnet when the first two attempts ran on a smaller model (Haiku, DeepSeek, a local model). When the first two already ran on Sonnet there is no stronger allowed model: the task goes to `needs_human`.
- Conflict: today's failover lists for coding go to `agy` then `codex`, and `codex` is read-only here; those are not stronger. The rule needs its own ladder, not the failover list.
- Privacy guard: escalation never moves private work to a non-private provider; escalating to Claude is allowed.
- The condensed trace must be redacted like the budget note and capped in size.
- DI-058 asked the owner whether a failing cheap run may fall back to a stronger model automatically or must stop and ask. Owner answered on 2026-12-19: yes, automatically, with the choices below. It is still a proposal: no story is queued until the owner asks for one.

Owner choices (2026-12-19):

- **Strikes:** two failed attempts of the same task key on the cheap tier; the third attempt runs one tier up.
- **What counts as a strike:** failing tests, a reviewer rejection, and infrastructure errors (timeouts, the 1800 s limit). A task that ends with no file edits or no PR does not count.
- **After the stronger model fails, or when the first attempts already ran on the strongest allowed model:** stop. The story goes to `needs_human` with the cost and attempt summary from the budget guard. Opus is never used.
- **Connection blips:** a lost connection to the orchestrator with no failed task row counts as nothing. Only an infrastructure error that ended a task row as failed is a strike.
- **Soft cap:** the stronger attempt may go over the story's soft cap (it only warns). The hard cap and the 80% stop still apply.
- **Replanning:** the strike count resets when a story is replanned; the cost stays in the story's total.

## 5. A read API for consumers (Vantage, n-agents)

Gap: `GET /tasks/{id}` returns the whole task row and `GET /scrum/usage` returns grouped sums. No documented, tested per-call shape exists.

- Read-only endpoints, all with `schema_version` at the top of every payload (a string; bumped on any change of the keys):
  - `GET /usage/calls`: one row per call with ids (`story`, `sprint`, `project`, `role`, `agent`, `task_key`), `model`, `tier`, `tokens` (`fresh`, `cache_read`, `cache_write`, `out`, `reasoning`), `cost_usd`, `cost_basis`, `cache_savings_usd`, `pricing_version`, `latency_seconds`, `attempt`, `is_rework`, `status`, `budget_exceeded`, `finished_at`. Filters: story, sprint, project, since, until, limit with a cursor.
  - `GET /usage/stories`: per story `story`, `project`, `sprint`, `cap_usd` as `{soft, hard}` (null when no budget is configured), `spent_usd` (known cost over all attempts), `cost_incomplete` (true when any row has no cost), `rows_without_cost`, and `attempts[]`. Each attempt has `task_key`, `n` (the attempt number of that task key, as DI-126 counts it), `cost_usd`, `rework` (bool), `tier`, `tokens` (`fresh`, `cache_read`, `cache_write`, `out`, `reasoning`) and `finished_at`.
  - `GET /usage/sprints`: per sprint `project`, `sprint`, `budget_usd` (the optional `sprint_usd`, else null), `spent_usd`, `cost_incomplete`, `guard_events[]` (as recorded by story 4) and `pricing_versions[]` (every version that priced a row of the sprint).
  - Story `points` and the story's closed flag are NOT in this API. They live in the private planning repo, which this public repo does not read. The consumer (Vantage) joins them from its own board data.
- Fresh input: for Claude, `agents/claude_agent.py` stores `tokens_in` as the uncached input only (cache read and write are separate columns), so fresh = `tokens_in`. The board note in `orchestrator/main.py` still says Claude `tokens_in` includes the cached re-read, and DI-058's 98.8% input figure was measured before this was pinned down. The story must settle, per provider and per period, what `tokens_in` means, correct the note, and say in the documentation which rows are which. For Codex (one total) and Antigravity (total includes thinking) fresh input is null. `reasoning` is filled only where a provider reports it (a new nullable column), else null.
- Access follows `GET /scrum/usage` (same secret-key rule); the endpoint changes nothing.
- Every field the system does not know is `null`; zero is used only for a measured zero. `latency_seconds` is `finished_at - started_at`, null when either is missing.
- The shape is written in `docs/usage-api.md`. A contract test fails when the response keys and the documented keys differ, and a second test shows null (not 0) for unknown fields. No secrets, no host names, read-only.

## 6. Honest baseline

Gap: no figure exists for "what this sprint would have cost without caching and routing". (`baseline` in the experiment harness means the unmodified flags, a different thing.)

- Definition, written in this document and in the code docstring: baseline cost = for every priced call of the sprint, all input tokens (fresh + cache read + cache write) at the fresh input rate of ONE named reference model (config key `baseline_reference`, a model with a verified price), plus output tokens at its output rate, with no cache discount and no routing (every call as if it ran on that model).
- Calls with unknown tokens or no reference price are left out and counted ("n of N calls included").
- Everywhere the figure is shown it carries `estimate: true`, the basis text ("same tokens, <model>, no cache, no routing") and the included-call count. A sprint with no included calls shows "no data".
- Actual cost beside it is the sum of known row costs; the difference is shown only when both are known.
- Tests: a hand-computed example with a cache and a routed call; excluded calls counted; label present in the API output; "no data" case.
