#!/usr/bin/env python
"""Сборщик промпта исполнителю для внешнего оркестратора. Без LLM, только stdlib, Python 3.10+.

    python sprint_prompt.py junior sprint/T3.md
    python sprint_prompt.py reviewer sprint/T3.md --extra "Раздел «Ревью [r]»"
    python sprint_prompt.py tester sprint/T3.md --extra-file notes.txt --out prompt.txt

Склеивает в один текст: роль (`role-<имя>.md` рядом со скриптом), раздел режима из `modes.md`
(по строке `Режим:` и `Модели:` в шапке SPRINT.md), общие правила исполнителей (строка
`Правила исполнителей:`), карточку и доп. указания. Промпт печатается в stdout или в --out.

Код возврата: 0 — готово, 2 — ошибка.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent
MODE_SECTIONS = {
    "дорожки": "Дорожки",
    "внешний оркестратор": "Внешний оркестратор",
}
TWO_MODELS_SECTION = "Две модели вместо трёх"


class PromptError(Exception):
    pass


def header_value(sprint_text: str, name: str) -> str:
    match = re.search(rf"^{re.escape(name)}:\s*(.+?)\s*$", sprint_text, re.M)
    if not match:
        return ""
    value = match.group(1)
    value = re.sub(r"\s+\(.*\)\s*$", "", value)  # пояснение в скобках из шаблона
    return "" if value.strip().lower() in {"нет", "-", ""} else value.strip()


def section(text: str, title: str) -> str:
    """Раздел `## <title>` до следующего `## `."""
    match = re.search(rf"^## {re.escape(title)}\s*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    return match.group(1).strip() if match else ""


def role_file(role: str) -> Path:
    path = Path(role)
    if path.suffix == ".md" and path.is_file():
        return path
    candidate = SKILL_DIR / f"role-{role}.md"
    if not candidate.is_file():
        known = sorted(p.stem.removeprefix("role-") for p in SKILL_DIR.glob("role-*.md"))
        raise PromptError(f"нет роли «{role}»; есть: {', '.join(known)}")
    return candidate


def build(root: Path, role: str, card: str, extra: str = "") -> str:
    root = root.resolve()
    card_path = root / card
    if not card_path.is_file():
        raise PromptError(f"нет карточки {card_path}")
    sprint_path = root / "SPRINT.md"
    sprint_text = sprint_path.read_text(encoding="utf-8") if sprint_path.is_file() else ""

    role_path = role_file(role)
    parts = [
        f"Проект: {root} — работай в этой папке; правила проекта — в его AGENTS.md.",
        f"Файлы скилла (templates.md, modes.md, map_check.py): {SKILL_DIR}",
        f"Карточка: {card}. Верни только отчёт по шаблону из роли, до 150 слов.",
        f"\n=== РОЛЬ ({role_path.name}) ===\n{role_path.read_text(encoding='utf-8').strip()}",
    ]

    modes_text = (SKILL_DIR / "modes.md").read_text(encoding="utf-8") if (SKILL_DIR / "modes.md").is_file() else ""
    mode = header_value(sprint_text, "Режим").lower()
    titles = [title for key, title in MODE_SECTIONS.items() if key in mode]
    if header_value(sprint_text, "Модели") == "2":
        titles.append(TWO_MODELS_SECTION)
    for title in titles:
        body = section(modes_text, title)
        if body:
            parts.append(f"\n=== РЕЖИМ: {title} (важнее шагов роли) ===\n{body}")

    rules = header_value(sprint_text, "Правила исполнителей")
    if rules:
        rules_path = root / rules
        if not rules_path.is_file():
            raise PromptError(f"в шапке указан файл правил {rules}, но его нет")
        parts.append(f"\n=== ПРАВИЛА ИСПОЛНИТЕЛЕЙ ({rules}) ===\n{rules_path.read_text(encoding='utf-8').strip()}")

    parts.append(f"\n=== КАРТОЧКА ({card}) ===\n{card_path.read_text(encoding='utf-8').strip()}")
    if extra.strip():
        parts.append(f"\n=== ДОП. УКАЗАНИЯ (важнее роли) ===\n{extra.strip()}")
    return "\n".join(parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Собрать промпт исполнителю.")
    parser.add_argument("role", help="имя роли (junior, tester, reviewer, qa, mapper…) или путь к файлу роли")
    parser.add_argument("card", help="путь к карточке от корня проекта, например sprint/T3.md")
    parser.add_argument("--extra", default="", help="доп. указания текстом")
    parser.add_argument("--extra-file", help="доп. указания из файла")
    parser.add_argument("--root", default=".", help="корень проекта")
    parser.add_argument("--out", help="записать промпт в файл, а не в stdout")
    args = parser.parse_args(argv)
    try:
        extra = args.extra
        if args.extra_file:
            extra = (extra + "\n" + Path(args.extra_file).read_text(encoding="utf-8")).strip()
        prompt = build(Path(args.root), args.role, args.card, extra)
    except (PromptError, OSError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2
    if args.out:
        Path(args.out).write_text(prompt, encoding="utf-8")
    else:
        sys.stdout.write(prompt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
