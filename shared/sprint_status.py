#!/usr/bin/env python
"""Установщик статуса задачи в SPRINT.md с коммитом. Без LLM, только stdlib, Python 3.10+.

    python sprint_status.py T3 x                  поставить [x] и закоммитить только SPRINT.md
    python sprint_status.py T3 r --note "ждёт ревью"
    python sprint_status.py T3 --from-card        взять отметку из строки `ОТМЕТКА:` карточки (дорожки)
    python sprint_status.py T3 h --no-commit

Отметки: пробел (или `_`), r, !, ?, h, x — можно в скобках: `[x]`.
Коммитит только SPRINT.md (`git commit -- SPRINT.md`): чужие изменения в рабочей копии не трогает.

Код возврата: 0 — готово, 2 — ошибка.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

MARKS = {" ", "r", "!", "?", "h", "x"}


class StatusError(Exception):
    pass


def normalize(mark: str) -> str:
    value = mark.strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    value = " " if value in {"", "_", " "} else value.strip().lower()
    if value not in MARKS:
        raise StatusError(f"неизвестная отметка «{mark}»; можно: пробел, r, !, ?, h, x")
    return value


def mark_from_card(root: Path, task: str) -> str:
    card = root / "sprint" / f"{task}.md"
    if not card.is_file():
        raise StatusError(f"нет карточки {card}")
    found = re.findall(r"^ОТМЕТКА:\s*\[(.)\]", card.read_text(encoding="utf-8"), re.M)
    if not found:
        raise StatusError(f"в {card.name} нет строки «ОТМЕТКА: [..]»")
    return normalize(found[-1])


def set_status(root: Path, task: str, mark: str, note: str = "") -> str:
    """Меняет отметку в строке задачи и возвращает новую строку."""
    sprint = root / "SPRINT.md"
    if not sprint.is_file():
        raise StatusError(f"нет {sprint}")
    lines = sprint.read_text(encoding="utf-8").splitlines(keepends=True)
    pattern = re.compile(rf"^(\s*-\s*\[)(.)(\]\s*{re.escape(task)}\.)")
    hits = [i for i, line in enumerate(lines) if pattern.match(line)]
    if not hits:
        raise StatusError(f"в SPRINT.md нет строки задачи {task}")
    if len(hits) > 1:
        raise StatusError(f"в SPRINT.md несколько строк задачи {task}")
    i = hits[0]
    ending = "\n" if lines[i].endswith("\n") else ""
    line = pattern.sub(lambda m: m.group(1) + mark + m.group(3), lines[i].rstrip("\r\n"))
    if note:
        line += f" | {note}"
    lines[i] = line + ending
    sprint.write_text("".join(lines), encoding="utf-8")
    return line


def commit(root: Path, task: str, mark: str) -> None:
    message = f"{task}: статус [{mark}]"
    proc = subprocess.run(
        ["git", "-C", str(root), "commit", "-q", "-m", message, "--", "SPRINT.md"],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise StatusError(f"git commit: {(proc.stderr or proc.stdout).strip()}")


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Поставить статус задачи в SPRINT.md.")
    parser.add_argument("task", help="номер задачи, например T3 или S1-4")
    parser.add_argument("mark", nargs="?", help="отметка: пробел, r, !, ?, h, x")
    parser.add_argument("--from-card", action="store_true", help="взять отметку из строки ОТМЕТКА: карточки")
    parser.add_argument("--note", default="", help="дописать пометку в строку задачи")
    parser.add_argument("--no-commit", action="store_true", help="не коммитить")
    parser.add_argument("--root", default=".", help="корень проекта")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        if args.from_card:
            mark = mark_from_card(root, args.task)
        elif args.mark is not None:
            mark = normalize(args.mark)
        else:
            raise StatusError("укажите отметку или --from-card")
        line = set_status(root, args.task, mark, args.note)
        if not args.no_commit:
            commit(root, args.task, mark)
    except (StatusError, OSError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2
    print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
