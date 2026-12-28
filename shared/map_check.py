#!/usr/bin/env python
"""Карта проекта: генерация раздела `## Generated` и проверка `## Meaning`. Без LLM, stdlib, Python 3.10+.

    python map_check.py            проверить: Generated совпадает с кодом, Meaning покрывает все модули
    python map_check.py --write    перестроить Generated из кода и проверить Meaning
    python map_check.py --map PATH другая карта (по умолчанию PROJECT_MAP.md)

`## Generated` строится только скриптом: модули (папки с кодом), их публичные имена и маршруты,
граф зависимостей по импортам (Python — `ast`, Go — по go.mod, JS и TS — относительные импорты):
в маленьком проекте (до 30 файлов кода) — между файлами, в большом — между папками.
Руками его не правят.
`## Meaning` пишет картограф: зачем каждый модуль и какие у него инварианты.

После --write печатаются новые и пропавшие связи: их сверяют с инвариантами в Meaning.

Код возврата: 0 — карта актуальна, 1 — есть что поправить, 2 — ошибка.
"""

from __future__ import annotations

import argparse
import ast
import posixpath
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

CODE_EXT = {
    ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".rs", ".java", ".kt",
    ".rb", ".php", ".cs", ".swift", ".scala", ".c", ".cc", ".cpp", ".h", ".hpp",
}
JS_EXT = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
SKIP_DIRS = {
    "sprint", "sprints", "docs", "node_modules", "dist", "build", ".venv", "venv",
    "vendor", "__pycache__", "migrations",
}
TEST_DIRS = {"tests", "test", "__tests__", "spec", "testdata"}
REQUIRED_SECTIONS = ("Что есть", "Meaning", "Generated")
GENERATED_NOTE = "<!-- генерирует map_check.py --write, руками не править -->"
MAX_SYMBOLS = 6
MAX_FILES = 8
FILE_GRAPH_LIMIT = 30  # до стольких файлов кода граф строится по файлам, иначе по папкам

GO_SYMBOL = re.compile(r"^(?:func(?:\s*\([^)]*\))?\s+|type\s+)([A-Z]\w*)", re.M)
JS_SYMBOL = re.compile(
    r"^export\s+(?:default\s+)?(?:async\s+)?"
    r"(?:function\*?|class|const|let|var|interface|type|enum)\s+([A-Za-z_$][\w$]*)",
    re.M,
)
ROUTE = re.compile(r"""\.(?:get|post|put|patch|delete)\(\s*['"](/[^'"]*)['"]""")
ROUTE_PREFIX = re.compile(r"""prefix\s*=\s*['"](/[^'"]*)['"]""")
JS_IMPORT = re.compile(r"""(?:from\s+|import\s+|require\(\s*)['"](\.{1,2}/[^'"]+)['"]""")
GO_IMPORT_BLOCK = re.compile(r"^import\s*\((.*?)^\)", re.M | re.S)
GO_IMPORT_LINE = re.compile(r'^import\s+(?:\w+\s+)?"([^"]+)"', re.M)
EDGE = re.compile(r'\["([^"]+)"\]\s*-->\s*\w+\["([^"]+)"\]')
MODULE_LINE = re.compile(r"^- `([^`]+/)`", re.M)


class CheckError(Exception):
    pass


@dataclass
class Report:
    map_path: str
    missing_sections: list[str] = field(default_factory=list)
    generated_stale: bool = False
    added_modules: list[str] = field(default_factory=list)
    removed_modules: list[str] = field(default_factory=list)
    added_edges: list[str] = field(default_factory=list)
    removed_edges: list[str] = field(default_factory=list)
    meaning_missing: list[str] = field(default_factory=list)
    meaning_stale: list[str] = field(default_factory=list)
    written: bool = False

    @property
    def problems(self) -> int:
        return (
            len(self.missing_sections)
            + (0 if self.written else int(self.generated_stale))
            + len(self.meaning_missing)
            + len(self.meaning_stale)
        )


# ---------- что считается модулем ----------

