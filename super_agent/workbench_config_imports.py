"""The two whole-file imports: a config document, and the ledger (#151 C/G).

Why this module exists
----------------------
Split out of :mod:`super_agent.workbench_config_ops` by #179, which added four
rule-layer operations to a file that was already over the 300-logic-line target.
The split follows the subject that was already written in its docstring: the
single-field writes there refuse per value, and these two **merge a body into a
file** — so their failures are cross-file, and their plans carry text or a merged
document rather than one field's new value.

The conflict cap lives here because only these two read it; the single-field
operations never produce a row list.
"""
from __future__ import annotations

import json
from pathlib import Path

from .workbench_config_plan import IMMEDIATE, NEEDS_RESTART, plan, rel, rooted
from .workbench_config_projects import read_project_table

#: How many conflict rows an import's preview carries. The evidence is a diff, not
#: a ledger: a hundred rows buries the first one, which is the one to decide about.
CONFLICT_CAP = 40


def config_import(root, doc: dict, body: dict) -> dict:
    """C2: restore a migration package — JSON files, rule layers, and ``auth/``.

    The plan carries the **merged** primary document and the conflict rows, so
    preview is "here is the file after the import and here is what disagrees". The
    other two halves of a package travel beside it:

    * ``rules`` — the two layers' ``.md`` files. Until QA cid 7385400228 P0-4 this
      planner read ``body["files"]`` only, so an exported package's rules were
      **silently dropped** and the caller saw ``ok``. They are written through the
      same multi-file transaction as :func:`rules_import`, because a layer is a
      directory and half of one is worse than none.
    * ``auth`` — base64 files restored under ``auth/`` (SR ruling
      cid 7385229416 §1/§3). A new machine that arrives without credentials
      cannot dispatch, which is the whole point of the package.

    ``auth/`` is accepted here **and nowhere else**: every name still goes through
    :func:`super_agent.workbench_config_paths.contained`, so ``../x`` is refused and
    ``auth/…`` is allowed only because this planner asks for it.
    """
    from . import workbench_config_io as cfg_io
    from . import workbench_config_paths as paths_mod
    from . import workbench_config_write as writer

    prepared = cfg_io.prepare_import(root, body)
    if not prepared.get("ok"):
        return plan(target="config/agent.json", document=doc, restart=NEEDS_RESTART,
                    code=prepared["code"], errors=prepared["errors"])
    files = body.get("files") or {}
    # The primary document must be a **document**: an ``auth`` entry is base64
    # bytes, and picking one as "the file to diff" made ``merge`` receive a string
    # (measured on a package whose only entry was a credential).
    documents = {name: value for name, value in files.items()
                 if isinstance(value, dict)
                 and not paths_mod.under_auth(Path(root) / str(name))}
    if not documents:
        # A package may legitimately carry **only** credentials (a rotated token, a
        # layer corrected by hand): then there is no document to diff and this is
        # still an import. The plan says so and the batch writes the files.
        return _restore_only(root, doc, body)
    target_rel = "config/agent.json" if "config/agent.json" in documents \
        else next(iter(sorted(documents)))
    incoming = documents[target_rel]
    path = rooted(root, target_rel)
    try:
        current = writer.read_document(path)
    except writer.WriteError as exc:
        return plan(target=target_rel, document={}, restart=NEEDS_RESTART,
                    code="target_unreadable", errors=[str(exc)])
    merged = cfg_io.merge(current, incoming)
    if target_rel == "config/agent.json":
        _, problem = writer.validate_document(merged)
        if problem:
            return plan(target=target_rel, document=current, restart=NEEDS_RESTART,
                        code="invalid_document", errors=[f"导入后未通过校验：{problem}"])
    conflicts = cfg_io.conflicts(current, incoming)
    warnings = [(f"导入覆盖 {len(conflicts)} 个字段（冲突项见 evidence.conflicts）；"
                 "未在导入文件里的字段保持原值")]
    if target_rel == "config/agent.json":
        warnings.append("agent.json 改动需重启引擎才生效（档 B）")
    primary = plan(target=target_rel, document=merged, restart=NEEDS_RESTART,
                   warnings=warnings,
                   extra={"conflicts": conflicts[:CONFLICT_CAP],
                          "conflict_count": len(conflicts), "file": target_rel})
    # A package carries ``auth`` **beside** ``files`` (the export's shape), so the
    # credentials it holds are merged in before any path is validated: reading only
    # ``files`` made every real package restore nothing (QA P0-5).
    credentials = {**files, **(body.get("auth") or {})}
    primary = _with_rest(primary, root, credentials, covered=target_rel)
    return _with_rules(primary, root, merged, body.get("rules"))


