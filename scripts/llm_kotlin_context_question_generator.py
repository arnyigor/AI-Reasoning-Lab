import argparse
import random
from pathlib import Path


# Консервативные настройки.
# Для кода и структурированного текста лучше сильно не жадничать.
DEFAULT_REASONING_RATIO = 0.12
DEFAULT_ANSWER_RATIO = 0.10
DEFAULT_SAFETY_RATIO = 0.10
DEFAULT_FILL_RATIO = 0.75
CHARS_PER_TOKEN = 2.0


def parse_context(value: str) -> int:
    s = value.strip().upper()
    if s.endswith("K"):
        return int(float(s[:-1]) * 1024)
    return int(s)


def format_money(cents: int) -> str:
    return f"{cents / 100:.2f}"


def compute_target_chars(context_tokens: int) -> int:
    reasoning = int(context_tokens * DEFAULT_REASONING_RATIO)
    answer = int(context_tokens * DEFAULT_ANSWER_RATIO)
    safety = int(context_tokens * DEFAULT_SAFETY_RATIO)

    prompt_tokens = context_tokens - reasoning - answer - safety
    if prompt_tokens < 1000:
        raise ValueError("Слишком маленький размер контекста.")

    target_tokens = int(prompt_tokens * DEFAULT_FILL_RATIO)
    return max(3000, int(target_tokens * CHARS_PER_TOKEN))


def maybe_invalid_line(rng: random.Random, idx: int) -> str | None:
    roll = rng.random()
    if roll < 0.05:
        return f"broken_line_{idx}"
    if roll < 0.08:
        return f"O{idx:05d}|C{rng.randint(1, 40):03d}|BOOKS|oops|PAID|{rng.randint(1, 999999)}"
    if roll < 0.10:
        return f"O{idx:05d}|C{rng.randint(1, 40):03d}|UNKNOWN|12.50|PAID|{rng.randint(1, 999999)}"
    return None


def generate_transaction_line(rng: random.Random, idx: int) -> str:
    invalid = maybe_invalid_line(rng, idx)
    if invalid is not None:
        return invalid

    order_id = f"O{rng.randint(1, max(30, idx)):05d}"
    customer_id = f"C{rng.randint(1, 40):03d}"
    category = rng.choice(["BOOKS", "TOOLS", "GAMES", "HOME"])
    amount_cents = rng.randint(100, 250000)
    status = rng.choice(["NEW", "PAID", "SHIPPED", "CANCELLED"])
    updated_at = rng.randint(1, 999999)

    return f"{order_id}|{customer_id}|{category}|{format_money(amount_cents)}|{status}|{updated_at}"


def parse_line(line: str):
    parts = line.split("|")
    if len(parts) != 6:
        return None

    order_id, customer_id, category, amount_str, status, updated_at_str = parts

    if category not in {"BOOKS", "TOOLS", "GAMES", "HOME"}:
        return None
    if status not in {"NEW", "PAID", "SHIPPED", "CANCELLED"}:
        return None

    try:
        updated_at = int(updated_at_str)
    except ValueError:
        return None

    try:
        if "." in amount_str:
            left, right = amount_str.split(".", 1)
            if len(right) == 1:
                right = right + "0"
            if len(right) != 2:
                return None
            amount_cents = int(left) * 100 + int(right)
        else:
            amount_cents = int(amount_str) * 100
    except ValueError:
        return None

    return {
        "order_id": order_id,
        "customer_id": customer_id,
        "category": category,
        "amount_cents": amount_cents,
        "status": status,
        "updated_at": updated_at,
        "raw": line,
    }


