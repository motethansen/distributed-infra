# distributed-infra — Architecture

**As of 2027-01-02.** The current, running architecture of the fleet. This is the "how it
actually works now" reference; design rationale lives in [rqlite-failover.md](rqlite-failover.md),
the track history in [ROADMAP.md](ROADMAP.md), who may use which agent in
[AGENT_ROSTER_AND_ACCESS.md](AGENT_ROSTER_AND_ACCESS.md), and how to run it yourself in
[SETUP.md](SETUP.md). Secrets handling is in [SECURITY.md](SECURITY.md).

Addresses in this document are placeholders (`<mac-mini-ip>` and so on). Yours come from
`tailscale ip -4` on each machine and live in your gitignored `.env` and `config/machines.yaml`.

---

## 1 — What it is

A personal **distributed task queue with a worker fleet**, running across home
machines on a private **Tailscale** network. The contract is a single **queue**:
producers create tasks, workers pull the ones they can run, CLI agents do the
reasoning, results write back to the same task row. Control flows one direction —
**human → queue → worker → agent** — with no agent-to-agent hierarchy.

The queue is **highly available**: its state lives in a Raft cluster of 3 voters (two always-on home
machines and one cloud Docker host, all on the tailnet) and the orchestrator API runs
active-active, so **the fleet survives any single voter failing, including the home internet
connection going down** (demonstrated live). Laptops are never voters, so they can be switched off.

Stack: FastAPI · httpx · Pydantic · **rqlite** (Raft-backed SQLite) · subscription-CLI agents.

---

## 2 — Fleet topology

Tailscale tailnet (`<tailnet>.ts.net`). Auth between services is a shared
`SECRET_KEY` in an `x-secret-key` header. Machine liveness in `/machines` is derived
from Tailscale itself (`tailscale status`), with worker-poll recency as a separate
`worker_active` signal.

| Machine | Tailscale IP | Role in the system | Supervision |
|---|---|---|---|
| **mac-mini** | `<mac-mini-ip>` | orchestrator + worker + **rqlite voter** + WhatsApp bridge + WAHA + Vantage monitor | launchd |
| **pop-os** | `<pop-os-ip>` | orchestrator + worker + **rqlite voter** (a desktop, always on) | systemd `--user` (lingering) |
| **thinkpad-x1** | `<thinkpad-ip>` | orchestrator + worker + rqlite **non-voting replica**. A work laptop that may be switched off. | systemd `--user` (lingering) |
| **cloud Docker host** (a small droplet) | `<droplet-ip>` | **rqlite voter** only, in Docker | Docker `--restart unless-stopped` |
| **macbook-pro** | `<macbook-ip>` | owner's own machine: dev checkout, `dis-agent` / `da` CLIs. An **optional worker**: it takes work only while it is awake and online. Never relied on. | launchd |

- **mac-mini** is the always-on primary (orchestrator, WhatsApp bridge, Vantage, one voter).
- **pop-os** is the always-on secondary (second orchestrator, one voter).
- **thinkpad-x1** is a work laptop, used together with the MacBook. It runs an orchestrator, a worker and a
  non-voting replica, but the fleet never depends on it, and it can be switched off at any time. Its orchestrator
  and worker simply drop out of the failover lists. It was a voter until 2027-01-01.
- The **cloud Docker host** is the third Raft vote. It has no compute role, and rqlite listens
  **only on its Tailscale address**, never on a public interface. It keeps the queue writable
  when the home internet or router is down, because mac-mini and pop-os are still 2 of 3.
- **macbook-pro** submits work and reviews it. It is not an rqlite node. It also runs an **optional
  worker** (agent, script, test and lint tasks; no Flutter or build tasks) that takes work only while
  the laptop is awake and online. mac-mini and pop-os are the always-on workers, and nothing may
  depend on the MacBook or the thinkpad. Tasks prefer mac-mini by default, so the MacBook mostly takes overflow, or
  tasks pinned to it. A task claimed by a laptop that then sleeps is only reclaimed after the stale
  limit (6 hours), so switch the worker off before closing the lid: a local on/off command stops it
  and keeps it off across logins until it is switched on again.

The earlier design used a Synology NAS as the third voter. The NAS was decommissioned
on 2026-11-01 and replaced by the cloud Docker host; nothing in the running system refers to it.

