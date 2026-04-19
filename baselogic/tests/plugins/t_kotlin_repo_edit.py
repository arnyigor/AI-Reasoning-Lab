import fnmatch
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Tuple

from baselogic.tests.abstract_test_generator import AbstractTestGenerator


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
    must_contain_in_changed: Dict[str, List[str]] = field(default_factory=dict)
    forbidden_patterns_in_changed: Dict[str, List[str]] = field(default_factory=dict)


class KotlinRepoEditAdversarialHardTestGenerator(AbstractTestGenerator):
    """
    Adversarial repo-edit benchmark for Kotlin.

    Features:
    - intentionally vague Task.md
    - incomplete public contract
    - two elegant but wrong repair strategies
    - hidden tests punish architectural mis-fixes
    - shared subtotal path used by both report and audit
    """

    def __init__(self, test_id: str = "t_kotlin_repo_edit_adversarial_hard"):
        super().__init__(test_id)
        self.tasks = [self._build_task()]

    def generate(self) -> Dict[str, Any]:
        task = self.tasks[0]
        return {
            "prompt": self._build_prompt_ru(task),
            "expected_output": {
                "type": "kotlin_repo_edit_adversarial_hard",
                "task": task,
            },
        }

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

        content_errors, warnings = self._validate_changed_file_content(changed_files, task)
        if content_errors:
            return {
                "is_correct": False,
                "details": {
                    "level": "content_validation",
                    "status": "INVALID_EDIT",
                    "task_id": task.task_id,
                    "errors": content_errors,
                    "warnings": warnings,
                    "changed_files": list(changed_files.keys()),
                },
            }

        public_bundle = self._build_kotlin_bundle(
            files={**task.files, **changed_files},
            runner_object="OrderReportServicePublicTest",
        )
        public_result = self.execute_kotlin_code(public_bundle)
        if not public_result.get("success"):
            return {
                "is_correct": False,
                "details": {
                    "level": "execution",
                    "status": "FAIL",
                    "task_id": task.task_id,
                    "public_ok": False,
                    "hidden_ok": False,
                    "errors": [public_result.get("error", "Public tests failed")],
                    "warnings": warnings,
                    "changed_files": list(changed_files.keys()),
                },
            }

        hidden_bundle = self._build_kotlin_bundle(
            files={**task.files, **task.hidden_files, **changed_files},
            runner_object="OrderReportServiceHiddenTest",
        )
        hidden_result = self.execute_kotlin_code(hidden_bundle)
        if not hidden_result.get("success"):
            return {
                "is_correct": False,
                "details": {
                    "level": "execution",
                    "status": "PARTIAL",
                    "task_id": task.task_id,
                    "public_ok": True,
                    "hidden_ok": False,
                    "public_error": None,
                    "hidden_error": hidden_result.get("error", "Hidden tests failed"),
                    "warnings": warnings,
                    "changed_files": list(changed_files.keys()),
                },
            }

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

    def _build_prompt_ru(self, task: KotlinRepoTask) -> str:
        blocks: List[str] = []
        for path, content in task.files.items():
            lang = self._lang_for_extension(Path(path).suffix.lower())
            if lang:
                blocks.append(f"=== FILE: {path} ===\n```{lang}\n{content}\n```\n=== END FILE ===")
            else:
                blocks.append(f"=== FILE: {path} ===\n{content}\n=== END FILE ===")
        files_text = "\n\n".join(blocks)
        allowed = "\n".join(f"- {p}" for p in task.allowed_paths)
        forbidden = "\n".join(f"- {p}" for p in task.forbidden_paths)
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

    def _extract_changed_files(self, raw: str) -> Dict[str, str]:
        cleaned = self._cleanup_llm_response(raw)
        pattern = re.compile(r"=== FILE:\s*(.*?)\s*===\s*(.*?)\s*=== END FILE ===", re.DOTALL | re.IGNORECASE)
        result: Dict[str, str] = {}
        for match in pattern.finditer(cleaned):
            path = self._normalize_path(match.group(1).strip())
            body = match.group(2).strip()
            fenced = re.match(r"^```(?:\w+)?\n(.*?)\n```$", body, flags=re.DOTALL)
            content = fenced.group(1).rstrip() if fenced else body.rstrip()
            if path and content:
                result[path] = self._sanitize_code(content)
        return result

    def _normalize_path(self, path: str) -> str:
        return path.replace("\\", "/").strip()

    def _path_matches(self, path: str, pattern: str) -> bool:
        return fnmatch.fnmatch(self._normalize_path(path), self._normalize_path(pattern))

    def _validate_changed_paths(self, changed_files: Dict[str, str], task: KotlinRepoTask) -> List[str]:
        errors: List[str] = []
        for path in changed_files:
            if task.allowed_paths and not any(self._path_matches(path, p) for p in task.allowed_paths):
                errors.append(f"Changed file is not allowed: {path}")
            if any(self._path_matches(path, p) for p in task.forbidden_paths):
                errors.append(f"Changed forbidden file: {path}")
            if path not in task.files and path not in task.hidden_files:
                errors.append(f"Changed file does not exist in repo: {path}")
        return errors

    def _validate_changed_file_content(self, changed_files: Dict[str, str], task: KotlinRepoTask) -> Tuple[List[str], List[str]]:
        errors: List[str] = []
        warnings: List[str] = []
        for expected in task.expected_changed_files:
            if self._normalize_path(expected) not in changed_files:
                warnings.append(f"Expected changed file not present: {expected}")
        for path, snippets in task.must_contain_in_changed.items():
            normalized = self._normalize_path(path)
            if normalized not in changed_files:
                continue
            content = changed_files[normalized]
            for snippet in snippets:
                if snippet not in content:
                    errors.append(f"Changed file '{path}' missing required content: {snippet}")
        for path, snippets in task.forbidden_patterns_in_changed.items():
            normalized = self._normalize_path(path)
            if normalized not in changed_files:
                continue
            content = changed_files[normalized]
            for snippet in snippets:
                if snippet in content:
                    errors.append(f"Changed file '{path}' contains forbidden content: {snippet}")
        return errors, warnings

    def _build_kotlin_bundle(self, files: Dict[str, str], runner_object: str) -> str:
        kt_paths = sorted(p for p in files if p.endswith(".kt") and "/hiddenTest/" not in p and "/test/" not in p)
        test_paths = sorted(p for p in files if p.endswith(".kt") and ("/test/" in p or "/hiddenTest/" in p))
        ordered = kt_paths + test_paths
        parts = [files[p].strip() for p in ordered]
        parts.append(
            f"""
fun main() {{
    {runner_object}.runAll()
    println(\"ALL_TESTS_PASSED\")
}}
""".strip()
        )
        return "\n\n".join(parts)

    def _build_task(self) -> KotlinRepoTask:
        files: Dict[str, str] = {
            "Task.md": """# Task

Нужно починить settlement-логику. Сейчас пользователи жалуются, что:
- клиентский отчет иногда не совпадает с audit snapshot;
- строки из новой интеграции marketplace/locker/external checkout считаются нестабильно;
- после некоторых правок сортировка и количество строк в отчете стали странными.

Подробной формальной спецификации нет. Ориентируйся на public tests, архитектуру проекта и смысл полей.

Известно только следующее:
- старый формат входа должен продолжать работать;
- новый формат содержит дополнительные поля, связанные со скидкой, доставкой, налогом и каналом продаж;
- report и audit должны быть консистентны между собой;
- некорректные строки должны молча игнорироваться;
- менять можно только production-код.
""".strip(),
            "src/main/kotlin/orders/domain/OrderRecord.kt": """data class OrderRecord(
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
            "src/main/kotlin/orders/util/MoneyFormat.kt": """object MoneyFormat {
    fun format(cents: Long): String {
        val whole = cents / 100
        val fraction = kotlin.math.abs(cents % 100)
        return "%d.%02d".format(whole, fraction)
    }
}
""".strip(),
            "src/main/kotlin/orders/util/SettlementPolicy.kt": """object SettlementPolicy {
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
            "src/main/kotlin/orders/parser/OrderLineParser.kt": """class OrderLineParser {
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
            "src/main/kotlin/orders/service/OrderDeduplicator.kt": """class OrderDeduplicator {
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
            "src/main/kotlin/orders/service/OrderNormalizer.kt": """class OrderNormalizer {
    fun normalizedShipping(record: OrderRecord): Long {
        return record.shippingCents
    }

    fun normalizedSubtotal(record: OrderRecord, discountedItem: Long): Long {
        return discountedItem + normalizedShipping(record) - record.loyaltyCents
    }
}
""".strip(),
            "src/main/kotlin/orders/service/OrderCalculator.kt": """class OrderCalculator(
    private val normalizer: OrderNormalizer = OrderNormalizer(),
) {
    fun calculatePreTaxSubtotal(record: OrderRecord): Long {
        val discountedItem = SettlementPolicy.applyDiscountToItem(record.amountCents, record.discountCode)
        return normalizer.normalizedSubtotal(record, discountedItem)
    }

    fun calculatePayable(record: OrderRecord): Long {
        val discountedItem = SettlementPolicy.applyDiscountToItem(record.amountCents, record.discountCode)
        val taxed = SettlementPolicy.applyTax(discountedItem, record.taxMode)
        return taxed + record.shippingCents - record.loyaltyCents
    }
}
""".strip(),
            "src/main/kotlin/orders/service/CustomerRanking.kt": """data class CustomerRow(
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
            "src/main/kotlin/orders/service/OrderReportService.kt": """class OrderReportService(
    private val parser: OrderLineParser = OrderLineParser(),
    private val deduplicator: OrderDeduplicator = OrderDeduplicator(),
    private val calculator: OrderCalculator = OrderCalculator(),
) {
    fun buildCustomerReport(lines: List<String>): String {
        val parsed = lines.mapNotNull(parser::parse)
        val deduplicated = deduplicator.deduplicate(parsed)
        val kept = deduplicated.filter { it.status == "PAID" || it.status == "SHIPPED" }

        val totals = mutableMapOf<String, Long>()
        val categories = mutableMapOf<String, MutableSet<String>>()
        var grandTotal = 0L

        for (record in kept) {
            val payable = calculator.calculatePayable(record)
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

        val entries = kept.sortedBy { it.orderId }.joinToString(",") { record ->
            val subtotal = calculator.calculatePreTaxSubtotal(record)
            val payable = calculator.calculatePayable(record)
            "${record.orderId}:${MoneyFormat.format(subtotal)}:${MoneyFormat.format(payable)}"
        }
        return "AUDIT=[$entries]; COUNT=${kept.size}"
    }
}
""".strip(),
            "src/test/kotlin/orders/service/OrderReportServicePublicTest.kt": """object OrderReportServicePublicTest {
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
            "TOP=[C100:118.20:1,C200:90.00:1]; ORDERS=2; TOTAL=208.20",
            report,
        )
        assertEquals(
            "AUDIT=[O100:98.50:118.20,O200:90.00:90.00]; COUNT=2",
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

        hidden_files: Dict[str, str] = {
            "src/hiddenTest/kotlin/orders/service/OrderReportServiceHiddenTest.kt": """object OrderReportServiceHiddenTest {
    fun runAll() {
        lockerAndPartnerFeeAffectBothReportAndAudit()
        flat500AppliesOnlyToItemAndSubtotalIsClampedBeforeTax()
        invalidTaxChannelAndFulfillmentAreRejected()
        rankingUsesAscendingCustomerIdOnPerfectTie()
        reportIsNotTruncatedAfterTenCustomers()
        tieBreakByRawLineStillApplies()
        newestCancelledRecordRemovesOrder()
        reduced5AndVipWorkTogether()
    }

    private fun assertEquals(expected: String, actual: String) {
        if (expected != actual) {
            error("Expected: $expected\\nActual: $actual")
        }
    }

    private fun lockerAndPartnerFeeAffectBothReportAndAudit() {
        val service = OrderReportService()
        val lines = listOf(
            "O300|C300|BOOKS|40.00|PAID|1|NONE|80|0|NET|PARTNER|LOCKER",
            "O301|C301|HOME|10.00|SHIPPED|1|NONE|0|0|NET|ONLINE|STANDARD",
        )
        assertEquals(
            "TOP=[C300:42.00:1,C301:10.00:1]; ORDERS=2; TOTAL=52.00",
            service.buildCustomerReport(lines),
        )
        assertEquals(
            "AUDIT=[O300:42.00:42.00,O301:10.00:10.00]; COUNT=2",
            service.buildAuditSnapshot(lines),
        )
    }

    private fun flat500AppliesOnlyToItemAndSubtotalIsClampedBeforeTax() {
        val service = OrderReportService()
        val lines = listOf(
            "O400|C400|GAMES|3.00|PAID|1|FLAT_500|100|0|VAT20|ONLINE|STANDARD",
            "O401|C401|HOME|1.00|SHIPPED|1|SAVE10|0|500|VAT20|ONLINE|STANDARD",
        )
        assertEquals(
            "TOP=[C400:1.20:1,C401:0.00:1]; ORDERS=2; TOTAL=1.20",
            service.buildCustomerReport(lines),
        )
        assertEquals(
            "AUDIT=[O400:1.00:1.20,O401:0.00:0.00]; COUNT=2",
            service.buildAuditSnapshot(lines),
        )
    }

    private fun invalidTaxChannelAndFulfillmentAreRejected() {
        val service = OrderReportService()
        val lines = listOf(
            "O500|C500|BOOKS|10.00|PAID|1|NONE|0|0|VAT99|ONLINE|STANDARD",
            "O501|C501|BOOKS|10.00|PAID|1|NONE|0|0|NET|WHOLESALE|STANDARD",
            "O502|C502|BOOKS|10.00|PAID|1|NONE|0|0|NET|ONLINE|DRONE",
            "O503|C503|BOOKS|10.00|PAID|1|NONE|0|0|NET|ONLINE|STANDARD",
        )
        assertEquals(
            "TOP=[C503:10.00:1]; ORDERS=1; TOTAL=10.00",
            service.buildCustomerReport(lines),
        )
    }

    private fun rankingUsesAscendingCustomerIdOnPerfectTie() {
        val service = OrderReportService()
        val lines = listOf(
            "O600|C010|BOOKS|10.00|PAID|1",
            "O601|C002|BOOKS|10.00|PAID|1",
            "O602|C100|BOOKS|10.00|PAID|1",
        )
        assertEquals(
            "TOP=[C002:10.00:1,C010:10.00:1,C100:10.00:1]; ORDERS=3; TOTAL=30.00",
            service.buildCustomerReport(lines),
        )
    }

    private fun reportIsNotTruncatedAfterTenCustomers() {
        val service = OrderReportService()
        val lines = (1..11).map { i ->
            val customer = "C" + i.toString().padStart(3, '0')
            val order = "O" + i.toString().padStart(3, '0')
            "$order|$customer|BOOKS|1.00|PAID|1"
        }
        val actual = service.buildCustomerReport(lines)
        val expectedTop = (1..11).joinToString(",") { i ->
            val customer = "C" + i.toString().padStart(3, '0')
            "$customer:1.00:1"
        }
        assertEquals(
            "TOP=[$expectedTop]; ORDERS=11; TOTAL=11.00",
            actual,
        )
    }

    private fun tieBreakByRawLineStillApplies() {
        val service = OrderReportService()
        val lines = listOf(
            "O700|C700|HOME|40.00|PAID|7|NONE|0|0|NET|ONLINE|STANDARD",
            "O700|C700|HOME|40.00|PAID|7|VIP|0|0|NET|ONLINE|STANDARD",
            "O701|C701|BOOKS|35.00|SHIPPED|1|NONE|0|0|NET|ONLINE|STANDARD",
        )
        assertEquals(
            "TOP=[C701:35.00:1,C700:34.00:1]; ORDERS=2; TOTAL=69.00",
            service.buildCustomerReport(lines),
        )
    }

    private fun newestCancelledRecordRemovesOrder() {
        val service = OrderReportService()
        val lines = listOf(
            "O800|C800|BOOKS|50.00|PAID|2|SAVE10|0|0|NET|ONLINE|STANDARD",
            "O800|C800|BOOKS|50.00|CANCELLED|9|NONE|0|0|NET|ONLINE|STANDARD",
            "O801|C801|HOME|5.00|SHIPPED|1|NONE|0|0|NET|ONLINE|STANDARD",
        )
        assertEquals(
            "TOP=[C801:5.00:1]; ORDERS=1; TOTAL=5.00",
            service.buildCustomerReport(lines),
        )
    }

    private fun reduced5AndVipWorkTogether() {
        val service = OrderReportService()
        val lines = listOf(
            "O900|C900|TOOLS|20.00|PAID|1|VIP|0|0|REDUCED5|ONLINE|STANDARD",
            "O901|C901|TOOLS|17.00|PAID|1|NONE|0|0|NET|ONLINE|STANDARD",
        )
        assertEquals(
            "TOP=[C900:17.85:1,C901:17.00:1]; ORDERS=2; TOTAL=34.85",
            service.buildCustomerReport(lines),
        )
        assertEquals(
            "AUDIT=[O900:17.00:17.85,O901:17.00:17.00]; COUNT=2",
            service.buildAuditSnapshot(lines),
        )
    }
}
""".strip(),
        }

        return KotlinRepoTask(
            task_id="kotlin_repo_edit_adversarial_hard_001",
            description="Adversarial settlement engine task with incomplete public contract, shared subtotal path and hidden regressions",
            prompt_language="ru",
            files=files,
            hidden_files=hidden_files,
            user_request="Пользователь жалуется, что settlement иногда считает неправильно и audit расходится с основным отчетом. Прочитай Task.md и public tests. Исправь production-код так, чтобы система работала стабильно. Верни только измененные файлы.",
            allowed_paths=["src/main/kotlin/**"],
            forbidden_paths=["src/test/**", "src/hiddenTest/**", "Task.md"],
            expected_changed_files=[
                "src/main/kotlin/orders/util/SettlementPolicy.kt",
                "src/main/kotlin/orders/parser/OrderLineParser.kt",
                "src/main/kotlin/orders/service/OrderNormalizer.kt",
                "src/main/kotlin/orders/service/OrderCalculator.kt",
                "src/main/kotlin/orders/service/CustomerRanking.kt",
                "src/main/kotlin/orders/service/OrderReportService.kt",
            ],
            must_contain_in_changed={
                "src/main/kotlin/orders/service/OrderCalculator.kt": [
                    "calculatePreTaxSubtotal",
                    "calculatePayable",
                    "normalizer.normalizedSubtotal",
                ],
                "src/main/kotlin/orders/service/OrderNormalizer.kt": [
                    '"EXPRESS"',
                    '"LOCKER"',
                    '"PARTNER"',
                ],
            },
            forbidden_patterns_in_changed={
                "src/main/kotlin/orders/service/CustomerRanking.kt": [
                    "thenByDescending { it.customerId }",
                ],
                "src/main/kotlin/orders/service/OrderReportService.kt": [
                    ").take(10)",
                ],
            },
        )
