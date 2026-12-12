#!/usr/bin/env python
"""Сверка карты проекта с изменениями спринта. Без LLM, только stdlib, Python 3.10+.

    python map_check.py                 база — коммит, где появился SPRINT.md (план спринта)
    python map_check.py --base <rev>    своя база, например main или хеш коммита
    python map_check.py --base empty    весь проект как новый (первая карта)
    python map_check.py --map PATH      другая карта (по умолчанию PROJECT_MAP.md)

Смотрит `git diff --name-status <база>..HEAD` и текущую карту. Сообщает:
новые файлы, публичные имена и маршруты, которых нет на карте; удалённые файлы и имена,
которые на карте остались; отсутствующие секции «Связи» и «Что есть». Для новых и изменённых
файлов печатает их импорты — подсказку для графа связей.

Код возврата: 0 — расхождений нет, 1 — есть, 2 — ошибка.
"""

from __future__ import annotations

import argparse
import ast
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

CODE_EXT = {
    ".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".rs", ".java", ".kt",
    ".rb", ".php", ".cs", ".swift", ".scala", ".c", ".cc", ".cpp", ".h", ".hpp",
}
SYMBOL_EXT = {".py", ".go", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}
SKIP_DIRS = {
    "sprint", "sprints", "docs", "node_modules", "dist", "build", ".venv", "venv",
    "vendor", "__pycache__", "migrations",
}
TEST_DIRS = {"tests", "test", "__tests__", "spec", "testdata"}
REQUIRED_SECTIONS = ("Связи", "Что есть")

GO_SYMBOL = re.compile(r"^(?:func(?:\s*\([^)]*\))?\s+|type\s+)([A-Z]\w*)", re.M)
JS_SYMBOL = re.compile(
    r"^export\s+(?:default\s+)?(?:async\s+)?"
    r"(?:function\*?|class|const|let|var|interface|type|enum)\s+([A-Za-z_$][\w$]*)",
    re.M,
)
ROUTE = re.compile(r"""\.(?:get|post|put|patch|delete)\(\s*['"](/[^'"]*)['"]""")
ROUTE_PREFIX = re.compile(r"""prefix\s*=\s*['"](/[^'"]*)['"]""")
JS_IMPORT = re.compile(
    r"""(?:from\s+|import\s+|require\(\s*)['"](\.{1,2}/[^'"]+)['"]"""
)
GO_IMPORT_BLOCK = re.compile(r"^import\s*\((.*?)^\)", re.M | re.S)
GO_IMPORT_LINE = re.compile(r'^import\s+(?:\w+\s+)?"([^"]+)"', re.M)


class CheckError(Exception):
    pass


@dataclass
class Report:
    base: str
    map_path: str
    missing_files: list[str] = field(default_factory=list)
    missing_symbols: dict[str, list[str]] = field(default_factory=dict)
    missing_routes: list[str] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)
    missing_sections: list[str] = field(default_factory=list)
    imports: dict[str, list[str]] = field(default_factory=dict)

    @property
    def problems(self) -> int:
        return (
            len(self.missing_files)
            + sum(len(v) for v in self.missing_symbols.values())
            + len(self.missing_routes)
            + len(self.stale)
            + len(self.missing_sections)
        )


# ---------- git ----------

def git(root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise CheckError(f"git {' '.join(args)}: {proc.stderr.strip()}")
    return proc.stdout


def file_at(root: Path, rev: str, path: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(root), "show", f"{rev}:{path}"], capture_output=True, text=True,
        encoding="utf-8", errors="replace",
    )
    return proc.stdout if proc.returncode == 0 else ""


def sprint_base(root: Path) -> str:
    """Коммит, в котором появился SPRINT.md: план спринта, кода в нём ещё нет."""
    out = git(root, "log", "--diff-filter=A", "--format=%H", "--", "SPRINT.md").split()
    if not out:
        raise CheckError("не нашёл коммит с SPRINT.md, укажите --base")
    return out[-1]


