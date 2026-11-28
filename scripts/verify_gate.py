#!/usr/bin/env python
"""Zero-token deterministic verification gate & diff extractor (Python 3.10+ stdlib).

Auto-detects Java (Gradle/Maven wrappers), Go, Python, Node/TS, Rust, and Make
projects, runs build/lint/tests, strips noisy boilerplate and verbose Java
stacktrace frames, and extracts compact git diffs for the Reviewer.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

NOISE_LINE_PATTERNS = [
    re.compile(r"^\s*\[INFO\]\s+(Downloading|Downloaded|Building|---|\s*$)"),
    re.compile(r"^\s*> Task :.*(UP-TO-DATE|NO-SOURCE|FROM-CACHE)\s*$"),
    re.compile(r"^\s*at\s+(org\.junit\.|jdk\.internal\.|java\.base/jdk\.internal\.|sun\.reflect\.|org\.springframework\.cglib\.|org\.apache\.maven\.surefire\.|worker\.org\.gradle\.)"),
    re.compile(r"^\s*\.\.\.\s+\d+\s+more\s*$"),
    re.compile(r"^\s*Progress \(\d+\):"),
]

SIGNAL_PATTERNS = [
    re.compile(r"(FAIL|FAILED|ERROR|Exception|AssertionError|Caused by:|Traceback|panic:|--- FAIL:|cannot find symbol|undefined:|syntax error|TS\d{4}:|error\[E\d+\])", re.IGNORECASE),
    re.compile(r"^\s*at\s+"),
    re.compile(r"^\s*[>^~]+"),
    re.compile(r"Expected:|Actual:|expected:|got:|want:"),
]


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def compress_error_output(raw: str, max_lines: int = 60, max_chars: int = 6000) -> str:
    cleaned = strip_ansi(raw).replace("\r\n", "\n").replace("\r", "\n")
    raw_lines = [ln.rstrip() for ln in cleaned.splitlines()]

    filtered: list[str] = []
    skipped_frames = 0
    for ln in raw_lines:
        if any(p.search(ln) for p in NOISE_LINE_PATTERNS):
            if ln.lstrip().startswith("at "):
                skipped_frames += 1
            continue
        if skipped_frames > 0:
            filtered.append(f"    ... ({skipped_frames} framework stack frames omitted)")
            skipped_frames = 0
        if ln.strip():
            filtered.append(ln)

    if skipped_frames > 0:
        filtered.append(f"    ... ({skipped_frames} framework stack frames omitted)")

    if len(filtered) <= max_lines:
        selected = filtered
    else:
        # Prioritize signal lines + surrounding context, falling back to tail.
        signal_indices = {
            i for i, ln in enumerate(filtered) if any(p.search(ln) for p in SIGNAL_PATTERNS)
        }
        keep: set[int] = set()
        for idx in signal_indices:
            for offset in (-1, 0, 1, 2):
                j = idx + offset
                if 0 <= j < len(filtered):
                    keep.add(j)

        if keep:
            ordered = sorted(keep)
            if len(ordered) > max_lines:
                ordered = ordered[: max_lines // 2] + ordered[-(max_lines - max_lines // 2) :]
            selected = [filtered[i] for i in ordered]
        else:
            selected = filtered[-max_lines:]

        omitted = len(filtered) - len(selected)
        if omitted > 0:
            selected.append(f"... ({omitted} output lines compressed)")

    result = "\n".join(selected)
    if len(result) > max_chars:
        result = result[: max_chars - 40] + "\n... (output truncated to char budget)"
    return result


def detect_verify_commands(root: Path) -> tuple[str, list[str]]:
    is_win = os.name == "nt"

    # 1. Java Gradle (prefer project wrapper)
    if (root / "build.gradle").exists() or (root / "build.gradle.kts").exists():
        if is_win and (root / "gradlew.bat").exists():
            return "java-gradle", ["gradlew.bat test --console=plain"]
        if not is_win and (root / "gradlew").exists():
            return "java-gradle", ["./gradlew test --console=plain"]
        if shutil.which("gradle"):
            return "java-gradle", ["gradle test --console=plain"]
        return "java-gradle", []

    # 2. Java Maven (prefer project wrapper)
    if (root / "pom.xml").exists():
        if is_win and (root / "mvnw.cmd").exists():
            return "java-maven", ["mvnw.cmd test -B -q"]
        if not is_win and (root / "mvnw").exists():
            return "java-maven", ["./mvnw test -B -q"]
        if shutil.which("mvn"):
            return "java-maven", ["mvn test -B -q"]
        return "java-maven", []

    # 3. Go
    if (root / "go.mod").exists():
        if shutil.which("go"):
            return "go", ["go vet ./...", "go test ./..."]
        return "go", []

    # 4. Rust
    if (root / "Cargo.toml").exists():
        if shutil.which("cargo"):
            return "rust", ["cargo test --quiet"]
        return "rust", []

    # 5. Node / TypeScript
    pkg_json = root / "package.json"
    if pkg_json.exists():
        try:
            data = json.loads(pkg_json.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = {}
        scripts = data.get("scripts", {}) if isinstance(data, dict) else {}
        if (root / "pnpm-lock.yaml").exists() and shutil.which("pnpm"):
            runner = "pnpm run"
        elif (root / "yarn.lock").exists() and shutil.which("yarn"):
            runner = "yarn"
        else:
            runner = "npm run"

        cmds: list[str] = []
        for key in ("typecheck", "lint", "test"):
            if key in scripts and "no test specified" not in str(scripts[key]):
                cmds.append(f"{runner} {key}")
        return "node", cmds

    # 6. Python
    if (
        (root / "pyproject.toml").exists()
        or (root / "pytest.ini").exists()
        or (root / "setup.py").exists()
        or (root / "tests").is_dir()
    ):
        cmds = []
        if shutil.which("ruff"):
            cmds.append("ruff check .")
        # Check if pytest is importable by current python
        py = sys.executable or "python"
        has_pytest = subprocess.run(
            [py, "-c", "import pytest"], capture_output=True
        ).returncode == 0
        if has_pytest:
            cmds.append(f'"{py}" -m pytest -q')
        elif (root / "tests").is_dir():
            cmds.append(f'"{py}" -m unittest discover -s tests')
        return "python", cmds

    # 7. Makefile fallback
    makefile = root / "Makefile"
    if makefile.exists() and shutil.which("make"):
        try:
            if re.search(r"^test\s*:", makefile.read_text(encoding="utf-8", errors="replace"), re.M):
                return "make", ["make test"]
        except OSError:
            pass

    return "unknown", []


def collect_git_info(root: Path, with_diff: bool = False, max_diff_lines: int = 250) -> dict:
    info = {
        "is_git": False,
        "changed_files_count": 0,
        "changed_lines_count": 0,
        "changed_files": [],
        "diff_stat": "",
        "diff": "",
    }
    if not (root / ".git").exists() or not shutil.which("git"):
        return info

    info["is_git"] = True
    try:
        stat = subprocess.run(
            ["git", "-C", str(root), "diff", "--stat"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15
        )
        numstat = subprocess.run(
            ["git", "-C", str(root), "diff", "--numstat"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15
        )
        status = subprocess.run(
            ["git", "-C", str(root), "status", "--short"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15
        )

        files: list[str] = []
        total_lines = 0
        for ln in numstat.stdout.splitlines():
            parts = ln.split("\t")
            if len(parts) == 3:
                add = int(parts[0]) if parts[0].isdigit() else 0
                rem = int(parts[1]) if parts[1].isdigit() else 0
                total_lines += add + rem
                files.append(parts[2])

        untracked = [
            ln[3:].strip()
            for ln in status.stdout.splitlines()
            if ln.startswith("?? ")
        ]
        for u in untracked:
            if u not in files:
                files.append(u)
                u_path = root / u
                if u_path.is_file():
                    try:
                        with u_path.open("rb") as fh:
                            total_lines += sum(1 for _ in fh)
                    except OSError:
                        pass

        info["changed_files"] = files
        info["changed_files_count"] = len(files)
        info["changed_lines_count"] = total_lines
        stat_text = stat.stdout.strip()
        if untracked:
            stat_text = (stat_text + "\n" if stat_text else "") + "Untracked: " + ", ".join(untracked[:10])
        info["diff_stat"] = stat_text

        if with_diff:
            diff_proc = subprocess.run(
                ["git", "-C", str(root), "diff", "--unified=3"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15
            )
            diff_lines = diff_proc.stdout.splitlines()
            if len(diff_lines) > max_diff_lines:
                omitted = len(diff_lines) - max_diff_lines
                info["diff"] = "\n".join(diff_lines[:max_diff_lines]) + f"\n... ({omitted} diff lines truncated)"
            else:
                info["diff"] = diff_proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return info


def run_verify(
    root: Path,
    explicit_cmd: str | None = None,
    timeout: int = 300,
    max_error_lines: int = 60,
    max_chars: int = 6000,
    with_diff: bool = False,
    max_diff_lines: int = 250,
    check_inline_limit: bool = False,
    inline_max_lines: int = 20,
    inline_max_files: int = 2,
) -> dict:
    started = time.monotonic()

    if explicit_cmd and explicit_cmd.strip().lower() != "auto":
        stack = "custom"
        cmds = [explicit_cmd]
    else:
        stack, cmds = detect_verify_commands(root)

    step_results: list[dict] = []
    overall_status = "PASS"

    if not cmds:
        overall_status = "NO_VERIFY_CMD"
    else:
        for cmd in cmds:
            t0 = time.monotonic()
            try:
                proc = subprocess.run(
                    cmd,
                    cwd=str(root),
                    shell=True,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                )
                combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
                passed = proc.returncode == 0
                step_results.append({
                    "cmd": cmd,
                    "returncode": proc.returncode,
                    "status": "PASS" if passed else "FAIL",
                    "duration_sec": round(time.monotonic() - t0, 2),
                    "compressed_output": "" if passed else compress_error_output(combined, max_error_lines, max_chars),
                })
                if not passed:
                    overall_status = "FAIL"
                    break
            except subprocess.TimeoutExpired as exc:
                raw = ((exc.stdout or "") if isinstance(exc.stdout, str) else "") + "\n" + (
                    (exc.stderr or "") if isinstance(exc.stderr, str) else ""
                )
                step_results.append({
                    "cmd": cmd,
                    "returncode": 124,
                    "status": "FAIL",
                    "duration_sec": round(time.monotonic() - t0, 2),
                    "compressed_output": f"TIMEOUT after {timeout}s\n" + compress_error_output(raw, max_error_lines, max_chars),
                })
                overall_status = "FAIL"
                break

    git_info = collect_git_info(root, with_diff=with_diff, max_diff_lines=max_diff_lines)
    inline_check = None
    if check_inline_limit:
        inline_check = {
            "changed_files": git_info["changed_files_count"],
            "changed_lines": git_info["changed_lines_count"],
            "max_files": inline_max_files,
            "max_lines": inline_max_lines,
            "within_limit": (
                git_info["changed_files_count"] <= inline_max_files
                and git_info["changed_lines_count"] <= inline_max_lines
            ),
        }

    return {
        "status": overall_status,
        "stack": stack,
        "duration_sec": round(time.monotonic() - started, 2),
        "steps": step_results,
        "git": git_info,
        "inline_limit": inline_check,
    }


def format_report(res: dict) -> str:
    lines = [
        f"## Verify Gate: {res['status']} (stack={res['stack']}, {res['duration_sec']}s)",
    ]
    if res["status"] == "NO_VERIFY_CMD":
        lines.append("No build/test runner auto-detected (or tool not in PATH). Pass --cmd '<command>'.")
    for step in res["steps"]:
        lines.append(f"- `{step['cmd']}` -> **{step['status']}** ({step['duration_sec']}s)")
        if step["compressed_output"]:
            lines.append("```text")
            lines.append(step["compressed_output"])
            lines.append("```")

    git = res["git"]
    if git["is_git"] and git["diff_stat"]:
        lines.append("")
        lines.append(f"### Git Summary ({git['changed_files_count']} files, {git['changed_lines_count']} lines)")
        lines.append("```text")
        lines.append(git["diff_stat"])
        lines.append("```")
    if res["inline_limit"] is not None:
        il = res["inline_limit"]
        verdict = "OK" if il["within_limit"] else "EXCEEDED"
        lines.append(
            f"### Inline Fix Budget: **{verdict}** "
            f"({il['changed_files']}/{il['max_files']} files, {il['changed_lines']}/{il['max_lines']} lines)"
        )
    if git["diff"]:
        lines.append("")
        lines.append("### Git Diff (for Reviewer)")
        lines.append("```diff")
        lines.append(git["diff"])
        lines.append("```")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic zero-token verify gate and diff collector.")
    parser.add_argument("--root", default=".", help="Repository root directory")
    parser.add_argument("--cmd", default=None, help="Explicit verify command (overrides auto-detect)")
    parser.add_argument("--timeout", type=int, default=300, help="Timeout per command in seconds")
    parser.add_argument("--max-error-lines", type=int, default=60, help="Max compressed error lines on failure")
    parser.add_argument("--max-chars", type=int, default=6000, help="Max compressed error chars")
    parser.add_argument("--with-diff", action="store_true", help="Include capped git diff for Reviewer")
    parser.add_argument("--max-diff-lines", type=int, default=250, help="Max diff lines to include")
    parser.add_argument("--check-inline-limit", action="store_true", help="Check Reviewer inline-fix line/file limits")
    parser.add_argument("--inline-max-lines", type=int, default=20, help="Max lines for Reviewer inline fix")
    parser.add_argument("--inline-max-files", type=int, default=2, help="Max files for Reviewer inline fix")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.exists():
        print(f"Error: root path does not exist: {root}", file=sys.stderr)
        return 2

    res = run_verify(
        root=root,
        explicit_cmd=args.cmd,
        timeout=args.timeout,
        max_error_lines=args.max_error_lines,
        max_chars=args.max_chars,
        with_diff=args.with_diff,
        max_diff_lines=args.max_diff_lines,
        check_inline_limit=args.check_inline_limit,
        inline_max_lines=args.inline_max_lines,
        inline_max_files=args.inline_max_files,
    )

    if args.as_json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print(format_report(res))

    if res["status"] == "PASS":
        return 0
    if res["status"] == "NO_VERIFY_CMD":
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
