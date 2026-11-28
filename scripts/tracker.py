#!/usr/bin/env python
"""Lightweight local execution & token tracker for lean-coder runs (Python 3.10+ stdlib).

Stores append-only JSONL ledgers in <repo>/.lean-coder/runs/<run_id>/ledger.jsonl
and renders compact Markdown efficiency reports with both exact (CLI/API) and
deterministic payload-estimated (~tokens) metrics.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import shutil
import subprocess
import sys
import uuid
from collections import defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

STATE_DIR_NAME = ".lean-coder"


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return max(1, math.ceil(ascii_chars / 4.0 + non_ascii / 2.0))


def runs_root(root: Path) -> Path:
    return root / STATE_DIR_NAME / "runs"


def compute_git_diff_lines(root: Path) -> int:
    if not (root / ".git").exists() or not shutil.which("git"):
        return 0
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "diff", "--numstat"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10
        )
        total = 0
        for ln in proc.stdout.splitlines():
            parts = ln.split("\t")
            if len(parts) == 3:
                total += (int(parts[0]) if parts[0].isdigit() else 0)
                total += (int(parts[1]) if parts[1].isdigit() else 0)
        return total
    except (OSError, subprocess.SubprocessError):
        return 0


def init_run(root: Path, goal: str, profile: str, run_id: str | None = None) -> dict:
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    rid = run_id or f"{ts}-{uuid.uuid4().hex[:6]}"
    rdir = runs_root(root) / rid
    rdir.mkdir(parents=True, exist_ok=True)
    meta = {
        "run_id": rid,
        "goal": goal,
        "profile": profile,
        "created_at": utc_now(),
        "root": str(root.resolve()),
    }
    (rdir / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    (rdir / "ledger.jsonl").touch(exist_ok=True)
    return meta


def resolve_run_dir(root: Path, run_id: str | None = None, latest: bool = False) -> Path:
    base = runs_root(root)
    if run_id:
        rdir = base / run_id
        if not rdir.exists():
            raise FileNotFoundError(f"Run not found: {run_id}")
        return rdir
    if latest and base.exists():
        dirs = sorted([d for d in base.iterdir() if d.is_dir()], key=lambda p: p.name)
        if dirs:
            return dirs[-1]
    raise FileNotFoundError("No runs found. Run `tracker.py init` first.")


def append_event(
    root: Path,
    run_id: str,
    task: str,
    role: str,
    model: str,
    status: str,
    backend: str = "native",
    attempt: int = 1,
    duration_sec: float = 0.0,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    cached_tokens: int = 0,
    payload_file: str | None = None,
    diff_lines: int = 0,
    auto_diff: bool = False,
    cost_usd: float | None = None,
    note: str = "",
) -> dict:
    rdir = resolve_run_dir(root, run_id=run_id)
    est_in = 0
    token_mode = "exact"
    if input_tokens is None and output_tokens is None:
        token_mode = "estimated"
        if payload_file:
            p = Path(payload_file)
            if p.exists():
                est_in = estimate_tokens(p.read_text(encoding="utf-8", errors="replace"))
    elif input_tokens is None:
        input_tokens = 0
    elif output_tokens is None:
        output_tokens = 0

    if auto_diff:
        diff_lines = compute_git_diff_lines(root)

    event = {
        "timestamp": utc_now(),
        "task": task,
        "role": role,
        "model": model,
        "backend": backend,
        "status": status,
        "attempt": attempt,
        "duration_sec": round(duration_sec, 2),
        "token_mode": token_mode,
        "input_tokens": input_tokens if token_mode == "exact" else 0,
        "output_tokens": output_tokens if token_mode == "exact" else 0,
        "cached_tokens": cached_tokens,
        "estimated_tokens": est_in if token_mode == "estimated" else 0,
        "diff_lines": diff_lines,
        "cost_usd": cost_usd,
        "note": note,
    }
    ledger = rdir / "ledger.jsonl"
    with ledger.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\n")
    return event


def build_report(root: Path, run_id: str | None = None, latest: bool = False) -> tuple[dict, str]:
    rdir = resolve_run_dir(root, run_id=run_id, latest=latest)
    meta = json.loads((rdir / "meta.json").read_text(encoding="utf-8"))
    events: list[dict] = []
    ledger = rdir / "ledger.jsonl"
    if ledger.exists():
        for ln in ledger.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                events.append(json.loads(ln))

    by_role_model: dict[tuple[str, str, str], dict] = defaultdict(
        lambda: {"calls": 0, "exact_in": 0, "exact_out": 0, "cached": 0, "est": 0, "sec": 0.0}
    )
    tasks: dict[str, dict] = defaultdict(
        lambda: {"attempts": 0, "verify_fails": 0, "final_status": "in_progress", "diff_lines": 0}
    )

    inline_fix_saves = 0
    self_heal_saves = 0
    escalations = 0
    total_cost = 0.0
    has_cost = False

    for ev in events:
        key = (ev["role"], ev["model"], ev["backend"])
        bucket = by_role_model[key]
        bucket["calls"] += 1
        bucket["exact_in"] += int(ev.get("input_tokens", 0))
        bucket["exact_out"] += int(ev.get("output_tokens", 0))
        bucket["cached"] += int(ev.get("cached_tokens", 0))
        bucket["est"] += int(ev.get("estimated_tokens", 0))
        bucket["sec"] += float(ev.get("duration_sec", 0.0))

        if ev.get("cost_usd") is not None:
            total_cost += float(ev["cost_usd"])
            has_cost = True

        tid = ev["task"]
        t = tasks[tid]
        if ev["role"] == "coder":
            t["attempts"] = max(t["attempts"], int(ev.get("attempt", 1)))
        if ev["role"] == "verify_gate" and ev["status"] == "fail":
            t["verify_fails"] += 1
        if ev["role"] == "verify_gate" and ev["status"] == "pass" and t["verify_fails"] > 0:
            self_heal_saves += 1
        if ev["role"] == "reviewer" and ev["status"] == "fixed_and_approved":
            inline_fix_saves += 1
        if ev["role"] == "escalation" or ev["status"] == "escalated":
            escalations += 1
        if ev["role"] == "reviewer" and ev["status"] in ("approve", "fixed_and_approved"):
            t["final_status"] = ev["status"]
        elif ev["status"] == "blocked":
            t["final_status"] = "blocked"
        if ev.get("diff_lines", 0):
            t["diff_lines"] = max(t["diff_lines"], int(ev["diff_lines"]))

    total_tasks = len(tasks)
    first_pass = sum(
        1 for t in tasks.values()
        if t["final_status"] in ("approve", "fixed_and_approved") and t["attempts"] <= 1 and t["verify_fails"] == 0
    )
    first_pass_rate = round((first_pass / total_tasks) * 100, 1) if total_tasks else 0.0
    total_exact_in = sum(b["exact_in"] for b in by_role_model.values())
    total_exact_out = sum(b["exact_out"] for b in by_role_model.values())
    total_cached = sum(b["cached"] for b in by_role_model.values())
    total_est = sum(b["est"] for b in by_role_model.values())
    total_diff = sum(t["diff_lines"] for t in tasks.values())

    summary_data = {
        "meta": meta,
        "total_events": len(events),
        "total_tasks": total_tasks,
        "first_pass_rate_pct": first_pass_rate,
        "self_heal_saves": self_heal_saves,
        "reviewer_inline_fix_saves": inline_fix_saves,
        "escalations": escalations,
        "total_diff_lines": total_diff,
        "tokens": {
            "exact_input": total_exact_in,
            "exact_output": total_exact_out,
            "cached": total_cached,
            "estimated_payload": total_est,
        },
        "cost_usd": round(total_cost, 6) if has_cost else None,
        "tasks": dict(tasks),
    }

    md = [
        f"# Lean Coder Run Report: `{meta['run_id']}`",
        f"- **Goal:** {meta['goal']}",
        f"- **Profile:** `{meta['profile']}` | **Started:** {meta['created_at']}",
        f"- **Tasks:** {total_tasks} | **1st-Attempt Pass Rate:** {first_pass_rate}% | **Total Diff:** {total_diff} lines",
        f"- **Token-Saving Wins:** {self_heal_saves} Verify Gate self-heals, {inline_fix_saves} Reviewer inline fixes (saved Coder round-trips), {escalations} escalations",
        f"- **Tokens:** exact `in={total_exact_in} / out={total_exact_out} / cached={total_cached}` | payload estimate `~{total_est}`"
        + (f" | **CLI/API Cost:** ${total_cost:.4f}" if has_cost else ""),
        "",
        "## Breakdown by Role & Model",
        "| Role | Model | Backend | Calls | Exact In/Out | Cached | ~Est Payload | Time (s) |",
        "| :--- | :--- | :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for (role, model, backend), b in sorted(by_role_model.items()):
        md.append(
            f"| {role} | `{model}` | {backend} | {b['calls']} | {b['exact_in']}/{b['exact_out']} | "
            f"{b['cached']} | ~{b['est']} | {b['sec']:.1f} |"
        )

    if tasks:
        md.extend([
            "",
            "## Tasks",
            "| Task | Status | Coder Attempts | Gate Fails | Diff Lines |",
            "| :--- | :--- | ---: | ---: | ---: |",
        ])
        for tid, t in sorted(tasks.items()):
            md.append(
                f"| `{tid}` | {t['final_status']} | {t['attempts']} | {t['verify_fails']} | {t['diff_lines']} |"
            )

    return summary_data, "\n".join(md)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Execution & token tracker for lean-coder.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize a new tracked run")
    p_init.add_argument("--root", default=".")
    p_init.add_argument("--goal", required=True)
    p_init.add_argument("--profile", default="antigravity-native")
    p_init.add_argument("--run-id", default=None)
    p_init.add_argument("--json", action="store_true", dest="as_json")

    p_log = sub.add_parser("log", help="Log an execution step")
    p_log.add_argument("--root", default=".")
    p_log.add_argument("--run", required=True, dest="run_id")
    p_log.add_argument("--task", required=True)
    p_log.add_argument(
        "--role",
        required=True,
        choices=["grill_me", "orchestrator", "coder", "verify_gate", "reviewer", "escalation"],
    )
    p_log.add_argument("--model", default="local")
    p_log.add_argument("--backend", default="native")
    p_log.add_argument("--status", required=True)
    p_log.add_argument("--attempt", type=int, default=1)
    p_log.add_argument("--duration-sec", type=float, default=0.0)
    p_log.add_argument("--input-tokens", type=int, default=None)
    p_log.add_argument("--output-tokens", type=int, default=None)
    p_log.add_argument("--cached-tokens", type=int, default=0)
    p_log.add_argument("--payload-file", default=None)
    p_log.add_argument("--diff-lines", type=int, default=0)
    p_log.add_argument("--auto-diff", action="store_true")
    p_log.add_argument("--cost-usd", type=float, default=None)
    p_log.add_argument("--note", default="")
    p_log.add_argument("--json", action="store_true", dest="as_json")

    p_rep = sub.add_parser("report", help="Render run summary report")
    p_rep.add_argument("--root", default=".")
    p_rep.add_argument("--run", default=None, dest="run_id")
    p_rep.add_argument("--latest", action="store_true")
    p_rep.add_argument("--write", action="store_true", help="Write summary.md into run directory")
    p_rep.add_argument("--json", action="store_true", dest="as_json")

    p_list = sub.add_parser("list", help="List recorded runs")
    p_list.add_argument("--root", default=".")

    args = parser.parse_args(argv)
    root = Path(args.root).resolve()

    if args.command == "init":
        meta = init_run(root, args.goal, args.profile, args.run_id)
        if args.as_json:
            print(json.dumps(meta, indent=2, ensure_ascii=False))
        else:
            print(meta["run_id"])
        return 0

    if args.command == "log":
        ev = append_event(
            root=root,
            run_id=args.run_id,
            task=args.task,
            role=args.role,
            model=args.model,
            status=args.status,
            backend=args.backend,
            attempt=args.attempt,
            duration_sec=args.duration_sec,
            input_tokens=args.input_tokens,
            output_tokens=args.output_tokens,
            cached_tokens=args.cached_tokens,
            payload_file=args.payload_file,
            diff_lines=args.diff_lines,
            auto_diff=args.auto_diff,
            cost_usd=args.cost_usd,
            note=args.note,
        )
        if args.as_json:
            print(json.dumps(ev, indent=2, ensure_ascii=False))
        else:
            print(f"logged: {ev['task']} [{ev['role']}/{ev['model']}] -> {ev['status']}")
        return 0

    if args.command == "report":
        data, md = build_report(root, run_id=args.run_id, latest=args.latest or not args.run_id)
        if args.write:
            rdir = resolve_run_dir(root, run_id=data["meta"]["run_id"])
            (rdir / "summary.md").write_text(md + "\n", encoding="utf-8")
        if args.as_json:
            print(json.dumps(data, indent=2, ensure_ascii=False))
        else:
            print(md)
        return 0

    if args.command == "list":
        base = runs_root(root)
        if not base.exists():
            print("No runs recorded.")
            return 0
        for d in sorted(base.iterdir(), key=lambda p: p.name):
            meta_file = d / "meta.json"
            if meta_file.exists():
                m = json.loads(meta_file.read_text(encoding="utf-8"))
                print(f"{m['run_id']}  [{m['profile']}]  {m['goal']}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
