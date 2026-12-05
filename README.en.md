[English](README.en.md) | [中文](README.md)

# super_agent_for_kimi_code

> **A scheduler and memory layer for one person running several AI coding projects at once.**
> You do not need a bigger context window. You need the right things to stop living in your context window.
> An unofficial companion to [Kimi Code CLI](https://github.com/MoonshotAI/kimi-code), not affiliated with Moonshot AI.

---

## The problem, in one paragraph

You are one person with several projects. Each project has an AI agent session that writes code, a session that reviews it, and a session that decides what to do next. It works — until it doesn't. The deciding session spends its day copying results from one place to another. Your own top-level session fills up with project detail and has to be restarted. And when it restarts, it has forgotten everything except what you can retype.

The ceiling is not the model. **The ceiling is how much one person can hold in their head at once.**

## What this project does

Two things, and only two:

1. **A program moves the paperwork.** When a worker delivers, a deterministic state machine — plain code, no model involved — decides who is notified next. A model is only consulted when a decision genuinely needs judgement.
2. **Memory lives in Issues, not in sessions.** Requirements, briefs, deliveries, review verdicts and decisions are recorded where they can be searched. A restarted session reads a short brief plus a few references and continues.

Everything else in this repository follows from those two.

### The two claims worth arguing about

**Claim 1 — You do not need a bigger context window.** A window overflows not because it is too small but because the wrong things were put in it. Making it bigger delays the overflow *and* makes every turn costlier — everything in the window is re-read on every turn. Move project detail out; keep intent, authorization and open decisions in. See [07](docs/design-philosophy/07-perpetual-context.en.md).

**Claim 2 — A single agent does not need to be smart.** An ant has a tiny brain, no map and no plan, yet a colony migrates across terrain and allocates foragers across food sources. Evolution optimised the colony, not the ant. Keep each agent narrow; put the intelligence in the interaction rules and the durable record. See [07 §3.2](docs/design-philosophy/07-perpetual-context.en.md).

## 60 seconds

| | |
|---|---|
| **Roles are thin** | A strong AT clarifies requirements up front; the PM only routes structured decisions and never rewrites requirements or re-decides QA policy. |
| **Transitions are code** | "This delivery goes to review now" is a rule, not a judgement. A state machine executes it for free and never gets tired. |
| **Memory is a record** | Issues are the long-term truth. The local index is a rebuildable cache — delete it and it comes back. |
| **Rotation is routine** | Because nothing valuable lives only in a session, throwing a session away is cheap. That is what makes long-running work possible. |

```text
  you ──► supervisor  (long-lived, small context: intent · authorization · arbitration)
              │
     ┌────────┼────────┐
     ▼        ▼        ▼
   PM (A)   PM (B)   PM (C)      one per project
     │        │        │
     ▼        ▼        ▼
 worker→QA worker→QA worker→QA   one-shot, isolated, archived when done
     │        │        │
     └────────┼────────┘
              ▼
        Issues = the durable record
        requirements · briefs · deliveries · verdicts · decisions

  the engine (plain code) moves items between these boxes;
  it never decides whether the work is any good.
```

## AT requirement-first mode

Development starts from an approved requirement revision. AT asks one question at a time through a local page; the user picks options, adds context and confirms. The supervisor approves an exact revision/hash, and the PM only executes deterministic routing. Stale deliveries, reviews, answers and outbox actions cannot advance a new revision.

See the [AT operations guide](docs/at_mode.md) for the schema, commands, T1/T2 flow and rollback. Public configuration defaults to `at_mode=false`.

## Try it

The dependencies are the ones in `pyproject.toml`: Python **3.10 or newer**, `aiohttp` (only for the GitHub HTTP client), and on Windows `tzdata` (`zoneinfo` needs it to resolve `Asia/Shanghai`). Install once:

```bash
python -m pip install -e .
```

Skip it and you stop at `ModuleNotFoundError: No module named 'aiohttp'` — it is needed at import time, not an optional accelerator.

### Three-step start

One prerequisite: `python -m pip install -e .` (previous section).

**1. Build the workbench root, copy the start template.**

```bash
python -m super_agent.cli init --root D:/my_workbench
mkdir -p D:/my_workbench/scripts
cp scripts/linux/start_launcher.sh D:/my_workbench/scripts/
# Windows (PowerShell): New-Item -ItemType Directory -Force D:\my_workbench\scripts
#                       Copy-Item scripts\windows\start_launcher.ps1 D:\my_workbench\scripts\
```

`init` does **not** create `scripts/` (it builds only `config/ data/ state/ handoff/ archive/ backups/ auth/ trash/`), so the `mkdir` line is not optional — without it `cp` fails with `Not a directory`. After copying, the template lives at `<root>/scripts/start_launcher.sh`, and that is the path step 3 runs.

`init` prints the three variables you need. **Copy all three**, not just the first:

```text
next: 在同一个 shell 里设这三个变量，再跑 doctor 核对（只设根不够：另两个不设时 doctor 描述的是本仓，不是你刚建的根）
  export SAFKC_WORKBENCH=D:\my_workbench
  export SAFKC_AGENT_CONFIG=D:\my_workbench\config\agent.json
  export SAFKC_ALLOWLIST=D:\my_workbench\allowlist.json
```

**2. Set those three.** A root alone is not enough: the root answers "which deployment", the other two decide which private config and which allowlist are read. Leave one out and `doctor` describes this checkout instead of your root — it prints `WARN workbench 根已解析，但 shell 还没指向它` with the three lines again.

**3. Run.**

```bash
SAFKC_WORKBENCH=D:/my_workbench bash D:/my_workbench/scripts/start_launcher.sh
# Windows (PowerShell): $env:SAFKC_WORKBENCH='D:\my_workbench'
#                       D:\my_workbench\scripts\start_launcher.ps1
```

This runs **the copy step 1 put in `<root>/scripts/`**, not the template in the checkout — same content, but only the former belongs to your deployment. **Run it from the safkc checkout** (or set `SAFKC_CHECKOUT=<that checkout>`): the script finds `super_agent/` that way, and anywhere else it exits 2 with "not a super_agent checkout".

With no root it says "build one first" and exits 2 — no traceback. Defaults are `mode=observe`, `source=none`: compute only, read nothing remote, so the first run proves the environment.

`init` builds **two** config files and they are not interchangeable: `config/agent.json` is the private config (read automatically by the loader; only the keys in its fixed map are projected out of it) and `engine.json` is the engine config (passed to `--config`). **The page port is only dependable in `engine.json`**: `workbench_ui` is not in `agent.json`'s map, so a normal deployment drops it and the page falls back to the default port. Passing `agent.json` as `--config` happens to work, because `config.load` deep-merges the whole file — that is a side effect, not the contract. **Do not rely on it.**

**Check it came up (three criteria)**, in a second terminal:

```bash
python -c "import json,sys; h=json.load(open(sys.argv[1])); print(h.get('pid'), h.get('code_commit'), h.get('degraded'))" D:/my_workbench/data/health.json
```

`pid` changes on every start; `code_commit` matches `git rev-parse --short HEAD`; `degraded=false`. All three, or it is not up. The page address is in `<root>/data/workbench_ui.url`.

**No such file means the page did not come up**, and the usual cause is a taken port (default `58733`). Check with `netstat -ano | grep 58733`. To move it, write the setting into `<root>/engine.json` (not `agent.json`):

```json
{"workbench_ui": {"port": 58999}}
```

⚠️ Known defect (#204, not fixed here): when the port is taken the page leg is **silently absent** — no error, `degraded` stays `false`, and nothing lands in `events.jsonl`; only "the url file is missing" reveals it. Judge by that file, not by `degraded=false` alone.

To read GitHub for real, set `SAFKC_SOURCE=live` and give it a token; to let it act, fill the allowlist and switch `SAFKC_MODE=assist`. The seven steps below are the detailed view of each one, with the traps they cost.

### Seven steps in detail: what each should show

Seven steps. Each says what you should see and where to look when you don't. Step 3 is new: since 2026-11 the engine wants an explicit workbench root instead of guessing one.

**1. Clone and install.** Check `python -V` first: the requirement is `requires-python` in `pyproject.toml`, i.e. 3.10+.

```bash
git clone <this repo> && cd super_agent_for_kimi_code
python -m pip install -e .
```

Look for `Successfully installed … super-agent-0.1.0` (with `aiohttp` and friends listed ahead of it). (If it fails: Python below 3.10, or pip not on PATH.)

**2. Run the health check.** No credentials needed for this step. If your shell has `SAFKC_AGENT_CONFIG` set (pointing at some private workbench), run `env -u SAFKC_AGENT_CONFIG` first — otherwise paths resolve to that workbench instead of this clone.

```bash
python -m super_agent.cli doctor
```

On a fresh machine you will see `[FAIL] bus-down`, a final `result: fail`, and exit code 1. **That is normal here**: no event-bus daemon is running yet, and `doctor` counts "bus unreachable" as a fail rather than a warn. Nothing after step 3 depends on it (see "Four things that look wrong but aren't" below). Every other row should be `[OK]`. This step also prints one `workbench unresolved (…)` line: that is what step 3 fixes, so settle the root there. Anything else: read the check name on that row; each row carries a plain-language explanation, and the table lives in `super_agent/engine_parts/doctor.py`.

**3. Pin the workbench root.** The root is this deployment's own directory: runtime state, private config and backups all live under it. Exactly one of three things decides it, in this order:

1. `--root <dir>` — named explicitly for this one run;
2. `$SAFKC_WORKBENCH` — the deployment's standing answer;
3. **reverse inference** — only when `<runtime>/events.jsonl` really exists and the candidate carries a workbench marker (`config/agent.json`, `engine.json`, `allowlist.json` or `data`), and it always prints a WARN naming the directory it picked.

With none of the three, it **fails** (rc=2, `inspect: 工作台根未解析…`) rather than falling back to the current directory or this checkout: every path below the root follows it, and a guessed root is worse than a refusal.

```bash
python -m super_agent.cli init --root D:/my_workbench
export SAFKC_WORKBENCH=D:/my_workbench              # Windows: set SAFKC_WORKBENCH=D:/my_workbench
export SAFKC_AGENT_CONFIG=D:/my_workbench/config/agent.json
export SAFKC_ALLOWLIST=D:/my_workbench/allowlist.json
python -m super_agent.cli inspect
```

`init` prints `initialized D:\my_workbench  created=11 entries`, lists `config/`, `data/`, `state/`, `handoff/`, `archive/issues/`, `backups/`, `trash/`, `auth/` plus `config/agent.json`, `engine.json`, `allowlist.json`, and then prints those three `export` lines. Running it again on the same root is refused: `init: … 已存在：init 不覆盖已有配置（确要重建请加 --force）`, rc=1.

The `SAFKC_ALLOWLIST` line is part of #205: `init` writes an empty `allowlist.json` under the root, but `agent.json` carries no `github.allowlist_file`, so without the variable the engine still reads this checkout's copy — filling in the root's own allowlist has no effect. Three ways to connect it: set `SAFKC_ALLOWLIST` (portable), write `"github": {"allowlist_file": "<absolute>"}` in `<root>/config/agent.json` (bakes a machine path into the config), or pass `--allowlist` (this run only).

`inspect` starts with `workbench  root=D:\my_workbench source=env`, then one `config` line (exists, revision, schema), one `dirs` line (`present=8/8`) and one `token` line giving the **source** only, never the value. **`source=env` is the check for this step**:

- `source=inferred` — the environment variable did not take effect; act on the `WARN 工作台根是反推得到的（…）；建议显式设 $SAFKC_WORKBENCH` line it printed itself;
- `source=argument` — you passed `--root`, which covers this run only; the next command will not remember it;
- rc=2 with `inspect: 工作台根未解析…` — none of the three was given; pick one as the message suggests.

The `SAFKC_AGENT_CONFIG` line matters just as much: the root answers "which deployment is this", while relative paths such as `paths.state_dir` live in `<root>/config/agent.json`. Without it, `doctor`'s `paths` row still points at this checkout's default (`…\super_agent_for_kimi_code\new_workbench\config\agent.json`) and runtime state lands inside the source tree.

**4. Tell it which repository to watch.** `config/allowlist.json` ships empty (`{"projects": {}}`). That is not a packaging mistake, it is deliberately left for you: it decides which project, which issue, which action the engine may touch.

The empty table is a **valid** configuration meaning "zero projects allowed", not a broken file: the `config` row stays `[OK] ok … allowlist ok projects=[]`, and `once` still exits 0 — it reads fine, it just approves no action. (Whether the overall `result` is ok still depends on other rows, e.g. fail with no bus — see step 2.) So the two cases look different: a broken file says `config-bad` explicitly (below); an empty table says nothing and allows nothing. **Go by `projects=[]`, not by whether something complained.**

```bash
cat > config/allowlist.json <<'EOF'
{"schema_version": 1,
 "defaults": {"mode": "observe", "creation_mode": "pm_created"},
 "projects": {
  "my-project": {"repo": "yourname/yourrepo", "cwd": ".",
                 "mode": "observe", "creation_mode": "pm_created",
                 "issues": [1], "actions": ["collect", "reconcile"],
                 "max_active_writers": 1, "roles": ["worker", "qa"], "at_mode": false}}}
EOF
python -m super_agent.cli doctor
```

The `config` row should read `allowlist ok projects=['my-project']`. A malformed file (missing `schema_version`, a `repo` that is not `owner/name`) gives `[FAIL] config-bad: allowlist …` and rc=1 instead of being silently skipped. What `once` / `run` do next depends on whether a good copy exists (`<state_dir>/allowlist.last-good`): with one, it stays in force and a WARN is printed; without one, `config refused: …` at rc=2 and no round runs. Both shapes and their exact text are in [docs/quickstart.md](docs/quickstart.md). Field meanings: `config/sample.allowlist.json`.

That is the nine-field shape. A newcomer should not copy nine fields on the first try: the loader only requires `schema_version`, `projects`, and each project's `repo` and `cwd`; everything else has a default. The minimal runnable table is in [docs/quickstart.md](docs/quickstart.md).

Watch which file is actually read: `doctor`'s `paths` row prints `allowlist=<path>`. Shipped, it points at this checkout's `config/allowlist.json`; to make the allowlist follow the workbench root instead of staying in the source tree, the simplest way is `SAFKC_ALLOWLIST=<root>/allowlist.json` (`init` already printed it). You can also add `"github": {"allowlist_file": "<absolute path>"}` to `<root>/config/agent.json` — a relative value resolves against the process's working directory, so the pointer lands somewhere else silently (measured: `"allowlist.json"` gives `config-bad: cannot read allowlist allowlist.json; nothing is allowed`). `init` has already created an empty `<root>/allowlist.json`, but **it does not take effect until the variable is set or the key is written**: the `config/agent.json` that `init` writes is only `{"schema_version":1,"paths":{"state_dir":"data"}}`.

**5. Give it a real source.** The default is `source=none`, which reads nothing. Reading GitHub needs a token and a minimal engine config:

```bash
export GITHUB_TOKEN=<your read-only token>
cat > safkc.json <<'EOF'
{"github": {"source": "live", "repo": "yourname/yourrepo"}}
EOF
```

Scopes the token needs are in [docs/auth.md](docs/auth.md); do not put it in any tracked file.

**6. Run one round and see what it read.**

```bash
python -m super_agent.cli once --mode observe --source live --config safkc.json
```

You should see one line `mode=observe issues=N new_comments=M processed=M needs_person=… external_actions=0`: `issues` is how many issues it read, `new_comments` how many comments this round (the first round counts the whole history), and `external_actions=0` is by design — observe takes no external action at all.

Without `github.repo` it exits 1 and prints `warning: issues: SourceError: github.repo must be 'owner/name' for source=live` rather than pretending the round ran.

**7. Let it keep running, and look only at "what needs a human".**

```bash
python -m super_agent.launcher --mode observe --source live --config safkc.json run
python -m super_agent.cli reporter --out status.html      # in a second terminal
```

`status.html` is a self-contained page you open in a browser. To let it actually act, switch `--mode observe` to `assist` and list actions in the allowlist — until then it only computes.

**`launcher run` prints no per-round lines.** `round=N ok=observe …` is `cli run` output, produced by the reporting in `super_agent/runloop.py`; the launcher drives `runner.Runner`, where none of those three modules contains a `print`. Once it is running, stdout carries only these kinds of line: `WARN allowlist …`, `上游解析：…`, `[DELIVERY] …`, `[DECIDE] …`; a stop signal that it actually handles appends one `launcher stopped: phase=… stalled=…` (`launcher.py` prints it after the `finally`; killing the process with `timeout` or Task Manager never gets there). To see whether it is running and how many rounds it has done, look below — not at stdout:

```bash
grep -c '"type": "run.started"' D:/my_workbench/data/events.jsonl   # rounds so far
python -m super_agent.launcher status                                # last_loop_at = when the newest round finished
```

`status` prints the lock and the health snapshot (`last_loop_at`, `phase`, `code_commit`); `--state-dir` is a **global** option and goes before `status`: `python -m super_agent.launcher --state-dir <state_dir> status` (after it, argparse rejects it). The third view is readapi's `/healthz` (default `58732`, `readapi.port` in the `--config` file) — **not the page's port**: the page (`58733`) serves only `/`, `/deployment`, `/projects`, `/config`, `/backups` and `/api/*.json`, and has no `/healthz` (without the token every path answers 401 first; only with it do you see the 404). It gives each leg's `running` / `last_error` but no round field; rounds still come from `events.jsonl` or `last_loop_at` in `health.json`.

`launcher run` instead of `cli run` differs in exactly one thing, and it is what this step is for: **the launcher starts the local page as one of its legs.** The address is not on stdout; it is written to `<state_dir>/workbench_ui.url`:

```bash
cat D:/my_workbench/data/workbench_ui.url
# http://127.0.0.1:58733/?t=<token>
```

- port `58733` by default; change it in the `--config` JSON with `{"workbench_ui": {"port": 58734}}` — `workbench_ui` is not in the private file's mapping table, so a `workbench_ui` entry in `agent.json` is dropped and the page falls back to the default port;
- same place to turn the page off: `{"workbench_ui": {"enabled": "off"}}` (`off`, `none`, `0`, `false` all work);
- **the token is regenerated on every start**, so always read the address from this file — never hardcode it, never put it in a tracked file;
- **standing login password** (#176): open `/login` and set one under "set login password" (it requires the `?t=` token, so whoever reaches the page first cannot claim it). Afterwards:
   - any unauthenticated visit gets the login page; a correct password sets a 30-day signed cookie that **survives an engine restart**;
   - once a password exists the `?t=` token **no longer authorises**, so do not treat the URL file as a long-lived credential;
   - five consecutive failures lock the form for 15 minutes (`max_failures` / `lockout_minutes` in `config/workbench_ui.json`); a locked attempt answers 429 with `Retry-After`;
   - **only the hash is stored** (PBKDF2-HMAC-SHA256, 600 000 iterations); the plaintext is never written, logged or put in the event stream. That file holds the hash, so keep it readable by this machine only: `chmod 600 config/workbench_ui.json` (Windows has no POSIX mode bits; the file inherits the directory ACL);
   - forgot it: delete `workbench_ui.password_hash` from that file, restart the page, and use the printed `?t=` to set a new one;
   - logout is `POST /logout` (it expires the cookie), never a GET — a one-click logout link can be cleared by a prefetcher;
   - the session is a **stateless signature**: logout makes the browser stop sending it, and a copy kept outside the browser stays valid until it expires or the password changes;
- **no `<state_dir>/workbench_ui.url` means the page is not running.** A held port is the usual cause: run `netstat -ano | grep 58733` and see whether something else is listening; change the port or disable the page, then start again. The engine itself is unaffected and keeps running rounds.

Measured once: with `{"workbench_ui": {"port": 58734}}` the file reads `http://127.0.0.1:58734/?t=…`, `curl` on that address returns `http=200`, and the page title is "现在什么需要我".

The home page shows "需要我" — read-only, GET only, writes no config and starts no process. The four neighbours ("部署", "项目", "配置（脱敏）", "备份／归档") answer "what is this configured as", from the same source as `inspect`.

Allowlist refusals are **not on standard output**. They go into one line of `<state_dir>/events.jsonl` (this checkout's `data/events.jsonl` when no root is set):

```json
{"type": "dispatch.refused", "reason": "no project claims this repository (repository not allowlisted)", "issue": <issue number>}
```

`once` and `cli run` print only their one summary line: seeing `external_actions=0` with `rc=0` tells you **nothing** about whether there was no work or whether work was refused by the allowlist. `launcher run` does not print even that summary, so for it stdout says less still.

Look at the event stream instead — for now it is the only place the reason surfaces (putting it on stdout is registered under #81):

```bash
grep '"type": "dispatch.refused"' D:/my_workbench/data/events.jsonl
grep '"type": "run.completed"'  D:/my_workbench/data/events.jsonl | tail -1
```

The first line is every refusal with its `reason` (only written when a dispatchable action actually reached the allowlist gate and was refused — the block at `engine.py:2617`; with zero projects and nothing to dispatch it never appears); the second is the newest round's summary (`processed`, `needs_person`, `external_actions`) — the same numbers `cli run` prints, moved here.

One thing not to waste time on: you cannot verify a refusal by putting a wrong issue number in the allowlist. `issues` is rewritten every round to the numbers the source actually returned (`_sync_allowlist_issues` in `engine.py`), so a wrong number does not survive. The durable, reproducible refusal is a **project name that does not match the repository** — the `no project claims this repository` line above.

### Four things that look wrong but aren't

**`bus` is optional.** It is a WSS event bus (`super_agent.wss_bus`) used to wake sessions automatically. Without it, `observe` works normally: with the bus port closed, `once` and `run --mode observe` still finish every round at `rc=0` (measured); only the `bus` row in `doctor` reports `[FAIL] bus-down … unreachable: timed out`. A failing `bus` row does not affect the first five minutes; start the daemon when you want automatic wake-ups: `python -m super_agent.wss_bus --daemon` (`--status` to check, `--install-autostart` to start it at login).

**`new_workbench/` is optional.** It is this checkout's own default workbench directory (runtime state, session ledger, private config). safkc runs without it — a fresh clone does not have it, and `git ls-files new_workbench/` returns nothing. Seeing `…\new_workbench\config\agent.json` on the `paths` row of `doctor` is the **default config path**; the file not existing is normal, and the path showing up means `SAFKC_AGENT_CONFIG` is not pointing at your own root, not that you installed something wrong (once step 3 pinned a root, you stop seeing it).

**The workbench root has one definition, and it is not `new_workbench/`.** The root is the directory step 3 pinned (`--root` → `$SAFKC_WORKBENCH` → evidence-based inference); `new_workbench/` is only the historical default where there is no root. With neither, the engine still runs a round (`once --source none` measured `rc=0`), it just keeps runtime state inside the current checkout and `doctor`'s workbench row says `workbench unresolved (…)`. **Not setting a root does not scatter runtime state into whatever directory you run from** — the inference demands real `events.jsonl` evidence and refuses to guess without it.

**`doctor`'s exit code follows `result`.** `result: ok` and `result: warn` are both rc=0; only `result: fail` is rc=1. `warn` does not mean unusable (an unfinished assignment, for example) — it means "worth a look". In scripts, branch on the exit code, not on grepping `[WARN]`.

Beyond the dependencies there is a local regression suite: `python -m unittest discover -s tests -v` (growing, every counterexample included).

## Want the ideas, not the code

Seven short papers, each arguing one design decision. Read 01 and 07 if you only have ten minutes.

| # | Paper | The argument in one line |
|---|---|---|
| [01](docs/design-philosophy/01-core-architecture.en.md) | **Core architecture** | Roles, outsourced memory, events, staged delivery — the whole shape. |
| [02](docs/design-philosophy/02-requirements-analyst.en.md) | **Requirements Analyst** | Vague requirements arrive too early. Pre-review makes them decidable first. |
| [03](docs/design-philosophy/03-agent-communication.en.md) | **Agent-to-agent communication** | Short instructions plus references beat long explanations, which are re-read every turn. |
| [04](docs/design-philosophy/04-human-reporter.en.md) | **Human-facing Reporter** | A status view should be read-only, honest about unknowns, and answer one question. |
| [05](docs/design-philosophy/05-artifact-recycle-bin.en.md) | **Artifact recycle bin** | Usable while work runs, reclaimable after, traceable throughout. |
| [06](docs/design-philosophy/06-token-economics.en.md) | **Token economics** | The expensive token is the repeated one. Four kinds of spend, each removable. |
| [07](docs/design-philosophy/07-perpetual-context.en.md) | **Perpetual context** | Chasing a bigger window is the wrong direction. Ants solved this already. |

Every paper ships in Chinese and English. [Index](docs/design-philosophy/README.md).

## For engineers: the one page that matters

```text
super_agent/
  cli.py               once · run · doctor · status · brief · replay · reporter
  engine.py            the state machine: triage by fixed rules, dispatch at most one action
  assignments.py       Thread × Assignment lifecycle (queued → working → waiting_review → …)
  store.py             index / events / outbox / health — all rebuildable except the record
  github_source.py     read-only Issue comment collection
  dispatch_adapter.py  create, bind, archive — the thin layer that talks to sessions
  brief.py · ctx_gate.py · reporter.py    recovery pack · context gate · status page
tests/                 growing suite, stdlib unittest, every counterexample encoded
config/                allowlist: which project, which issue, which action is permitted
```

Three properties worth knowing before you read the code:

- **One dependency.** `aiohttp`, declared in `pyproject.toml`, and only for the GitHub HTTP client; every other module is standard library.
- **Observe is the default.** `--mode observe` performs zero external actions; the counter is asserted to stay at 0. Nothing happens until you explicitly allow it.
- **Two allowlists, two questions.** One says *which issues may this engine touch*; the other says *which actions may it take*. They are checked separately, in that order.

Design status and what is actually finished: [docs/STATUS.md](docs/STATUS.md). Conventions and the privacy gate: [AGENTS.md](AGENTS.md).

## A note on numbers

This project reports effects qualitatively rather than promising percentages. The one figure we use — **roughly one attempt in three lands without rework** — is our own observation on our own task mix, stated as an order of magnitude, not a guarantee. A different model or codebase will move it. See [06 · Token economics](docs/design-philosophy/06-token-economics.en.md) §5 for what we explicitly cannot claim.

## License

MIT. See [LICENSE](LICENSE).