def resolve_base(root: Path, base: str | None) -> str:
    """`empty` — пустое дерево: весь проект считается новым (для первой карты)."""
    if base == "empty":
        proc = subprocess.run(
            ["git", "-C", str(root), "hash-object", "-t", "tree", "--stdin"],
            input="", capture_output=True, text=True,
        )
        if proc.returncode != 0:
            raise CheckError(f"git hash-object: {proc.stderr.strip()}")
        return proc.stdout.strip()
    return base or sprint_base(root)


def changed_files(root: Path, base: str) -> list[tuple[str, str, str]]:
    """(статус, старый путь, новый путь) для изменений base..HEAD."""
    result = []
    for line in git(root, "diff", "--name-status", "-M", f"{base}..HEAD").splitlines():
        parts = line.split("\t")
        status = parts[0][0]
        if status == "R" and len(parts) == 3:
            result.append(("R", parts[1], parts[2]))
        elif len(parts) >= 2:
            result.append((status, parts[1], parts[1]))
    return result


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


def is_module(path: str) -> bool:
    p = PurePosixPath(path)
    return (
        p.suffix in CODE_EXT
        and not any(part in SKIP_DIRS or part.startswith(".") for part in p.parts[:-1])
        and not is_test(path)
        and not is_config(path)
    )


# ---------- публичные имена, маршруты, импорты ----------

def is_route_handler(node: ast.AST) -> bool:
    """Обработчик маршрута (`@router.get(...)` и т. п.): на карте его описывает маршрут, а не имя."""
    for deco in getattr(node, "decorator_list", []):
        func = deco.func if isinstance(deco, ast.Call) else deco
        if isinstance(func, ast.Attribute) and func.attr in {"get", "post", "put", "patch", "delete"}:
            return True
    return False


def public_symbols(path: str, src: str) -> set[str]:
    suffix = PurePosixPath(path).suffix
    if suffix == ".py":
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return set()
        return {
            node.name
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and not node.name.startswith("_")
            and not is_route_handler(node)
        }
    if suffix == ".go":
        return set(GO_SYMBOL.findall(src))
    if suffix in SYMBOL_EXT:
        return set(JS_SYMBOL.findall(src))
    return set()


def routes(src: str) -> set[str]:
    prefixes = ROUTE_PREFIX.findall(src)
    found = set(prefixes)
    for route in ROUTE.findall(src):
        if route not in ("/", ""):
            found.add(route)
    return found


def imports(path: str, src: str) -> list[str]:
    suffix = PurePosixPath(path).suffix
    found: list[str] = []
    if suffix == ".py":
        try:
            tree = ast.parse(src)
        except SyntaxError:
            return []
        stdlib = getattr(sys, "stdlib_module_names", set())
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                name = "." * node.level + (node.module or "")
                if node.level or (node.module and node.module.split(".")[0] not in stdlib):
                    found.append(name)
            elif isinstance(node, ast.Import):
                found += [a.name for a in node.names if a.name.split(".")[0] not in stdlib]
    elif suffix == ".go":
        block = GO_IMPORT_BLOCK.search(src)
        names = re.findall(r'"([^"]+)"', block.group(1)) if block else []
        names += GO_IMPORT_LINE.findall(src)
        found = [n for n in names if "." in n.split("/")[0]]
    elif suffix in SYMBOL_EXT:
        found = JS_IMPORT.findall(src)
    return sorted(set(found))


# ---------- есть ли на карте ----------

def mentioned(text: str, token: str) -> bool:
    pattern = r"(?<![\w/.-])" + re.escape(token) + r"(?![\w-])"
    return re.search(pattern, text) is not None


def path_on_map(text: str, path: str) -> bool:
    """Файл есть на карте, если упомянут он сам (полностью или хвостом пути)
    или его папка-модуль (полностью или хвостом, со слешем на конце)."""
    parts = PurePosixPath(path).parts
    for i in range(len(parts)):
        if mentioned(text, "/".join(parts[i:])):
            return True
    folder = parts[:-1]
    for i in range(len(folder)):
        if mentioned(text, "/".join(folder[i:]) + "/"):
            return True
    return False