Two kinds of checkout: development happens on the owner's laptop; mac-mini, pop-os and thinkpad run the
live services from `~/Projects/distributed-infra` and deploy with `git pull --ff-only` followed by
a service restart. Story work for the Scrum desk is built in a **separate** clone
(`~/Projects/distributed-infra-stories`), so an unreviewed branch is never loaded by a restart.

---

## 3 — The HA queue (rqlite cluster)

The queue is an **rqlite Raft cluster** (v10.2.7) with **3 voters** and any number of non-voting replicas. Each
node serves HTTP on **:4001** and runs Raft on **:4002**, advertising its tailnet address. Writes route to the
elected leader (any node forwards); a write is durable on a **quorum (2 of 3 voters)** before it acks. Any one
voter can be down. A non-voting replica holds a full copy and gives its orchestrator a local node, but it
never counts toward quorum, so it can go away freely.

| Node | Role | How it runs | Data |
|---|---|---|---|
| mac-mini | voter | Docker `rqlite/rqlite`, ports published **only on its Tailscale address** (`-p <tailscale-ip>:4001:4001 -p <tailscale-ip>:4002:4002`), restart `unless-stopped` | named volume |
| pop-os | voter | native Linux binary `~/rqlite/rqlited`, systemd user unit `rqlite-node.service` ([template](../scripts/rqlite-node.service.example)) | `~/rqlite-data` |
| cloud Docker host | voter | Docker `rqlite/rqlite`, ports published **only on its Tailscale address** | named volume |
| thinkpad | non-voter | same native binary and unit as pop-os, with `-raft-non-voter` added | `~/rqlite-data` |

Nodes join over the **Raft** port (`-join <peer-ip>:4002`; rqlite v10 rejects the HTTP port and
the `http://` scheme). The schema is one `tasks` table plus the Scrum tables; the orchestrator creates
them at startup (`ensure_schema`). Design notes and the history of this choice: [rqlite-failover.md](rqlite-failover.md).

**Validated:** cross-node replication; a chaos drill (250 tasks, 8 concurrent claimers, leader hard-killed
3 times under load: 0 double-claims, 0 losses, always back to 3/3); leader election in about 4 s.

**Check it:** `curl -s "http://<mac-mini-ip>:4001/nodes?nonvoters&timeout=3s"` should list 3 voters plus the
thinkpad as a non-voter, all reachable (the thinkpad shows as unreachable while it is switched off, which
is fine). The `timeout=3s` matters: without it `/nodes` waits on any unreachable member.

## 4 — Orchestrator (active-active)

Three orchestrator instances front the same rqlite queue. Each is stateless given the
cluster, so all serve identical results.

- **mac-mini** — launchd `com.techstartups.orchestrator`, port 8000.
- **pop-os** — systemd `--user` `orchestrator.service`, port 8000.
- **thinkpad** — systemd `--user` `orchestrator.service`, port 8000. Optional: the laptop may be off.
- All: `QUEUE_BACKEND=rqlite`, `RQLITE_URL=http://<THIS_TAILSCALE_IP>:4001` (each talks to its
  local rqlite node; followers forward writes to the leader). A node that is a non-voter works the same
  way for its orchestrator.

Backend selection is one line in `orchestrator/main.py`:
`QUEUE_BACKEND=rqlite` → `import db_rqlite as db` (else the aiosqlite `db`). The rqlite
backend (`orchestrator/db_rqlite.py`) mirrors `db.py`'s signatures over rqlite's HTTP
API (`/db/execute`, `/db/query`, `/db/request`).

**Key endpoints:** `POST /tasks` (create), `POST /tasks/claim` (worker atomic pull),
`/tasks/{id}/complete|fail|needs-human`, `GET /tasks`, `GET /machines`, `GET /health`.

---

## 5 — Request & data flow

