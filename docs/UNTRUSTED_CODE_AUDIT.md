# Аудит мест исполнения недоверенного кода

Дата среза: ветка `feature/plugin-infrastructure`, после P1.2 (нативный backend с Job Objects, контейнер — экспериментальный).
Область: `baselogic/tests/**`, `baselogic/core/**`.

Классификация:

* **EXEC-MIGRATED** — код модели исполняется общим изолированным исполнителем.
* **EXEC-DISABLED** — исполнение в процессе теста осталось в коде, но плагин
  исключён из discovery (файл начинается с `_`) до миграции.
* **SYNTAX** — только проверка синтаксиса/статический анализ; доказательством
  работоспособности не считается.
* **INFRA** — подпроцесс не для исполнения кода модели (git clone, инвентаризация).
* **NONE** — совпадение по тексту (комментарий, докстринг, имя переменной).

## Что исполняет код модели

| Файл | Как | Статус |
|---|---|---|
| `baselogic/tests/t03_code_gen.py` | `run_code("python", ...)` + доверенный хвост с assert-тестами; `exec`/`eval` удалены | **EXEC-MIGRATED (P1.1)** |
| `baselogic/tests/plugins/t_instructions_code.py` | `run_code(...)` для python/javascript; `compile()` только в `_check_syntax` | **EXEC-MIGRATED (P1) + SYNTAX** |
| `baselogic/tests/plugins/_t_neural_labyrinth.py` | `compile()` + `exec()` в процессе, таймаут через `thread.join` | **EXEC-DISABLED (P1.1)** |
| `baselogic/tests/plugins/_t_mvc_complex_code_problem.py` | `exec()` кода модели и тестов в процессе | **EXEC-DISABLED (P1.1)** |
| `baselogic/tests/plugins/_t_spreadsheet_codegen.py` | `subprocess.run(python -I ...)` с полным `os.environ`, без лимитов | **EXEC-DISABLED (P1.1)** |
| `baselogic/tests/plugins/_t_kotlin_code.py` | `JVMRunner` (kotlinc + java) | **EXEC-DISABLED (P1.1)** |
| `baselogic/tests/plugins/_t_kotlin_repo_edit.py` | `execute_kotlin_code` → `JVMRunner` | **EXEC-DISABLED (P1.1)** |
| `baselogic/tests/plugins/_t_complex_code_problem.py` | `exec()` кода модели и тестов | **EXEC-DISABLED (P0)** |
| `baselogic/core/jvm_runner.py` | `kotlinc` + `java`; используется только отключёнными плагинами | **EXEC (subprocess), вне активного набора** |
| `baselogic/core/isolated_runner.py` | единая точка исполнения: контейнер или процесс | **INFRA (исполнитель)** |

## Не является исполнением кода модели

| Файл | Что делает |
|---|---|
| `t_async_context_hell.py`, `t_async_race_bug_hunt.py`, `t_kmp_compose_bug_hunt.py` | `git clone` тестового репозитория |
| `baselogic/core/system_checker.py` | инвентаризация системы (nvidia-smi, wmic и т.п.) |
| `baselogic/core/preflight.py` | опрос версий инструментов (`--version`) |
| `baselogic/core/safe_evaluator.py` | AST-вычислитель; `eval()` только в докстринге |
| `baselogic/core/llama_cpp_log_parser.py` | совпадение по слову `eval` в комментарии |

## Гарантии и ограничения исполнителя (P1.1)

Обеспечено на контейнерном backend'е: отдельная ФС, `--network=none`, лимиты
CPU/памяти/PID ядром, read-only корень, без capabilities.

Обеспечено на процессном backend'е (доверенный код / явный opt-in): временный
рабочий каталог, очищенное окружение (без секретов), лимиты времени, RSS-памяти,
числа процессов, CPU-времени и объёма вывода, гарантированное убийство дерева
процессов, проверка целостности вердикта одноразовым маркером.

Не обеспечено (осознанно, зафиксировано):

1. `subprocess` — не песочница: без контейнера ФС и сеть не изолированы ОС.
2. Python-guard (пути вне рабочего каталога, не-loopback соединения) —
   best-effort: обходится через `ctypes`/`os.system`.
3. Loopback-соединения разрешены: их требует self-pipe `asyncio` на Windows.
4. Для Node/TypeScript/Kotlin в процессном backend'е guard отсутствует; эти языки
   безопасны только в контейнере.
5. Лимит памяти — опрос RSS дерева каждые 20 мс: всплеск между опросами может
   проскочить.
6. Код модели исполняется в одном процессе с доверенным хвостом тестов, поэтому
   теоретически может интроспектировать его состояние. Отдельный процесс для
   тестов — задача следующего этапа.

## Изменения P1.2

* `t03_code_gen` — единственный оставшийся активный плагин, исполняющий код модели;
  он исполняется через `isolated_runner` (нативный backend с Job Object, при
  доступном контейнере — контейнер). `exec`/`eval` в процессе теста нет.
* Внешний доверенный валидатор (`validated_execution.py`) вообще не даёт модели
  видеть ожидаемые значения: вердикт считается на хосте по данным её ответов.
* Небезопасный запуск (нативный backend через opt-in) помечается
  `unsafe_execution=true` и исключается из официального рейтинга
  (`BC_RATING_INCLUDE_NATIVE=1` — осознанное включение).
* Эвристика «exit code 137/139 = OOM» удалена: статус памяти определяется
  фактическим срабатыванием лимита (Job Object / docker), а не кодом выхода.