def route_on_map(text: str, route: str) -> bool:
    """Параметры пути сравниваются без имён: `/{booking_id}` и `/{id}`, `/:id` — одно и то же."""
    def norm(value: str) -> str:
        return re.sub(r"\{[^}/]*\}|:[A-Za-z_]\w*", "{}", value)

    return norm(route) in norm(text)


def headings(text: str) -> set[str]:
    return {m.strip() for m in re.findall(r"^#{2,3}\s+(.+?)\s*$", text, re.M)}


# ---------- сверка ----------

def check(root: Path, base: str | None = None, map_name: str = "PROJECT_MAP.md") -> Report:
    root = root.resolve()
    map_file = root / map_name
    if not map_file.is_file():
        raise CheckError(f"нет карты {map_file}")
    text = map_file.read_text(encoding="utf-8")
    label = base or ""
    base = resolve_base(root, base)
    report = Report(base=label if label == "empty" else base, map_path=map_name)

    found_headings = headings(text)
    report.missing_sections = [s for s in REQUIRED_SECTIONS if s not in found_headings]

    new_routes: set[str] = set()
    for status, old, new in changed_files(root, base):
        if status in ("D", "R") and is_module(old) and path_on_map(text, old):
            if not (status == "R" and old == new):
                report.stale.append(f"{old} (файл {'удалён' if status == 'D' else 'переименован в ' + new})")
        if status == "D" or not is_module(new):
            continue
        before = file_at(root, base, old) if status in ("M", "R") else ""
        after = file_at(root, "HEAD", new)

        if not path_on_map(text, new):
            report.missing_files.append(new)

        added = public_symbols(new, after) - public_symbols(old, before)
        removed = public_symbols(old, before) - public_symbols(new, after)
        stem = PurePosixPath(new).stem
        on_map = path_on_map(text, new)
        missing = sorted(
            s for s in added
            if not mentioned(text, s) and not (on_map and s == stem)  # компонент App в App.jsx
        )
        if missing:
            report.missing_symbols[new] = missing
        report.stale += [f"{s} (имя удалено из {new})" for s in sorted(removed) if mentioned(text, s)]

        new_routes |= routes(after) - routes(before)
        hint = imports(new, after)
        if hint:
            report.imports[new] = hint

    report.missing_routes = sorted(r for r in new_routes if not route_on_map(text, r))
    return report


def format_report(report: Report) -> str:
    lines = [f"Сверка {report.map_path} с изменениями {report.base[:8]}..HEAD"]

    def block(title: str, items: list[str], mark: str) -> None:
        if items:
            lines.append(title)
            lines.extend(f"  {mark} {item}" for item in items)

    block("Нет на карте — файлы:", report.missing_files, "+")
    block(
        "Нет на карте — публичные имена:",
        [f"{path}: {', '.join(names)}" for path, names in report.missing_symbols.items()],
        "+",
    )
    block("Нет на карте — маршруты:", report.missing_routes, "+")
    block("Устарело на карте:", report.stale, "-")
    if report.missing_sections:
        lines.append("Нет секций: " + ", ".join(f"«{s}»" for s in report.missing_sections))
    if report.imports:
        lines.append("Импорты новых и изменённых файлов (подсказка для «Связей»):")
        for path, names in list(report.imports.items())[:40]:
            lines.append(f"  {path} → {', '.join(names)}")
    lines.append(
        f"Итог: расхождений — {report.problems}" if report.problems else "Итог: карта актуальна"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Сверка карты проекта с изменениями спринта.")
    parser.add_argument("--base", help="база сравнения (по умолчанию — коммит плана спринта)")
    parser.add_argument("--map", default="PROJECT_MAP.md", help="путь к карте от корня проекта")
    parser.add_argument("--root", default=".", help="корень проекта")
    args = parser.parse_args(argv)
    try:
        report = check(Path(args.root), args.base, args.map)
    except CheckError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2
    print(format_report(report))
    return 1 if report.problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
