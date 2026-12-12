"""Тесты скрипта сверки карты. Каждый тест собирает маленький git-репозиторий во временной папке."""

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

GOOD_MAP = """# Карта проекта

## Модули
- `app/rooms.py` — комнаты
  - `create_room`, `list_rooms`

## Связи
```mermaid
flowchart LR
  rooms --> db
```

## Что есть
- комнаты: создание и список
"""

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
}


class Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.path), *args], check=True, capture_output=True, text=True,
            env=GIT_ENV,
        ).stdout

    def write(self, rel: str, text: str) -> None:
        file = self.path / rel
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD").strip()


class MapCheckCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Repo(Path(tmp.name).resolve())
        self.repo.write("PROJECT_MAP.md", GOOD_MAP)
        self.repo.write("app/rooms.py", "def create_room():\n    pass\n\n\ndef list_rooms():\n    pass\n")
        self.repo.commit("init")
        self.repo.write("SPRINT.md", "# Спринт\n")
        self.base = self.repo.commit("План спринта")

    def check(self, **kwargs: str) -> map_check.Report:
        return map_check.check(self.repo.path, **kwargs)


class Files(MapCheckCase):
    def test_clean_sprint_has_no_problems(self) -> None:
        self.repo.write("app/rooms.py", "def create_room():\n    return 1\n\n\ndef list_rooms():\n    pass\n")
        self.repo.commit("T1")
        report = self.check()
        self.assertEqual(report.problems, 0, map_check.format_report(report))

    def test_new_file_and_symbols_missing_from_map(self) -> None:
        self.repo.write("app/bookings.py", "def create_booking():\n    pass\n\n\ndef _helper():\n    pass\n")
        self.repo.commit("T2")
        report = self.check()
        self.assertEqual(report.missing_files, ["app/bookings.py"])
        self.assertEqual(report.missing_symbols, {"app/bookings.py": ["create_booking"]})

    def test_folder_on_map_covers_its_files(self) -> None:
        self.repo.write("PROJECT_MAP.md", GOOD_MAP + "- `app/payments/` — платежи, `charge`\n")
        self.repo.write("app/payments/stripe.py", "def charge():\n    pass\n")
        self.repo.commit("T2")
        report = self.check()
        self.assertEqual(report.missing_files, [])
        self.assertEqual(report.missing_symbols, {})

    def test_deleted_file_still_on_map_is_stale(self) -> None:
        self.repo.git("rm", "-q", "app/rooms.py")
        self.repo.commit("удалили комнаты")
        report = self.check()
        self.assertEqual(len(report.stale), 1)
        self.assertIn("app/rooms.py", report.stale[0])

    def test_removed_symbol_still_on_map_is_stale(self) -> None:
        self.repo.write("app/rooms.py", "def create_room():\n    pass\n")
        self.repo.commit("убрали list_rooms")
        report = self.check()
        self.assertEqual(report.stale, ["list_rooms (имя удалено из app/rooms.py)"])

    def test_tests_configs_and_sprint_files_are_ignored(self) -> None:
        self.repo.write("tests/test_rooms.py", "def test_x():\n    pass\n")
        self.repo.write("app/rooms_test.go", "package app\nfunc TestX() {}\n")
        self.repo.write("frontend/vite.config.js", "export default {}\n")
        self.repo.write("frontend/src/api.test.js", "export const x = 1\n")
        self.repo.write("sprint/T1.md", "карточка\n")
        self.repo.commit("T1")
        self.assertEqual(self.check().problems, 0)

    def test_missing_sections_are_reported(self) -> None:
        self.repo.write("PROJECT_MAP.md", "# Карта\n\n## Модули\n- `app/rooms.py` create_room list_rooms\n")
        self.repo.commit("T1")
        self.assertEqual(self.check().missing_sections, ["Связи", "Что есть"])


