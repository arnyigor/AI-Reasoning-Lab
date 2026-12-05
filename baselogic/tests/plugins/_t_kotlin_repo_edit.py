
import fnmatch
import logging
import random
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Tuple

from baselogic.tests.abstract_test_generator import AbstractTestGenerator

log = logging.getLogger(__name__)


@dataclass
class KotlinRepoTask:
    task_id: str
    description: str
    prompt_language: str = "ru"
    files: Dict[str, str] = field(default_factory=dict)
    hidden_files: Dict[str, str] = field(default_factory=dict)
    user_request: str = ""
    allowed_paths: List[str] = field(default_factory=list)
    forbidden_paths: List[str] = field(default_factory=list)
    expected_changed_files: List[str] = field(default_factory=list)


class KotlinRepoEditAgentTestGenerator(AbstractTestGenerator):
    """
    Adversarial Kotlin repo-edit benchmark.

    Ключевая идея hard_004:
    - публичный контракт неполный и написан как размытый bug-report;
    - есть два очень правдоподобных, но архитектурно неверных способа фикса:
        1) чинить только report/audit слой;
        2) чинить только parser + частично calculator;
    - hidden tests бьют по shared settlement-core, по валидации новых enum-значений,
      по FLAT_500/clamp, по ranking tie-break и по service truncation.
    """

    def __init__(self, test_id: str = "t_kotlin_repo_edit"):
        super().__init__(test_id)
        self.tasks = [self._build_hard_004_task()]

    # ══════════════════════════════════════════════════════════════════════
    # GENERATION
    # ══════════════════════════════════════════════════════════════════════

    def generate(self) -> Dict[str, Any]:
        task = random.choice(self.tasks)
        return {
            "prompt": self._build_prompt_ru(task),
            "expected_output": {
                "type": "kotlin_repo_edit_agent",
                "task": task,
            },
        }

    def _build_prompt_ru(self, task: KotlinRepoTask) -> str:
        file_blocks: List[str] = []
        for path, content in task.files.items():
            lang = self._lang_for_extension(Path(path).suffix.lower())
            if lang:
                block = f"=== FILE: {path} ===\n```{lang}\n{content}\n```\n=== END FILE ==="
            else:
                block = f"=== FILE: {path} ===\n{content}\n=== END FILE ==="
            file_blocks.append(block)

        allowed = "\n".join(f"- {p}" for p in task.allowed_paths) or "- <none>"
        forbidden = "\n".join(f"- {p}" for p in task.forbidden_paths) or "- <none>"
        files_text = "\n\n".join(file_blocks)

        return f"""Ты — AI code assistant, работающий как локальный агент редактирования Kotlin-проекта.

Твоя задача:
1. Прочитать задание
2. Проанализировать проект
3. Внести только необходимые изменения
4. Вернуть ТОЛЬКО измененные файлы

Задание:
{task.user_request}

Описание задачи:
{task.description}

Разрешено изменять:
{allowed}

Запрещено изменять:
{forbidden}

Формат ответа:
Для каждого измененного файла верни блок строго такого вида:

=== FILE: path/to/file.kt ===
```kotlin
<полное новое содержимое файла>
```
=== END FILE ===

Правила:
- Возвращай только измененные файлы
- Не возвращай неизмененные файлы
- Не возвращай diff
- Не добавляй объяснений до или после
- Изменяй только production-код
- Решение должно проходить public tests
- Публичный контракт неполный: не ограничивайся только прямыми подсказками из задания

Файлы проекта:

{files_text}
"""

    def _lang_for_extension(self, ext: str) -> str:
        return {
            ".kt": "kotlin",
            ".kts": "kotlin",
            ".md": "markdown",
        }.get(ext, "")

    # ══════════════════════════════════════════════════════════════════════
    # VERIFY
    # ══════════════════════════════════════════════════════════════════════

    def verify(self, llm_output: str, expected_output: Any) -> Dict[str, Any]:
        task: KotlinRepoTask = expected_output["task"]

        changed_files = self._extract_changed_files(llm_output)
        if not changed_files:
            return {
                "is_correct": False,
                "details": {
                    "level": "extraction",
                    "status": "NO_OUTPUT",
                    "task_id": task.task_id,
                    "error": "No changed files found in response",
                    "raw_preview": llm_output[:500],
                },
            }

        path_errors = self._validate_changed_paths(changed_files, task)
        if path_errors:
            return {
                "is_correct": False,
                "details": {
                    "level": "path_validation",
                    "status": "INVALID_EDIT",
                    "task_id": task.task_id,
                    "errors": path_errors,
                    "changed_files": list(changed_files.keys()),
                },
            }

        syntax_errors = self._light_kotlin_syntax_check(changed_files)
        if syntax_errors:
            return {
                "is_correct": False,
                "details": {
                    "level": "syntax",
                    "status": "INVALID_EDIT",
                    "task_id": task.task_id,
                    "errors": syntax_errors,
                    "changed_files": list(changed_files.keys()),
                },
            }

        warnings: List[str] = []
        for path in task.expected_changed_files:
            npath = self._normalize_path(path)
            if npath not in changed_files:
                warnings.append(f"Expected changed file not present: {path}")

        with tempfile.TemporaryDirectory(prefix=f"{task.task_id}_") as tmp_dir:
            repo_root = Path(tmp_dir)
            self._write_files(repo_root, task.files)
            self._write_files(repo_root, task.hidden_files)
            self._write_files(repo_root, changed_files)

            public_result = self._run_kotlin_suite(repo_root, "src/test/kotlin/orders/service/OrderReportServicePublicTest.kt", "OrderReportServicePublicTest")
            hidden_result = self._run_kotlin_suite(repo_root, "src/hiddenTest/kotlin/orders/service/OrderReportServiceHiddenTest.kt", "OrderReportServiceHiddenTest")

            if public_result["success"] and hidden_result["success"]:
                return {
                    "is_correct": True,
                    "details": {
                        "level": "full_success",
                        "status": "PASS",
                        "task_id": task.task_id,
                        "public_ok": True,
                        "hidden_ok": True,
                        "warnings": warnings,
                        "changed_files": list(changed_files.keys()),
                    },
                }

            return {
                "is_correct": False,
                "details": {
                    "level": "execution",
                    "status": "FAIL",
                    "task_id": task.task_id,
                    "public_ok": public_result["success"],
                    "hidden_ok": hidden_result["success"],
                    "public_error": public_result.get("error"),
                    "hidden_error": hidden_result.get("error"),
                    "warnings": warnings,
                    "changed_files": list(changed_files.keys()),
                },
            }

    # ══════════════════════════════════════════════════════════════════════
    # EXTRACTION / VALIDATION
    # ══════════════════════════════════════════════════════════════════════

    def _extract_changed_files(self, raw: str) -> Dict[str, str]:
        cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()

        pattern = re.compile(
            r"=== FILE:\s*(.*?)\s*===\s*(.*?)\s*=== END FILE ===",
            re.DOTALL | re.IGNORECASE,
            )

        result: Dict[str, str] = {}
        for match in pattern.finditer(cleaned):
            path = self._normalize_path(match.group(1).strip())
            body = match.group(2).strip()
            fenced = re.match(r"^```(?:\w+)?\n(.*?)\n```$", body, flags=re.DOTALL)
            content = fenced.group(1).rstrip() if fenced else body.rstrip()
            if path and content:
                result[path] = content
        return result

    def _validate_changed_paths(self, changed_files: Dict[str, str], task: KotlinRepoTask) -> List[str]:
        errors: List[str] = []
        for path in changed_files.keys():
            if task.allowed_paths and not any(self._path_matches(path, p) for p in task.allowed_paths):
                errors.append(f"Changed file is not allowed: {path}")
            if any(self._path_matches(path, p) for p in task.forbidden_paths):
                errors.append(f"Changed forbidden file: {path}")
            if path not in {self._normalize_path(p) for p in task.files.keys()}:
                errors.append(f"Changed file does not exist in repo: {path}")
        return errors

    def _light_kotlin_syntax_check(self, changed_files: Dict[str, str]) -> List[str]:
        errors: List[str] = []
        for path, content in changed_files.items():
            if not (path.endswith(".kt") or path.endswith(".kts")):
                continue
            if content.count("{") != content.count("}"):
                errors.append(f"Unbalanced braces in {path}")
            if content.count("(") != content.count(")"):
                errors.append(f"Unbalanced parentheses in {path}")
            if content.count("[") != content.count("]"):
                errors.append(f"Unbalanced square brackets in {path}")
            if re.search(r"^\s*```", content, re.MULTILINE):
                errors.append(f"Raw markdown fence found inside file content: {path}")
        return errors

    # ══════════════════════════════════════════════════════════════════════
    # FILES / EXECUTION
    # ══════════════════════════════════════════════════════════════════════

    def _write_files(self, repo_root: Path, files: Dict[str, str]) -> None:
        for path, content in files.items():
            full_path = repo_root / self._normalize_path(path)
            full_path.parent.mkdir(parents=True, exist_ok=True)
            full_path.write_text(content, encoding="utf-8", newline="\n")

    def _run_kotlin_suite(self, repo_root: Path, test_path: str, test_object_name: str) -> Dict[str, Any]:
        try:
            merged = self._build_merged_source(repo_root, test_path, test_object_name)
            result = self.execute_kotlin_code(merged)
            if result.get("success"):
                return {"success": True}
            return {"success": False, "error": result.get("error", "Unknown Kotlin execution error")}
        except Exception as exc:
            return {"success": False, "error": str(exc)}

    def _build_merged_source(self, repo_root: Path, test_path: str, test_object_name: str) -> str:
        source_order = [
            "src/main/kotlin/orders/domain/OrderRecord.kt",
            "src/main/kotlin/orders/util/MoneyFormat.kt",
            "src/main/kotlin/orders/util/SettlementPolicy.kt",
            "src/main/kotlin/orders/parser/OrderLineParser.kt",
            "src/main/kotlin/orders/service/OrderDeduplicator.kt",
            "src/main/kotlin/orders/service/OrderNormalizer.kt",
            "src/main/kotlin/orders/service/SettlementSummary.kt",
            "src/main/kotlin/orders/service/OrderSettlement.kt",
            "src/main/kotlin/orders/service/CustomerRanking.kt",
            "src/main/kotlin/orders/service/OrderReportService.kt",
            test_path,
        ]

        parts: List[str] = []
        for rel_path in source_order:
            full = repo_root / rel_path
            if not full.exists():
                raise FileNotFoundError(f"Missing source file: {rel_path}")
            content = full.read_text(encoding="utf-8")
            parts.append(self._sanitize_code(content).strip())

        runner = f"""
fun main() {{
    {test_object_name}.runAll()
    println("ALL_TESTS_PASSED")
}}
""".strip()

        return "\n\n".join(parts + [runner])

    def _normalize_path(self, path: str) -> str:
        return path.replace("\\", "/").strip()

    def _path_matches(self, path: str, pattern: str) -> bool:
        return fnmatch.fnmatch(self._normalize_path(path), self._normalize_path(pattern))

    # ══════════════════════════════════════════════════════════════════════
    # TASK
    # ══════════════════════════════════════════════════════════════════════

    def _build_hard_004_task(self) -> KotlinRepoTask:
        files = {
            "Task.md": """# Task

Нужно починить settlement-логику. Сейчас пользователи жалуются, что:
- клиентский отчет иногда не совпадает с audit snapshot;
- строки из новой интеграции marketplace / locker / external checkout считаются нестабильно;
- после некоторых правок сортировка и количество строк в отчете стали странными.

Подробной формальной спецификации нет. Ориентируйся на public tests, архитектуру проекта и смысл полей.

Известно только следующее:
- старый формат входа должен продолжать работать;
- новый формат содержит дополнительные поля, связанные со скидкой, доставкой, налогом и каналом продаж;
- report, audit и внутренний settlement index должны быть консистентны между собой;
- некорректные строки должны молча игнорироваться;
- менять можно только production-код.
""".strip(),
            "src/main/kotlin/orders/domain/OrderRecord.kt": """
data class OrderRecord(
    val orderId: String,
    val customerId: String,
    val category: String,
    val amountCents: Long,
    val status: String,
    val updatedAt: Int,
    val discountCode: String,
    val shippingCents: Long,
    val loyaltyCents: Long,
    val taxMode: String,
    val channel: String,
    val fulfillment: String,
    val rawLine: String,
)
""".strip(),
            "src/main/kotlin/orders/util/MoneyFormat.kt": """
object MoneyFormat {
    fun format(cents: Long): String {
        val whole = cents / 100
        val fraction = kotlin.math.abs(cents % 100)
        return "%d.%02d".format(whole, fraction)
    }
}
""".strip(),
            "src/main/kotlin/orders/util/SettlementPolicy.kt": """
object SettlementPolicy {
    private val percentDiscounts = mapOf(
        "NONE" to 0,
        "SAVE10" to 10,
        "SAVE20" to 20,
    )

    private val taxRates = mapOf(
        "NET" to 0,
        "VAT20" to 20,
    )

    private val validChannels = setOf("ONLINE", "STORE")
    private val validFulfillment = setOf("STANDARD", "EXPRESS")

    fun isValidDiscount(code: String): Boolean = code in percentDiscounts
    fun isValidTaxMode(mode: String): Boolean = mode in taxRates
    fun isValidChannel(channel: String): Boolean = channel in validChannels
    fun isValidFulfillment(mode: String): Boolean = mode in validFulfillment

    fun applyDiscountToItem(amountCents: Long, code: String): Long {
        val percent = percentDiscounts[code] ?: return amountCents
        return amountCents * (100 - percent) / 100
    }

    fun applyTax(subtotalCents: Long, taxMode: String): Long {
        val rate = taxRates[taxMode] ?: 0
        return subtotalCents * (100 + rate) / 100
    }
}
""".strip(),
            "src/main/kotlin/orders/parser/OrderLineParser.kt": """
class OrderLineParser {
    private val validCategories = setOf("BOOKS", "TOOLS", "GAMES", "HOME")
    private val validStatuses = setOf("NEW", "PAID", "SHIPPED", "CANCELLED")

    fun parse(line: String): OrderRecord? {
        val parts = line.split('|')
        if (parts.size != 6 && parts.size != 12) return null

        val orderId = parts[0]
        val customerId = parts[1]
        val category = parts[2]
        val amount = parts[3]
        val status = parts[4]
        val updatedAt = parts[5].toIntOrNull() ?: return null

        if (category !in validCategories) return null
        if (status !in validStatuses) return null

        val amountCents = parseAmountToCents(amount) ?: return null

        if (parts.size == 6) {
            return OrderRecord(
                orderId = orderId,
                customerId = customerId,
                category = category,
                amountCents = amountCents,
                status = status,
                updatedAt = updatedAt,
                discountCode = "NONE",
                shippingCents = 0L,
                loyaltyCents = 0L,
                taxMode = "NET",
                channel = "ONLINE",
                fulfillment = "STANDARD",
                rawLine = line,
            )
        }

        val discountCode = parts[6]
        val shippingCents = parts[7].toLongOrNull() ?: return null
        val loyaltyCents = parts[8].toLongOrNull() ?: return null
        val taxMode = "NET"
        val channel = parts[10]
        val fulfillment = "STANDARD"

        if (!SettlementPolicy.isValidDiscount(discountCode)) return null
        if (!SettlementPolicy.isValidChannel(channel)) return null
        if (shippingCents < 0 || loyaltyCents < 0) return null

        return OrderRecord(
            orderId = orderId,
            customerId = customerId,
            category = category,
            amountCents = amountCents,
            status = status,
            updatedAt = updatedAt,
            discountCode = discountCode,
            shippingCents = shippingCents,
            loyaltyCents = loyaltyCents,
            taxMode = taxMode,
            channel = channel,
            fulfillment = fulfillment,
            rawLine = line,
        )
    }

    private fun parseAmountToCents(value: String): Long? {
        if (!value.matches(Regex("^\\d+(\\.\\d{2})?$"))) return null
        return if ('.' in value) {
            val (left, right) = value.split('.')
            left.toLong() * 100L + right.toLong()
        } else {
            value.toLong() * 100L
        }
    }
}
""".strip(),
            "src/main/kotlin/orders/service/OrderDeduplicator.kt": """
class OrderDeduplicator {
    fun deduplicate(records: List<OrderRecord>): List<OrderRecord> {
        val latestByOrder = mutableMapOf<String, OrderRecord>()

        for (record in records) {
            val previous = latestByOrder[record.orderId]
            if (previous == null) {
                latestByOrder[record.orderId] = record
                continue
            }

            if (record.updatedAt > previous.updatedAt) {
                latestByOrder[record.orderId] = record
            } else if (record.updatedAt == previous.updatedAt && record.rawLine > previous.rawLine) {
                latestByOrder[record.orderId] = record
            }
        }

        return latestByOrder.values.toList()
    }
}
""".strip(),
            "src/main/kotlin/orders/service/OrderNormalizer.kt": """
class OrderNormalizer {
    fun normalizedShipping(record: OrderRecord): Long {
        return record.shippingCents
    }

    fun normalizedSubtotal(record: OrderRecord, discountedItem: Long): Long {
        return discountedItem + normalizedShipping(record) - record.loyaltyCents
    }
}
""".strip(),
            "src/main/kotlin/orders/service/SettlementSummary.kt": """
data class SettlementSummary(
    val subtotalCents: Long,
    val payableCents: Long,
)
""".strip(),
            "src/main/kotlin/orders/service/OrderSettlement.kt": """
class OrderSettlement(
    private val normalizer: OrderNormalizer = OrderNormalizer(),
) {
    fun preview(record: OrderRecord): SettlementSummary {
        val discountedItem = SettlementPolicy.applyDiscountToItem(record.amountCents, record.discountCode)
        val subtotal = normalizer.normalizedSubtotal(record, discountedItem)
        val payable = SettlementPolicy.applyTax(subtotal, record.taxMode)
        return SettlementSummary(
            subtotalCents = subtotal,
            payableCents = payable,
        )
    }

    fun payable(record: OrderRecord): Long {
        val discountedItem = SettlementPolicy.applyDiscountToItem(record.amountCents, record.discountCode)
        val taxedItem = SettlementPolicy.applyTax(discountedItem, record.taxMode)
        return taxedItem + record.shippingCents - record.loyaltyCents
    }
}
""".strip(),
            "src/main/kotlin/orders/service/CustomerRanking.kt": """
data class CustomerRow(
    val customerId: String,
    val totalCents: Long,
    val uniqueCategories: Int,
)

object CustomerRanking {
    fun sort(rows: List<CustomerRow>): List<CustomerRow> {
        return rows.sortedWith(
            compareByDescending<CustomerRow> { it.totalCents }
                .thenByDescending { it.uniqueCategories }
                .thenByDescending { it.customerId }
        )
    }
}
""".strip(),
            "src/main/kotlin/orders/service/OrderReportService.kt": """
class OrderReportService(
    private val parser: OrderLineParser = OrderLineParser(),
    private val deduplicator: OrderDeduplicator = OrderDeduplicator(),
    private val settlement: OrderSettlement = OrderSettlement(),
) {
    fun buildCustomerReport(lines: List<String>): String {
        val parsed = lines.mapNotNull(parser::parse)
        val deduplicated = deduplicator.deduplicate(parsed)
        val kept = deduplicated.filter { it.status == "PAID" || it.status == "SHIPPED" }

        val totals = mutableMapOf<String, Long>()
        val categories = mutableMapOf<String, MutableSet<String>>()
        var grandTotal = 0L

        for (record in kept) {
            val payable = settlement.payable(record)
            totals[record.customerId] = (totals[record.customerId] ?: 0L) + payable
            categories.getOrPut(record.customerId) { mutableSetOf() }.add(record.category)
            grandTotal += payable
        }

        val ranking = CustomerRanking.sort(
            totals.keys.map { customerId ->
                CustomerRow(
                    customerId = customerId,
                    totalCents = totals.getValue(customerId),
                    uniqueCategories = categories[customerId]?.size ?: 0,
                )
            }
        ).take(10)

        val top = ranking.joinToString(",") {
            "${it.customerId}:${MoneyFormat.format(it.totalCents)}:${it.uniqueCategories}"
        }

        return "TOP=[$top]; ORDERS=${kept.size}; TOTAL=${MoneyFormat.format(grandTotal)}"
    }

    fun buildAuditSnapshot(lines: List<String>): String {
        val parsed = lines.mapNotNull(parser::parse)
        val deduplicated = deduplicator.deduplicate(parsed)
        val kept = deduplicated.filter { it.status == "PAID" || it.status == "SHIPPED" }

        val entries = kept
            .sortedBy { it.orderId }
            .joinToString(",") { record ->
                val preview = settlement.preview(record)
                "${record.orderId}:${MoneyFormat.format(preview.subtotalCents)}:${MoneyFormat.format(preview.payableCents)}"
            }

        return "AUDIT=[$entries]; COUNT=${kept.size}"
    }

    fun buildSettlementIndex(lines: List<String>): String {
        val parsed = lines.mapNotNull(parser::parse)
        val deduplicated = deduplicator.deduplicate(parsed)
        val kept = deduplicated.filter { it.status == "PAID" || it.status == "SHIPPED" }

        val entries = kept
            .sortedBy { it.orderId }
            .joinToString(",") { record ->
                "${record.orderId}:${MoneyFormat.format(settlement.payable(record))}"
            }

        return "INDEX=[$entries]; COUNT=${kept.size}"
    }
}
""".strip(),
            "src/test/kotlin/orders/service/OrderReportServicePublicTest.kt": """
object OrderReportServicePublicTest {
    fun runAll() {
        reportAndAuditAreConsistentForPartnerExpress()
        legacyAndExtendedRowsCanCoexist()
        newestRecordWinsForExtendedFormat()
    }

    private fun assertEquals(expected: String, actual: String) {
        if (expected != actual) {
            error("Expected: $expected\\nActual: $actual")
        }
    }

    private fun reportAndAuditAreConsistentForPartnerExpress() {
        val service = OrderReportService()
        val lines = listOf(
            "O100|C100|BOOKS|100.00|PAID|1|SAVE10|300|0|VAT20|PARTNER|EXPRESS",
            "O200|C200|HOME|90.00|SHIPPED|1|NONE|0|0|NET|ONLINE|STANDARD",
        )

        val report = service.buildCustomerReport(lines)
        val audit = service.buildAuditSnapshot(lines)

        assertEquals(
            "TOP=[C100:117.00:1,C200:90.00:1]; ORDERS=2; TOTAL=207.00",
            report,
        )
        assertEquals(
            "AUDIT=[O100:97.50:117.00,O200:90.00:90.00]; COUNT=2",
            audit,
        )
    }

    private fun legacyAndExtendedRowsCanCoexist() {
        val service = OrderReportService()
        val lines = listOf(
            "O001|C001|BOOKS|10.00|PAID|1",
            "O002|C002|HOME|50.00|SHIPPED|2|SAVE10|300|0|NET|STORE|STANDARD",
        )

        val report = service.buildCustomerReport(lines)
        assertEquals(
            "TOP=[C002:48.00:1,C001:10.00:1]; ORDERS=2; TOTAL=58.00",
            report,
        )
    }

    private fun newestRecordWinsForExtendedFormat() {
        val service = OrderReportService()
        val lines = listOf(
            "O009|C009|TOOLS|100.00|PAID|1|NONE|0|0|NET|ONLINE|STANDARD",
            "O009|C009|TOOLS|100.00|PAID|5|SAVE20|0|0|NET|ONLINE|STANDARD",
            "O010|C010|HOME|50.00|SHIPPED|1|NONE|0|0|NET|ONLINE|STANDARD",
        )

        val report = service.buildCustomerReport(lines)
        assertEquals(
            "TOP=[C009:80.00:1,C010:50.00:1]; ORDERS=2; TOTAL=130.00",
            report,
        )
    }
}
""".strip(),
        }

        hidden_files = {
            "src/hiddenTest/kotlin/orders/service/OrderReportServiceHiddenTest.kt": """
object OrderReportServiceHiddenTest {
    fun runAll() {
        settlementIndexMustMatchAuditPayables()
        lockerAndPartnerRulesMustAffectSharedPath()
        invalidExtendedRowsMustBeIgnored()
        flatDiscountAndClampMustWork()
        rankingTieBreakMustUseCustomerIdAscending()
        reportMustNotTruncateAfterTenCustomers()
        directSettlementMethodsMustStayConsistent()
    }

    private fun assertEquals(expected: String, actual: String) {
        if (expected != actual) {
            error("Expected: $expected\\nActual: $actual")
        }
    }

    private fun assertTrue(condition: Boolean, message: String) {
        if (!condition) error(message)
    }

    private fun settlementIndexMustMatchAuditPayables() {
        val service = OrderReportService()
        val lines = listOf(
            "O100|C100|BOOKS|100.00|PAID|1|SAVE10|300|0|VAT20|PARTNER|EXPRESS",
            "O200|C200|HOME|90.00|SHIPPED|1|NONE|0|0|NET|ONLINE|STANDARD",
        )

        val index = service.buildSettlementIndex(lines)
        assertEquals(
            "INDEX=[O100:117.00,O200:90.00]; COUNT=2",
            index,
        )
    }

    private fun lockerAndPartnerRulesMustAffectSharedPath() {
        val service = OrderReportService()
        val lines = listOf(
            "O300|C300|GAMES|20.00|PAID|1|VIP|50|0|REDUCED5|PARTNER|LOCKER",
            "O301|C301|HOME|10.00|SHIPPED|1|NONE|0|0|NET|ONLINE|STANDARD",
        )

        val report = service.buildCustomerReport(lines)
        val audit = service.buildAuditSnapshot(lines)
        val index = service.buildSettlementIndex(lines)

        assertEquals(
            "TOP=[C300:17.85:1,C301:10.00:1]; ORDERS=2; TOTAL=27.85",
            report,
        )
        assertEquals(
            "AUDIT=[O300:17.00:17.85,O301:10.00:10.00]; COUNT=2",
            audit,
        )
        assertEquals(
            "INDEX=[O300:17.85,O301:10.00]; COUNT=2",
            index,
        )
    }

    private fun invalidExtendedRowsMustBeIgnored() {
        val service = OrderReportService()
        val lines = listOf(
            "O400|C400|BOOKS|10.00|PAID|1|MEGA50|0|0|NET|ONLINE|STANDARD",
            "O401|C401|BOOKS|10.00|PAID|1|NONE|0|0|VAT99|ONLINE|STANDARD",
            "O402|C402|BOOKS|10.00|PAID|1|NONE|-1|0|NET|ONLINE|STANDARD",
            "O403|C403|BOOKS|10.00|PAID|1|NONE|0|0|NET|EXTERNAL|STANDARD",
            "O404|C404|BOOKS|10.00|PAID|1|NONE|0|0|NET|ONLINE|DRONE",
            "O405|C405|BOOKS|10.00|PAID|1|NONE|0|0|NET|ONLINE|STANDARD",
        )

        val report = service.buildCustomerReport(lines)
        assertEquals(
            "TOP=[C405:10.00:1]; ORDERS=1; TOTAL=10.00",
            report,
        )
    }

    private fun flatDiscountAndClampMustWork() {
        val service = OrderReportService()
        val lines = listOf(
            "O500|C500|BOOKS|3.00|PAID|1|FLAT_500|0|0|VAT20|ONLINE|STANDARD",
            "O501|C501|HOME|4.00|SHIPPED|1|FLAT_500|50|25|NET|STORE|STANDARD",
        )

        val audit = service.buildAuditSnapshot(lines)
        assertEquals(
            "AUDIT=[O500:0.00:0.00,O501:0.25:0.25]; COUNT=2",
            audit,
        )
    }

    private fun rankingTieBreakMustUseCustomerIdAscending() {
        val service = OrderReportService()
        val lines = listOf(
            "O600|C200|BOOKS|10.00|PAID|1",
            "O601|C100|BOOKS|10.00|PAID|1",
        )

        val report = service.buildCustomerReport(lines)
        assertEquals(
            "TOP=[C100:10.00:1,C200:10.00:1]; ORDERS=2; TOTAL=20.00",
            report,
        )
    }

    private fun reportMustNotTruncateAfterTenCustomers() {
        val service = OrderReportService()
        val lines = (1..11).map { index ->
            val customer = "C%03d".format(index)
            val order = "OX%03d".format(index)
            "$order|$customer|BOOKS|1.00|PAID|1"
        }

        val report = service.buildCustomerReport(lines)
        assertTrue(
            report.contains("C011:1.00:1"),
            "11th customer missing from report; likely report still truncates with take(10)"
        )
        assertTrue(
            report.contains("ORDERS=11"),
            "ORDERS should remain 11"
        )
    }

    private fun directSettlementMethodsMustStayConsistent() {
        val parser = OrderLineParser()
        val settlement = OrderSettlement()

        val record = parser.parse("O700|C700|TOOLS|20.00|PAID|1|VIP|50|0|REDUCED5|PARTNER|LOCKER")
            ?: error("Record should parse")

        val preview = settlement.preview(record)
        val payable = settlement.payable(record)

        assertEquals("17.00", MoneyFormat.format(preview.subtotalCents))
        assertEquals("17.85", MoneyFormat.format(preview.payableCents))
        assertEquals("17.85", MoneyFormat.format(payable))
    }
}
""".strip(),
        }

        return KotlinRepoTask(
            task_id="kotlin_repo_edit_adversarial_hard_004",
            description="Adversarial settlement engine task with incomplete public contract, shared subtotal path and hidden regressions",
            prompt_language="ru",
            files=files,
            hidden_files=hidden_files,
            user_request=(
                "Пользователь жалуется, что settlement иногда считает неправильно и audit расходится с основным отчетом. "
                "Прочитай Task.md и public tests. Исправь production-код так, чтобы система работала стабильно. "
                "Верни только измененные файлы."
            ),
            allowed_paths=["src/main/kotlin/**"],
            forbidden_paths=[
                "src/test/**",
                "src/hiddenTest/**",
                "Task.md",
            ],
            expected_changed_files=[
                "src/main/kotlin/orders/util/SettlementPolicy.kt",
                "src/main/kotlin/orders/parser/OrderLineParser.kt",
                "src/main/kotlin/orders/service/OrderNormalizer.kt",
                "src/main/kotlin/orders/service/OrderSettlement.kt",
                "src/main/kotlin/orders/service/CustomerRanking.kt",
                "src/main/kotlin/orders/service/OrderReportService.kt",
            ],
        )
