# `lean-coder` — переносимый скилл экономичной оркестрации кодинга

`lean-coder` — это переносимый пакет скилла для **Antigravity** и **Claude Code**, который заставляет ИИ-агента одновременно **доводить задачи до рабочего результата** и **жёстко экономить токены и лимиты подписок** (Gemini + Claude).

Архитектура построена на принципе **«Мозг и протокол в `.md` + детерминизм в Python-скриптах (0 токенов)»**:
- **Старшая модель** (Оркестратор / Ревьюер) думает, уточняет требования (`grill_me`), планирует граф подзадач и принимает `git diff`, но **не пишет продуктовый код**.
- **Младшая модель** (или вторая подписка через CLI-мост) получает чистую сессию и компактный `TaskPacket` и пишет код.
- **Python-скрипты (только stdlib, 0 внешних пакетов)** бесплатно строят карту репозитория, прогоняют сборку/тесты/линтеры с обрезкой шума и ведут честный трекинг расхода.

Скилл работает с **любым репозиторием** и имеет встроенную первоклассную поддержку **Java (Gradle/Maven)**, **Go**, **Kotlin**, **Python**, **TypeScript/JavaScript** и **Rust**.

---

## Содержание
1. [Как устроен граф выполнения](#1-как-устроен-граф-выполнения)
2. [Главные механизмы экономии токенов](#2-главные-механизмы-экономии-токенов)
3. [Структура пакета](#3-структура-пакета)
4. [Установка и обновление](#4-установка-и-обновление)
5. [Как пользоваться в Antigravity и Claude Code](#5-как-пользоваться-в-antigravity-и-claude-code)
6. [Профили маршрутизации подписок (Gemini + Claude)](#6-профили-маршрутизации-подписок-gemini--claude)
7. [Контракты сообщений между ролями](#7-контракты-сообщений-между-ролями)
8. [Справочник CLI-скриптов](#8-справочник-cli-скриптов)
9. [Специфика Java и Go проектов](#9-специфика-java-и-go-проектов)
10. [Трекинг и отчёты](#10-трекинг-и-отчёты)
11. [Проверка и тесты](#11-проверка-и-тесты)

---

## 1. Как устроен граф выполнения

```mermaid
flowchart TD
    U["Пользователь: задача"] --> T{"Triage: оценка сложности"}

    T -->|"Тривиальная (1 файл, <=20 строк)"| FP["Fast-Path: сразу Coder + Verify Gate"]
    T -->|"Неясные требования / риски"| GM["Skill: grill_me (3-5 вопросов до кода)"]
    T -->|"Чёткое ТЗ"| CM["Context Map: repo_map.py (0 токенов)"]
    GM --> CM

    CM --> ORC["Orchestrator (старшая модель): план DAG + TaskPacket + DoD, код НЕ пишет"]

    ORC -->|"TaskPacket"| COD["Coder (младшая модель / 2-я подписка): чистая сессия"]
    FP --> COD

    COD -->|"WorkReport (<=5 строк)"| VG["Verify Gate: verify_gate.py (0 токенов: build/lint/test + git diff)"]

    VG -->|"FAIL и попытка <= 2"| COD
    VG -->|"FAIL и попытка > 2"| ESC{"Escalation в Orchestrator"}
    ESC -->|"Разбить задачу мельче"| ORC
    ESC -->|"Повысить тир модели"| COD

    VG -->|"PASS"| REV["Reviewer (старшая модель): читает ТОЛЬКО TaskPacket + DoD + git diff"]

    REV -->|"APPROVE"| TRK["Tracker: запись результата"]
    REV -->|"SMALL FIX (<=20 строк, <=2 файла)"| VG2["Повторный Verify Gate (0 токенов)"]
    VG2 -->|"PASS"| TRK
    VG2 -->|"FAIL"| COD
    REV -->|"REJECT (список file:line)"| COD

    TRK --> MORE{"Есть ещё подзадачи?"}
    MORE -->|"Да"| ORC
    MORE -->|"Нет"| DONE["Финальный Verify Gate + tracker.py report"]
```

### Роли и их границы
| Роль | Что делает | Что строго запрещено |
| :--- | :--- | :--- |
| **Orchestrator** | Оценивает сложность, запускает `grill_me`, изучает `repo_map`, разбивает работу на DAG подзадач, выпускает `TaskPacket` и решает эскалации. | Писать продуктовый код, массово читать весь репозиторий целиком. |
| **Coder** | Работает в чистой эфемерной сессии по одному `TaskPacket`, правит только `editable_files`, возвращает компактный `WorkReport`. | Менять файлы вне `editable_files`, пересказывать `git diff` текстом, тащить историю прошлых задач. |
| **Verify Gate** | Детерминированный скрипт (`0 токенов`): автодетект стека, запуск тестов/линтера, сжатие логов ошибок, сбор `git diff`. | Не вызывает LLM вообще. |
| **Reviewer** | Аудит по `TaskPacket + DoD + git diff`. Может сделать мелкий inline-фикс (`<= 20` строк, `<= 2` файла, без смены контрактов) с обязательным повторным прогоном `Verify Gate`. | Переписывать архитектуру под видом мелкой правки или принимать код без повторной проверки после своей правки. |

---

## 2. Главные механизмы экономии токенов

1. **Протокол без сырых логов:** между ролями передаются только структурированные пакеты (`TaskPacket`, `WorkReport`, `ReviewVerdict`, `EscalationNotice`).
2. **Карта репо за 0 токенов (`repo_map.py`):** вместо чтения десятков файлов Оркестратор получает дерево файлов и сигнатуры классов/методов/функций в пределах заданного лимита символов (~500–2500 токенов).
3. **Self-heal без пробуждения старшей модели:** если упал тест или компиляция, сжатый блок ошибки (до 60 строк) идёт напрямую Кодеру (до 2 попыток). Оркестратор и Ревьюер не тратят на это ни токена.
4. **Ревью только по `git diff` + Prompt Cache:** по умолчанию Ревьюер работает в ведущей сессии Оркестратора (`Lead`-режим), используя уже закэшированный контекст задачи и догружая только короткий `git diff`.
5. **Inline-правки Ревьюера:** мелкие баги (опечатка, проверка на `null`/`err`, импорт) Ревьюер исправляет сразу на месте вместо дорогого возврата задачи обратно в Кодер.
6. **Ограниченные ретраи + эскалация:** максимум 2 попытки на дешёвой модели — после этого задача передекомпозируется или поднимается на модель уровнем выше, исключая бесконечные циклы.
7. **Префлайт `grill_me`:** 3–5 вопросов до старта предотвращают самую дорогую ошибку — переписывание неправильно понятой фичи.

---

## 3. Структура пакета

```text
lean-coder/
├── SKILL.md                     # Главный ранбук скилла (читается агентом при активации)
├── README.md                    # Эта документация
├── install.py                   # Установщик/деинсталлятор для Antigravity и Claude Code
├── references/                  # Подгружаются по требованию (progressive disclosure)
│   ├── protocol.md              # Формальные схемы TaskPacket / WorkReport / ReviewVerdict / EscalationNotice
│   ├── grill_me.md              # Протокол префлайт-интервью (3-5 вопросов + ConfirmedSpec)
│   ├── review_checklist.md      # Чеклист diff-ревью и лимиты на inline-правки
│   └── routing.json             # 5 профилей маршрутизации под подписки Gemini и Claude
├── scripts/                     # Python 3.10+ stdlib (0 внешних зависимостей)
│   ├── repo_map.py              # Компактная карта репозитория и сигнатур
│   ├── verify_gate.py           # Автодетект сборки/тестов, обрезка логов, git diff, inline-budget
│   ├── tracker.py               # Логгер ledger.jsonl и генератор Markdown-отчётов
│   └── cli_bridge.py            # Кросс-подписочный мост между `claude` и `gemini` CLI
└── tests/
    └── test_scripts.py          # 11 автотестов (unittest)
```

---

## 4. Установка и обновление

> **Важно для Windows:** всегда запускай скрипты через `python` (а не `python3`, который на Windows часто ведёт на заглушку Microsoft Store).

### Глобальная установка (работает во всех репозиториях)
```bash
# Предпросмотр без изменений (dry-run)
python install.py --target all --dry-run

# Установить только в Antigravity (~/.gemini/config/skills/lean-coder)
python install.py --target antigravity

# Установить только в Claude Code (~/.claude/skills/lean-coder)
python install.py --target claude

# Установить сразу в оба
python install.py --target all
```

### Локальная установка в конкретный репозиторий (для шаринга с командой)
```bash
python install.py --target all --project /path/to/your/repo
```
Скопирует скилл в `.agents/skills/lean-coder` (Antigravity) и `.claude/skills/lean-coder` (Claude Code).

### Обновление и удаление
- **Обновить:** просто повторно запустить ту же команду `install.py` — старая копия заменяется чистой.
- **Удалить:**
  ```bash
  python install.py --target antigravity --uninstall
  python install.py --target claude --uninstall
  ```

---

## 5. Как пользоваться в Antigravity и Claude Code

После установки агент видит `lean-coder` в списке доступных скиллов автоматически (благодаря YAML frontmatter в `SKILL.md`).

### Как активировать в промпте
Можно либо явно сослаться на скилл, либо описать задачу с запросом на оркестрацию:

- **Стандартная задача (внутри текущей подписки):**
  > «Используй скилл `lean-coder`: добавь идемпотентность по `Idempotency-Key` в `OrderController` и покрой unit-тестами.»
- **С принудительным префлайт-интервью (`grill_me`):**
  > «Запусти `lean-coder` с `grill_me`: нужно перевести расчёт скидок в `PricingService` на новую модель тарифов.»
- **С балансировкой двух подписок (Gemini + Claude):**
  > «Работай по `lean-coder` в профиле `hybrid-gemini-lead`: план и ревью делай здесь, а кодинг делегируй в Claude CLI.»
  *(или в Claude Code: «Работай по `lean-coder` в профиле `hybrid-claude-lead`: делегируй кодинг в Gemini CLI.»)*
- **Быстрая правка (Fast-Path):**
  > «Через `lean-coder`: поправь обработку пустого `userId` в `AuthService.java`, без лишних кругов.»

---

## 6. Профили маршрутизации подписок (Gemini + Claude)

Базовые профили заданы в [`references/routing.json`](./references/routing.json):

| Профиль | Orchestrator | Coder (1–2 попытки) | Coder (эскалация) | Reviewer | Когда выбирать |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `antigravity-native` *(по умолчанию)* | `inherit` (старшая) | Субагент `flash` (`flash_lite` для мелочей) | Субагент `pro` | `lead` (общий кэш) | Работаешь в Antigravity, хочешь тратить подписку экономно |
| `claude-native` | `opus` | Субагент `haiku` | Субагент `sonnet` | `lead` (`opus`) | Работаешь в Claude Code внутри подписки Claude |
| `hybrid-claude-lead` | Claude (`opus`) | Gemini CLI (`gemini-2.5-flash`) через `cli_bridge.py` | Claude (`sonnet`) | `lead` (`opus`) | Хочешь экономить лимит Claude на генерации кода за счёт подписки Gemini |
| `hybrid-gemini-lead` | Antigravity (`pro`) | Claude CLI (`haiku`) через `cli_bridge.py` | Antigravity (`pro`) | `lead` (`pro`) | Хочешь разгрузить лимит Gemini за счёт подписки Claude |
| `economy` | `sonnet` | `flash_lite` | `flash` | `lead` (`sonnet`) | Максимальная экономия квот на рутинных задачах |

### Переопределение под конкретный проект
Создай файл `<repo>/.lean-coder/routing.json` — он переопределяет дефолтный профиль и лимиты (`max_attempts`, `reviewer_inline_fix_max_lines`, `isolated_reviewer: true/false` и т.д.) локально для этого репозитория.

---

## 7. Контракты сообщений между ролями

Полные схемы и примеры описаны в [`references/protocol.md`](./references/protocol.md). Кратко:

- **`TaskPacket` (Orchestrator -> Coder):** `task_id`, `goal`, `read_only_context` (пути + диапазоны строк), `editable_files`, `constraints`, `dod`, `verify_cmd`, `max_attempts`. Целевой размер `<= 400` токенов.
- **`WorkReport` (Coder -> Gate / Reviewer):** `task_id`, `status` (`DONE` | `BLOCKED`), `changed_files`, `summary` (`<= 5` строк), `notes`. Дифф не вставляется — его собирает `verify_gate.py`.
- **`ReviewVerdict` (Reviewer -> Orchestrator / Coder):** `verdict` (`APPROVE` | `FIXED_AND_APPROVED` | `REJECT`), `inline_fixes`, `issues` (`[{file, line, severity, exact_fix}]`).
- **`EscalationNotice` (Gate / Coder -> Orchestrator):** причина, сжатая ошибка, рекомендация (`UPGRADE_MODEL` | `SPLIT_TASK` | `NEED_USER_INPUT`).

---

## 8. Справочник CLI-скриптов

Все скрипты можно запускать вручную для отладки или напрямую из агента.

### `scripts/repo_map.py` — карта репозитория
```bash
# Карта всего проекта с бюджетом 12 000 символов (~3000 токенов)
python scripts/repo_map.py --root /path/to/repo --max-chars 12000

# Фокус на конкретный модуль монорепозитория
python scripts/repo_map.py --root /path/to/repo --focus services/billing

# Только дерево файлов без сигнатур / JSON-вывод
python scripts/repo_map.py --root /path/to/repo --no-symbols
python scripts/repo_map.py --root /path/to/repo --json
```

### `scripts/verify_gate.py` — детерминированный шлюз проверки
```bash
# Автодетект стека + запуск проверок + git diff для Ревьюера
python scripts/verify_gate.py --root /path/to/repo --with-diff

# Явная команда проверки (например, точечный тест в Gradle/Go)
python scripts/verify_gate.py --root /path/to/repo --cmd "./gradlew test --tests *AuthServiceTest"

# Проверка после inline-правки Ревьюера (контроль лимита <=20 строк и <=2 файлов)
python scripts/verify_gate.py --root /path/to/repo --check-inline-limit --inline-max-lines 20 --inline-max-files 2
```
Коды возврата: `0` — `PASS`, `1` — `FAIL` (вывод уже очищен и сжат до сути ошибки), `2` — команда проверки не обнаружена.

### `scripts/tracker.py` — трекинг и отчёты
```bash
# 1. Инициализировать запуск (печатает run_id)
python scripts/tracker.py init --root . --goal "Add Idempotency-Key" --profile antigravity-native

# 2. Записать шаг
python scripts/tracker.py log --root . --run <run_id> --task T-01 --role coder --model flash --status pass --attempt 1 --auto-diff

# 3. Сформировать отчёт и сохранить в summary.md
python scripts/tracker.py report --root . --run <run_id> --write

# Посмотреть последний отчёт или список запусков
python scripts/tracker.py report --root . --latest
python scripts/tracker.py list --root .
```

### `scripts/cli_bridge.py` — мост между `claude` и `gemini` CLI
```bash
# Проверить наличие локальных бинарников (python, git, claude, gemini)
python scripts/cli_bridge.py --check

# Dry-run: проверить команду и оценку токенов промпта без реального вызова LLM
python scripts/cli_bridge.py run --provider claude --model haiku --packet task.yaml --cwd . --dry-run

# Боевой вызов с автоматическим парсингом токенов и записью в tracker.py
python scripts/cli_bridge.py run --provider gemini --model gemini-2.5-flash --packet task.yaml --cwd . --run <run_id> --task T-01 --attempt 1
```

---

## 9. Специфика Java и Go проектов

Скрипты специально оптимизированы под Java и Go бэкенды:
- **Java (`repo_map.py`):** извлекает `package`, Spring/JPA-аннотации (`@RestController`, `@Service`, `@Repository`, `@Component`, `@Configuration`, `@Entity`, `@FeignClient`, `@GrpcService`), объявления `class`/`interface`/`record`/`enum` и `public`/`protected` методы, игнорируя `target/`, `build/`, `.gradle/`.
- **Java (`verify_gate.py`):** в приоритете использует проектные обёртки `gradlew.bat` / `./gradlew` и `mvnw.cmd` / `./mvnw` (не требуя глобальных `gradle`/`mvn` в PATH), вырезает `[INFO] Downloading...`, `UP-TO-DATE` и фреймворковые фреймы стектрейсов (`org.junit.*`, `jdk.internal.*`, `org.apache.maven.surefire.*`, `org.springframework.cglib.*`), оставляя ваш код и `AssertionError`/`Caused by:`.
- **Go (`repo_map.py` и `verify_gate.py`):** извлекает `package`, экспортируемые `type ... struct/interface`, функции и методы ресиверов; запускает `go vet ./...` и `go test ./...` с сохранением блоков `--- FAIL:`.

---

## 10. Трекинг и отчёты

Все данные запусков складываются в `<repo>/.lean-coder/runs/<run_id>/`:
- `meta.json` — цель, профиль, время старта.
- `ledger.jsonl` — пошаговый append-only журнал (роль, модель, бэкенд, попытка, статус, время, размер diff, токены).
- `summary.md` — итоговый Markdown-отчёт (таблица по ролям/моделям, процент прохождения с 1-й попытки, количество спасённых кругов через Verify Gate и inline-правки Ревьюера).

**Рекомендация:** добавь `.lean-coder/` в глобальный или проектный `.gitignore`, чтобы рабочие журналы не попадали в коммиты.

**Про точность токенов:**
- При делегировании через `cli_bridge.py` (`claude -p --output-format json` / `gemini -p --output-format json`) пишутся **точные токены** (`input`, `output`, `cached` и `cost_usd`).
- Для нативных субагентов внутри IDE-подписок хост не отдаёт биллинг скрипту, поэтому трекер фиксирует **точные операционные метрики** (попытки, время, diff, спасённые круги) и детерминированную **оценку объёма пакетов (`~tokens`)**.

---

## 11. Проверка и тесты

Запуск полного набора unit/integration-тестов (проверяют `SKILL.md`, `routing.json`, `repo_map`, `verify_gate`, `tracker`, `cli_bridge`, `install`):

```bash
python -m unittest discover -s tests -v
```
