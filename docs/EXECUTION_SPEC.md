# Спецификация исполнения сгенерированного кода

Область: `baselogic/core/isolated_runner.py`, `baselogic/core/execution_backends.py`.
Версия контракта: P1.1.

## Backend'ы

| Backend | Изоляция | Для чего | Как включается |
|---|---|---|---|
| `container` | ФС контейнера, `--network=none`, лимиты ядра | недоверенный код модели | автоматически, если CLI и образ доступны |
| `process` | временный каталог + очищенное окружение + guard (только Python) | доверенный код, диагностика, тесты | `trusted=True` **или** явный opt-in `BC_ALLOW_UNSAFE_EXECUTION=1` |

Правила выбора:

1. `backend=None` → контейнер, если он доступен.
2. Контейнера нет и код недоверенный и нет opt-in → статус `ISOLATION_UNAVAILABLE`
   (проблема окружения, из рейтинга исключается). **Автоматического отката на
   локальный процесс нет.**
3. `backend="process"` без `trusted=True` и без opt-in → `ISOLATION_UNAVAILABLE`.
4. Opt-in пишется в лог как предупреждение: он для разработки, а не для прогонов.

Контейнерный backend использует:

```
docker run --rm --network=none --memory=<M>m --memory-swap=<M>m --cpus=<N>
           --pids-limit=<P> --read-only --tmpfs /tmp:rw,size=64m
           --cap-drop=ALL --security-opt=no-new-privileges
           -v <workdir>:/work -w /work <image> sh -lc "<cmd>"
```

Образы задаются переменными `BC_CONTAINER_IMAGE_PYTHON` (по умолчанию
`python:3.12-slim`), `BC_CONTAINER_IMAGE_JAVASCRIPT` (`node:22-slim`),
`BC_CONTAINER_IMAGE_KOTLIN` (`eclipse-temurin:17-jdk`). Отсутствие образа —
`ISOLATION_UNAVAILABLE`, автоматический `docker pull` не выполняется.

`probe_container(deep=True)` запускает self-test внутри контейнера:
недоступность хостовых файлов, отсутствие сети, срабатывание лимита памяти.

## Языки и форматы

| Язык | Точка входа по умолчанию | Форматы | Компилятор |
|---|---|---|---|
| Python | `main.py` | многофайловый проект, импорты соседних модулей | `py_compile` (только синтаксис) |
| JavaScript | `main.mjs` (ESM) / `main.cjs` (CJS) | `module_format="esm"` (по умолчанию) или `"cjs"` | нет |
| TypeScript | `main.ts` | `module_format="cjs"` (по умолчанию) или `"esm"` (tsc + `package.json {"type":"module"}`) | `tsc` |
| Kotlin | `Main.kt` | многофайловый проект, класс точки входа `<Имя>Kt` | `kotlinc` (PATH, `BC_KOTLINC` или Android Studio) |

Неизвестный `module_format` → `SETUP_ERROR`. Файлы проекта (`files=...`) не могут
выходить за пределы рабочего каталога: абсолютные пути и `..` запрещены.

Kotlin: `test_code` пишется в отдельный файл `TrustedTests.kt` с собственным
`fun main()`, точка входа — `TrustedTestsKt`; код модели не должен содержать
`fun main()` в этом режиме.

## Лимиты

| Лимит | Значение по умолчанию | Статус при превышении |
|---|---|---|
| время | 20 с (компиляция — не менее 180 с) | `TIMEOUT` |
| RSS-память | 512 МБ (компиляция — не менее 2048 МБ) | `MEMORY_LIMIT` |
| процессы в дереве | 32 | `PROCESS_LIMIT` |
| CPU-время | не ограничено (`cpu_limit_s=None`) | `CPU_LIMIT` |
| объём stdout/stderr | 64 КБ на поток | `OUTPUT_LIMIT`, `truncated=True` |

Память процесса измеряется опросом RSS дерева каждые 20 мс и убийством дерева при
превышении; в контейнере дополнительно действует лимит ядра (`--memory`).

## Целостность вердикта

Доверенный хвост с тестами печатает одноразовый маркер
`__BC_TESTS_COMPLETED__ <nonce>` (nonce случайный на каждый запуск, в файлы не
попадает). Итог:

* код возврата 0 **и** маркер есть → `OK`;
* код возврата ≠ 0 → `RUNTIME_ERROR`;
* код возврата 0, но маркера нет (например, `sys.exit(0)`/`os._exit(0)` в коде
  модели) → `TESTS_NOT_COMPLETED`, успехом не считается.

Тесты берутся из набора задач (доверенные), а не из ответа модели, и
вычисляются отдельными доверенными проверками. Остаточный риск: код модели
исполняется в одном процессе с доверенным хвостом, поэтому теоретически может
интроспектировать его состояние. Полная независимость требует выноса тестов в
отдельный процесс/сервис — задача следующего этапа.

## Статусы

`OK`, `COMPILE_ERROR`, `RUNTIME_ERROR`, `TIMEOUT`, `MEMORY_LIMIT`,
`OUTPUT_LIMIT`, `PROCESS_LIMIT`, `CPU_LIMIT`, `TESTS_NOT_COMPLETED` — вина
модели (влияют на рейтинг).

`COMPILER_MISSING`, `SETUP_ERROR`, `ISOLATION_UNAVAILABLE` — проблемы окружения
(`is_environment_problem()`), в рейтинг не попадают.
