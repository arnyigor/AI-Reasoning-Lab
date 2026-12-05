# Пилотная калибровка Coding Generator (P2.2)

Манифест одинаковых задач для трёх моделей. Полный бенчмарк автоматически не
запускается: команды приведены для ручного запуска.

## Манифест

* файл: `baselogic/tests/plugins/coding/manifests/pilot_20260101.json`
* `manifest_id`: `75859803fb1ba44a`
* seed: `20260101`, 10 пар (шаблон, уровень) × 2 варианта = **20 кейсов**
* версии: генератор `2.2.0`, валидатор `1.2.0`, scoring `1.0.0`
* шаблоны: `cart` (component, L1), `inventory`/`scheduler`/`booking` (application, L1–L3)
* оба варианта бизнес-правила покрыты манифестом (`round/ceil`, `error/backorder`,
  `lexicographic/fifo`, `half_open/inclusive`)

Проверки манифеста: `pytest tests/test_coding_manifest.py` (совпадение с
пересборкой, воспроизводимость prompt/сценария/спецификации, покрытие вариантов).

## Модели (3 уровня)

Названия подставить под доступные провайдеру; на этой машине локальный сервер
(`127.0.0.1:8091`) не запущен, OpenRouter доступен (428 моделей).

| Роль | Пример класса | Идентификатор |
|---|---|---|
| small | 3–8B | `<SMALL_MODEL>` |
| medium | 20–35B | `<MEDIUM_MODEL>` |
| large | 70B+ / frontier | `<LARGE_MODEL>` |

## Запросы

* 20 кейсов × 3 модели = **60 запросов**, по одному ответу на кейс;
* без автоматического исправления: неудачный кейс не перезапрашивается;
* `temperature=0`, `max_tokens>=3072` (многофайловые ответы L3 длиннее);
* один и тот же prompt (гарантирован манифестом и проверкой `prompt_sha256`).

## Конфигурация запуска

```bash
# 1) манифест пилота (обязательно: фиксирует набор и порядок кейсов)
export BC_CODING_MANIFEST=baselogic/tests/plugins/coding/manifests/pilot_20260101.json
export BC_TESTS_TO_RUN="t_coding"
export BC_RUNS_PER_TEST=20          # 20 кейсов на модель (по числу кейсов манифеста)

# 2) явный opt-in нативного исполнения (не включается автоматически)
export BC_ALLOW_UNSAFE_EXECUTION=1

# 3) модели (пример: одна за прогон)
export BC_MODELS_0_NAME="<MODEL_ID>"
export BC_MODELS_0_CLIENT_TYPE="openai_compatible"
export BC_MODELS_0_API_BASE="https://openrouter.ai/api/v1"
export BC_MODELS_0_API_KEY="<ключ>"
export BC_MODELS_0_GENERATION_MAX_TOKENS="3072"
export BC_MODELS_0_GENERATION_TEMPERATURE="0"

# 4) отдельный каталог результатов, чтобы не перезаписать историю
python scripts/run_baselogic_benchmark.py
```

Результаты пишутся в `results/raw/*.json` новыми файлами: существующие не
перезаписываются. Отчёт по пилоту:

```bash
python scripts/coding_pilot_report.py   --manifest baselogic/tests/plugins/coding/manifests/pilot_20260101.json   --results results/raw
```

## Ожидаемый формат отчёта

```
модель              кейсов  Pass Rate  Mean Score  Coverage
...
## Семейство            (mean_score по component/application)
## Шаблон/уровень       (mean_score по каждой паре)
## Уровень              (mean_score по L1/L2/L3)
## Ошибки по классам    (compile, runtime, format, business_rule,
                        persistence, execution, infra)
## Время и токены       (среднее время, средние токены; PP/TG/TTFT — если есть)
```

## Важно

* Нативное исполнение **не изолирует** файловую систему и сеть: Job Objects дают
  лимиты памяти/процессов, но не песочницу. `BC_ALLOW_UNSAFE_EXECUTION=1`
  включается только вручную, записи помечаются `unsafe_execution=true` и по
  умолчанию не входят в официальный рейтинг.
* Coverage считается относительно манифеста (10 пар), а не по присутствующим
  записям; записи других `manifest_id` в метрики не попадают.