def solve_case(lines: list[str]) -> str:
    latest_by_order = {}

    for line in lines:
        parsed = parse_line(line)
        if parsed is None:
            continue

        order_id = parsed["order_id"]
        prev = latest_by_order.get(order_id)

        if prev is None:
            latest_by_order[order_id] = parsed
        else:
            if parsed["updated_at"] > prev["updated_at"]:
                latest_by_order[order_id] = parsed
            elif parsed["updated_at"] == prev["updated_at"] and parsed["raw"] > prev["raw"]:
                latest_by_order[order_id] = parsed

    kept = []
    for rec in latest_by_order.values():
        if rec["status"] in {"PAID", "SHIPPED"}:
            kept.append(rec)

    customer_total = {}
    customer_categories = {}

    total_cents = 0
    for rec in kept:
        cid = rec["customer_id"]
        customer_total[cid] = customer_total.get(cid, 0) + rec["amount_cents"]
        customer_categories.setdefault(cid, set()).add(rec["category"])
        total_cents += rec["amount_cents"]

    ranking = []
    for cid, total in customer_total.items():
        cat_count = len(customer_categories[cid])
        ranking.append((cid, total, cat_count))

    ranking.sort(key=lambda x: (-x[1], -x[2], x[0]))
    top10 = ranking[:10]

    top_items = [f"{cid}:{format_money(total)}:{cat_count}" for cid, total, cat_count in top10]
    return f"TOP=[{','.join(top_items)}]; ORDERS={len(kept)}; TOTAL={format_money(total_cents)}"


