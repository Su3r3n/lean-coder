---
name: lean-coder
description: >-
  Token-efficient multi-role coding orchestrator for any repository (especially
  Java, Go, Python, and TypeScript). Use when implementing features, refactors,
  or multi-file bug fixes where you want structured requirements intake
  (grill_me), low-cost delegation of code writing to a smaller model or second
  CLI subscription (Gemini/Claude), zero-token deterministic verification,
  diff-only code review with small inline fixes, and execution/token tracking.
---

# Lean Coder — Token-Efficient Coding Orchestrator

Orchestrate coding tasks using a strict **Orchestrator -> Coder -> Verify Gate -> Reviewer** graph. Maximize task completion while minimizing token spend by keeping context compact, delegating implementation to cheaper models/subscriptions, and offloading mechanical work to zero-token Python scripts.

> **Runtime rule (Windows & Unix):** Always invoke bundled scripts with `python` (never `python3`, which may trigger the Windows Store stub). All scripts live in `./scripts/` relative to this skill directory and use Python 3.10+ stdlib only.

## Core Invariants

1. **Orchestrator never writes production code.** Plan, decompose, emit `TaskPacket`s, and decide escalations only.
2. **No raw logs between roles.** Communicate strictly via `TaskPacket`, `WorkReport`, and `ReviewVerdict` defined in [protocol.md](./references/protocol.md).
3. **Ephemeral Coder sessions.** Start every subtask with a fresh Coder context containing only its `TaskPacket` and targeted file slices.
4. **Zero-token Verify Gate before every review.** Never pay an LLM to spot syntax, type, lint, or test failures.
5. **Bounded retries + guaranteed escalation.** Max `2` Coder attempts on the cheap tier before escalating to the Orchestrator to re-split or upgrade model tier.
6. **Diff-only Review + bounded inline fix.** Reviewer reads `TaskPacket + DoD + git diff` (not whole files). Inline fixes are strictly limited to `<= 20` changed lines across `<= 2` files with no public API/contract change, followed by a mandatory Verify Gate re-run.

---

## Execution Graph

### Phase 0: Triage, `grill_me`, and Run Init

1. Read routing profile from [routing.json](./references/routing.json) (overridden by `<repo>/.lean-coder/routing.json` if present).
2. Classify complexity:
   - **Trivial (Fast-Path):** 1 file, `<= 20` lines, unambiguous DoD -> skip `grill_me` and multi-task DAG; emit a single `TaskPacket` directly to Phase 3.
   - **Ambiguous / High-risk:** run the pre-flight interview in [grill_me.md](./references/grill_me.md) (max 3-5 targeted questions) and freeze a short `ConfirmedSpec` before planning.
   - **Clear multi-file spec:** proceed directly to Phase 1.
3. Initialize tracking:
   ```bash
   python <skill_dir>/scripts/tracker.py init --root . --goal "<short goal>" --profile "<profile>"
   ```
   Save the returned `run_id`.

### Phase 1: Context Map (0 Tokens)

Generate a compact repository skeleton instead of reading files blindly:
```bash
python <skill_dir>/scripts/repo_map.py --root . --max-chars 12000
```
Use `--focus <subdir>` for large monorepos. Read only specific line ranges of key files needed to design interfaces and write accurate `TaskPacket`s.

### Phase 2: Orchestrator Planning

1. Break work into a minimal DAG of cohesive subtasks (target: 1-3 closely related files per task with machine-checkable DoD). Avoid over-splitting.
2. For the next ready subtask, write a strict `TaskPacket` (see [protocol.md](./references/protocol.md)) containing:
   - `task_id`, `goal`, exact `read_only_context` (with line ranges), `editable_files`, `constraints`, verifiable `dod`, `verify_cmd` (`auto` or explicit), and `max_attempts: 2`.
3. Log planning step:
   ```bash
   python <skill_dir>/scripts/tracker.py log --root . --run <run_id> --task <task_id> --role orchestrator --model <model> --status pass
   ```

