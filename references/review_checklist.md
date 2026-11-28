# Diff-Only Review Checklist & Inline Fix Policy

Reviewer reads **only** `TaskPacket` + `DoD` + `git diff` (from `verify_gate.py --with-diff`). Read extra lines from a file only if a hunk cannot be verified in isolation.

## 1. High-Signal Audit Checklist (in priority order)

1. **DoD completeness:** Does every bullet in `TaskPacket.dod` have corresponding code AND test coverage?
2. **Scope & contracts:** Were only `editable_files` modified? Are public signatures, serialization formats, and constraints intact?
3. **Correctness & edge cases:** Null/empty inputs, boundary conditions, error propagation, resource leaks, time/timezone/clock determinism, concurrency/transaction boundaries (critical in Java/Go backends).
4. **Security & data safety:** Injection risks, auth checks, sensitive data in logs, unchecked user input.
5. **Diff hygiene:** No leftover debug prints, commented-out code, unrelated formatting churn, or accidental secrets.

Skip nitpicking style already covered by linters/formatters.

## 2. Bounded Inline-Fix Policy

To eliminate expensive Coder round-trips, the Reviewer MAY edit code directly **only when ALL conditions hold**:

- Total inline change is **`<= 20` lines** across **`<= 2` files**.
- No change to public APIs, exported types, DB schemas, or dependency manifests.
- Fix is unambiguous (typo, missing null/err check, off-by-one, missing import, minor test assertion, doc/lint nit).

### Mandatory Post-Fix Rule
After any inline edit, the Reviewer **MUST** run:
```bash
python <skill_dir>/scripts/verify_gate.py --root . --check-inline-limit
```
- Only emit `verdict: FIXED_AND_APPROVED` if the Verify Gate returns `PASS`.
- If the defect requires structural changes or exceeds the 20-line / 2-file cap, do **not** edit — emit `verdict: REJECT` with exact `{file, line, severity, exact_fix}` items.
