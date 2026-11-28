#!/usr/bin/env python
"""Zero-token compact repository & symbol map generator (Python 3.10+ stdlib).

Produces a token-budgeted skeleton of a repository so the Orchestrator can plan
accurate TaskPackets without bulk-reading source files. Supports Java, Go,
Kotlin, Python, JS/TS, and Rust out of the box.
"""

from __future__ import annotations

import argparse
import ast
import json
import math
import os
import re
import subprocess
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

DEFAULT_IGNORES = {
    ".git",
    ".hg",
    ".svn",
    ".lean-coder",
    ".idea",
    ".vscode",
    ".gradle",
    ".mvn",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    "dist",
    "build",
    "out",
    "target",
    "vendor",
    "coverage",
    ".next",
    ".nuxt",
}

BINARY_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".svg", ".pdf",
    ".zip", ".tar", ".gz", ".jar", ".war", ".class", ".exe", ".dll",
    ".so", ".dylib", ".bin", ".wasm", ".lock", ".woff", ".woff2", ".ttf",
}

JAVA_ANNOTATIONS = (
    "@RestController", "@Controller", "@Service", "@Repository",
    "@Component", "@Configuration", "@Entity", "@FeignClient",
    "@GrpcService", "@SpringBootApplication",
)
JAVA_TYPE_RE = re.compile(
    r"^\s*(?:public\s+|protected\s+)?(?:abstract\s+|final\s+|sealed\s+|non-sealed\s+|static\s+)*"
    r"(class|interface|record|enum)\s+([A-Za-z_]\w*(?:<[^>{]+>)?)"
)
JAVA_METHOD_RE = re.compile(
    r"^\s*(public|protected)\s+(?:static\s+|final\s+|synchronized\s+|default\s+|abstract\s+)*"
    r"(?:<[^>]+>\s+)?([A-Za-z_][\w.<>,\[\]\s?]*?)\s+([A-Za-z_]\w*)\s*\(([^)]{0,120})\)"
)
JAVA_KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "new", "throw"}

GO_PKG_RE = re.compile(r"^\s*package\s+([A-Za-z_]\w*)")
GO_TYPE_RE = re.compile(r"^\s*type\s+([A-Z]\w*)\s+(struct|interface|[\w.*\[\]]+)")
GO_FUNC_RE = re.compile(
    r"^\s*func\s+(?:\(([^)]{1,40})\)\s+)?([A-Z]\w*)\s*(\([^)]{0,120}\)(?:\s*[^{\n]{0,60})?)"
)

KT_PKG_RE = re.compile(r"^\s*package\s+([\w.]+)")
KT_TYPE_RE = re.compile(
    r"^\s*(?:(?:public|internal|sealed|data|enum|abstract|open)\s+)*"
    r"(class|interface|object)\s+([A-Za-z_]\w*)"
)
KT_FUN_RE = re.compile(
    r"^\s*(?:(?:public|internal|override|suspend|inline)\s+)*fun\s+(?:<[^>]+>\s+)?([A-Za-z_]\w*)\s*\(([^)]{0,100})\)"
)

TS_EXPORT_RE = re.compile(
    r"^\s*export\s+(?:default\s+)?(?:declare\s+)?(?:async\s+)?"
    r"(class|interface|type|enum|function|const)\s+([A-Za-z_$][\w$]*)"
)

RUST_PUB_RE = re.compile(
    r"^\s*pub(?:\([^)]+\))?\s+(?:async\s+)?(struct|enum|trait|fn|type|mod)\s+([A-Za-z_]\w*)"
)


def estimate_tokens(text: str) -> int:
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return max(1, math.ceil(ascii_chars / 4.0 + non_ascii / 2.0)) if text else 0


def list_repo_files(root: Path, focus: str | None = None) -> list[Path]:
    search_root = (root / focus).resolve() if focus else root.resolve()
    if not search_root.exists():
        return []

    files: list[Path] = []
    if (root / ".git").exists():
        try:
            cmd = ["git", "-C", str(root), "ls-files", "--cached", "--others", "--exclude-standard"]
            if focus:
                cmd.append(focus)
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    p = root / line
                    if p.is_file() and p.suffix.lower() not in BINARY_EXTS:
                        if not any(part in DEFAULT_IGNORES for part in p.relative_to(root).parts):
                            files.append(p)
                return sorted(files)
        except (OSError, subprocess.SubprocessError):
            pass

    for dirpath, dirnames, filenames in os.walk(search_root):
        dirnames[:] = sorted(d for d in dirnames if d not in DEFAULT_IGNORES)
        for fname in sorted(filenames):
            p = Path(dirpath) / fname
            if p.suffix.lower() in BINARY_EXTS:
                continue
            files.append(p)
    return sorted(files)