def _restore_only(root, doc: dict, body: dict) -> dict:
    """A package with no JSON document: restore its files, rules and credentials.

    Same writes as the primary path, without a document merge or a per-field diff
    — there is nothing to diff against. ``rows`` stays empty, which is what
    ``preview`` renders as "no field changed, N files restored".
    """
    made = plan(target="config/agent.json", document=doc, restart=NEEDS_RESTART,
                warnings=["包内没有 JSON 文档：只恢复文件、规则与凭据"])
    made = _with_rest(made, root, {**(body.get("files") or {}),
                                   **(body.get("auth") or {})},
                      covered="config/agent.json")
    if not made["ok"]:
        return made
    made["evidence"].pop("extra_files", None)
    files = {**(body.get("files") or {}), **(body.get("auth") or {})}
    from . import workbench_config_paths as paths_mod
    from . import workbench_config_rules as rules

    writes = []
    for name, value in sorted(files.items()):
        if paths_mod.under_auth(Path(root) / str(name)):
            continue
        target, problem = paths_mod.contained(root, name)
        if problem:
            return {**made, "ok": False, "code": "bad_path", "errors": [problem]}
        writes.append({"rel": paths_mod.root_label(root, target),
                       "path": str(target), "text": str(value)})
    auth_files, auth_errors = _auth_rest(root, files)
    if auth_errors:
        return {**made, "ok": False, "code": "bad_auth", "errors": auth_errors}
    writes.extend(auth_files)
    rules_files = []
    if body.get("rules"):
        rules_files, errors = rules.import_writes(root, doc, body["rules"])
        if errors:
            return {**made, "ok": False, "code": "bad_rule_file", "errors": errors}
    made["evidence"]["extra_files"] = writes + rules_files
    made["evidence"]["summary"] = (f"{len(writes) + len(rules_files)} 个文件"
                                   "（无文档变更）")
    return made


def _with_rules(made: dict, root, merged: dict, section) -> dict:
    """Attach the package's ``rules`` layer files to the same plan (P0-4).

    The roots come from the **merged** document: the package may carry a new
    ``charter.repo_root``, and rules written to the old one would land where the
    next session does not read them.
    """
    from . import workbench_config_rules as rules

    if not section:
        return made
    problem = rules.import_problem(section)
    if problem:
        made["ok"] = False
        made["code"] = "bad_rules"
        made["errors"].append(problem)
        return made
    writes, errors = rules.import_writes(root, merged, section)
    if errors:
        made["ok"] = False
        made["code"] = "bad_rule_file"
        made["errors"] = errors
        return made
    dropped = [w for w in writes if rules.inside_global(w["path"])]
    if dropped:
        made["ok"] = False
        made["code"] = "global_layer_refused"
        made["errors"] = [(f"{w['rel']} 会写进本仓全局层 rules/："
                           "全局层由 git 更新") for w in dropped]
        return made
    if writes:
        made["evidence"]["rules_files"] = writes
        made["warnings"].append(
            f"包内规则 {len(writes)} 个文件随导入恢复（两层；全局层不动）")
    return made


def _with_rest(made: dict, root, files: dict, *, covered: str) -> dict:
    """Attach every **other** file of the package as a second write.

    The first version imported exactly one file: a package carries ``agent.json``
    and the project table, so 「导入配置包」 wrote half of it and reported success
    (#179 第 3 项). The primary file keeps the per-field diff the service knows how
    to render; the rest are written whole through the multi-file transaction,
    which preflights all of them before the first byte moves.

    A file the package names but this deployment does not have is **created** —
    that is what migrating to a new machine means — and the label is kept
    root-relative so the response carries no absolute path.
    """
    from . import workbench_config_io as cfg_io
    from . import workbench_config_paths as paths_mod

    rest = []
    for name in sorted(set(files) - {covered}):
        if paths_mod.under_auth(Path(root) / name):
            # ``auth/`` is assembled by :func:`_auth_rest`, which decodes it; the
            # JSON branch would re-encode a credential file as a document.
            continue
        target, problem = paths_mod.contained(root, name)
        if problem:
            made["ok"] = False
            made["code"] = "bad_path"
            made["errors"].append(f"不接受 {name}：{problem}")
            return made
        rest.append({"rel": paths_mod.root_label(root, target),
                     "path": str(target),
                     "text": json.dumps(cfg_io.merge({}, files[name]),
                                        ensure_ascii=False, indent=2,
                                        sort_keys=True) + "\n"})
    auth_files, auth_errors = _auth_rest(root, files)
    rest.extend(auth_files)
    if auth_errors:
        made["ok"] = False
        made["code"] = "bad_auth"
        made["errors"].extend(auth_errors)
        return made
    if rest:
        made["evidence"]["extra_files"] = rest
        made["warnings"].append(
            f"导入还会写另外 {len(rest)} 个文件：" + "、".join(f["rel"] for f in rest))
    return made


