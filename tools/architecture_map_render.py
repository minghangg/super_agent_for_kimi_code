"""Rendering half of ``tools/architecture_map.py`` (P4-6).

The generator answers two separate questions: **what is in the tree** (scan,
imports, public names) and **what does the page look like** (tables, links,
plugin sections). They change for different reasons, so they are two files --
the same split ``module_size.py`` / ``size_baseline.py`` already made in this
directory, and the reason ``architecture_map.py`` stays under the 300-logic-line
target while still doing both jobs.

Nothing here re-reads the tree except the plugin scans, which need the raw AST
of modules the caller already parsed once; the caller passes those trees in.
"""
from __future__ import annotations

import ast
import os
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from architecture_map import Module

#: Directory names that hold one platform's complete implementation. A package
#: with two of them is rendered as a pair so a missing file is a visible gap.
PLATFORM_DIRS = ("windows", "linux", "posix", "darwin", "macos")

#: Registry names that mean "a plugin goes here". The suffix is the whole rule:
#: an uppercase dict called ``DEFAULTS`` is a table, and listing every table
#: would bury the names that answer "where do I register a new one".
REGISTRY_SUFFIXES = ("NAMES", "BACKENDS", "REGISTRY", "PLUGINS", "SOURCES",
                     "RUNTIMES", "PROVIDERS")

#: Class-name suffixes that mark a swappable implementation.
IMPLEMENTATION_SUFFIXES = ("Source", "Runtime", "Backend")


def short(name: str) -> str:
    """A dotted module name without its common ``super_agent.`` prefix."""
    return name.split(".", 1)[1] if "." in name else name


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def _link(path: Path, label: str, output: Path) -> str:
    rel = os.path.relpath(path, output.parent).replace(os.sep, "/")
    return f"[`{label}`]({rel})"


def _symbols(names: list[str]) -> str:
    if not names:
        return "—"
    return "、".join(f"`{n}`" if n else '`""`' for n in names)


def platform_groups(root: Path) -> list[tuple[Path, dict[str, dict[str, Path]]]]:
    """``(package dir, {platform: {filename: path}})`` for paired trees."""
    groups: dict[Path, dict[str, dict[str, Path]]] = {}
    for directory in sorted(p for p in root.rglob("*") if p.is_dir()):
        if directory.name not in PLATFORM_DIRS or "__pycache__" in directory.parts:
            continue
        if not (directory / "__init__.py").is_file():
            continue
        files = {p.name: p for p in directory.glob("*.py")}
        groups.setdefault(directory.parent, {})[directory.name] = files
    return [(parent, trees) for parent, trees in sorted(groups.items())
            if len(trees) >= 2]


def trees(modules: list[Module]) -> dict[str, ast.Module]:
    """Parse every readable module once; the three plugin scans share it."""
    out = {}
    for module in modules:
        if module.error:
            continue
        out[module.name] = ast.parse(module.path.read_text(encoding="utf-8"))
    return out


def _dict_target(node: ast.stmt) -> str:
    if isinstance(node, ast.Assign) and len(node.targets) == 1:
        target = node.targets[0]
    elif isinstance(node, ast.AnnAssign):
        target = node.target
    else:
        return ""
    if not isinstance(target, ast.Name):
        return ""
    return target.id


def registries(parsed: dict[str, ast.Module]) -> list[tuple[str, str, list[str]]]:
    """``(module, name, keys)`` for module-level plugin registries.

    A registry is an uppercase dict whose name says it is one (``RUNTIME_NAMES``,
    ``SESSION_BACKENDS``). Listing every uppercase table instead would print
    ``DEFAULTS`` and ``ALLOWED_KEYS`` beside the names that answer "where do I
    register a new one", and the plugin section would stop being a plugin section.

    Its **keys** must be identifiers (``kimi``, ``github``). ``EXCLUDED_NAMES``
    ends in ``NAMES`` too, but its keys are file names (``engine.pid``) -- a skip
    list, not a plugin point.
    """
    out = []
    for module_name, tree in parsed.items():
        for node in tree.body:
            name = _dict_target(node)
            if not (name.isupper() and not name.startswith("_")):
                continue
            if not name.endswith(REGISTRY_SUFFIXES):
                continue
            if not isinstance(node.value, ast.Dict):
                continue
            keys = [k.value for k in node.value.keys
                    if isinstance(k, ast.Constant) and isinstance(k.value, str)]
            if any(not key.isidentifier() for key in keys):
                continue
            out.append((module_name, name, keys))
    return out


def implementations(parsed: dict[str, ast.Module]) -> list[tuple[str, str, str]]:
    """``(class, module, bases)`` for classes that name a swappable piece."""
    out = []
    for module_name, tree in parsed.items():
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            if not node.name.endswith(IMPLEMENTATION_SUFFIXES):
                continue
            bases = "、".join(ast.unparse(b) for b in node.bases) or "—"
            out.append((node.name, module_name, bases))
    return out


def factories(parsed: dict[str, ast.Module]) -> list[tuple[str, str]]:
    """``(function, module)`` for top-level ``build`` factories."""
    out = []
    for module_name, tree in parsed.items():
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    and node.name == "build":
                out.append(("build", module_name))
    return out


