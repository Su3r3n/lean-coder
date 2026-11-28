# Pre-Flight Skill: `grill_me`

Purpose: eliminate specification ambiguity **before** spending tokens on planning or coding. Rewriting a misunderstood feature costs 5-10x more tokens than 3 clarifying questions upfront.

## When to Trigger
- Requirements have missing contracts (API shape, error codes, DB schema, concurrency rules).
- Multiple valid architectural approaches exist with different trade-offs.
- Non-trivial backend changes (auth, transactions, migrations, public endpoints, distributed state).

## When to Skip
- The user already provided a crisp spec/DoD or a single-file well-defined bug fix.
- Do not ask questions whose answers are already obvious from the repository code (check `repo_map.py` first!).

## Protocol

1. **Inspect first (cheap):** Run `repo_map.py` so you never ask about things already visible in the codebase.
2. **Ask 3 to 5 sharp questions max** in a single batch. Group by impact:
   - **Contract & Inputs/Outputs:** exact API/method signatures, payloads, status codes, error types.
   - **Edge Cases & Failure Modes:** nulls, retries, idempotency, timeouts, race conditions.
   - **Scope & Non-Goals:** what must explicitly NOT be touched or refactored.
   - **Verification (DoD):** which tests or observable behaviors prove the task is done.
3. **Propose sensible defaults** for each question (e.g., `(Recommended)`), so the user can reply with "ok, defaults" in one line.
4. **Freeze `ConfirmedSpec`:** summarize agreed decisions in `<= 10` compact bullet lines and immediately proceed to Phase 1/2. Never re-ask answered questions in later turns.