def _auth_rest(root, files: dict) -> tuple[list[dict], list[str]]:
    """The package's ``auth`` half: base64 files restored under ``auth/``.

    ``files`` may carry them either as base64 strings (the export's shape) or as
    inline JSON documents (an operator pasting a token file by hand); both are
    accepted, because refusing the second would make the page unable to fix one
    credential without a new export.

    Every name is re-checked here even though ``prepare_import`` already ran: the
    destination is ``auth/``, which that function deliberately permits, so this is
    the only place that can prove the bytes are going where the ruling says.
    """
    import base64

    from . import workbench_config_paths as paths_mod

    out: list[dict] = []
    errors: list[str] = []
    section = files if isinstance(files, dict) else {}
    for name in sorted(section):
        text = str(name)
        if not paths_mod.under_auth(Path(root) / text):
            continue
        target, problem = paths_mod.contained(root, text)
        if problem:
            errors.append(f"不接受 {text}：{problem}")
            continue
        raw = section[name]
        try:
            if isinstance(raw, dict) and set(raw) == {"base64"}:
                content = base64.b64decode(raw["base64"], validate=True)
            elif isinstance(raw, str):
                content = base64.b64decode(raw, validate=True)
            else:
                content = (json.dumps(raw, ensure_ascii=False, indent=2,
                                      sort_keys=True) + "\n").encode("utf-8")
        except (ValueError, TypeError) as exc:
            errors.append(f"{text} 不是合法 base64：{type(exc).__name__}: {exc}")
            continue
        # Kept as **bytes**: a key file is not text, and a decoded round trip
        # raises ``UnicodeEncodeError: surrogates not allowed`` on the write.
        out.append({"rel": paths_mod.root_label(root, target),
                    "path": str(target), "data": content})
    return out, errors


def ledger_import(root, doc: dict, body: dict) -> dict:
    """G2: append the matching rows of an exported ledger; never rewrite it.

    The plan carries the text to append rather than a JSON document: the ledger
    is JSONL, so a planner that produced a dict would force the caller to
    re-encode it and lose the exact bytes the export wrote. ``append`` marks that
    for the service, which picks the append path instead of the replace path.
    """
    from . import workbench_ledger_io as ledger_io
    from . import workbench_ui_config as ui_config

    config_path = rooted(root, "config/agent.json")
    path = ui_config.runtime_file(root, doc, config_path, ledger_io.LEDGER_NAME)
    if path is None:
        # No ledger yet: the import creates it. An append to a file that does not
        # exist is a normal first import, and refusing it would force the operator
        # to touch the file by hand — which is how a row bypasses the checks.
        candidates = ui_config.runtime_dirs(root, doc, config_path)
        path = Path(candidates[0]) / ledger_io.LEDGER_NAME if candidates else \
            rooted(root, "data/" + ledger_io.LEDGER_NAME)
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        return plan(target=rel(root, path), document={}, restart=IMMEDIATE,
                    code="text_required", errors=["ledger_import 需要 text（JSONL 正文）"])
    repo = str(body.get("repo") or "").strip()
    made = ledger_io.import_rows(path, text, repo=repo,
                                known=_known_repos(root, doc))
    if not made.get("ok"):
        return plan(target=rel(root, path), document={}, restart=IMMEDIATE,
                    code=made["code"], errors=made["errors"])
    evidence = dict(made["evidence"])
    evidence.update({"append": True, "path": str(path),
                     "repo": repo, "known": sorted(_known_repos(root, doc))})
    out = plan(target=rel(root, path), document={}, restart=IMMEDIATE,
               warnings=made["warnings"], extra=evidence)
    out["append_text"] = made["text"]
    out["append"] = True
    return out


def _known_repos(root, doc: dict) -> set:
    """Every repository this deployment lists — the allowlist's ``repo`` values."""
    try:
        table = read_project_table(root, doc)
    except (OSError, ValueError):
        return set()
    out = set()
    for entry in (table.get("projects") or {}).values():
        if isinstance(entry, dict) and str(entry.get("repo") or "").strip():
            out.add(str(entry["repo"]).strip().lower())
    return out


__all__ = ["CONFLICT_CAP", "config_import", "ledger_import"]