def extract_python_symbols(content: str) -> list[str]:
    symbols: list[str] = []
    try:
        tree = ast.parse(content)
    except SyntaxError:
        return symbols

    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            methods = [
                f"{n.name}()"
                for n in node.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and (not n.name.startswith("_") or n.name == "__init__")
            ]
            suffix = f" [{', '.join(methods[:8])}]" if methods else ""
            symbols.append(f"L{node.lineno}: class {node.name}{suffix}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("_"):
                continue
            args = [a.arg for a in node.args.args[:6]]
            prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
            symbols.append(f"L{node.lineno}: {prefix} {node.name}({', '.join(args)})")
    return symbols


def extract_java_symbols(content: str) -> list[str]:
    symbols: list[str] = []
    pending_ann: list[str] = []
    for idx, line in enumerate(content.splitlines(), start=1):
        stripped = line.strip()
        if stripped.startswith("package "):
            symbols.append(stripped.rstrip(";"))
            continue
        matched_ann = [a for a in JAVA_ANNOTATIONS if stripped.startswith(a)]
        if matched_ann:
            pending_ann.append(matched_ann[0])
            continue
        m_type = JAVA_TYPE_RE.match(line)
        if m_type:
            ann_str = (" ".join(pending_ann) + " ") if pending_ann else ""
            pending_ann.clear()
            symbols.append(f"L{idx}: {ann_str}{m_type.group(1)} {m_type.group(2)}")
            continue
        if stripped and not stripped.startswith("@") and not stripped.startswith("//") and not stripped.startswith("*"):
            pending_ann.clear()
        m_method = JAVA_METHOD_RE.match(line)
        if m_method:
            ret_type = " ".join(m_method.group(2).split())
            name = m_method.group(3)
            params = " ".join(m_method.group(4).split())
            if name not in JAVA_KEYWORDS and ret_type not in JAVA_KEYWORDS:
                symbols.append(f"L{idx}: {m_method.group(1)} {ret_type} {name}({params})")
    return symbols


def extract_go_symbols(content: str) -> list[str]:
    symbols: list[str] = []
    for idx, line in enumerate(content.splitlines(), start=1):
        m_pkg = GO_PKG_RE.match(line)
        if m_pkg:
            symbols.append(f"package {m_pkg.group(1)}")
            continue
        m_type = GO_TYPE_RE.match(line)
        if m_type:
            symbols.append(f"L{idx}: type {m_type.group(1)} {m_type.group(2)}")
            continue
        m_func = GO_FUNC_RE.match(line)
        if m_func:
            recv = f"({m_func.group(1).strip()}) " if m_func.group(1) else ""
            sig = " ".join(m_func.group(3).strip().split())
            symbols.append(f"L{idx}: func {recv}{m_func.group(2)}{sig}")
    return symbols


def extract_kotlin_symbols(content: str) -> list[str]:
    symbols: list[str] = []
    for idx, line in enumerate(content.splitlines(), start=1):
        m_pkg = KT_PKG_RE.match(line)
        if m_pkg:
            symbols.append(f"package {m_pkg.group(1)}")
            continue
        m_type = KT_TYPE_RE.match(line)
        if m_type:
            symbols.append(f"L{idx}: {m_type.group(1)} {m_type.group(2)}")
            continue
        m_fun = KT_FUN_RE.match(line)
        if m_fun:
            params = " ".join(m_fun.group(2).split())
            symbols.append(f"L{idx}: fun {m_fun.group(1)}({params})")
    return symbols


def extract_ts_symbols(content: str) -> list[str]:
    symbols: list[str] = []
    for idx, line in enumerate(content.splitlines(), start=1):
        m = TS_EXPORT_RE.match(line)
        if m:
            symbols.append(f"L{idx}: export {m.group(1)} {m.group(2)}")
    return symbols


def extract_rust_symbols(content: str) -> list[str]:
    symbols: list[str] = []
    for idx, line in enumerate(content.splitlines(), start=1):
        m = RUST_PUB_RE.match(line)
        if m:
            symbols.append(f"L{idx}: pub {m.group(1)} {m.group(2)}")
    return symbols


def extract_symbols(path: Path, max_per_file: int = 18) -> list[str]:
    ext = path.suffix.lower()
    if ext not in {".py", ".java", ".go", ".kt", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".rs"}:
        return []
    try:
        if path.stat().st_size > 512_000:
            return ["(skipped: >512KB)"]
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    if ext == ".py":
        syms = extract_python_symbols(content)
    elif ext == ".java":
        syms = extract_java_symbols(content)
    elif ext == ".go":
        syms = extract_go_symbols(content)
    elif ext == ".kt":
        syms = extract_kotlin_symbols(content)
    elif ext in {".ts", ".tsx", ".js", ".jsx", ".mjs"}:
        syms = extract_ts_symbols(content)
    elif ext == ".rs":
        syms = extract_rust_symbols(content)
    else:
        syms = []

    if len(syms) > max_per_file:
        omitted = len(syms) - max_per_file
        syms = syms[:max_per_file] + [f"... (+{omitted} more symbols)"]
    return syms


def build_repo_map(
    root: Path,
    focus: str | None = None,
    max_files: int = 120,
    max_chars: int = 12000,
    include_symbols: bool = True,
) -> dict:
    files = list_repo_files(root, focus=focus)
    total_files = len(files)
    shown_files = files[:max_files]

    entries: list[dict] = []
    lines: list[str] = [
        f"# Repo Map: {root.resolve().name}" + (f" (focus: {focus})" if focus else ""),
        f"Files: showing {len(shown_files)} of {total_files}",
        "",
    ]

    char_count = sum(len(x) + 1 for x in lines)
    truncated = False

    for fpath in shown_files:
        rel = fpath.relative_to(root).as_posix()
        try:
            with fpath.open("rb") as fh:
                line_cnt = sum(1 for _ in fh)
        except OSError:
            line_cnt = 0

        syms = extract_symbols(fpath) if include_symbols else []
        block_lines = [f"- {rel} ({line_cnt}L)"]
        for s in syms:
            block_lines.append(f"    {s}")

        block_text = "\n".join(block_lines) + "\n"
        if char_count + len(block_text) > max_chars:
            truncated = True
            break

        lines.extend(block_lines)
        char_count += len(block_text)
        entries.append({"path": rel, "lines": line_cnt, "symbols": syms})

    if truncated or total_files > len(shown_files):
        remaining = total_files - len(entries)
        lines.append(f"\n... ({remaining} files omitted due to budget; use --focus <subdir> to inspect)")

    rendered = "\n".join(lines)
    est_tokens = estimate_tokens(rendered)
    rendered += f"\n\n[repo_map: {len(entries)}/{total_files} files, {len(rendered)} chars, ~{est_tokens} tokens]"

    return {
        "root": str(root.resolve()),
        "focus": focus,
        "total_files": total_files,
        "shown_files": len(entries),
        "truncated": truncated or total_files > len(shown_files),
        "estimated_tokens": est_tokens,
        "entries": entries,
        "rendered": rendered,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build a compact token-efficient map of any repository.")
    parser.add_argument("--root", default=".", help="Repository root directory")
    parser.add_argument("--focus", default=None, help="Optional subdirectory to focus on")
    parser.add_argument("--max-files", type=int, default=120, help="Max files to inspect")
    parser.add_argument("--max-chars", type=int, default=12000, help="Max output character budget")
    parser.add_argument("--no-symbols", action="store_true", help="List file paths only without symbols")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if not root.exists():
        print(f"Error: root path does not exist: {root}", file=sys.stderr)
        return 2

    result = build_repo_map(
        root=root,
        focus=args.focus,
        max_files=args.max_files,
        max_chars=args.max_chars,
        include_symbols=not args.no_symbols,
    )

    if args.as_json:
        out = {k: v for k, v in result.items() if k != "rendered"}
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        print(result["rendered"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
