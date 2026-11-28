#!/usr/bin/env python
"""Cross-subscription CLI bridge for Claude Code (`claude`) and Gemini CLI (`gemini`).

Enables hybrid subscription routing: e.g. Orchestrator thinks in Antigravity/Gemini
while delegating Coder TaskPackets to `claude -p`, or Orchestrator thinks in Claude
Code while delegating Coder TaskPackets to `gemini -p`. Automatically parses token
usage when the CLI emits JSON and logs steps into tracker.py.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))
import tracker  # noqa: E402

CODER_ENVELOPE = """You are the Coder agent in the lean-coder protocol.
Follow ONLY the TaskPacket below. Edit ONLY files listed in editable_files.
Do NOT paste git diffs or long explanations.
At the end, return ONLY a compact YAML WorkReport (<= 5 lines summary):
```yaml
task_id: <id>
status: DONE # or BLOCKED
changed_files: [...]
summary: "<= 5 lines"
notes: []
```

--- TASK PACKET ---
{packet}
"""


def resolve_executable(name: str) -> str | None:
    """Resolve CLI binary safely on Windows (prefer .cmd/.exe via PATHEXT over .ps1) and Unix."""
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        return shutil.which(f"{name}.ps1")
    return None


def check_environment() -> dict:
    tools = {}
    for name in ("python", "git", "claude", "gemini"):
        path = resolve_executable(name)
        tools[name] = {"available": path is not None, "path": path}
    return {
        "os": os.name,
        "python_executable": sys.executable,
        "tools": tools,
    }


def build_cli_command(provider: str, executable: str, prompt: str, model: str | None = None) -> list[str]:
    if executable.lower().endswith(".ps1"):
        base = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", executable]
    else:
        base = [executable]

    if provider == "claude":
        cmd = base + ["-p", prompt, "--output-format", "json"]
        if model:
            cmd += ["--model", model]
        return cmd

    if provider == "gemini":
        cmd = base + ["-p", prompt, "--output-format", "json"]
        if model:
            cmd += ["-m", model]
        return cmd

    raise ValueError(f"Unsupported provider: {provider}")


def parse_cli_output(provider: str, raw_stdout: str, prompt_text: str) -> dict:
    """Extract clean result text and exact/estimated token usage from CLI JSON output."""
    text = raw_stdout.strip()
    parsed = {
        "result_text": text,
        "input_tokens": None,
        "output_tokens": None,
        "cached_tokens": 0,
        "cost_usd": None,
        "token_mode": "estimated",
    }
    if not text:
        return parsed

    # Attempt to parse JSON object (some CLIs emit leading warning lines before JSON).
    data = None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        brace = text.find("{")
        if brace != -1:
            try:
                data = json.loads(text[brace:])
            except json.JSONDecodeError:
                data = None

    if not isinstance(data, dict):
        parsed["input_tokens"] = None
        parsed["output_tokens"] = None
        parsed["estimated_tokens"] = tracker.estimate_tokens(prompt_text) + tracker.estimate_tokens(text)
        return parsed

    if provider == "claude":
        parsed["result_text"] = str(data.get("result", text))
        usage = data.get("usage") or {}
        if isinstance(usage, dict) and ("input_tokens" in usage or "output_tokens" in usage):
            parsed["input_tokens"] = int(usage.get("input_tokens", 0))
            parsed["output_tokens"] = int(usage.get("output_tokens", 0))
            parsed["cached_tokens"] = int(usage.get("cache_read_input_tokens", 0))
            parsed["token_mode"] = "exact"
        if "total_cost_usd" in data and data["total_cost_usd"] is not None:
            parsed["cost_usd"] = float(data["total_cost_usd"])
        return parsed

    if provider == "gemini":
        parsed["result_text"] = str(data.get("response", data.get("result", text)))
        stats = data.get("stats") or {}
        models = stats.get("models") if isinstance(stats, dict) else None
        if isinstance(models, dict) and models:
            in_tok = 0
            out_tok = 0
            cached_tok = 0
            for mdata in models.values():
                tokens = (mdata or {}).get("tokens", {})
                if isinstance(tokens, dict):
                    in_tok += int(tokens.get("prompt", tokens.get("input", 0)))
                    out_tok += int(tokens.get("candidates", tokens.get("output", 0)))
                    cached_tok += int(tokens.get("cached", 0))
            if in_tok or out_tok:
                parsed["input_tokens"] = in_tok
                parsed["output_tokens"] = out_tok
                parsed["cached_tokens"] = cached_tok
                parsed["token_mode"] = "exact"
        return parsed

    return parsed


def run_bridge(
    provider: str,
    packet_text: str,
    cwd: Path,
    model: str | None = None,
    timeout: int = 300,
    dry_run: bool = False,
    run_id: str | None = None,
    task_id: str | None = None,
    attempt: int = 1,
) -> dict:
    exe = resolve_executable(provider)
    prompt = CODER_ENVELOPE.format(packet=packet_text.strip())

    if dry_run:
        cmd = build_cli_command(provider, exe or provider, prompt, model=model)
        return {
            "status": "DRY_RUN",
            "provider": provider,
            "executable": exe,
            "command": cmd[:-1] if len(cmd) > 10 else cmd,
            "estimated_prompt_tokens": tracker.estimate_tokens(prompt),
        }

    if not exe:
        return {
            "status": "UNAVAILABLE",
            "provider": provider,
            "error": f"CLI '{provider}' not found in PATH. Fall back to native subagent.",
        }

    cmd = build_cli_command(provider, exe, prompt, model=model)
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        duration = round(time.monotonic() - t0, 2)
        parsed = parse_cli_output(provider, proc.stdout or "", prompt)
        status = "DONE" if proc.returncode == 0 else "ERROR"
        result = {
            "status": status,
            "provider": provider,
            "model": model or "default",
            "returncode": proc.returncode,
            "duration_sec": duration,
            "result_text": parsed["result_text"],
            "stderr": (proc.stderr or "").strip()[:1000],
            "token_mode": parsed["token_mode"],
            "input_tokens": parsed["input_tokens"],
            "output_tokens": parsed["output_tokens"],
            "cached_tokens": parsed["cached_tokens"],
            "cost_usd": parsed["cost_usd"],
        }
    except subprocess.TimeoutExpired:
        duration = round(time.monotonic() - t0, 2)
        result = {
            "status": "TIMEOUT",
            "provider": provider,
            "model": model or "default",
            "returncode": 124,
            "duration_sec": duration,
            "result_text": "",
            "stderr": f"Timed out after {timeout}s",
            "token_mode": "estimated",
            "input_tokens": None,
            "output_tokens": None,
            "cached_tokens": 0,
            "cost_usd": None,
        }

    if run_id and task_id:
        try:
            tracker.append_event(
                root=cwd,
                run_id=run_id,
                task=task_id,
                role="coder",
                model=model or f"{provider}-default",
                backend=f"{provider}-cli",
                status="pass" if result["status"] == "DONE" else "fail",
                attempt=attempt,
                duration_sec=result["duration_sec"],
                input_tokens=result["input_tokens"],
                output_tokens=result["output_tokens"],
                cached_tokens=result["cached_tokens"],
                cost_usd=result["cost_usd"],
                auto_diff=True,
            )
        except FileNotFoundError:
            pass

    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cross-subscription CLI bridge (Claude & Gemini).")
    parser.add_argument("--check", action="store_true", help="Check available local CLIs and exit")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")
    sub = parser.add_subparsers(dest="command")

    p_run = sub.add_parser("run", help="Delegate a TaskPacket to claude or gemini CLI")
    p_run.add_argument("--provider", required=True, choices=["claude", "gemini"])
    p_run.add_argument("--model", default=None)
    p_run.add_argument("--packet", default=None, help="Path to TaskPacket YAML/MD file")
    p_run.add_argument("--prompt", default=None, help="Inline TaskPacket text")
    p_run.add_argument("--cwd", default=".", help="Target repository directory")
    p_run.add_argument("--timeout", type=int, default=300)
    p_run.add_argument("--run", default=None, dest="run_id", help="Optional tracker run_id for auto-logging")
    p_run.add_argument("--task", default=None, dest="task_id", help="Optional task_id for auto-logging")
    p_run.add_argument("--attempt", type=int, default=1)
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--json", action="store_true", dest="run_as_json")

    args = parser.parse_args(argv)

    if args.check:
        env = check_environment()
        if args.as_json:
            print(json.dumps(env, indent=2, ensure_ascii=False))
        else:
            print(f"OS: {env['os']} | Python: {env['python_executable']}")
            for name, info in env["tools"].items():
                mark = "OK" if info["available"] else "MISSING"
                print(f"  {name:8s} [{mark:7s}] {info['path'] or '-'}")
        return 0

    if args.command == "run":
        if args.packet:
            packet_text = Path(args.packet).read_text(encoding="utf-8")
        elif args.prompt:
            packet_text = args.prompt
        else:
            print("Error: provide either --packet <file> or --prompt <text>", file=sys.stderr)
            return 2

        res = run_bridge(
            provider=args.provider,
            packet_text=packet_text,
            cwd=Path(args.cwd).resolve(),
            model=args.model,
            timeout=args.timeout,
            dry_run=args.dry_run,
            run_id=args.run_id,
            task_id=args.task_id,
            attempt=args.attempt,
        )
        as_json = args.as_json or args.run_as_json
        if as_json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            if res["status"] == "DRY_RUN":
                print(f"[DRY_RUN] provider={res['provider']} exe={res['executable']} ~prompt_tokens={res['estimated_prompt_tokens']}")
            elif res["status"] == "UNAVAILABLE":
                print(res["error"], file=sys.stderr)
            else:
                print(res["result_text"])
        return 0 if res["status"] in ("DONE", "DRY_RUN") else 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