```
   Ingress                Orchestrator API            Queue (Raft)          Workers            Agents
 ┌───────────┐   POST    ┌────────────────┐  db_rqlite ┌──────────────┐  claim ┌─────────┐  dispatch ┌──────────┐
 │ WhatsApp  │──/tasks──▶│  mac-mini :8000│──HTTP────▶│  rqlite :4001 │◀──────│ workers │──────────▶│ claude / │
 │ bridge    │           │       ⇅        │  execute  │  (leader gets │  pull  │ (poller)│           │ codex /  │
 │ da CLI    │──────────▶│ pop-os :8000   │  query    │   the write)  │───────▶│  ×3     │           │ agy / …  │
 │ schedulers│  (either) │  ACTIVE-ACTIVE │  request  │  ● ● ●  2/3    │        └────┬────┘           └──────────┘
 └───────────┘           └────────────────┘           │  quorum       │             │ complete/fail/needs_human
                                                       └──────────────┘             ▼  → back to the task row
```

1. A producer `POST`s a task to **either** orchestrator (bridge/CLI/scheduler).
2. The orchestrator writes it to rqlite (its local node forwards to the leader).
3. Workers **poll `/tasks/claim`** on their preferred orchestrator (failover list),
   which runs the atomic claim on rqlite and hands back one task.
4. The worker dispatches to the matching handler (`worker/handlers/<type>.py`), which
   may shell out to a CLI agent, then reports `complete`/`fail`/`needs_human` — which
   writes back to the same rqlite row.
5. The producer polls the row and relays the result (e.g. WhatsApp reply).

---

## 6 — Task model

**Lifecycle:** `pending → claimed → in_progress → done | failed | needs_human`.
Claiming is **atomic** — a single `UPDATE … WHERE id=(SELECT … LIMIT 1) AND
status='pending' RETURNING *` via rqlite `/db/request`, linearizable through Raft, so
no task is ever claimed twice (even with orchestrators running active-active).

