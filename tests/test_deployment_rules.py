"""``deployment_rules.export_project`` against real directories (P2-2)."""
from __future__ import annotations

import hashlib
import json

import pytest

from super_agent import deployment_rules


def sha256(path) -> str:
    digest = hashlib.sha256()
    digest.update(path.read_bytes())
    return "sha256:" + digest.hexdigest()


def write_allowlist(base, projects) -> None:
    base.mkdir(parents=True, exist_ok=True)
    (base / "allowlist.json").write_text(
        json.dumps({"projects": projects}, ensure_ascii=False, indent=1),
        encoding="utf-8")


def project_entry(cwd, rules_root) -> dict:
    return {"repo": "owner/name", "cwd": str(cwd), "rules_root": str(rules_root)}


def test_spec_and_rules_are_written_and_hashed(tmp_path):
    base = tmp_path / "workbench"
    stage = tmp_path / "stage"
    cwd = tmp_path / "checkout"
    rules = base / "layers" / "alpha"
    (rules / "nested").mkdir(parents=True)
    (rules / "worker.md").write_text("alpha rules\n", encoding="utf-8")
    (rules / "nested" / "qa.md").write_text("qa rules\n", encoding="utf-8")
    write_allowlist(base, {"alpha": project_entry(cwd, rules)})

    manifest, entries = deployment_rules.export_project(base, stage, "alpha")

    spec_path = stage / "projects" / "alpha" / "spec.json"
    on_disk = json.loads(spec_path.read_text(encoding="utf-8"))
    assert on_disk == manifest
    assert manifest["key"] == "alpha"
    assert manifest["rules_root"] == str(rules.resolve())

    assert (stage / "projects" / "alpha" / "rules" / "worker.md").read_text(
        encoding="utf-8") == "alpha rules\n"
    assert (stage / "projects" / "alpha" / "rules" / "nested" / "qa.md").read_text(
        encoding="utf-8") == "qa rules\n"

    by_rel = {row["path"]: row for row in entries}
    assert set(by_rel) == {
        "projects/alpha/spec.json",
        "projects/alpha/rules/worker.md",
        "projects/alpha/rules/nested/qa.md",
    }
    for rel, row in by_rel.items():
        path = stage / rel
        assert row["sha256"] == sha256(path)
        assert row["bytes"] == path.stat().st_size
    assert entries[0]["path"] == "projects/alpha/spec.json"


def test_rules_root_outside_the_workbench_is_allowed(tmp_path):
    base = tmp_path / "workbench"
    stage = tmp_path / "stage"
    outside = tmp_path / "elsewhere" / "rules"
    outside.mkdir(parents=True)
    (outside / "shared.md").write_text("outside\n", encoding="utf-8")
    write_allowlist(base, {"beta": project_entry(tmp_path / "checkout", outside)})

    manifest, entries = deployment_rules.export_project(base, stage, "beta")

    assert manifest["rules_root"] == str(outside.resolve())
    copied = stage / "projects" / "beta" / "rules" / "shared.md"
    assert copied.read_text(encoding="utf-8") == "outside\n"
    assert [row["path"] for row in entries] == [
        "projects/beta/spec.json",
        "projects/beta/rules/shared.md",
    ]


def test_missing_rules_directory_fails_and_stages_nothing(tmp_path):
    base = tmp_path / "workbench"
    stage = tmp_path / "stage"
    missing = tmp_path / "not-there"
    write_allowlist(base, {"gamma": project_entry(tmp_path / "checkout", missing)})

    with pytest.raises(ValueError, match="rules_root"):
        deployment_rules.export_project(base, stage, "gamma")

    assert not (stage / "projects" / "gamma").exists()
    assert not (stage / "projects" / "gamma" / "spec.json").exists()


def test_rules_root_that_is_a_file_fails(tmp_path):
    base = tmp_path / "workbench"
    stage = tmp_path / "stage"
    as_file = tmp_path / "rules.md"
    as_file.write_text("not a directory\n", encoding="utf-8")
    write_allowlist(base, {"delta": project_entry(tmp_path / "checkout", as_file)})

    with pytest.raises(ValueError, match="rules_root"):
        deployment_rules.export_project(base, stage, "delta")

    assert not (stage / "projects" / "delta").exists()


def test_unknown_key_fails_without_writing(tmp_path):
    base = tmp_path / "workbench"
    stage = tmp_path / "stage"
    rules = tmp_path / "rules"
    rules.mkdir()
    write_allowlist(base, {"alpha": project_entry(tmp_path / "checkout", rules)})

    with pytest.raises(ValueError, match="alpha"):
        deployment_rules.export_project(base, stage, "missing")

    assert not (stage / "projects" / "missing").exists()


def test_project_without_rules_root_writes_only_the_spec(tmp_path):
    base = tmp_path / "workbench"
    stage = tmp_path / "stage"
    cwd = tmp_path / "checkout"
    cwd.mkdir()
    write_allowlist(base, {"eps": {"repo": "owner/name", "cwd": str(cwd)}})

    manifest, entries = deployment_rules.export_project(base, stage, "eps")

    assert manifest["rules_root"] is None
    assert [row["path"] for row in entries] == ["projects/eps/spec.json"]
    assert not (stage / "projects" / "eps" / "rules").exists()


def test_two_projects_stay_isolated(tmp_path):
    base = tmp_path / "workbench"
    stage = tmp_path / "stage"
    rules_a = base / "layers" / "alpha"
    rules_b = base / "layers" / "beta"
    for rules, text in ((rules_a, "alpha\n"), (rules_b, "beta\n")):
        rules.mkdir(parents=True)
        (rules / "worker.md").write_text(text, encoding="utf-8")
    write_allowlist(base, {
        "alpha": project_entry(tmp_path / "checkout-a", rules_a),
        "beta": project_entry(tmp_path / "checkout-b", rules_b),
    })

    manifest_a, entries_a = deployment_rules.export_project(base, stage, "alpha")
    manifest_b, entries_b = deployment_rules.export_project(base, stage, "beta")

    assert manifest_a["key"] == "alpha" and manifest_b["key"] == "beta"
    assert (stage / "projects" / "alpha" / "rules" / "worker.md").read_text(
        encoding="utf-8") == "alpha\n"
    assert (stage / "projects" / "beta" / "rules" / "worker.md").read_text(
        encoding="utf-8") == "beta\n"
    assert all(row["path"].startswith("projects/alpha/") for row in entries_a)
    assert all(row["path"].startswith("projects/beta/") for row in entries_b)
    assert not (stage / "projects" / "alpha" / "rules" / "beta.md").exists()
    assert json.loads((stage / "projects" / "beta" / "spec.json").read_text(
        encoding="utf-8"))["key"] == "beta"
