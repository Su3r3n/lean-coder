"""Тесты установщика. Все записи идут только во временные папки."""

from __future__ import annotations

import contextlib
import io
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import install  # noqa: E402

SKILLS = ("my-code", "my-sprint")
BASES = (Path(".claude") / "skills", Path(".gemini") / "config" / "skills")


def run(*args: str) -> int:
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return install.main(list(args))


class TempCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()


class SkillFiles(unittest.TestCase):
    def test_frontmatter(self) -> None:
        for name in SKILLS:
            text = (ROOT / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
            front = text.split("---")[1]
            self.assertIn(f"name: {name}\n", front)
            self.assertIn("disable-model-invocation: true", front)
            self.assertIn(f"/{name}", front)

    def test_referenced_shared_files_exist(self) -> None:
        """Каждый файл, на который ссылаются скиллы и роли, лежит в shared/."""
        shared = {p.name for p in (ROOT / "shared").iterdir() if p.suffix in (".md", ".py")}
        texts = [(ROOT / "skills" / n / "SKILL.md").read_text(encoding="utf-8") for n in SKILLS]
        texts += [(ROOT / "shared" / n).read_text(encoding="utf-8") for n in shared if n.endswith(".md")]
        pattern = r"(role-[a-z]+\.md|templates\.md|sprint-end\.md|modes\.md|map_check\.py|sprint_prompt\.py|sprint_status\.py)"
        for text in texts:
            for ref in re.findall(pattern, text):
                self.assertIn(ref, shared)


class Skills(TempCase):
    def test_install_update_uninstall(self) -> None:
        home = str(self.tmp)
        self.assertEqual(run("--home", home), 0)
        self.assertEqual(run("--home", home), 0)  # повторная установка
        for base in BASES:
            for name in SKILLS:
                self.assertTrue((self.tmp / base / name / "SKILL.md").is_file())
                for shared in [*(ROOT / "shared").glob("*.md"), *(ROOT / "shared").glob("*.py")]:
                    self.assertTrue((self.tmp / base / name / shared.name).is_file())
            self.assertEqual(sorted(p.name for p in (self.tmp / base).iterdir()), list(SKILLS))
        agent = self.tmp / ".claude" / "agents" / "my-worker.md"
        self.assertIn(install.AGENT_MARKER, agent.read_text(encoding="utf-8"))
        self.assertEqual(run("--home", home, "--uninstall"), 0)
        for base in BASES:
            self.assertEqual(list((self.tmp / base).iterdir()), [])
        self.assertFalse(agent.exists())

    def test_foreign_agent_is_kept(self) -> None:
        agent = self.tmp / ".claude" / "agents" / "my-worker.md"
        agent.parent.mkdir(parents=True)
        agent.write_text("чужой", encoding="utf-8")
        for extra in ((), ("--uninstall",)):
            self.assertEqual(run("--home", str(self.tmp), *extra), 1)
            self.assertEqual(agent.read_text(encoding="utf-8"), "чужой")
        self.assertFalse((self.tmp / BASES[0]).exists())

    def test_antigravity_only_skips_agents(self) -> None:
        self.assertEqual(run("--home", str(self.tmp), "--target", "antigravity"), 0)
        self.assertFalse((self.tmp / ".claude").exists())

    def test_dry_run_writes_nothing(self) -> None:
        self.assertEqual(run("--home", str(self.tmp), "--dry-run"), 0)
        self.assertEqual(list(self.tmp.iterdir()), [])

    def test_foreign_skill_is_kept_and_nothing_else_changes(self) -> None:
        foreign = self.tmp / BASES[1] / "my-sprint"
        foreign.mkdir(parents=True)
        (foreign / "SKILL.md").write_text("чужой", encoding="utf-8")
        for extra in ((), ("--uninstall",)):
            self.assertEqual(run("--home", str(self.tmp), *extra), 1)
            self.assertEqual((foreign / "SKILL.md").read_text(encoding="utf-8"), "чужой")
        self.assertFalse((self.tmp / BASES[0]).exists())

    def test_refuses_to_overwrite_own_sources(self) -> None:
        """Репозиторий склонирован прямо в целевую папку скилла."""
        clone = self.tmp / BASES[0] / "my-code"
        shutil.copytree(ROOT, clone, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        for extra in ((), ("--uninstall",)):
            proc = subprocess.run(
                [sys.executable, str(clone / "install.py"), "--home", str(self.tmp), *extra],
                capture_output=True,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertTrue((clone / "install.py").is_file())
            self.assertTrue((clone / "skills" / "my-code" / "SKILL.md").is_file())


class Init(TempCase):
    def test_new_project_and_idempotency(self) -> None:
        self.assertEqual(run("--init", str(self.tmp)), 0)
        first = (self.tmp / "AGENTS.md").read_bytes()
        self.assertEqual((self.tmp / "CLAUDE.md").read_text(encoding="utf-8"), "@AGENTS.md\n")
        self.assertEqual(run("--init", str(self.tmp)), 0)
        self.assertEqual((self.tmp / "AGENTS.md").read_bytes(), first)
        self.assertEqual((self.tmp / "CLAUDE.md").read_text(encoding="utf-8"), "@AGENTS.md\n")

    def test_hides_local_files_from_git(self) -> None:
        subprocess.run(["git", "init", "-q", str(self.tmp)], check=True)
        exclude = self.tmp / ".git" / "info" / "exclude"
        for _ in range(2):  # повторный запуск ничего не дублирует
            self.assertEqual(run("--init", str(self.tmp)), 0)
        lines = exclude.read_text(encoding="utf-8").splitlines()
        self.assertEqual(lines.count("/HANDOFF.md"), 1)
        self.assertEqual(lines.count("/todo.md"), 1)
        (self.tmp / "HANDOFF.md").write_text("x", encoding="utf-8")
        status = subprocess.run(
            ["git", "-C", str(self.tmp), "status", "--porcelain"], capture_output=True, text=True
        ).stdout
        self.assertNotIn("HANDOFF.md", status)

    def test_keeps_user_text_and_crlf(self) -> None:
        (self.tmp / "AGENTS.md").write_bytes("# Мои правила\r\nстрока\r\n".encode())
        (self.tmp / "CLAUDE.md").write_bytes(b"notes")
        self.assertEqual(run("--init", str(self.tmp)), 0)
        agents = (self.tmp / "AGENTS.md").read_bytes()
        self.assertTrue(agents.startswith("# Мои правила\r\nстрока\r\n".encode()))
        self.assertNotIn(b"\n", agents.replace(b"\r\n", b""))
        self.assertEqual((self.tmp / "CLAUDE.md").read_bytes(), b"notes\n\n@AGENTS.md\n")

    def test_updates_only_own_block(self) -> None:
        text = f"до\n{install.BLOCK_START}\nстарое\n{install.BLOCK_END}\nпосле\n"
        (self.tmp / "AGENTS.md").write_text(text, encoding="utf-8")
        self.assertEqual(run("--init", str(self.tmp)), 0)
        result = (self.tmp / "AGENTS.md").read_text(encoding="utf-8")
        self.assertNotIn("старое", result)
        self.assertTrue(result.startswith("до\n"))
        self.assertTrue(result.endswith("\nпосле\n"))

    def test_broken_markers_or_encoding_change_nothing(self) -> None:
        for content in (f"{install.BLOCK_START}\nобрыв\n".encode(), "привет".encode("cp1251")):
            (self.tmp / "AGENTS.md").write_bytes(content)
            self.assertEqual(run("--init", str(self.tmp)), 1)
            self.assertEqual((self.tmp / "AGENTS.md").read_bytes(), content)
            self.assertFalse((self.tmp / "CLAUDE.md").exists())


if __name__ == "__main__":
    unittest.main()
