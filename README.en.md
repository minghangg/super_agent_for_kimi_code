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

### From zero to watching your first issue

Six steps. Each says what you should see and where to look when you don't.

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

On a fresh machine you will see `[FAIL] bus-down`, a final `result: fail`, and exit code 1. **That is normal here**: no event-bus daemon is running yet, and `doctor` counts "bus unreachable" as a fail rather than a warn. Nothing after step 3 depends on it (see "Three things that look wrong but aren't" below). Every other row should be `[OK]`. (Anything else: read the check name on that row; each row carries a plain-language explanation, and the table lives in `super_agent/engine_parts/doctor.py`.)

**3. Tell it which repository to watch.** `config/allowlist.json` ships empty (`{"projects": {}}`). That is not a packaging mistake, it is deliberately left for you: it decides which project, which issue, which action the engine may touch.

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

The `config` row should read `allowlist ok projects=['my-project']`. A malformed file (missing `schema_version`, a `repo` that is not `owner/name`) gives `[FAIL] config-bad: allowlist …` and rc=1 instead of being silently skipped. What happens next depends on whether a good copy exists: with one, it stays in force (`still using the previous copy`); without one, nothing is allowed. Field meanings: `config/sample.allowlist.json`.

**4. Give it a real source.** The default is `source=none`, which reads nothing. Reading GitHub needs a token and a minimal engine config:

```bash
export GITHUB_TOKEN=<your read-only token>
cat > safkc.json <<'EOF'
{"github": {"source": "live", "repo": "yourname/yourrepo"}}
EOF
```

Scopes the token needs are in [docs/auth.md](docs/auth.md); do not put it in any tracked file.

**5. Run one round and see what it read.**

```bash
python -m super_agent.cli once --mode observe --source live --config safkc.json
```

You should see one line `mode=observe issues=N new_comments=M processed=M needs_person=… external_actions=0`: `issues` is how many issues it read, `new_comments` how many comments this round (the first round counts the whole history), and `external_actions=0` is by design — observe takes no external action at all.

Without `github.repo` it exits 1 and prints `warning: issues: SourceError: github.repo must be 'owner/name' for source=live` rather than pretending the round ran.

**6. Let it keep running, and look only at "what needs a human".**

```bash
python -m super_agent.cli run --mode observe --source live --config safkc.json
python -m super_agent.cli reporter --out status.html      # in a second terminal
```

`run` prints one `round=N ok=observe …` line per round; `status.html` is a self-contained page you open in a browser. To let it actually act, switch `--mode observe` to `assist` and list actions in the allowlist — until then it only computes.

Allowlist refusals are **not on standard output**. They go into one line of `data/events.jsonl`:

```json
{"type": "dispatch.refused", "reason": "no project claims this repository (repository not allowlisted)", "issue": 146}
```

`once` / `run` print only their one summary line: seeing `external_actions=0` with `rc=0` tells you **nothing** about whether there was no work or whether work was refused by the allowlist. Look at that event — for now it is the only place the reason surfaces (putting it on stdout is registered under #81).

One thing not to waste time on: you cannot verify a refusal by putting a wrong issue number in the allowlist. `issues` is rewritten every round to the numbers the source actually returned (`_sync_allowlist_issues` in `engine.py`), so a wrong number does not survive. The durable, reproducible refusal is a **project name that does not match the repository** — the `no project claims this repository` line above.

### Three things that look wrong but aren't

**`bus` is optional.** It is a WSS event bus (`super_agent.wss_bus`) used to wake sessions automatically. Without it, `observe` works normally: with the bus port closed, `once` and `run --mode observe` still finish every round at `rc=0` (measured); only the `bus` row in `doctor` reports `[FAIL] bus-down … unreachable: timed out`. A failing `bus` row does not affect the first five minutes; start the daemon when you want automatic wake-ups: `python -m super_agent.wss_bus --daemon` (`--status` to check, `--install-autostart` to start it at login).

**`new_workbench/` is optional.** It is a workbench directory (runtime state, session ledger, private config). safkc runs without it — a fresh clone does not have it, and `git ls-files new_workbench/` returns nothing. Seeing `…\new_workbench\config\agent.json` on the `paths` row of `doctor` is the **default config path**; the file not existing is normal, and the path showing up means some feature would use it, not that you installed something wrong.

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