def is_test(path: str) -> bool:
    p = PurePosixPath(path)
    name = p.name
    return (
        any(part in TEST_DIRS for part in p.parts[:-1])
        or name.startswith("test_")
        or name == "conftest.py"
        or name.endswith(("_test.py", "_test.go"))
        or re.search(r"\.(test|spec)\.[cm]?[jt]sx?$", name) is not None
    )


def is_config(path: str) -> bool:
    name = PurePosixPath(path).name
    return re.search(r"\.config\.[cm]?[jt]s$", name) is not None or name in {"setup.py", "manage.py"}


def is_code(path: str) -> bool:
    p = PurePosixPath(path)
    return (
        p.suffix in CODE_EXT
        and not any(part in SKIP_DIRS or part.startswith(".") for part in p.parts[:-1])
        and not is_test(path)
        and not is_config(path)
    )


def module_of(path: str) -> str:
    parent = posixpath.dirname(path)
    return f"{parent}/" if parent else "./"


# ---------- разбор файлов ----------

def is_route_handler(node: ast.AST) -> bool:
    for deco in getattr(node, "decorator_list", []):
        func = deco.func if isinstance(deco, ast.Call) else deco
        if isinstance(func, ast.Attribute) and func.attr in {"get", "post", "put", "patch", "delete"}:
            return True
    return False


def public_symbols(path: str, src: str) -> list[str]:
    suffix = PurePosixPath(path).suffix
    if suffix == ".py":
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return []
        names = [
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and not node.name.startswith("_")
            and not is_route_handler(node)
        ]
    elif suffix == ".go":
        names = GO_SYMBOL.findall(src)
    elif suffix in JS_EXT:
        names = JS_SYMBOL.findall(src)
    else:
        names = []
    return sorted(set(names))


def routes(src: str) -> list[str]:
    found = set(ROUTE_PREFIX.findall(src))
    found |= {r for r in ROUTE.findall(src) if r not in ("/", "")}
    return sorted(found)