class Languages(MapCheckCase):
    def test_go_exported_names(self) -> None:
        self.repo.write(
            "svc/orders.go",
            'package svc\n\nimport (\n\t"fmt"\n\t"github.com/acme/app/db"\n)\n\n'
            "type Order struct{}\n\nfunc (o *Order) Total() int { return 0 }\n\n"
            "func NewOrder() *Order { fmt.Println(db.X); return nil }\n\nfunc helper() {}\n",
        )
        self.repo.commit("T2")
        report = self.check()
        self.assertEqual(report.missing_symbols["svc/orders.go"], ["NewOrder", "Order", "Total"])
        self.assertEqual(report.imports["svc/orders.go"], ["github.com/acme/app/db"])

    def test_typescript_exports_and_relative_imports(self) -> None:
        self.repo.write(
            "web/src/api.ts",
            "import { x } from './util'\nimport React from 'react'\n"
            "export async function request() {}\nexport const api = {}\n"
            "export interface Room {}\nconst hidden = 1\n",
        )
        self.repo.commit("T3")
        report = self.check()
        self.assertEqual(report.missing_symbols["web/src/api.ts"], ["Room", "api", "request"])
        self.assertEqual(report.imports["web/src/api.ts"], ["./util"])

    def test_new_routes_and_router_prefix(self) -> None:
        self.repo.write(
            "app/bookings.py",
            'from fastapi import APIRouter\nfrom app import rooms\n\n'
            'router = APIRouter(prefix="/api/bookings")\n\n\n'
            '@router.delete("/{booking_id}")\ndef delete_booking():\n    pass\n',
        )
        self.repo.commit("T4")
        report = self.check()
        self.assertEqual(report.missing_routes, ["/api/bookings", "/{booking_id}"])
        self.assertEqual(report.imports["app/bookings.py"], ["app", "fastapi"])
        # обработчик маршрута на карте описывается маршрутом, а не именем функции
        self.assertNotIn("app/bookings.py", report.missing_symbols)

    def test_route_params_compared_without_names(self) -> None:
        self.repo.write("PROJECT_MAP.md", GOOD_MAP + "- `app/bookings.py`: DELETE /api/bookings/{id}\n")
        self.repo.write(
            "app/bookings.py",
            'router = APIRouter(prefix="/api/bookings")\n\n\n'
            '@router.delete("/{booking_id}")\ndef delete_booking():\n    pass\n',
        )
        self.repo.commit("T4")
        self.assertEqual(self.check().missing_routes, [])

    def test_component_named_like_its_file_is_covered_by_the_file(self) -> None:
        self.repo.write("PROJECT_MAP.md", GOOD_MAP + "- `web/src/App.jsx` — интерфейс\n")
        self.repo.write("web/src/App.jsx", "export default function App() { return null }\n")
        self.repo.commit("T6")
        self.assertEqual(self.check().missing_symbols, {})


class Base(MapCheckCase):
    def test_base_is_the_commit_that_added_sprint_md(self) -> None:
        self.assertEqual(map_check.sprint_base(self.repo.path), self.base)

    def test_changes_before_the_sprint_are_not_counted(self) -> None:
        # app/rooms.py появился до плана спринта: в сверку не попадает, даже если его нет на карте.
        self.repo.write("PROJECT_MAP.md", "# Карта\n\n## Связи\n\n## Что есть\n")
        self.repo.commit("T1: карта")
        self.assertEqual(self.check().missing_files, [])

    def test_empty_base_treats_whole_project_as_new(self) -> None:
        self.repo.write("PROJECT_MAP.md", "# Карта\n\n## Связи\n\n## Что есть\n")
        self.repo.commit("карта без модулей")
        report = self.check(base="empty")
        self.assertEqual(report.base, "empty")
        self.assertEqual(report.missing_files, ["app/rooms.py"])

    def test_explicit_base(self) -> None:
        report = self.check(base="HEAD~1")
        self.assertEqual(report.base, "HEAD~1")


class Cli(MapCheckCase):
    def run_main(self, *args: str) -> tuple[int, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = map_check.main(["--root", str(self.repo.path), *args])
        return code, out.getvalue()

    def test_exit_codes(self) -> None:
        self.assertEqual(self.run_main()[0], 0)
        self.repo.write("app/new.py", "def thing():\n    pass\n")
        self.repo.commit("T1")
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("app/new.py", out)
        self.assertEqual(self.run_main("--map", "NOPE.md")[0], 2)


if __name__ == "__main__":
    unittest.main()