**Placement (#5b):** agent-style tasks default to `_preferred_machine=mac-mini`; other
capable workers may claim only after a 20s overflow grace. A hard `_target_machine` pin
overrides. Ordering: `priority DESC, created_at ASC`. Capability-scoped — a worker only
claims task types it advertises (iOS builds → mac-mini, Android → thinkpad, etc.).

**Handlers are auto-discovered:** task type `X` runs `worker/handlers/X.py::handle_X()`;
drop in a file and the type exists. **24 types** across build / dev / agent / content /
info / reasoning-autonomy (`plan`, `project`) / finance / composites.

---

## 7 — Workers & failover

Each worker (`worker/main.py` + `worker/poller.py`, port 8001) polls every 10s and
claims by capability, with a concurrency cap (overflow to peers).

**Multi-orchestrator failover (#20 Phase 3):** the poller takes `ORCHESTRATOR_URLS`
(comma-separated), uses the last-known-good endpoint, and fails over to the next on any
connection error — so a worker keeps claiming/reporting even if one orchestrator is
down. Set to `http://<pop-os-ip>:8000,http://<thinkpad-ip>:8000,http://<mac-mini-ip>:8000` on the
pop-os and thinkpad workers.
A switched-off machine in the list is just skipped. Demonstrated live: mac-mini orchestrator stopped →
thinkpad worker kept processing via thinkpad's orchestrator.

| Worker | Supervision | Endpoints |
|---|---|---|
| mac-mini | launchd `com.techstartups.worker` | single (dies with mac-mini anyway) |
| pop-os | systemd `--user` `infra-worker.service` | pop-os, thinkpad, mac-mini (failover) |
| thinkpad | systemd `--user` `infra-worker.service` | pop-os, thinkpad, mac-mini (failover) |
| macbook | launchd `com.techstartups.worker` | mac-mini, thinkpad (failover) |

---

## 8 — Agents & model routing

One runner (`agents/runner.py`) fronts subscription-CLI agents — **claude, codex, agy,
deepseek, content, social** — the CLIs use their own login sessions, DeepSeek uses
`DEEPSEEK_API` (only `claude` is multi-turn). Groq was removed 2026-10-28. When a caller routes by `task_kind`/`sensitivity`,
`config/routing.yaml` picks the cheapest agent+model:

- privacy / coding / planning → `claude · sonnet` · reasoning/bulk → `deepseek` · mechanical → `claude · haiku`
- **Privacy guard (hard):** email/finance/calendar/personal never leave to DeepSeek (China-hosted).
- **Failover:** when the routed agent is unavailable (usage/session limit, rate limit, quota,
  not logged in) the task moves down its class's `fallbacks` list in `routing.yaml`
  (e.g. claude → codex → agy). The limited agent is skipped until the reset time it
  reported (`data/agent_cooldowns.json`, per machine). Timeouts and real errors do not
  fail over. Multi-turn chats send their recent `history`, so the next agent picks up
  mid-conversation; the reply says who answered. See `agents/failover.py`.
- **DeepSeek is text-only.** It has no shell or file access, so a developer task for it returns code as text and a
  Claude integrator applies it. If it answers an agentic prompt with a tool call written out as text, the agent retries
  once, then fails the run (`printed a tool call as text`) and the task moves to Claude Sonnet, which can edit files;
  Claude is tried first; if Claude is unavailable or already tried, the rest of the normal chain follows (which may include codex). No cooldown is set, so DeepSeek keeps answering plain questions.
- **Harness access (`clients/fleet-mcp`):** a stdio MCP server registered in Claude Code (so
  T3 Code's Claude threads), Codex, OpenCode and Antigravity gives them `fleet_ask` /
  `fleet_result` / `fleet_tasks` / `fleet_machines`. It submits `agent_run` tasks, so the
  failover above applies; named conversations are kept locally and can be continued from a
  different harness.
- **Opus is reserved for the Product Owner role** and is capped per day; every other role defaults to **Sonnet** (`config/roles.yaml`).

Headless `claude` needs the workspace trusted + an active login on each worker; a lapsed
login is a recurring failure mode (on macOS the CLI keeps its login in the Keychain, which a launchd job can fail to unlock).

---

## 9 — Ingress / interfaces

- **WhatsApp bridge** — `services/whatsapp-bridge/bridge.py` on mac-mini (:3001) + WAHA
  Docker (:3000, NOWEB). Self-chat commands → tasks; polls results → replies. Family
  roster (#17), morning-brief scheduler. A `FAILED` WAHA session needs `/restart`, not
  `/start` (see Troubleshooting in the README).
- **`da` CLI** (`orchestrator/da.py`) — terminal control (queue, status, review, resolve).
- **Direct HTTP API** — any client with the secret key.

---

## 10 — Failure behavior

| Event | Queue writable? | Fleet impact |
|---|---|---|
| **mac-mini down** | ✅ yes (pop-os + cloud host = quorum) | pop-os orchestrator + worker keep running (failover); WhatsApp down (bridge is on mac-mini); mac-mini-pinned tasks wait |
| **pop-os down** | ✅ yes (mac-mini + cloud host) | mac-mini orchestrator + worker keep running; tasks pinned to pop-os wait. **Linux CI stops too**: pop-os hosts the Linux runners (section 14), and a reboot shows them offline for a minute or two |
| **thinkpad switched off** | ✅ yes (it is not a voter) | none: its orchestrator and worker drop out of the failover lists. Tasks pinned to it (Android builds) wait. CI is unaffected: it hosts no runners and no CI cron jobs (section 14) |
| **cloud host down** | ✅ yes (mac-mini + pop-os) | none: it is voter-only. Losing it AND the home internet together is the case to watch |
| **home internet down** | ✅ yes (mac-mini + pop-os are still 2 of 3) | cloud-hosted services keep running; agents that need their provider's API stall |
| **macbook sleeps or goes offline** | ✅ yes | it stops polling and the fleet carries on; a task it had already claimed waits for the stale limit (6 hours) before it is reclaimed, so switch the worker off first |
| **any 2 voters down** | ❌ no quorum → read-only | fleet stalls (3 voters tolerate 1, not 2) |
| **network partition** | majority side writable; minority read-only | Raft prevents split-brain |

---

## 11 — Key paths & operations

| What | Where |
|---|---|
| Orchestrator API | `orchestrator/main.py` · backends `orchestrator/db.py` (sqlite) / `orchestrator/db_rqlite.py` (cluster) |
| Worker | `worker/main.py` · `worker/poller.py` · handlers `worker/handlers/<type>.py` |
| Agents | `agents/runner.py` + `agents/*_agent.py` · routing `config/routing.yaml` |
| Machine roster | `config/machines.yaml` (gitignored, per-host) |
| rqlite runbook / design | [rqlite-failover.md](rqlite-failover.md) · unit template `scripts/rqlite-node.service.example` |

**Rollback:** the pre-cutover SQLite snapshot (`~/Projects/distributed-infra/data/queue.db`)
is untouched. Reverting = set `QUEUE_BACKEND=sqlite` where it is actually defined and restart. Removing it is not
enough: the default is `sqlite` only when NEITHER the service definition (plist `EnvironmentVariables`, unit `Environment=`)
NOR `.env` sets it, and a `QUEUE_BACKEND=rqlite` line in `.env` keeps the cluster in use. Check both places, then restart
(launchd: bootout + bootstrap; systemd: `systemctl --user restart orchestrator`).

**Decommissioned (2026-07-12):** the Phase-1 Litestream replication (the stopgap before
rqlite) has been removed now that the cluster is live — the `com.techstartups.litestream`
launchd job on mac-mini is stopped and disabled, and the thinkpad replica deleted. The
pre-cutover `queue.db` snapshot is kept for cold rollback.

---

## 12 — What's HA, and what isn't

**HA now:** queue data (3 Raft voters, survives 1 loss) · orchestrator API (active-active) ·
worker task loop (endpoint failover). The SPOF that started #20 — *primary down = fleet
dead + data lost* — is closed and demonstrated closed.

**Still single-instance (by design / low value):** the WhatsApp bridge (co-located with the
mac-mini orchestrator; both fail together) and the `da` CLI are single-endpoint. A Tailscale
MagicDNS name for the orchestrator would be a convenience but isn't required — client-side
failover already covers it.

### Queue cluster operations

All three voters are addressed by **Tailscale IP** (LAN addresses drift; `/machines` shows each machine's
current LAN IPs and whether Tailscale reaches it directly or through a relay).

- **Version:** all nodes run the same rqlite version. v10.2.7 has **no promote/demote command**, and simply
  restarting a node with the flag changed does nothing (it keeps the role saved in its Raft state). To change
  a node between voter and non-voter: stop it, `DELETE /remove` it **on the leader**, then start it again
  with or without `-raft-non-voter` and `-join <other-node>:4002`, **keeping its existing data directory** so it
  catches up from its own log. Change one node at a time and promote the new voter before demoting the old
  one, so there are never fewer than 3 voters. Afterwards run `PRAGMA quick_check` on every node
  (`/db/query?level=none&q=PRAGMA%20quick_check`); each should answer `ok`.
- **Do not wipe a node's data directory to resync it.** On pop-os, twice, a node started from an empty
  directory restored from the leader's snapshot and its local `db.sqlite` came up `database disk image is
  malformed` (reads that go to the leader still worked, so it is easy to miss; `/health` on that node's
  orchestrator showed `degraded`). The cause was not found. A node that rejoined with its existing data
  directory was fine.
- **Changing a node's advertised address:** restart it with the new `-raft-adv-addr` and `-join` while a
  quorum is running.
- **Before any membership change:** `curl <LEADER_TAILSCALE_IP>:4001/db/backup -o ~/Backups/rqlite-queue-<date>.sqlite`.
  Ask the **leader**: a follower answers `500`, and the file it leaves is a 26-byte error message, not a backup.
- **Never** publish 4001/4002 on a public interface: rqlite here has no authentication. Reach it over Tailscale only.
- Leadership sits wherever the last election put it (it may be the cloud host); it does not matter for
  correctness. `.stepdown <node>` in the rqlite CLI asks for a move but did not take effect in testing, so do
  not rely on it.

---

## 13 — The Scrum desk (planning and delivery on top of the queue)

On top of the task queue sits a Scrum layer driven by the `dis-agent` CLI
(`scripts/dis-agent`, `scripts/dis_agent.py`). It turns a request into reviewed, merged work:

| Step | Command | Who |
|---|---|---|
| Propose stories | `dis-agent po` | Product Owner (Claude Opus, capped per day) |
| Plan a story: tasks, roles, machines, order | `dis-agent plan` | Scrum Master (Claude Sonnet) |
| Approve exactly that plan | `dis-agent approve` | the owner |
| Run it | `dis-agent go` | developers on mac-mini / thinkpad |
| Independent acceptance tests | `dis-agent validate` | tester (agy) |
| Code review | `dis-agent ask --role reviewer` | reviewer (Codex, read-only) |
| Close | `dis-agent close` | **only the owner**, after seeing validation and review |

Rules the desk enforces: plans are bound to a digest, so editing the story or tasks voids the approval;
stories build in a separate clone and branch (`dis/<project>-<sprint>-S-<n>`); a story closes only on the
owner's confirmation; DeepSeek never sees private data (the privacy guard in `config/routing.yaml`).
Roles and who may use which agent: [AGENT_ROSTER_AND_ACCESS.md](AGENT_ROSTER_AND_ACCESS.md).
Plans, reviews, validations and run records are kept in the owner's notes repository (vizneoprojects), next to the backlog and
sprint notes: `data/scrum/<project>` in a checkout is a link to `<project>/_scrum/` there (`dis-agent link-plans`), and
`dis-agent` pulls before and commits and pushes after every command (`dis-agent plans-check` says what is missing).
Raw agent output (`*.textout.json`) is not recorded.

The **Vantage** monitor (a separate service) shows the board and each component's health. Every component
reports status, availability and errors to Vantage with the drop-in reporter in `clients/fleet-mcp/vantage_reporter.py`.

---

## 14 — CI hosting

Tests for the product repositories and for this one run on the fleet's own machines, not on GitHub's. There are three
mechanisms. **pop-os is the primary CI host for all of them**; the thinkpad hosts none of the first two, so it can be
switched off without losing CI (checked on 2027-01-02 by stopping its services and by rebooting pop-os).

| Mechanism | Where it runs | What it does |
|---|---|---|
| GitHub self-hosted runners | pop-os (six runner services for four repositories, three of them for the busiest); mac-mini (macOS-only jobs and overflow) | Take the jobs of repositories whose workflows use `runs-on: [self-hosted, ...]`. |
| Cron CI (`ci-watch.sh`, every 3 minutes) | pop-os, four cron lines | Repositories that are not on GitHub Actions: a watcher runs the stages against each new commit and reports a status. |
| `ci-watch.timer` (`scripts/ci_watch.py`) | pop-os and thinkpad (systemd `--user`), mac-mini (launchd, as a fallback) | Tests and secret scan of this repository's pull requests. See [local-ci.md](local-ci.md). |

**Runner labels.** A runner carries `self-hosted`, `Linux`, `X64` plus what a workflow asks for: `fleet` (any machine in
the pool may take the job), `flutter`, and a per-machine label (`popos`) that a workflow can use to pin a job. Labels
are changed with the GitHub API (`POST` / `DELETE` on a runner's `labels`), so moving a repository's CI between
machines is a label change, not a workflow change. Add `fleet` only after the repository's own jobs have passed there.

**What a clean Linux runner needs that a long-lived one hid**

- **A pinned locale.** The pop-os login locale is `en_SG`, which formats Singapore dollars as `$12.50` where `en_US`
  gives `SGD 12.50`; two web tests failed deterministically on it. Each runner's `.env` sets `LANG=en_US.UTF-8`,
  matching the machines that ran CI before. A test that depends on the locale should pin it itself as well.
- **Pinned Python packages.** A new runner installs the newest releases, which made an OpenAPI snapshot test fail.
  A constraints file (`pip install -c`) keeps every runner on the same versions.
- **Toolchains from the runner's environment** (`~/.config/fleet-path.env`: dart, flutter, node, wrangler), plus Docker
  for jobs that start a `postgres:16` service container.

**Operating a runner**

- The units use `KillMode=process`, so `systemctl --user restart` leaves the old listener running and the new one
  logs *A session for this runner already exists*. To restart one: check that no `Runner.Worker` process belongs to it,
  `stop` the unit, `TERM` the remaining `Runner.Listener` of that directory, then `start`. Never do this while it is busy.
- After a reboot a runner can show **offline** for a minute or two, for the same reason: GitHub still holds the old
  session. It reconnects by itself.
- Changes to a runner's `.env` only apply after such a restart.

**Single points of failure.** With the thinkpad's runners gone, the Linux jobs of every repository have one host. If
pop-os is down they wait (mac-mini's runners only take jobs that fit them), and a pull request simply stays pending. To
add capacity, register another runner on a different machine with the same labels.
