# Lean Coder — Message Protocol

All inter-role communication MUST use these compact structured contracts. Raw terminal logs, multi-paragraph explanations, and pasted diffs are forbidden.

---

## 1. `TaskPacket` (Orchestrator -> Coder)

Keep under **400 tokens** whenever possible. Give exact file paths and line ranges so the Coder does not waste tokens searching the repo.

```yaml
task_id: T-01
goal: "Add JWT expiration check in AuthService and cover with unit tests."
read_only_context:
  - path: "src/main/java/com/app/auth/TokenClaims.java"
    lines: "1-60"
editable_files:
  - "src/main/java/com/app/auth/AuthService.java"
  - "src/test/java/com/app/auth/AuthServiceTest.java"
constraints:
  - "Keep public method signature verify(String token) unchanged"
  - "Do not add new dependencies"
dod:
  - "Expired token throws TokenExpiredException (HTTP 401)"
  - "Valid token behavior unchanged"
  - "Unit test covers expired, valid, and null exp claim"
verify_cmd: "auto" # or explicit command e.g. "./gradlew test --tests *AuthServiceTest"
max_attempts: 2
```

### Field rules
- `read_only_context`: files the Coder must read for interfaces/types, never edit. Always specify `lines` when file > 100 lines.
- `editable_files`: explicit write scope. If Coder discovers another file must change, it returns `status: BLOCKED` with `notes` instead of silently expanding scope.
- `dod`: objective, testable acceptance criteria.

---

## 2. `WorkReport` (Coder -> Verify Gate / Reviewer)

Keep strictly **<= 150 tokens**. Never paste `git diff` or file contents — `verify_gate.py` collects the diff deterministically.

```yaml
task_id: T-01
status: DONE # DONE | BLOCKED
changed_files:
  - "src/main/java/com/app/auth/AuthService.java"
  - "src/test/java/com/app/auth/AuthServiceTest.java"
summary: "Added Instant.now().isAfter(claims.exp()) check in AuthService.verify and added 3 unit tests."
notes: [] # Only blockers, scope questions, or subtle assumptions (max 3 bullets)
```

---

## 3. `ReviewVerdict` (Reviewer -> Orchestrator / Coder)

```yaml
task_id: T-01
verdict: FIXED_AND_APPROVED # APPROVE | FIXED_AND_APPROVED | REJECT
inline_fixes:
  - "AuthService.java:42 — guarded null claims.exp() before isAfter()"
issues: [] # Required only for REJECT
```

Example `REJECT`:
```yaml
task_id: T-01
verdict: REJECT
inline_fixes: []
issues:
  - file: "src/main/java/com/app/auth/AuthService.java"
    line: 44
    severity: high
    exact_fix: "Use injected Clock instead of Instant.now() so tests are deterministic."
```

---

## 4. `EscalationNotice` (Verify Gate / Coder -> Orchestrator)

Triggered only when `attempt >= max_attempts` or `status == BLOCKED`.

```yaml
task_id: T-01
reason: "Failed Verify Gate after 2 attempts on flash tier"
last_error_summary: "AuthServiceTest.testExpiredToken: expected TokenExpiredException but got NullPointerException at AuthService.java:42"
recommendation: "UPGRADE_MODEL" # UPGRADE_MODEL | SPLIT_TASK | NEED_USER_INPUT
```