def escape_kotlin_string(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"')


def build_public_tests(rng: random.Random, target_chars: int) -> str:
    parts = []
    case_id = 1

    while len("".join(parts)) < target_chars:
        line_count = rng.randint(10, 28)
        lines = [generate_transaction_line(rng, case_id * 1000 + i) for i in range(line_count)]
        expected = solve_case(lines)

        kotlin_list = ",\n        ".join(f"\"{escape_kotlin_string(line)}\"" for line in lines)

        block = f"""
CASE {case_id}
Input:
val lines = listOf(
        {kotlin_list}
)
Expected:
"{expected}"

"""
        parts.append(block)
        case_id += 1

    return "".join(parts)


def get_task_prompt(public_tests: str, context_tokens: int, seed: int) -> str:
    return f"""[KOTLIN_TASK]

Return only Kotlin code.
Do not write explanations.
Implement the exact function:

fun buildCustomerReport(lines: List<String>): String

Task:
Each input line is expected in the format:

orderId|customerId|category|amount|status|updatedAt

Example:
O00001|C001|BOOKS|19.99|PAID|120

Rules:
1. Ignore malformed lines.
2. Valid categories: BOOKS, TOOLS, GAMES, HOME.
3. Valid statuses: NEW, PAID, SHIPPED, CANCELLED.
4. Deduplicate by orderId:
   keep only the record with the largest updatedAt.
5. If updatedAt is equal for the same orderId, keep lexicographically larger full raw line.
6. After deduplication keep only records with status PAID or SHIPPED.
7. Aggregate by customerId:
   - total amount
   - number of unique categories
8. Sort customers by:
   - total amount descending
   - unique category count descending
   - customerId ascending
9. Keep only top 10 customers.
10. Output format must be exactly:

TOP=[customerId:total:catCount,customerId:total:catCount,...]; ORDERS=<count>; TOTAL=<sum>

Where:
- total and TOTAL must always have exactly 2 decimal places
- ORDERS is the number of kept deduplicated records after all filtering

Constraints:
- Kotlin
- clean implementation
- use standard library only
- output only code

Context target: {context_tokens} tokens
Seed: {seed}

[PUBLIC_TESTS]

{public_tests}

[REFERENCE_SOLUTION]

private fun referenceSolutionNote(): String {{
    return "The real reference solution is stored below for validation."
}}
"""


def get_reference_kotlin_solution() -> str:
    return r'''fun buildCustomerReport(lines: List<String>): String {
    data class Record(
        val orderId: String,
        val customerId: String,
        val category: String,
        val amountCents: Long,
        val status: String,
        val updatedAt: Int,
        val raw: String
    )

    fun parseAmountToCents(amount: String): Long? {
        return try {
            if ('.' in amount) {
                val parts = amount.split('.')
                if (parts.size != 2) return null
                val left = parts[0]
                var right = parts[1]
                if (right.length == 1) right += "0"
                if (right.length != 2) return null
                left.toLong() * 100L + right.toLong()
            } else {
                amount.toLong() * 100L
            }
        } catch (_: Exception) {
            null
        }
    }

    fun formatMoney(cents: Long): String {
        val whole = cents / 100
        val frac = kotlin.math.abs(cents % 100)
        return "%d.%02d".format(whole, frac)
    }

    fun parseLine(line: String): Record? {
        val parts = line.split("|")
        if (parts.size != 6) return null

        val orderId = parts[0]
        val customerId = parts[1]
        val category = parts[2]
        val amountStr = parts[3]
        val status = parts[4]
        val updatedAtStr = parts[5]

        val validCategories = setOf("BOOKS", "TOOLS", "GAMES", "HOME")
        val validStatuses = setOf("NEW", "PAID", "SHIPPED", "CANCELLED")

        if (category !in validCategories) return null
        if (status !in validStatuses) return null

        val updatedAt = updatedAtStr.toIntOrNull() ?: return null
        val amountCents = parseAmountToCents(amountStr) ?: return null

        return Record(
            orderId = orderId,
            customerId = customerId,
            category = category,
            amountCents = amountCents,
            status = status,
            updatedAt = updatedAt,
            raw = line
        )
    }

    val latestByOrder = mutableMapOf<String, Record>()

    for (line in lines) {
        val rec = parseLine(line) ?: continue
        val prev = latestByOrder[rec.orderId]

        if (prev == null) {
            latestByOrder[rec.orderId] = rec
        } else {
            if (rec.updatedAt > prev.updatedAt) {
                latestByOrder[rec.orderId] = rec
            } else if (rec.updatedAt == prev.updatedAt && rec.raw > prev.raw) {
                latestByOrder[rec.orderId] = rec
            }
        }
    }

    val kept = latestByOrder.values.filter { it.status == "PAID" || it.status == "SHIPPED" }

    val totalByCustomer = mutableMapOf<String, Long>()
    val categoriesByCustomer = mutableMapOf<String, MutableSet<String>>()

    var totalSum = 0L

    for (rec in kept) {
        totalByCustomer[rec.customerId] = (totalByCustomer[rec.customerId] ?: 0L) + rec.amountCents
        categoriesByCustomer.getOrPut(rec.customerId) { mutableSetOf() }.add(rec.category)
        totalSum += rec.amountCents
    }

    data class CustomerRow(
        val customerId: String,
        val total: Long,
        val categoryCount: Int
    )

    val ranking = totalByCustomer.map { (customerId, total) ->
        CustomerRow(
            customerId = customerId,
            total = total,
            categoryCount = categoriesByCustomer[customerId]?.size ?: 0
        )
    }.sortedWith(
        compareByDescending<CustomerRow> { it.total }
            .thenByDescending { it.categoryCount }
            .thenBy { it.customerId }
    ).take(10)

    val top = ranking.joinToString(",") {
        "${it.customerId}:${formatMoney(it.total)}:${it.categoryCount}"
    }

    return "TOP=[$top]; ORDERS=${kept.size}; TOTAL=${formatMoney(totalSum)}"
}
'''


def save_task(text: str, out_dir: str, context_str: str) -> str:
    path = Path(out_dir)
    path.mkdir(parents=True, exist_ok=True)

    safe_context = context_str.lower().replace(" ", "").replace("/", "_")
    file_path = path / f"kotlin_task_{safe_context}.txt"
    file_path.write_text(text, encoding="utf-8")
    return str(file_path)


def parse_args():
    parser = argparse.ArgumentParser(description="Генератор Kotlin coding task под размер контекста")
    parser.add_argument("--context", type=str, default="32K", help="Например: 8K, 32K, 65K")
    parser.add_argument("--seed", type=int, default=42, help="Seed")
    parser.add_argument("--out-dir", type=str, default="generated_tasks", help="Папка сохранения")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    context_tokens = parse_context(args.context)
    target_chars = compute_target_chars(context_tokens)

    rng = random.Random(args.seed)
    public_tests = build_public_tests(rng, target_chars)
    prompt = get_task_prompt(public_tests, context_tokens, args.seed)
    reference_solution = get_reference_kotlin_solution()

    full_text = prompt + "\n" + reference_solution + "\n"
    saved_path = save_task(full_text, args.out_dir, args.context)

    print("=" * 80)
    print("Готово")
    print(f"Контекст: {context_tokens}")
    print(f"Seed:     {args.seed}")
    print(f"Файл:     {saved_path}")
    print("=" * 80)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())