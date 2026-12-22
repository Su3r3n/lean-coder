"""Тесты скриптов внешнего оркестратора: sprint_prompt.py и sprint_status.py."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "shared"))

import sprint_prompt  # noqa: E402
import sprint_status  # noqa: E402

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
}

SPRINT = """# Спринт: тест
План: проверен
Режим: {mode}
Модели: {models}
Правила исполнителей: {rules}

- [ ] T1. Каркас | тип: code | риск: обычный | зависит: нет
- [ ] T2. Брони | тип: code | риск: высокий | зависит: T1
"""


class Project(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.make(mode="последовательный", models="3", rules="нет")
        (self.root / "sprint").mkdir()
        (self.root / "sprint" / "T2.md").write_text(
            "TASK: T2 — Брони\nRISK: высокий — гонки\nОТМЕТКА: [r]\n", encoding="utf-8"
        )
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")

    def make(self, **values: str) -> None:
        (self.root / "SPRINT.md").write_text(SPRINT.format(**values), encoding="utf-8")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), *args], check=True, capture_output=True, text=True,
            env=GIT_ENV,
        ).stdout


class Status(Project):
    def run_status(self, *args: str) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return sprint_status.main(["--root", str(self.root), *args])

    def test_sets_mark_and_commits_only_sprint_md(self) -> None:
        (self.root / "other.txt").write_text("чужая правка", encoding="utf-8")
        self.git("add", "other.txt")
        old_env = dict(os.environ)
        os.environ.update(GIT_ENV)
        try:
            self.assertEqual(self.run_status("T1", "x"), 0)
        finally:
            os.environ.clear()
            os.environ.update(old_env)
        self.assertIn("- [x] T1. Каркас", (self.root / "SPRINT.md").read_text(encoding="utf-8"))
        self.assertEqual(self.git("log", "-1", "--format=%s").strip(), "T1: статус [x]")
        self.assertEqual(self.git("show", "--name-only", "--format=", "HEAD").split(), ["SPRINT.md"])
        self.assertIn("other.txt", self.git("diff", "--cached", "--name-only"))

    def test_note_and_bracket_mark_without_commit(self) -> None:
        self.assertEqual(self.run_status("T2", "[h]", "--note", "ждём ключ", "--no-commit"), 0)
        text = (self.root / "SPRINT.md").read_text(encoding="utf-8")
        self.assertIn("- [h] T2. Брони | тип: code | риск: высокий | зависит: T1 | ждём ключ", text)
        self.assertIn("- [ ] T1.", text)

    def test_from_card(self) -> None:
        self.assertEqual(self.run_status("T2", "--from-card", "--no-commit"), 0)
        self.assertIn("- [r] T2.", (self.root / "SPRINT.md").read_text(encoding="utf-8"))

    def test_errors(self) -> None:
        self.assertEqual(self.run_status("T9", "x", "--no-commit"), 2)
        self.assertEqual(self.run_status("T1", "z", "--no-commit"), 2)
        self.assertEqual(self.run_status("T1", "--from-card", "--no-commit"), 2)  # нет карточки T1
        self.assertEqual(self.run_status("T1", "--no-commit"), 2)  # нет отметки

    def test_normalize(self) -> None:
        self.assertEqual(sprint_status.normalize("[ ]"), " ")
        self.assertEqual(sprint_status.normalize("_"), " ")
        self.assertEqual(sprint_status.normalize("X"), "x")


class Prompt(Project):
    def test_sequential_mode_has_role_and_card_only(self) -> None:
        text = sprint_prompt.build(self.root, "junior", "sprint/T2.md")
        self.assertIn("=== РОЛЬ (role-junior.md) ===", text)
        self.assertIn("# Роль: младшая", text)
        self.assertIn("=== КАРТОЧКА (sprint/T2.md) ===\nTASK: T2 — Брони", text)
        self.assertNotIn("=== РЕЖИМ", text)
        self.assertNotIn("ПРАВИЛА ИСПОЛНИТЕЛЕЙ", text)

    def test_lanes_two_models_rules_and_extra(self) -> None:
        (self.root / "rules.md").write_text("git add только по именам\n", encoding="utf-8")
        self.make(mode="дорожки, внешний оркестратор", models="2", rules="rules.md")
        text = sprint_prompt.build(self.root, "tester", "sprint/T2.md", extra="только API")
        self.assertIn("=== РЕЖИМ: Дорожки", text)
        self.assertIn("=== РЕЖИМ: Внешний оркестратор", text)
        self.assertIn("=== РЕЖИМ: Две модели вместо трёх", text)
        self.assertIn("=== ПРАВИЛА ИСПОЛНИТЕЛЕЙ (rules.md) ===\ngit add только по именам", text)
        self.assertTrue(text.rstrip().endswith("только API"))
        self.assertLess(text.index("ПРАВИЛА ИСПОЛНИТЕЛЕЙ"), text.index("=== КАРТОЧКА"))

    def test_header_hint_in_parentheses_is_ignored(self) -> None:
        self.make(mode="последовательный   (не последовательный — см. `modes.md`)", models="3", rules="нет")
        self.assertNotIn("=== РЕЖИМ", sprint_prompt.build(self.root, "junior", "sprint/T2.md"))

    def test_errors(self) -> None:
        with self.assertRaises(sprint_prompt.PromptError):
            sprint_prompt.build(self.root, "nobody", "sprint/T2.md")
        with self.assertRaises(sprint_prompt.PromptError):
            sprint_prompt.build(self.root, "junior", "sprint/T9.md")
        self.make(mode="последовательный", models="3", rules="missing.md")
        with self.assertRaises(sprint_prompt.PromptError):
            sprint_prompt.build(self.root, "junior", "sprint/T2.md")

    def test_cli_writes_file(self) -> None:
        out = self.root / "prompt.txt"
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = sprint_prompt.main(["--root", str(self.root), "reviewer", "sprint/T2.md", "--out", str(out)])
        self.assertEqual(code, 0)
        self.assertIn("# Роль: средняя", out.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
