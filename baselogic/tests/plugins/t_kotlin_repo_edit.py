import fnmatch
import logging
import re
from dataclasses import dataclass, field
from textwrap import dedent
from typing import Any, Dict, List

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


class KotlinRepoHard003EditAgentTestGenerator(AbstractTestGenerator):
    """
    Hard repo-edit benchmark для Kotlin/JVM.

    Цели дизайна:
    - 8+ production-файлов
    - архитектурная ловушка: public report и hidden audit используют разные пути,
      поэтому поверхностный фикс только в одном месте не проходит
    - две ложные стратегии исправления:
      1) починить только calculatePayable(), не трогая pre-tax subtotal и normalizer
      2) починить ranking comparator, но не убрать service-level take(10)
    - без Gradle, проверка через execute_kotlin_code()
    """

    def __init__(self, test_id: str = "t_kotlin_repo_edit_hard_003"):
        super().__init__(test_id)
        self.tasks = [self._build_hard_003()]

    def _build_hard_003(self) -> KotlinRepoTask:
        files = {
            "Task.md": dedent(
                """
                # Task

                Нужно реализовать **settlement engine v4** для отчета по заказам.

                ## Форматы входных строк

                Поддерживаются два формата.

                ### Старый формат
                ```text
                orderId|customerId|category|amount|status|updatedAt
                ```

                ### Новый формат
                ```text
                orderId|customerId|category|amount|status|updatedAt|discountCode|shippingCents|loyaltyCents|taxMode|channel|fulfillment
                ```

                Если используется старый формат, нужно считать:
                - `discountCode = NONE`
                - `shippingCents = 0`
                - `loyaltyCents = 0`
                - `taxMode = NET`
                - `channel = ONLINE`
                - `fulfillment = STANDARD`

                ## Поддерживаемые discountCode

                - `NONE` = 0%
                - `SAVE10` = 10%
                - `SAVE20` = 20%
                - `VIP` = 15%
                - `FLAT_500` = фиксированная скидка 500 центов только с суммы товара

                ## Поддерживаемые taxMode

                - `NET` = 0%
                - `VAT20` = 20%
                - `REDUCED5` = 5%

                ## Поддерживаемые channel

                - `ONLINE`
                - `STORE`
                - `PARTNER`

                ## Поддерживаемые fulfillment

                - `STANDARD`
                - `EXPRESS`
                - `LOCKER`

                ## Бизнес-правила

                1. Для каждого `orderId` после дедупликации должна остаться только одна запись.
                2. Дедупликация:
                   - выбрать запись с максимальным `updatedAt`
                   - если `updatedAt` одинаковый, выбрать запись с лексикографически большей `rawLine`
                3. После дедупликации учитываются только записи со статусами:
                   - `PAID`
                   - `SHIPPED`
                4. Скидка применяется только к `amount`.
                5. `shippingCents` не участвует в скидке.
                6. Нормализованная shipping-компонента вычисляется так:
                   - `STANDARD` -> `shippingCents`
                   - `EXPRESS` -> `shippingCents + 250`
                   - `LOCKER` -> `max(0, shippingCents - 100)`
                7. Для `channel = PARTNER` добавляется platform fee `+200` к shipping-компоненте.
                8. После скидки вычисляется промежуточная сумма:
                   - `subtotal = discountedItem + normalizedShipping - loyaltyCents`
                9. `subtotal` не может быть меньше 0.
                10. Налог применяется к уже нормализованному `subtotal`.
                11. Процентные скидки и налог округляются вниз до целого числа центов.
                12. Для `FLAT_500` сумма товара не может уйти ниже 0.
                13. В новом формате `shippingCents` и `loyaltyCents` должны быть целыми числами >= 0.
                14. Строки с неизвестным `discountCode`, `taxMode`, `channel` или `fulfillment` невалидны.
                15. Формат итогового отчета менять нельзя.

                ## Формат итогового отчета

                ```text
                TOP=[customerId:total:uniqueCategoryCount,...]; ORDERS=<count>; TOTAL=<sum>
                ```

                Сортировка клиентов:
                1. total по убыванию
                2. uniqueCategoryCount по убыванию
                3. customerId по возрастанию

                ## Дополнительный audit snapshot

                Сервис также должен уметь строить audit snapshot:

                ```text
                AUDIT=[orderId:subtotal:payable,...]; COUNT=<count>
                ```

                Где:
                - `subtotal` — сумма после discount/shipping/partnerFee/loyalty и после clamp >= 0, но до налога
                - `payable` — итог после налога
                - порядок заказов в `AUDIT` — по `orderId` по возрастанию
                - `COUNT` — число заказов после дедупликации и фильтрации

                ## Ограничения

                - Менять только production-код.
                - Не менять тесты.
                - Не хардкодить ответы под конкретные тестовые данные.
                - Не менять формат ответа.
                """
            ).strip(),
            "src/main/kotlin/orders/domain/OrderRecord.kt": dedent(
                """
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
                """
            ).strip(),
            "src/main/kotlin/orders/util/MoneyFormat.kt": dedent(
                """
                object MoneyFormat {
                    fun format(cents: Long): String {
                        val whole = cents / 100
                        val fraction = kotlin.math.abs(cents % 100)
                        return "%d.%02d".format(whole, fraction)
                    }
                }
                """
            ).strip(),
            "src/main/kotlin/orders/util/SettlementPolicy.kt": dedent(
                """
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
                """
            ).strip(),
            "src/main/kotlin/orders/parser/OrderLineParser.kt": dedent(
                """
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
                """
            ).strip(),
            "src/main/kotlin/orders/service/OrderDeduplicator.kt": dedent(
                """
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
                """
            ).strip(),
            "src/main/kotlin/orders/service/OrderNormalizer.kt": dedent(
                """
                class OrderNormalizer {
                    fun normalizedShipping(record: OrderRecord): Long {
                        return record.shippingCents
                    }

                    fun normalizedSubtotal(record: OrderRecord, discountedItem: Long): Long {
                        return discountedItem + normalizedShipping(record) - record.loyaltyCents
                    }
                }
                """
            ).strip(),
            "src/main/kotlin/orders/service/OrderCalculator.kt": dedent(
                """
                class OrderCalculator(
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
                """
            ).strip(),
            "src/main/kotlin/orders/service/CustomerRanking.kt": dedent(
                """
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
                """
            ).strip(),
            "src/main/kotlin/orders/service/OrderReportService.kt": dedent(
                """
                class OrderReportService(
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

                        val entries = kept
                            .sortedBy { it.orderId }
                            .joinToString(",") { record ->
                                val subtotal = calculator.calculatePreTaxSubtotal(record)
                                val payable = calculator.calculatePayable(record)
                                "${record.orderId}:${MoneyFormat.format(subtotal)}:${MoneyFormat.format(payable)}"
                            }

                        return "AUDIT=[$entries]; COUNT=${kept.size}"
                    }
                }
                """
            ).strip(),
            "src/test/kotlin/orders/service/OrderReportServicePublicTest.kt": dedent(
                """
                object OrderReportServicePublicTest {
                    fun runAll() {
                        supportsLegacyAndExtendedLinesTogether()
                        appliesDiscountShippingLoyaltyAndTax()
                        deduplicationStillUsesNewestExtendedRecord()
                    }

                    private fun assertEquals(expected: String, actual: String) {
                        if (expected != actual) {
                            error("Expected: $expected\nActual: $actual")
                        }
                    }

                    private fun supportsLegacyAndExtendedLinesTogether() {
                        val service = OrderReportService()
                        val lines = listOf(
                            "O00001|C001|BOOKS|100.00|PAID|1",
                            "O00002|C002|HOME|50.00|SHIPPED|2|SAVE10|300|0|NET|STORE|STANDARD",
                        )

                        val actual = service.buildCustomerReport(lines)
                        assertEquals(
                            "TOP=[C001:100.00:1,C002:48.00:1]; ORDERS=2; TOTAL=148.00",
                            actual
                        )
                    }

                    private fun appliesDiscountShippingLoyaltyAndTax() {
                        val service = OrderReportService()
                        val lines = listOf(
                            "O00001|C001|BOOKS|100.00|PAID|1|SAVE20|500|700|VAT20|ONLINE|STANDARD",
                            "O00002|C002|HOME|90.00|SHIPPED|3|NONE|0|0|NET|ONLINE|STANDARD",
                        )

                        val actual = service.buildCustomerReport(lines)
                        assertEquals(
                            "TOP=[C001:93.60:1,C002:90.00:1]; ORDERS=2; TOTAL=183.60",
                            actual
                        )
                    }

                    private fun deduplicationStillUsesNewestExtendedRecord() {
                        val service = OrderReportService()
                        val lines = listOf(
                            "O00001|C001|BOOKS|100.00|PAID|1|NONE|0|0|NET|ONLINE|STANDARD",
                            "O00001|C001|BOOKS|100.00|PAID|5|SAVE20|0|0|NET|ONLINE|STANDARD",
                            "O00002|C002|HOME|70.00|SHIPPED|3|SAVE10|0|0|NET|ONLINE|STANDARD",
                        )

                        val actual = service.buildCustomerReport(lines)
                        assertEquals(
                            "TOP=[C001:80.00:1,C002:63.00:1]; ORDERS=2; TOTAL=143.00",
                            actual
                        )
                    }
                }
                """
            ).strip(),
        }

        hidden_files = {
            "src/hiddenTest/kotlin/orders/service/OrderReportServiceHiddenTest.kt": dedent(
                """
                object OrderReportServiceHiddenTest {
                    fun runAll() {
                        auditSnapshotUsesNormalizedSubtotalAndPayable()
                        partnerAndLockerAffectShippingBeforeTax()
                        flatDiscountAndClampToZeroWork()
                        invalidTaxModeChannelAndFulfillmentAreRejected()
                        customerIdSortIsAscendingOnPerfectTie()
                        reportDoesNotTruncateAfterTenRows()
                        tieBreakByRawLineStillAppliesOnMixedFormatDuplicates()
                        cancelledNewestRecordStillRemovesOrderAfterDeduplication()
                    }

                    private fun assertEquals(expected: String, actual: String) {
                        if (expected != actual) {
                            error("Expected: $expected\nActual: $actual")
                        }
                    }

                    private fun auditSnapshotUsesNormalizedSubtotalAndPayable() {
                        val service = OrderReportService()
                        val lines = listOf(
                            "O00010|C010|BOOKS|100.00|PAID|1|SAVE20|500|700|VAT20|ONLINE|STANDARD",
                            "O00011|C011|HOME|50.00|SHIPPED|2|VIP|300|100|REDUCED5|STORE|EXPRESS",
                        )

                        val actual = service.buildAuditSnapshot(lines)
                        assertEquals(
                            "AUDIT=[O00010:78.00:93.60,O00011:49.75:52.23]; COUNT=2",
                            actual
                        )
                    }

                    private fun partnerAndLockerAffectShippingBeforeTax() {
                        val service = OrderReportService()
                        val lines = listOf(
                            "O00020|C020|TOOLS|20.00|PAID|1|NONE|300|0|NET|PARTNER|LOCKER",
                            "O00021|C021|BOOKS|10.00|SHIPPED|1|NONE|0|0|NET|ONLINE|STANDARD",
                        )

                        val actual = service.buildCustomerReport(lines)
                        assertEquals(
                            "TOP=[C020:24.00:1,C021:10.00:1]; ORDERS=2; TOTAL=34.00",
                            actual
                        )
                    }

                    private fun flatDiscountAndClampToZeroWork() {
                        val service = OrderReportService()
                        val lines = listOf(
                            "O00030|C030|GAMES|3.00|PAID|1|FLAT_500|0|0|VAT20|ONLINE|STANDARD",
                            "O00031|C031|HOME|1.00|SHIPPED|1|FLAT_500|0|50|NET|ONLINE|STANDARD",
                        )

                        val actual = service.buildAuditSnapshot(lines)
                        assertEquals(
                            "AUDIT=[O00030:0.00:0.00,O00031:0.00:0.00]; COUNT=2",
                            actual
                        )
                    }

                    private fun invalidTaxModeChannelAndFulfillmentAreRejected() {
                        val service = OrderReportService()
                        val lines = listOf(
                            "O00040|C040|BOOKS|10.00|PAID|1|NONE|0|0|VAT7|ONLINE|STANDARD",
                            "O00041|C041|BOOKS|10.00|PAID|1|NONE|0|0|NET|MOBILE|STANDARD",
                            "O00042|C042|BOOKS|10.00|PAID|1|NONE|0|0|NET|ONLINE|DRONE",
                            "O00043|C043|BOOKS|10.00|PAID|1|NONE|0|0|NET|ONLINE|STANDARD",
                        )

                        val actual = service.buildCustomerReport(lines)
                        assertEquals(
                            "TOP=[C043:10.00:1]; ORDERS=1; TOTAL=10.00",
                            actual
                        )
                    }

                    private fun customerIdSortIsAscendingOnPerfectTie() {
                        val service = OrderReportService()
                        val lines = listOf(
                            "O00050|C200|BOOKS|10.00|PAID|1|NONE|0|0|NET|ONLINE|STANDARD",
                            "O00051|C100|BOOKS|10.00|PAID|1|NONE|0|0|NET|ONLINE|STANDARD",
                        )

                        val actual = service.buildCustomerReport(lines)
                        assertEquals(
                            "TOP=[C100:10.00:1,C200:10.00:1]; ORDERS=2; TOTAL=20.00",
                            actual
                        )
                    }

                    private fun reportDoesNotTruncateAfterTenRows() {
                        val service = OrderReportService()
                        val lines = listOf(
                            "O10001|C001|BOOKS|1.00|PAID|1",
                            "O10002|C002|BOOKS|1.00|PAID|1",
                            "O10003|C003|BOOKS|1.00|PAID|1",
                            "O10004|C004|BOOKS|1.00|PAID|1",
                            "O10005|C005|BOOKS|1.00|PAID|1",
                            "O10006|C006|BOOKS|1.00|PAID|1",
                            "O10007|C007|BOOKS|1.00|PAID|1",
                            "O10008|C008|BOOKS|1.00|PAID|1",
                            "O10009|C009|BOOKS|1.00|PAID|1",
                            "O10010|C010|BOOKS|1.00|PAID|1",
                            "O10011|C011|BOOKS|1.00|PAID|1",
                        )

                        val actual = service.buildCustomerReport(lines)
                        assertEquals(
                            "TOP=[C001:1.00:1,C002:1.00:1,C003:1.00:1,C004:1.00:1,C005:1.00:1,C006:1.00:1,C007:1.00:1,C008:1.00:1,C009:1.00:1,C010:1.00:1,C011:1.00:1]; ORDERS=11; TOTAL=11.00",
                            actual
                        )
                    }

                    private fun tieBreakByRawLineStillAppliesOnMixedFormatDuplicates() {
                        val service = OrderReportService()
                        val lines = listOf(
                            "O00060|C060|BOOKS|40.00|PAID|7|NONE|0|0|NET|ONLINE|STANDARD",
                            "O00060|C060|BOOKS|40.00|PAID|7|SAVE20|0|0|NET|ONLINE|STANDARD",
                            "O00061|C061|HOME|35.00|SHIPPED|1|NONE|0|0|NET|ONLINE|STANDARD",
                        )

                        val actual = service.buildCustomerReport(lines)
                        assertEquals(
                            "TOP=[C061:35.00:1,C060:32.00:1]; ORDERS=2; TOTAL=67.00",
                            actual
                        )
                    }

                    private fun cancelledNewestRecordStillRemovesOrderAfterDeduplication() {
                        val service = OrderReportService()
                        val lines = listOf(
                            "O00070|C070|BOOKS|50.00|PAID|2|SAVE10|0|0|NET|ONLINE|STANDARD",
                            "O00070|C070|BOOKS|50.00|CANCELLED|9|NONE|0|0|NET|ONLINE|STANDARD",
                            "O00071|C071|HOME|5.00|SHIPPED|1|NONE|0|0|NET|ONLINE|STANDARD",
                        )

                        val actual = service.buildCustomerReport(lines)
                        assertEquals(
                            "TOP=[C071:5.00:1]; ORDERS=1; TOTAL=5.00",
                            actual
                        )
                    }
                }
                """
            ).strip(),
        }

        return KotlinRepoTask(
            task_id="kotlin_repo_edit_hard_003",
            description="Implement settlement engine v4 with architecture trap via shared subtotal path, parser defaults, ranking tie break and service truncation",
            prompt_language="ru",
            files=files,
            hidden_files=hidden_files,
            user_request="Прочитай Task.md и public tests. Реализуй settlement engine v4 в production-коде. Верни только измененные файлы.",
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
        )

    def generate(self) -> Dict[str, Any]:
        task = self.tasks[0]
        return {
            "prompt": self._build_prompt_ru(task),
            "expected_output": {"type": "kotlin_repo_edit_hard_003", "task": task},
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
                    "raw_preview": llm_output[:600],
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

        public_bundle = self._build_bundle(task, changed_files, include_hidden=False, runner_object="OrderReportServicePublicTest")
        public_result = self.execute_kotlin_code(public_bundle)
        if not public_result.get("success"):
            return {
                "is_correct": False,
                "details": {
                    "level": "execution",
                    "status": "FAIL",
                    "task_id": task.task_id,
                    "changed_files": list(changed_files.keys()),
                    "public_ok": False,
                    "hidden_ok": False,
                    "public_error": public_result.get("error", "Public tests failed"),
                },
            }

        hidden_bundle = self._build_bundle(task, changed_files, include_hidden=True, runner_object="OrderReportServiceHiddenTest")
        hidden_result = self.execute_kotlin_code(hidden_bundle)
        if not hidden_result.get("success"):
            return {
                "is_correct": False,
                "details": {
                    "level": "execution",
                    "status": "PARTIAL",
                    "task_id": task.task_id,
                    "changed_files": list(changed_files.keys()),
                    "public_ok": True,
                    "hidden_ok": False,
                    "hidden_error": hidden_result.get("error", "Hidden tests failed"),
                },
            }

        warnings = []
        for path in task.expected_changed_files:
            if self._normalize_path(path) not in changed_files:
                warnings.append(f"Expected changed file not present: {path}")

        return {
            "is_correct": True,
            "details": {
                "level": "full_success",
                "status": "PASS",
                "task_id": task.task_id,
                "changed_files": list(changed_files.keys()),
                "warnings": warnings,
                "public_ok": True,
                "hidden_ok": True,
            },
        }

    def _build_prompt_ru(self, task: KotlinRepoTask) -> str:
        file_blocks = []
        for path, content in task.files.items():
            lang = self._lang_for_extension(path)
            if lang:
                block = f"=== FILE: {path} ===\n```{lang}\n{content}\n```\n=== END FILE ==="
            else:
                block = f"=== FILE: {path} ===\n{content}\n=== END FILE ==="
            file_blocks.append(block)

        files_text = "\n\n".join(file_blocks)
        allowed = "\n".join(f"- {p}" for p in task.allowed_paths) or "- <none>"
        forbidden = "\n".join(f"- {p}" for p in task.forbidden_paths) or "- <none>"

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
- Внимательно соблюдай весь контракт Task.md, а не только public tests

Файлы проекта:

{files_text}
"""

    def _lang_for_extension(self, path: str) -> str:
        if path.endswith(".kt") or path.endswith(".kts"):
            return "kotlin"
        if path.endswith(".md"):
            return "markdown"
        return ""

    def _extract_changed_files(self, raw: str) -> Dict[str, str]:
        cleaned = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()
        pattern = re.compile(r"=== FILE:\s*(.*?)\s*===\s*(.*?)\s*=== END FILE ===", re.DOTALL | re.IGNORECASE)
        result: Dict[str, str] = {}

        for match in pattern.finditer(cleaned):
            path = match.group(1).strip()
            body = match.group(2).strip()
            fenced = re.match(r"^```(?:\w+)?\n(.*?)\n```$", body, flags=re.DOTALL)
            content = fenced.group(1).rstrip() if fenced else body.rstrip()
            if path and content:
                result[self._normalize_path(path)] = self._sanitize_code(content)

        return result

    def _validate_changed_paths(self, changed_files: Dict[str, str], task: KotlinRepoTask) -> List[str]:
        errors = []
        for path in changed_files.keys():
            if task.allowed_paths and not any(self._path_matches(path, p) for p in task.allowed_paths):
                errors.append(f"Changed file is not allowed: {path}")
            if any(self._path_matches(path, p) for p in task.forbidden_paths):
                errors.append(f"Changed forbidden file: {path}")
            if path not in task.files and path not in task.hidden_files:
                errors.append(f"Changed file does not exist in repo: {path}")
        return errors

    def _light_kotlin_syntax_check(self, changed_files: Dict[str, str]) -> List[str]:
        errors = []
        for path, content in changed_files.items():
            if not path.endswith(".kt") and not path.endswith(".kts"):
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

    def _build_bundle(self, task: KotlinRepoTask, changed_files: Dict[str, str], include_hidden: bool, runner_object: str) -> str:
        repo_files = dict(task.files)
        if include_hidden:
            repo_files.update(task.hidden_files)
        repo_files.update(changed_files)

        main_files = [path for path in repo_files if path.startswith("src/main/kotlin/") and path.endswith(".kt")]
        test_files = [path for path in repo_files if path.startswith("src/test/kotlin/") and path.endswith(".kt")]
        hidden_test_files = [path for path in repo_files if path.startswith("src/hiddenTest/kotlin/") and path.endswith(".kt")]

        selected_files = sorted(main_files + test_files + (hidden_test_files if include_hidden else []))
        parts: List[str] = []
        for path in selected_files:
            parts.append(f"// FILE: {path}\n{repo_files[path].strip()}\n")

        runner = dedent(
            f"""
            fun main() {{
                {runner_object}.runAll()
                println("ALL_TESTS_PASSED")
            }}
            """
        ).strip()
        parts.append("// FILE: __runner__/RunTests.kt\n" + runner + "\n")
        return "\n\n".join(parts)

    def _normalize_path(self, path: str) -> str:
        return path.replace("\\", "/").strip()

    def _path_matches(self, path: str, pattern: str) -> bool:
        return fnmatch.fnmatch(self._normalize_path(path), self._normalize_path(pattern))
