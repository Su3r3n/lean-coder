#!/usr/bin/env python
"""Установщик личных скиллов для Claude Code и Antigravity (Python 3.10+, stdlib).

    python install.py                  поставить скиллы
    python install.py --uninstall      удалить скиллы
    python install.py --init <проект>  добавить в проект правила AGENTS.md
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
SKILLS_DIR = PACKAGE_ROOT / "skills"
SHARED_DIR = PACKAGE_ROOT / "shared"  # копируется в каждый скилл
AGENTS_DIR = PACKAGE_ROOT / "agents"  # субагенты, только для Claude Code
AGENT_TARGET = Path(".claude") / "agents"
AGENT_MARKER = "<!-- installed by my-agents -->"  # есть в каждом нашем файле агента
TEMPLATE = PACKAGE_ROOT / "templates" / "AGENTS.md"

MARKER = ".my-agents"  # есть только в папках, созданных этим установщиком
BLOCK_START = "<!-- my-agents:start -->"
BLOCK_END = "<!-- my-agents:end -->"
IMPORT_LINE = "@AGENTS.md"
LOCAL_FILES = ("HANDOFF.md", "todo.md")  # не коммитятся, прячутся через .git/info/exclude

TARGETS = {
    "claude": Path(".claude") / "skills",
    "antigravity": Path(".gemini") / "config" / "skills",
}


class InstallError(Exception):
    pass


def skill_sources() -> list[Path]:
    return sorted(p for p in SKILLS_DIR.iterdir() if (p / "SKILL.md").is_file())


def check_destination(dest: Path) -> None:
    """Отказывает, если запись или удаление могут задеть чужие файлы."""
    if dest.is_symlink():
        raise InstallError(f"{dest} — ссылка, не трогаю")
    resolved = dest.resolve()
    if resolved.is_relative_to(PACKAGE_ROOT) or PACKAGE_ROOT.is_relative_to(resolved):
        raise InstallError(f"{dest} пересекается с папкой исходников {PACKAGE_ROOT}")
    if dest.exists() and not (dest / MARKER).is_file():
        raise InstallError(f"{dest} уже существует и создан не этим установщиком")


def install_skill(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fresh = dest.parent / f".{dest.name}.new"
    old = dest.parent / f".{dest.name}.old"
    for leftover in (fresh, old):
        if leftover.exists():
            raise InstallError(f"Остаток прошлой установки: {leftover}. Проверьте и удалите.")

    shutil.copytree(source, fresh, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for shared in sorted([*SHARED_DIR.glob("*.md"), *SHARED_DIR.glob("*.py")]):
        shutil.copy2(shared, fresh / shared.name)
    (fresh / MARKER).write_text("installed by my-agents\n", encoding="utf-8")
    if dest.exists():
        dest.rename(old)
    try:
        fresh.rename(dest)
    except OSError:
        if old.exists():
            old.rename(dest)
        raise
    if old.exists():
        shutil.rmtree(old)


def manage_skills(home: Path, target: str, uninstall: bool, dry_run: bool) -> None:
    names = list(TARGETS) if target == "all" else [target]
    plan = [(src, home / TARGETS[n] / src.name) for n in names for src in skill_sources()]
    if not plan:
        raise InstallError(f"Не найдено ни одного скилла в {SKILLS_DIR}")

    agents = []
    if "claude" in names and AGENTS_DIR.is_dir():
        agents = [(src, home / AGENT_TARGET / src.name) for src in sorted(AGENTS_DIR.glob("*.md"))]

    # Сначала проверяются все пути, потом меняется хотя бы один.
    for _, dest in plan:
        check_destination(dest)
    for _, dest in agents:
        check_agent_destination(dest)

    for source, dest in plan:
        if uninstall:
            if not dest.exists():
                print(f"[пропуск]  не установлен: {dest}")
                continue
            if not dry_run:
                shutil.rmtree(dest)
            print(f"[{'проверка' if dry_run else 'удалён'}]  {dest}")
        else:
            if not dry_run:
                install_skill(source, dest)
            print(f"[{'проверка' if dry_run else 'установлен'}]  {dest}")

    for source, dest in agents:
        if uninstall:
            if not dest.exists():
                print(f"[пропуск]  не установлен: {dest}")
                continue
            if not dry_run:
                dest.unlink()
            print(f"[{'проверка' if dry_run else 'удалён'}]  {dest}")
        else:
            if not dry_run:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, dest)
            print(f"[{'проверка' if dry_run else 'установлен'}]  {dest}")


def check_agent_destination(dest: Path) -> None:
    """Отказывает, если файл агента с тем же именем создан не этим установщиком."""
    if dest.is_symlink():
        raise InstallError(f"{dest} — ссылка, не трогаю")
    if dest.exists() and AGENT_MARKER not in dest.read_text(encoding="utf-8", errors="replace"):
        raise InstallError(f"{dest} уже существует и создан не этим установщиком")


def read_keeping_newlines(path: Path) -> str:
    if not path.exists():
        return ""
    try:
        with path.open("r", encoding="utf-8", newline="") as fh:
            return fh.read()
    except UnicodeDecodeError as exc:
        raise InstallError(f"{path} не в UTF-8, не изменяю") from exc


def append_text(current: str, addition: str, newline: str) -> str:
    if not current:
        return addition
    gap = newline if current.endswith(("\n", "\r")) else newline * 2
    return current + gap + addition


def merged_agents(current: str, block: str) -> str:
    newline = "\r\n" if "\r\n" in current else "\n"
    block = block.strip().replace("\r\n", "\n").replace("\n", newline)
    starts, ends = current.count(BLOCK_START), current.count(BLOCK_END)
    if starts == 0 and ends == 0:
        return append_text(current, block + newline, newline)
    if starts != 1 or ends != 1 or current.index(BLOCK_START) > current.index(BLOCK_END):
        raise InstallError("В AGENTS.md повреждены метки my-agents, исправьте вручную")
    head = current[: current.index(BLOCK_START)]
    tail = current[current.index(BLOCK_END) + len(BLOCK_END) :]
    return head + block + tail


def merged_claude(current: str) -> str:
    if any(line.strip().lstrip("﻿") == IMPORT_LINE for line in current.splitlines()):
        return current
    newline = "\r\n" if "\r\n" in current else "\n"
    return append_text(current, IMPORT_LINE + newline, newline)


def init_project(project: Path, dry_run: bool) -> None:
    if not project.is_dir():
        raise InstallError(f"Нет такой папки: {project}")
    agents = project / "AGENTS.md"
    claude = project / "CLAUDE.md"
    block = TEMPLATE.read_text(encoding="utf-8")

    # Оба результата вычисляются до первой записи.
    changes = []
    for path, merge in ((agents, lambda t: merged_agents(t, block)), (claude, merged_claude)):
        before = read_keeping_newlines(path)
        changes.append((path, before, merge(before)))

    for path, before, after in changes:
        if before == after:
            print(f"[без изменений]  {path}")
            continue
        if not dry_run:
            with path.open("w", encoding="utf-8", newline="") as fh:
                fh.write(after)
        print(f"[{'проверка' if dry_run else 'записан'}]  {path}")

    exclude_local_files(project, dry_run)


def exclude_local_files(project: Path, dry_run: bool) -> None:
    """Прячет HANDOFF.md и todo.md от git, не трогая .gitignore проекта."""
    git_dir = project / ".git"
    if not git_dir.is_dir():
        print("[пропуск]  не git-репозиторий или worktree: HANDOFF.md и todo.md не скрыты")
        return
    exclude = git_dir / "info" / "exclude"
    current = read_keeping_newlines(exclude)
    present = {line.strip() for line in current.splitlines()}
    missing = [f"/{name}" for name in LOCAL_FILES if f"/{name}" not in present]
    if not missing:
        print(f"[без изменений]  {exclude}")
        return
    if not dry_run:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        newline = "\r\n" if "\r\n" in current else "\n"
        with exclude.open("w", encoding="utf-8", newline="") as fh:
            fh.write(append_text(current, newline.join(missing) + newline, newline))
    print(f"[{'проверка' if dry_run else 'записан'}]  {exclude}")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Личные скиллы для Claude Code и Antigravity.")
    parser.add_argument("--target", choices=[*TARGETS, "all"], default="all")
    parser.add_argument("--init", metavar="ПРОЕКТ", help="добавить правила в AGENTS.md и CLAUDE.md проекта")
    parser.add_argument("--uninstall", action="store_true", help="удалить установленные скиллы")
    parser.add_argument("--dry-run", action="store_true", help="только показать действия")
    parser.add_argument("--home", help="другая домашняя папка (для тестов)")
    args = parser.parse_args(argv)

    if args.init and args.uninstall:
        parser.error("--init и --uninstall вместе не используются")

    try:
        if args.init:
            init_project(Path(args.init).expanduser().resolve(), args.dry_run)
        else:
            home = Path(args.home).resolve() if args.home else Path.home()
            manage_skills(home, args.target, args.uninstall, args.dry_run)
    except (InstallError, OSError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
