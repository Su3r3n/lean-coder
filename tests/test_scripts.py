#!/usr/bin/env python
"""Unit and integration tests for the lean-coder skill package."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT))

import cli_bridge  # noqa: E402
import install  # noqa: E402
import repo_map  # noqa: E402
import tracker  # noqa: E402
import verify_gate  # noqa: E402


class TestSkillMetadata(unittest.TestCase):
    def test_skill_frontmatter_and_links(self) -> None:
        skill_md = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(skill_md.startswith("---\n"))
        m = re.match(r"^---\n(.*?)\n---", skill_md, re.S)
        self.assertIsNotNone(m)
        fm = m.group(1)
        self.assertIn("name: lean-coder", fm)
        self.assertIn("description:", fm)

        # Ensure every relative markdown link exists on disk
        for link in re.findall(r"\]\(\./([^)]+)\)", skill_md):
            target = ROOT / link
            self.assertTrue(target.exists(), f"Broken link in SKILL.md: ./{link}")

    def test_routing_json_valid(self) -> None:
        data = json.loads((ROOT / "references" / "routing.json").read_text(encoding="utf-8"))
        self.assertIn("default_profile", data)
        self.assertIn(data["default_profile"], data["profiles"])
        for profile_name in ("antigravity-native", "claude-native", "hybrid-claude-lead", "hybrid-gemini-lead"):
            self.assertIn(profile_name, data["profiles"])
            prof = data["profiles"][profile_name]
            for role in ("orchestrator", "coder", "coder_escalation", "reviewer"):
                self.assertIn(role, prof)


class TestRepoMap(unittest.TestCase):
    def test_java_go_python_ts_extraction_and_ignores(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            # Java file
            java_file = tmp / "src" / "main" / "java" / "AuthController.java"
            java_file.parent.mkdir(parents=True)
            java_file.write_text(
                "package com.example.auth;\n\n"
                "@RestController\n"
                "public class AuthController {\n"
                "    public ResponseEntity<String> login(String user) {\n"
                "        if (user == null) { return null; }\n"
                "        return null;\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            # Go file
            go_file = tmp / "internal" / "order" / "service.go"
            go_file.parent.mkdir(parents=True)
            go_file.write_text(
                "package order\n\n"
                "type OrderService struct {\n"
                "    repo Repo\n"
                "}\n\n"
                "func NewOrderService(r Repo) *OrderService { return nil }\n"
                "func (s *OrderService) CreateOrder(id string) error { return nil }\n"
                "func helper() {}\n",
                encoding="utf-8",
            )
            # Python file
            py_file = tmp / "tools" / "calc.py"
            py_file.parent.mkdir(parents=True)
            py_file.write_text(
                "class PricingEngine:\n"
                "    def compute(self, x):\n"
                "        return x * 2\n\n"
                "def normalize(v):\n"
                "    return v\n",
                encoding="utf-8",
            )
            # Ignored build output
            ignored = tmp / "target" / "Generated.java"
            ignored.parent.mkdir(parents=True)
            ignored.write_text("public class Generated {}\n", encoding="utf-8")

            res = repo_map.build_repo_map(tmp, max_chars=5000)
            rendered = res["rendered"]
            self.assertEqual(res["total_files"], 3)
            self.assertNotIn("Generated.java", rendered)
            self.assertIn("@RestController class AuthController", rendered)
            self.assertIn("public ResponseEntity<String> login(String user)", rendered)
            self.assertIn("type OrderService struct", rendered)
            self.assertIn("func (s *OrderService) CreateOrder(id string) error", rendered)
            self.assertNotIn("func helper", rendered)
            self.assertIn("class PricingEngine [compute()]", rendered)
            self.assertGreater(res["estimated_tokens"], 10)

    def test_char_budget_truncation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            for i in range(25):
                (tmp / f"mod_{i:02d}.py").write_text(
                    f"def func_{i}(a, b, c):\n    return a + b + c\n", encoding="utf-8"
                )
            res = repo_map.build_repo_map(tmp, max_chars=450)
            self.assertTrue(res["truncated"])
            self.assertLess(res["shown_files"], 25)


class TestVerifyGate(unittest.TestCase):
    def test_compress_java_stacktrace_noise(self) -> None:
        raw = "\n".join([
            "\x1b[32m[INFO] Downloading from central: https://repo.maven.apache.org/foo\x1b[0m",
            "> Task :compileJava UP-TO-DATE",
            "java.lang.AssertionError: expected:<401> but was:<200>",
            "    at com.example.auth.AuthServiceTest.testExpired(AuthServiceTest.java:42)",
            "    at org.junit.jupiter.engine.execution.ExecutableInvoker.invoke(ExecutableInvoker.java:98)",
            "    at jdk.internal.reflect.NativeMethodAccessorImpl.invoke0(Native Method)",
            "    at org.apache.maven.surefire.junitplatform.JUnitPlatformProvider.invoke(JUnitPlatformProvider.java:142)",
            "    at com.example.auth.AuthService.verify(AuthService.java:19)",
        ])
        compressed = verify_gate.compress_error_output(raw, max_lines=30)
        self.assertNotIn("Downloading from central", compressed)
        self.assertNotIn("UP-TO-DATE", compressed)
        self.assertNotIn("org.junit.jupiter", compressed)
        self.assertIn("AssertionError: expected:<401>", compressed)
        self.assertIn("AuthServiceTest.java:42", compressed)
        self.assertIn("framework stack frames omitted", compressed)

    def test_detect_java_wrappers_and_go(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "build.gradle").write_text("", encoding="utf-8")
            wrapper = "gradlew.bat" if os.name == "nt" else "gradlew"
            (tmp / wrapper).write_text("", encoding="utf-8")
            stack, cmds = verify_gate.detect_verify_commands(tmp)
            self.assertEqual(stack, "java-gradle")
            self.assertTrue(cmds and "gradlew" in cmds[0])

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "pom.xml").write_text("<project/>", encoding="utf-8")
            wrapper = "mvnw.cmd" if os.name == "nt" else "mvnw"
            (tmp / wrapper).write_text("", encoding="utf-8")
            stack, cmds = verify_gate.detect_verify_commands(tmp)
            self.assertEqual(stack, "java-maven")
            self.assertTrue(cmds and "mvnw" in cmds[0])

    def test_explicit_pass_fail_and_git_inline_limit(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            subprocess.run(["git", "init"], cwd=tmp, capture_output=True, stdin=subprocess.DEVNULL, timeout=15, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp, stdin=subprocess.DEVNULL, timeout=15, check=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp, stdin=subprocess.DEVNULL, timeout=15, check=True)

            sample = tmp / "app.py"
            sample.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
            subprocess.run(["git", "add", "app.py"], cwd=tmp, stdin=subprocess.DEVNULL, timeout=15, check=True)
            subprocess.run(
                ["git", "-c", "commit.gpgsign=false", "commit", "--no-verify", "-m", "init"],
                cwd=tmp, capture_output=True, stdin=subprocess.DEVNULL, timeout=15, check=True,
            )

            # Small inline edit (2 lines, 1 file)
            sample.write_text("def add(a, b):\n    return int(a) + int(b)\n", encoding="utf-8")

            py = sys.executable
            pass_res = verify_gate.run_verify(
                tmp,
                explicit_cmd=f'"{py}" -c "import app; assert app.add(2, 3) == 5"',
                with_diff=True,
                check_inline_limit=True,
            )
            self.assertEqual(pass_res["status"], "PASS")
            self.assertTrue(pass_res["inline_limit"]["within_limit"])
            self.assertIn("return int(a) + int(b)", pass_res["git"]["diff"])

            fail_res = verify_gate.run_verify(
                tmp,
                explicit_cmd=f'"{py}" -c "raise AssertionError(\'boom\')"',
            )
            self.assertEqual(fail_res["status"], "FAIL")
            self.assertIn("AssertionError: boom", fail_res["steps"][0]["compressed_output"])

            # Exceed inline limit (>20 lines)
            sample.write_text("\n".join(f"x_{i} = {i}" for i in range(30)) + "\n", encoding="utf-8")
            exceed_res = verify_gate.run_verify(
                tmp,
                explicit_cmd=f'"{py}" -c "print(1)"',
                check_inline_limit=True,
                inline_max_lines=20,
            )
            self.assertFalse(exceed_res["inline_limit"]["within_limit"])


class TestTracker(unittest.TestCase):
    def test_full_run_lifecycle_and_report(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            packet = tmp / "T-01.yaml"
            packet.write_text("task_id: T-01\ngoal: Add JWT expiry check\n", encoding="utf-8")

            meta = tracker.init_run(tmp, goal="JWT expiration", profile="hybrid-claude-lead", run_id="run-test-1")
            rid = meta["run_id"]
            tracker.append_event(tmp, rid, "T-01", "orchestrator", "opus", "pass", payload_file=str(packet))
            tracker.append_event(
                tmp, rid, "T-01", "coder", "gemini-2.5-flash", "pass",
                backend="gemini-cli", attempt=1, input_tokens=1200, output_tokens=350, cached_tokens=400,
                duration_sec=3.5, diff_lines=18,
            )
            tracker.append_event(tmp, rid, "T-01", "verify_gate", "local", "fail", attempt=1)
            tracker.append_event(
                tmp, rid, "T-01", "coder", "gemini-2.5-flash", "pass",
                backend="gemini-cli", attempt=2, input_tokens=900, output_tokens=150, duration_sec=2.1, diff_lines=20,
            )
            tracker.append_event(tmp, rid, "T-01", "verify_gate", "local", "pass", attempt=2, diff_lines=20)
            tracker.append_event(tmp, rid, "T-01", "reviewer", "opus", "fixed_and_approved", diff_lines=22)

            data, md = tracker.build_report(tmp, run_id=rid)
            self.assertEqual(data["total_tasks"], 1)
            self.assertEqual(data["self_heal_saves"], 1)
            self.assertEqual(data["reviewer_inline_fix_saves"], 1)
            self.assertEqual(data["tokens"]["exact_input"], 2100)
            self.assertEqual(data["tokens"]["exact_output"], 500)
            self.assertEqual(data["tokens"]["cached"], 400)
            self.assertGreater(data["tokens"]["estimated_payload"], 0)
            self.assertIn("Lean Coder Run Report", md)
            self.assertIn("1 Reviewer inline fixes", md)


class TestCliBridge(unittest.TestCase):
    def test_parse_claude_and_gemini_json_and_fallback(self) -> None:
        claude_raw = json.dumps({
            "result": "task_id: T-01\nstatus: DONE\n",
            "usage": {"input_tokens": 500, "output_tokens": 120, "cache_read_input_tokens": 300},
            "total_cost_usd": 0.0025,
        })
        c = cli_bridge.parse_cli_output("claude", claude_raw, "prompt")
        self.assertEqual(c["token_mode"], "exact")
        self.assertEqual(c["input_tokens"], 500)
        self.assertEqual(c["cached_tokens"], 300)
        self.assertAlmostEqual(c["cost_usd"], 0.0025)

        gemini_raw = "Some CLI notice\n" + json.dumps({
            "response": "task_id: T-02\nstatus: DONE\n",
            "stats": {"models": {"gemini-2.5-flash": {"tokens": {"prompt": 800, "candidates": 200, "cached": 100}}}},
        })
        g = cli_bridge.parse_cli_output("gemini", gemini_raw, "prompt")
        self.assertEqual(g["token_mode"], "exact")
        self.assertEqual(g["input_tokens"], 800)
        self.assertEqual(g["output_tokens"], 200)
        self.assertEqual(g["cached_tokens"], 100)

        plain = cli_bridge.parse_cli_output("gemini", "plain text response", "hello world")
        self.assertEqual(plain["token_mode"], "estimated")
        self.assertIsNone(plain["input_tokens"])

    def test_dry_run_and_check(self) -> None:
        env = cli_bridge.check_environment()
        self.assertIn("python", env["tools"])
        dry = cli_bridge.run_bridge("gemini", "task_id: T-01\ngoal: demo", ROOT, model="gemini-2.5-flash", dry_run=True)
        self.assertEqual(dry["status"], "DRY_RUN")
        self.assertGreater(dry["estimated_prompt_tokens"], 20)


class TestInstaller(unittest.TestCase):
    def test_install_and_uninstall_isolated_home_and_project(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td) / "home"
            fake_proj = Path(td) / "proj"
            fake_home.mkdir()
            fake_proj.mkdir()

            rc = install.main(["--target", "all", "--home", str(fake_home)])
            self.assertEqual(rc, 0)
            agy_dir = fake_home / ".gemini" / "config" / "skills" / "lean-coder"
            claude_dir = fake_home / ".claude" / "skills" / "lean-coder"
            self.assertTrue((agy_dir / "SKILL.md").exists())
            self.assertTrue((agy_dir / "scripts" / "repo_map.py").exists())
            self.assertFalse((agy_dir / "tests").exists())
            self.assertTrue((claude_dir / "SKILL.md").exists())
            self.assertTrue((claude_dir / "references" / "routing.json").exists())

            rc_un = install.main(["--target", "all", "--home", str(fake_home), "--uninstall"])
            self.assertEqual(rc_un, 0)
            self.assertFalse(agy_dir.exists())
            self.assertFalse(claude_dir.exists())

            rc_proj = install.main(["--target", "all", "--project", str(fake_proj)])
            self.assertEqual(rc_proj, 0)
            self.assertTrue((fake_proj / ".agents" / "skills" / "lean-coder" / "SKILL.md").exists())
            self.assertTrue((fake_proj / ".claude" / "skills" / "lean-coder" / "SKILL.md").exists())


if __name__ == "__main__":
    unittest.main()
