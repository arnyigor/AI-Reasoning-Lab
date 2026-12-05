# Аудит мест исполнения недоверенного кода

Дата среза: коммит `feature/plugin-infrastructure` (после P0 `44634ee`).
Область: `baselogic/tests/**`, `baselogic/core/**`.

Классификация:

* **EXEC** — исполняется код, сгенерированный моделью (или его тесты).
* **SYNTAX** — только проверка синтаксиса/статический анализ; доказательством работоспособности не считается.
* **INFRA** — подпроцесс не для исполнения кода модели (git clone, инвентаризация системы).
* **NONE** — совпадение по тексту (комментарий, докстринг, имя переменной `eval_match`).

## Что реально исполняет код модели

| Файл | Строки | Способ | Статус |
|---|---|---|---|
| `baselogic/tests/plugins/t_instructions_code.py` | 1069 | `compile()` в `_check_syntax` | **SYNTAX** |
| `baselogic/tests/plugins/t_instructions_code.py` | `_run_functional_test` | `run_code()` — изолированный процесс | **EXEC → переведено на общий исполнитель (P1)** |
| `baselogic/tests/t03_code_gen.py` | 160, 179, 228–229, 375, 467 | `exec(compile(...))` в процессе теста, ограниченный `SAFE_BUILTINS`, `eval()` для тест-выражения | **EXEC (in-process) — требует миграции** |
| `baselogic/tests/plugins/t_mvc_complex_code_problem.py` | 233–234, 253 | `exec()` кода модели и тестов в процессе | **EXEC (in-process)** |
| `baselogic/tests/plugins/t_neural_labyrinth.py` | 249, 469 | `compile()` + `exec()`, таймаут через `thread.join` (поток не убивается) | **EXEC (in-process)** |
| `baselogic/tests/plugins/t_spreadsheet_codegen.py` | 309 | `subprocess.run(python -I ...)` в temp-каталоге, но с полным `os.environ` (секреты видны), без лимитов памяти/вывода | **EXEC (subprocess, слабая изоляция)** |
| `baselogic/core/jvm_runner.py` | 209, 229 | `kotlinc` + `java` (рантайм для kotlin-задач) | **EXEC (subprocess)** |
| `baselogic/tests/plugins/_t_complex_code_problem.py` | 138, 145 | `exec()` кода модели и тестов | **EXEC (in-process), плагин отключён в P0** |

## Не является исполнением кода модели

| Файл | Строки | Что делает |
|---|---|---|
| `t_async_context_hell.py` | 203 | `git clone` тестового репозитория |
| `t_async_race_bug_hunt.py` | 206 | `git clone --depth 1` тестового репозитория |
| `t_kmp_compose_bug_hunt.py` | 186 | `git clone` тестового репозитория |
| `baselogic/core/system_checker.py` | 158–610 | инвентаризация системы (nvidia-smi, lscpu, wmic и т.п.) |
| `baselogic/core/preflight.py` | 78 | опрос версий инструментов (`--version`) |
| `baselogic/core/safe_evaluator.py` | 10 | AST-вычислитель; `eval()` только в докстринге |
| `baselogic/core/llama_cpp_log_parser.py` | 111 | совпадение по слову `eval` в комментарии |
| `baselogic/core/isolated_runner.py` | 301 | сам исполнитель (P1): запускает изолированные процессы |

## Известные ограничения текущего исполнителя

1. `subprocess` не является песочницей: файловая система и сеть не изолируются ОС.
2. Для Python включён best-effort guard: запрет `open()`/`os.open()` вне рабочего каталога,
   исходящих соединений и `bind` на не-loopback адреса. Обходится через `ctypes`/`os.system`.
3. Loopback-соединения остаются разрешёнными: их требует self-pipe `asyncio` на Windows.
4. Для Node/TypeScript/Kotlin guard отсутствует: там доступны файловая система и сеть.
5. Лимит памяти измеряется по RSS дерева процессов с частотой опроса 20 мс, поэтому
   кратковременный всплеск между опросами может остаться незамеченным.