def python_imports(src: str) -> list[tuple[int, str]]:
    """(уровень относительности, модуль) для каждого импорта."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return []
    result: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            result.append((node.level, base))
            for alias in node.names:  # from pkg import module
                result.append((node.level, f"{base}.{alias.name}" if base else alias.name))
        elif isinstance(node, ast.Import):
            result += [(0, alias.name) for alias in node.names]
    return result


def go_imports(src: str) -> list[str]:
    block = GO_IMPORT_BLOCK.search(src)
    names = re.findall(r'"([^"]+)"', block.group(1)) if block else []
    return names + GO_IMPORT_LINE.findall(src)


# ---------- граф ----------

class Project:
    def __init__(self, root: Path) -> None:
        self.root = root
        files = git_files(root)
        self.files = sorted(f for f in files if is_code(f))
        self.all_files = set(files)
        go_mod = root / "go.mod"
        match = re.search(r"^module\s+(\S+)", go_mod.read_text(encoding="utf-8"), re.M) if go_mod.is_file() else None
        self.go_module = match.group(1) if match else ""

    def read(self, path: str) -> str:
        try:
            return (self.root / path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return ""

    def resolve_python(self, path: str, level: int, name: str) -> str | None:
        parts = [p for p in name.split(".") if p]
        if level:
            base = PurePosixPath(path).parent
            for _ in range(level - 1):
                base = base.parent
            prefix = [] if str(base) == "." else list(base.parts)
            candidates = ["/".join(prefix + parts)] if parts else []
        else:
            candidates = []
            for i in range(len(parts), 0, -1):
                candidates.append("/".join(parts[:i]))
        for cand in candidates:
            for target in (f"{cand}.py", f"{cand}/__init__.py"):
                if level:
                    if target in self.all_files:
                        return target
                else:
                    for f in self.files:
                        if f == target or f.endswith("/" + target):
                            return f
        return None

    def resolve_js(self, path: str, spec: str) -> str | None:
        base = posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))
        candidates = [base] + [base + ext for ext in JS_EXT] + [f"{base}/index{ext}" for ext in JS_EXT]
        return next((c for c in candidates if c in self.all_files), None)

    def resolve_go(self, spec: str) -> str | None:
        if not self.go_module or not spec.startswith(self.go_module + "/"):
            return None
        rel = spec[len(self.go_module) + 1:]
        return next((f for f in self.files if posixpath.dirname(f) == rel), None)

    def edges_from(self, path: str, src: str, by_file: bool = False) -> set[str]:
        suffix = PurePosixPath(path).suffix
        targets: list[str | None] = []
        if suffix == ".py":
            targets = [self.resolve_python(path, lvl, name) for lvl, name in python_imports(src)]
        elif suffix in JS_EXT:
            targets = [self.resolve_js(path, spec) for spec in JS_IMPORT.findall(src)]
        elif suffix == ".go":
            targets = [self.resolve_go(spec) for spec in go_imports(src)]
        if by_file:
            return {t for t in targets if t and t != path}
        own = module_of(path)
        return {module_of(t) for t in targets if t and module_of(t) != own}


def git_files(root: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files"], capture_output=True, text=True, encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise CheckError(f"git ls-files: {proc.stderr.strip()}")
    return [line for line in proc.stdout.splitlines() if line]


def generate(root: Path) -> tuple[str, list[str], list[str]]:
    """Текст раздела Generated, список модулей и рёбер вида «a/ → b/»."""
    project = Project(root)
    modules: dict[str, list[str]] = {}
    module_routes: dict[str, set[str]] = {}
    edges: set[tuple[str, str]] = set()
    by_file = len(project.files) <= FILE_GRAPH_LIMIT
    for path in project.files:
        src = project.read(path)
        mod = module_of(path)
        names = public_symbols(path, src)
        shown = ", ".join(names[:MAX_SYMBOLS]) + (f", …+{len(names) - MAX_SYMBOLS}" if len(names) > MAX_SYMBOLS else "")
        entry = PurePosixPath(path).name + (f": {shown}" if names else "")
        modules.setdefault(mod, []).append(entry)
        module_routes.setdefault(mod, set()).update(routes(src))
        node = path if by_file else mod
        edges |= {(node, target) for target in project.edges_from(path, src, by_file)}

    lines = [GENERATED_NOTE, "", "### Модули"]
    for mod in sorted(modules):
        entries = modules[mod]
        listed = "; ".join(entries[:MAX_FILES]) + (f"; …+{len(entries) - MAX_FILES} файлов" if len(entries) > MAX_FILES else "")
        line = f"- `{mod}` — {listed}"
        if module_routes[mod]:
            line += "; маршруты: " + ", ".join(sorted(module_routes[mod]))
        lines.append(line)
    nodes = project.files if by_file else sorted(modules)
    ids = {node: f"m{i}" for i, node in enumerate(nodes, 1)}
    lines += ["", "### Связи" + (" (по файлам)" if by_file else ""), "```mermaid", "flowchart LR"]
    for src_mod, dst_mod in sorted(edges):
        if src_mod in ids and dst_mod in ids:
            lines.append(f'  {ids[src_mod]}["{src_mod}"] --> {ids[dst_mod]}["{dst_mod}"]')
    lines.append("```")
    edge_list = [f"{a} → {b}" for a, b in sorted(edges) if a in ids and b in ids]
    return "\n".join(lines), sorted(modules), edge_list


# ---------- разделы карты ----------

def find_section(text: str, title: str) -> tuple[int, int] | None:
    """Границы тела раздела `## <title>`: от строки после заголовка до следующего `## `."""
    match = re.search(rf"^## {re.escape(title)}\s*$\n?", text, re.M)
    if not match:
        return None
    nxt = re.search(r"^## ", text[match.end():], re.M)
    end = match.end() + nxt.start() if nxt else len(text)
    return match.end(), end


def section_text(text: str, title: str) -> str:
    span = find_section(text, title)
    return text[span[0]:span[1]] if span else ""


def replace_generated(text: str, body: str) -> str:
    span = find_section(text, "Generated")
    block = body.rstrip() + "\n\n"
    if span:
        return text[:span[0]] + block + text[span[1]:].lstrip("\n")
    return text.rstrip() + "\n\n## Generated\n" + block


def old_modules_and_edges(generated: str) -> tuple[set[str], set[str]]:
    modules = set(MODULE_LINE.findall(generated))
    edges = {f"{a} → {b}" for a, b in EDGE.findall(generated)}
    return modules, edges


def mentioned(text: str, token: str) -> bool:
    return re.search(r"(?<![\w/.-])" + re.escape(token) + r"(?![\w-])", text) is not None


def module_in_meaning(meaning: str, module: str) -> bool:
    parts = module.rstrip("/").split("/")
    return any(mentioned(meaning, "/".join(parts[i:]) + "/") for i in range(len(parts))) or (
        module == "./" and mentioned(meaning, "./")
    )


def headings(text: str) -> set[str]:
    return {m.strip() for m in re.findall(r"^##\s+(.+?)\s*$", text, re.M)}


# ---------- проверка и запись ----------

def check(root: Path, map_name: str = "PROJECT_MAP.md", write: bool = False) -> Report:
    root = root.resolve()
    map_file = root / map_name
    if not map_file.is_file():
        raise CheckError(f"нет карты {map_file}")
    text = map_file.read_text(encoding="utf-8")
    report = Report(map_path=map_name)

    fresh, modules, edges = generate(root)
    current = section_text(text, "Generated")
    old_mods, old_edges = old_modules_and_edges(current)
    report.generated_stale = current.strip() != fresh.strip()
    report.added_modules = sorted(set(modules) - old_mods)
    report.removed_modules = sorted(old_mods - set(modules))
    report.added_edges = sorted(set(edges) - old_edges)
    report.removed_edges = sorted(old_edges - set(edges))

    if write and report.generated_stale:
        text = replace_generated(text, fresh)
        map_file.write_text(text, encoding="utf-8")
        report.written = True

    found = headings(text)
    report.missing_sections = [s for s in REQUIRED_SECTIONS if s not in found]
    meaning = section_text(text, "Meaning")
    if "Meaning" in found:
        report.meaning_missing = [m for m in modules if not module_in_meaning(meaning, m)]
        listed = set(re.findall(r"`([^`\s]+/)`", meaning))
        report.meaning_stale = sorted(m for m in listed if m not in modules and not (root / m).is_dir())
    return report


def format_report(report: Report) -> str:
    lines = [f"Карта {report.map_path}"]
    if report.written:
        lines.append("Generated перестроен из кода.")
    elif report.generated_stale:
        lines.append("Generated устарел: запусти с --write.")
    if report.added_modules:
        lines.append("Новые модули: " + ", ".join(report.added_modules))
    if report.removed_modules:
        lines.append("Пропавшие модули: " + ", ".join(report.removed_modules))
    if report.added_edges:
        lines.append("Новые связи — сверь с инвариантами в Meaning:")
        lines += [f"  + {e}" for e in report.added_edges]
    if report.removed_edges:
        lines.append("Пропавшие связи:")
        lines += [f"  - {e}" for e in report.removed_edges]
    if report.meaning_missing:
        lines.append("Нет в Meaning (зачем модуль, инварианты): " + ", ".join(report.meaning_missing))
    if report.meaning_stale:
        lines.append("В Meaning есть модули, которых больше нет: " + ", ".join(report.meaning_stale))
    if report.missing_sections:
        lines.append("Нет секций: " + ", ".join(f"«{s}»" for s in report.missing_sections))
    lines.append(f"Итог: поправить — {report.problems}" if report.problems else "Итог: карта актуальна")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Генерация и проверка карты проекта.")
    parser.add_argument("--write", action="store_true", help="перестроить раздел Generated из кода")
    parser.add_argument("--map", default="PROJECT_MAP.md", help="путь к карте от корня проекта")
    parser.add_argument("--root", default=".", help="корень проекта")
    args = parser.parse_args(argv)
    try:
        report = check(Path(args.root), args.map, write=args.write)
    except CheckError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2
    print(format_report(report))
    return 1 if report.problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