def _package_rows(modules: list[Module], by_name: dict[str, Module]) -> list[str]:
    packages = sorted({m.package for m in modules if m.package})
    lines = ["## 包", "", "| 包 | 职责（docstring 首行） | 模块数 | 公开符号数 |",
             "|---|---|---|---|"]
    for package in packages:
        members = [m for m in modules if m.package == package]
        init = by_name.get(package)
        summary = init.summary if init else ""
        public = len({s for m in members for s in m.public})
        lines.append(f"| `{package}` | {_cell(summary) or '—'} | "
                     f"{len(members)} | {public} |")
    return lines + [""]


def _module_sections(modules: list[Module], by_name: dict[str, Module],
                     who: dict[str, list[str]], output: Path) -> list[str]:
    lines: list[str] = []
    packages = sorted({m.package for m in modules if m.package})
    for package in packages:
        members = [m for m in modules if m.package == package and not m.is_pkg]
        init = by_name.get(package)
        lines += [f"### {package}", ""]
        if init and init.summary:
            lines += [_cell(init.summary), ""]
        if not members:
            lines += ["（只有 `__init__.py`）", ""]
            continue
        lines += ["| 模块 | 职责 | 公开符号 | 被谁导入 |", "|---|---|---|---|"]
        for module in sorted(members, key=lambda m: m.name):
            duty = _cell(module.summary) if module.summary else "—"
            if module.error:
                duty = f"**读不到**：{_cell(module.error)}"
            callers = who.get(module.name, [])
            imported = (f"{len(callers)}：" + "、".join(
                f"`{short(name)}`" for name in callers)) if callers else "无人导入"
            lines.append(f"| {_link(module.path, module.short, output)} | {duty} | "
                         f"{_symbols(module.public)} | {imported} |")
        lines.append("")
    return lines


def _platform_section(root: Path) -> list[str]:
    groups = platform_groups(root)
    lines = ["## 平台实现", ""]
    if not groups:
        return lines + ["（未发现成对的平台目录）", ""]
    for parent, trees_by_name in groups:
        names = sorted(trees_by_name)
        lines += [(f"`{parent.relative_to(root.parent).as_posix()}` 下 "
                   f"{len(names)} 份实现："), ""]
        files = sorted({f for tree in trees_by_name.values() for f in tree})
        lines += [f"| 文件 | {' | '.join(names)} |", "|---|" + "---|" * len(names)]
        for filename in files:
            cells = ["有" if filename in trees_by_name[name] else "**缺**"
                     for name in names]
            lines.append(f"| `{filename}` | " + " | ".join(cells) + " |")
        lines.append("")
    return lines


def _plugin_sections(modules: list[Module]) -> list[str]:
    parsed = trees(modules)
    lines = ["## 插件点", "", "### 注册表", ""]
    found = registries(parsed)
    if found:
        lines += ["| 注册表 | 模块 | 键 |", "|---|---|---|"]
        for module_name, registry, keys in found:
            lines.append(f"| `{registry}` | `{short(module_name)}` | "
                         f"{_symbols(keys) if keys else '（空）'} |")
    else:
        lines.append("（无模块级插件注册表）")
    lines += ["", "### 可替换实现（类名以 `Source`／`Runtime`／`Backend` 结尾）", ""]
    found = implementations(parsed)
    if found:
        lines += ["| 类 | 模块 | 基类 |", "|---|---|---|"]
        for cls, module_name, bases in found:
            lines.append(f"| `{cls}` | `{short(module_name)}` | {bases} |")
    else:
        lines.append("（无）")
    lines += ["", "### 工厂函数", ""]
    found = factories(parsed)
    if found:
        lines += ["| 函数 | 模块 |", "|---|---|"]
        for func, module_name in found:
            lines.append(f"| `{func}()` | `{short(module_name)}` |")
    else:
        lines.append("（无）")
    return lines + [""]


def render(modules: list[Module], root: Path, output: Path,
           who: dict[str, list[str]]) -> str:
    """The whole document. Counts come from ``modules``; nothing is literal."""
    by_name = {m.name: m for m in modules}
    packages = sorted({m.package for m in modules if m.package})
    lines = [
        "# 模块地图（生成文件）",
        "",
        "> 本文件由 `tools/architecture_map.py` 生成，**不要手改**。",
        ("> 重新生成：`python tools/architecture_map.py`；"
         "校验是否过期：`python tools/architecture_map.py --check`。"),
        "",
        (f"扫描 `{root.name}/` 下 {len(modules)} 个模块、{len(packages)} 个包。"
         "下列数字与符号随代码重新生成，任何一处过期都会被 `--check` 判红。"),
        "",
        ("「被谁导入」列的是**直接**导入方（含函数内的导入与相对导入），"
         "模块名省略公共前缀。"),
        "",
    ]
    lines += _package_rows(modules, by_name)
    lines += _module_sections(modules, by_name, who, output)
    lines += _platform_section(root)
    lines += _plugin_sections(modules)
    return "\n".join(lines)
