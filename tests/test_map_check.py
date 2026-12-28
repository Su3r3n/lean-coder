"""Тесты карты: генерация раздела Generated и проверка Meaning. Каждый тест собирает git-репозиторий."""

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

import map_check  # noqa: E402

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
}

MAP = """# Карта проекта

## Что есть
- брони без пересечений

## Meaning
- `app/` — зачем: бизнес-логика броней; инварианты: брони комнаты не пересекаются
- `app/db/` — зачем: доступ к SQLite; инварианты: соединение одно на запрос
"""


class Repo(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git("init", "-q", "-b", "main")
        self.write("PROJECT_MAP.md", MAP)
        self.write("app/db/conn.py", "def connect():\n    pass\n")
        self.write(
            "app/bookings.py",
            "from app.db.conn import connect\n\n\ndef create_booking():\n    connect()\n\n\ndef _helper():\n    pass\n",
        )
        self.commit()

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), *args], check=True, capture_output=True, text=True,
            env=GIT_ENV,
        ).stdout

    def write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x")

    def map_text(self) -> str:
        return (self.root / "PROJECT_MAP.md").read_text(encoding="utf-8")


class Generate(Repo):
    def test_modules_symbols_and_edges(self) -> None:
        text, modules, edges = map_check.generate(self.root)
        self.assertEqual(modules, ["app/", "app/db/"])
        self.assertIn("- `app/` — bookings.py: create_booking", text)
        self.assertNotIn("_helper", text)
        self.assertEqual(edges, ["app/bookings.py → app/db/conn.py"])  # маленький проект — по файлам
        self.assertIn("### Связи (по файлам)", text)

    def test_large_project_graph_by_folders(self) -> None:
        old = map_check.FILE_GRAPH_LIMIT
        map_check.FILE_GRAPH_LIMIT = 1
        self.addCleanup(setattr, map_check, "FILE_GRAPH_LIMIT", old)
        text, _, edges = map_check.generate(self.root)
        self.assertEqual(edges, ["app/ → app/db/"])
        self.assertIn('m1["app/"] --> m2["app/db/"]', text)

    def test_tests_configs_and_hidden_dirs_are_not_modules(self) -> None:
        self.write("tests/test_x.py", "def test_x():\n    pass\n")
        self.write("web/vite.config.js", "export default {}\n")
        self.write(".github/scripts/x.py", "def x():\n    pass\n")
        self.write("sprint/T1.md", "карточка\n")
        self.commit()
        self.assertEqual(map_check.generate(self.root)[1], ["app/", "app/db/"])

    def test_relative_python_import_and_routes(self) -> None:
        self.write(
            "app/api/routes.py",
            "from fastapi import APIRouter\nfrom ..bookings import create_booking\n\n"
            'router = APIRouter(prefix="/api/bookings")\n\n\n'
            '@router.delete("/{booking_id}")\ndef delete_booking():\n    pass\n',
        )
        self.commit()
        text, _, edges = map_check.generate(self.root)
        self.assertIn("app/api/routes.py → app/bookings.py", edges)
        self.assertIn("маршруты: /api/bookings, /{booking_id}", text)
        self.assertNotIn("delete_booking", text)  # обработчик маршрута описан маршрутом

    def test_typescript_relative_imports(self) -> None:
        self.write("web/src/api.ts", "export async function request() {}\n")
        self.write("web/src/ui/App.tsx", "import { request } from '../api'\nexport default function App() {}\n")
        self.commit()
        text, _, edges = map_check.generate(self.root)
        self.assertIn("web/src/ui/App.tsx → web/src/api.ts", edges)
        self.assertIn("App.tsx: App", text)

    def test_go_imports_through_go_mod(self) -> None:
        self.write("go.mod", "module acme.io/app\n\ngo 1.24\n")
        self.write("store/store.go", "package store\n\nfunc Open() {}\n")
        self.write(
            "svc/orders.go",
            'package svc\n\nimport (\n\t"fmt"\n\t"acme.io/app/store"\n)\n\n'
            "type Order struct{}\n\nfunc NewOrder() { fmt.Println(store.Open) }\n",
        )
        self.commit()
        text, _, edges = map_check.generate(self.root)
        self.assertIn("svc/orders.go → store/store.go", edges)
        self.assertIn("orders.go: NewOrder, Order", text)

    def test_long_lists_are_truncated(self) -> None:
        names = "".join(f"def f{i}():\n    pass\n\n\n" for i in range(9))
        self.write("app/many.py", names)
        self.commit()
        self.assertIn("…+3", map_check.generate(self.root)[0])


class Check(Repo):
    def run_main(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = map_check.main(["--root", str(self.root), *args])
        return code, out.getvalue()

    def test_write_adds_generated_then_map_is_clean_and_idempotent(self) -> None:
        report = map_check.check(self.root, write=True)
        self.assertTrue(report.written)
        self.assertEqual(report.problems, 0, map_check.format_report(report))
        self.assertIn("## Generated", self.map_text())
        self.assertIn(map_check.GENERATED_NOTE, self.map_text())
        first = self.map_text()
        again = map_check.check(self.root, write=True)
        self.assertFalse(again.generated_stale)
        self.assertEqual(self.map_text(), first)

    def test_check_without_write_reports_stale_generated(self) -> None:
        map_check.check(self.root, write=True)
        self.commit()
        self.write("app/pay/charge.py", "from app.db.conn import connect\n\n\ndef charge():\n    pass\n")
        self.commit()
        report = map_check.check(self.root)
        self.assertTrue(report.generated_stale)
        self.assertEqual(report.added_modules, ["app/pay/"])
        self.assertEqual(report.added_edges, ["app/pay/charge.py → app/db/conn.py"])
        self.assertEqual(report.meaning_missing, ["app/pay/"])
        self.assertEqual(report.problems, 2)  # устаревший Generated + модуль без Meaning

    def test_write_keeps_other_sections_and_replaces_only_generated(self) -> None:
        self.write("PROJECT_MAP.md", MAP + "\n## Generated\nстарое\n\n## Стек и команды\n- make check\n")
        self.commit()
        map_check.check(self.root, write=True)
        text = self.map_text()
        self.assertNotIn("старое", text)
        self.assertIn("## Стек и команды\n- make check", text)
        self.assertIn("## Meaning", text)

    def test_removed_module_is_stale_in_meaning(self) -> None:
        self.git("rm", "-q", "-r", "app/db")
        self.write("app/bookings.py", "def create_booking():\n    pass\n")
        self.commit()
        report = map_check.check(self.root, write=True)
        self.assertEqual(report.meaning_stale, ["app/db/"])
        self.assertEqual(report.removed_modules, [])  # Generated раньше не было

    def test_missing_sections(self) -> None:
        self.write("PROJECT_MAP.md", "# Карта\n")
        self.commit()
        report = map_check.check(self.root, write=True)
        self.assertEqual(report.missing_sections, ["Что есть", "Meaning"])

    def test_cli_exit_codes(self) -> None:
        self.assertEqual(self.run_main()[0], 1)  # Generated ещё нет
        code, out = self.run_main("--write")
        self.assertEqual(code, 0, out)
        self.assertIn("Новые связи", out)
        self.assertEqual(self.run_main()[0], 0)
        self.assertEqual(self.run_main("--map", "NOPE.md")[0], 2)


if __name__ == "__main__":
    unittest.main()
