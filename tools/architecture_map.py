"""Generate ``docs/architecture/module_map.md`` from the source tree (P4-6).

Why this exists
---------------
``docs/architecture/README.md`` used to carry hand-counted facts: "12 modules
import ``platform_parts``", "7 call sites", "measured 0 lines". Every one of
them was true on the day it was written and wrong a week later, and nothing
failed when it went wrong -- a document that cannot be checked is a rumour with
formatting. The navigation job (what is this module, who imports it, where does
a plugin go) is exactly what an AST can answer, so the document is generated and
``--check`` turns staleness into a failing exit code.

What it emits
-------------
* **packages** -- one row per directory with ``__init__.py``: its first docstring
  line, module count, public-symbol count.
* **modules** -- per package: first docstring line, public symbols, importers.
  Public symbols are ``__all__`` when a module declares one, otherwise the
  top-level names that do not start with ``_``. "Importers" are the modules whose
  AST imports it (``import x``, ``from x import y`` and relative forms alike).
* **platform implementations** -- sibling trees such as ``windows/`` and
  ``linux/`` under one package, paired by filename, so a missing counterpart is
  visible instead of remembered.
* **plugin points** -- module-level registries (uppercase dicts), classes that
  name a swappable piece, and top-level ``build`` factories.

This file answers **what is in the tree**; :mod:`architecture_map_render`
answers what the page looks like. The split is the same one
``module_size.py`` / ``size_baseline.py`` made, and for the same reason: two
things that change for different reasons do not belong in one file.

Deliberate limits
-----------------
No line counts and no "how many call sites" prose: the map is the place for
counts, and it is rebuilt, so it cannot drift. Every module reference is a
relative Markdown link to a file that existed at scan time; :func:`check_links`
re-resolves them, so deleting a module and keeping an old map fails ``--check``
rather than shipping a dead link.

Usage::

    python tools/architecture_map.py           # rewrite the map
    python tools/architecture_map.py --check   # exit 1 when the map is stale
"""
from __future__ import annotations

import argparse
import ast
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "super_agent"

#: The renderer is a sibling file, loaded by path by the tests, where this
#: script's directory is not on ``sys.path`` (measured: ``ModuleNotFoundError``).
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import architecture_map_render as render_mod

_LINK = re.compile(r"\]\(([^)]+)\)")


@dataclass
class Module:
    """One ``.py`` file, as the map needs it."""

    path: Path
    name: str
    is_pkg: bool
    summary: str = ""
    public: list[str] = field(default_factory=list)
    imports: set[str] = field(default_factory=set)
    error: str = ""

    @property
    def short(self) -> str:
        return render_mod.short(self.name)

    @property
    def package(self) -> str:
        if self.is_pkg:
            return self.name
        return self.name.rsplit(".", 1)[0] if "." in self.name else ""


def _dotted(root: Path, path: Path) -> tuple[str, bool]:
    """Dotted name and package flag for ``path`` below ``root``."""
    rel = path.relative_to(root.parent).with_suffix("")
    parts = list(rel.parts)
    is_pkg = parts[-1] == "__init__"
    if is_pkg:
        parts = parts[:-1]
    return ".".join(parts), is_pkg


