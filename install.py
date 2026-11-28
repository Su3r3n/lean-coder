#!/usr/bin/env python
"""Cross-platform installer for the lean-coder skill (Antigravity + Claude Code).

Copies SKILL.md, README.md, references/, and scripts/ into Antigravity and/or
Claude Code global or project-local skill directories.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SKILL_NAME = "lean-coder"
PACKAGE_ROOT = Path(__file__).resolve().parent
INCLUDE_ITEMS = ["SKILL.md", "README.md", "references", "scripts"]
IGNORE_PATTERNS = shutil.ignore_patterns("__pycache__", "*.pyc", ".lean-coder", "*.tmp")


def resolve_targets(target: str, home: Path, project: Path | None) -> list[tuple[str, Path]]:
    destinations: list[tuple[str, Path]] = []
    if project is not None:
        if target in ("antigravity", "all"):
            destinations.append(("antigravity-project", project / ".agents" / "skills" / SKILL_NAME))
        if target in ("claude", "all"):
            destinations.append(("claude-project", project / ".claude" / "skills" / SKILL_NAME))
    else:
        if target in ("antigravity", "all"):
            destinations.append(("antigravity-global", home / ".gemini" / "config" / "skills" / SKILL_NAME))
        if target in ("claude", "all"):
            destinations.append(("claude-global", home / ".claude" / "skills" / SKILL_NAME))
    return destinations


def install_to(dest: Path, dry_run: bool = False) -> None:
    if dry_run:
        print(f"[DRY-RUN] Would install {SKILL_NAME} -> {dest}")
        return
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for item in INCLUDE_ITEMS:
        src = PACKAGE_ROOT / item
        dst = dest / item
        if src.is_dir():
            shutil.copytree(src, dst, ignore=IGNORE_PATTERNS)
        elif src.is_file():
            shutil.copy2(src, dst)
    print(f"[INSTALLED] {SKILL_NAME} -> {dest}")


def uninstall_from(dest: Path, dry_run: bool = False) -> None:
    if not dest.exists():
        print(f"[SKIP] Not installed: {dest}")
        return
    if dry_run:
        print(f"[DRY-RUN] Would remove {dest}")
        return
    shutil.rmtree(dest)
    print(f"[REMOVED] {dest}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install or uninstall lean-coder skill for Antigravity and Claude Code.")
    parser.add_argument("--target", choices=["antigravity", "claude", "all"], default="all")
    parser.add_argument("--project", default=None, help="Install into a specific project instead of global user config")
    parser.add_argument("--home", default=None, help="Override home directory (useful for testing)")
    parser.add_argument("--dry-run", action="store_true", help="Preview actions without modifying files")
    parser.add_argument("--uninstall", action="store_true", help="Remove installed skill from targets")
    args = parser.parse_args(argv)

    home = Path(args.home).resolve() if args.home else Path.home()
    project = Path(args.project).resolve() if args.project else None
    targets = resolve_targets(args.target, home=home, project=project)

    for label, dest in targets:
        print(f"Target ({label}): {dest}")
        if args.uninstall:
            uninstall_from(dest, dry_run=args.dry_run)
        else:
            install_to(dest, dry_run=args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