### Phase 3: Coder Delegation

Delegate the `TaskPacket` to a **fresh** Coder session according to the active profile in [routing.json](./references/routing.json):

- **Native Antigravity:** invoke a subagent with `Model: "flash"` (or `"flash_lite"` for mechanical edits).
- **Native Claude Code:** spawn a subagent with `model: "haiku"` (or `"sonnet"` for moderate logic).
- **Cross-Subscription Bridge (Gemini <-> Claude):** save the packet to a temp file and run:
  ```bash
  python <skill_dir>/scripts/cli_bridge.py run --provider <gemini|claude> --packet <packet.yaml> --cwd . --run <run_id> --task <task_id> --attempt <n>
  ```
  (Verify availability first with `cli_bridge.py --check`; if unavailable, fall back to native subagent.)

Require the Coder to return **only** a compact `WorkReport` (`<= 5` lines summary, changed files, blockers — never paste diffs).

### Phase 4: Deterministic Verify Gate (0 Tokens)

Immediately after Coder finishes, run:
```bash
python <skill_dir>/scripts/verify_gate.py --root . --with-diff
```
(Pass `--cmd "<verify_cmd>"` if the `TaskPacket` specified an explicit command.)

- **If `FAIL` and `attempt < max_attempts`:**
  - Log the failure with `tracker.py log --role verify_gate --status fail`.
  - Send **only** the compressed error block from `verify_gate.py` back to the Coder for a self-heal retry. **Do not wake the Orchestrator.**
- **If `FAIL` and `attempt >= max_attempts`:** proceed to **Phase 5 (Escalation)**.
- **If `PASS`:** log with `tracker.py log --role verify_gate --status pass --auto-diff` and proceed to **Phase 6 (Reviewer)**.

### Phase 5: Escalation

When a subtask exhausts `max_attempts` on the cheap model:
1. Log `tracker.py log --role escalation --status escalated`.
2. Return to the Orchestrator with the compressed failure output and `WorkReport`.
3. Orchestrator chooses one action:
   - **Re-split** the subtask into smaller verifiable units, OR
   - **Upgrade Coder tier** (e.g., `flash -> pro` or `haiku -> sonnet/opus`) for a single escalation attempt.
   - If still blocked by missing external info/environment, stop and report clearly to the user instead of burning tokens.

### Phase 6: Diff-Only Reviewer (with Bounded Inline Fix)

Follow [review_checklist.md](./references/review_checklist.md). By default, run review in the **Lead (Orchestrator) session** to reuse cached architectural context; use a separate subagent only when `isolated_reviewer: true` or the change is security/data-critical.

Input to Reviewer: **ONLY** `TaskPacket` + `DoD` + `git diff` from `verify_gate.py --with-diff`. Open full files only if a specific hunk is ambiguous.

Reviewer outputs a `ReviewVerdict`:
- **`APPROVE`:** log with `tracker.py log --role reviewer --status approve` -> task complete.
- **`FIXED_AND_APPROVED`:** if defect is trivial (`<= 20` lines, `<= 2` files, no contract change), apply inline fix directly, then **re-run `verify_gate.py`**.
  - Check inline budget with `python <skill_dir>/scripts/verify_gate.py --root . --check-inline-limit`.
  - If `verify_gate.py` passes -> log `--status fixed_and_approved` -> task complete.
  - If it fails -> revert inline fix or route exact error to Coder.
- **`REJECT`:** emit minimal list of `{file, line, severity, exact_fix}` -> route back to Coder (Phase 3) and log `--status reject`.

### Phase 7: Completion & Tracking Report

Once all DAG subtasks are complete, run a final repository verification (`verify_gate.py --root .`) and generate the run report:
```bash
python <skill_dir>/scripts/tracker.py report --root . --run <run_id> --write
```
Present a concise summary to the user: completed subtasks, verification result, and key efficiency metrics from the tracker report.