def _all_names(tree: ast.Module) -> list[str] | None:
    """``__all__`` as a literal list, or ``None`` when absent or dynamic."""
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [node.target.id]
        else:
            continue
        if "__all__" not in targets:
            continue
        if not isinstance(node.value, (ast.List, ast.Tuple)):
            return None
        return [e.value for e in node.value.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return None


def _public(tree: ast.Module) -> list[str]:
    """``__all__`` when declared, else every top-level name not starting with ``_``.

    The declaration wins because it is the contract: a re-exported helper is
    public even though its definition lives elsewhere, and a module-level name
    kept for a caller's import is not public just because it is importable.
    """
    declared = _all_names(tree)
    if declared is not None:
        return declared
    out: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                out.append(node.name)
        elif isinstance(node, ast.Assign):
            out += [t.id for t in node.targets if isinstance(t, ast.Name)
                    and t.id.isupper() and not t.id.startswith("_")]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            name = node.target.id
            if name.isupper() and not name.startswith("_"):
                out.append(name)
    return sorted(set(out))


def _relative_base(node: ast.ImportFrom, name: str, is_pkg: bool) -> str:
    """The absolute prefix a ``from ..x import y`` resolves to."""
    if node.level == 0:
        return node.module or ""
    parts = name.split(".")
    if not is_pkg:
        parts = parts[:-1]
    drop = node.level - 1
    if drop:
        parts = parts[:-drop] if drop <= len(parts) else []
    base = ".".join(parts)
    if node.module:
        base = f"{base}.{node.module}" if base else node.module
    return base


def _imports(tree: ast.Module, name: str, is_pkg: bool) -> set[str]:
    """Every dotted name this module imports, including submodule candidates.

    ``from . import source`` is recorded as both the package and the submodule,
    because a caller may import either and both mean "this file is used".
    """
    out: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = _relative_base(node, name, is_pkg)
            if not base:
                continue
            out.add(base)
            for alias in node.names:
                if alias.name != "*":
                    out.add(f"{base}.{alias.name}")
    return out


def _summary(tree: ast.Module) -> str:
    doc = ast.get_docstring(tree) or ""
    for line in doc.splitlines():
        if line.strip():
            return line.strip()
    return ""


def scan(root: Path = SOURCE) -> list[Module]:
    """Every module under ``root``, parsed. Unparsable files are kept as errors."""
    modules: list[Module] = []
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        name, is_pkg = _dotted(root, path)
        module = Module(path=path, name=name, is_pkg=is_pkg)
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (OSError, SyntaxError, UnicodeDecodeError) as exc:
            module.error = str(exc)
            modules.append(module)
            continue
        module.summary = _summary(tree)
        module.public = _public(tree)
        module.imports = _imports(tree, name, is_pkg)
        modules.append(module)
    return modules


def importers(modules: list[Module]) -> dict[str, list[str]]:
    """Dotted module name -> sorted names of modules that import it."""
    known = {m.name for m in modules}
    out: dict[str, set[str]] = {name: set() for name in known}
    for module in modules:
        for target in module.imports & known:
            if target != module.name:
                out[target].add(module.name)
    return {name: sorted(who) for name, who in out.items()}


def render(modules: list[Module], root: Path, output: Path) -> str:
    """The whole document. Counts come from ``modules``; nothing is literal."""
    return render_mod.render(modules, root, output, importers(modules))


def build_map(root: Path = SOURCE, output: Path | None = None) -> str:
    root = root.resolve()
    output = output or (root.parent / "docs" / "architecture" / "module_map.md")
    return render(scan(root), root, output.resolve())


def check_links(text: str, base: Path) -> list[str]:
    """Relative Markdown targets that do not resolve below ``base``."""
    problems = []
    for target in _LINK.findall(text):
        if "://" in target or target.startswith("#"):
            continue
        path = (base / target.split("#", 1)[0]).resolve()
        if not path.exists():
            problems.append(target)
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the architecture module map.")
    parser.add_argument("--check", action="store_true",
                        help="只校验：过期或有死链即 rc=1")
    parser.add_argument("--root", type=Path, default=SOURCE, help="扫描的源码根")
    parser.add_argument("--output", type=Path, default=None, help="输出文件")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if not root.is_dir():
        print(f"[architecture_map] 源码根不存在：{root}", file=sys.stderr)
        return 2
    output = (args.output or (root.parent / "docs" / "architecture" / "module_map.md")).resolve()
    text = build_map(root, output)
    if args.check:
        current = output.read_text(encoding="utf-8") if output.is_file() else ""
        if current != text:
            print(f"[architecture_map] 地图已过期：{output}\n"
                  "  运行 python tools/architecture_map.py 重新生成", file=sys.stderr)
            return 1
        dead = check_links(text, output.parent)
        if dead:
            print("[architecture_map] 死链：" + "、".join(dead), file=sys.stderr)
            return 1
        return 0
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8", newline="\n")
    print(f"[architecture_map] 已写入 {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
