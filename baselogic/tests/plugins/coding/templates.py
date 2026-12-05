"""
Шаблоны задач Coding Generator.

Семейства и шаблоны:

* ``component`` — ``cart``: корзина покупок (L1).
* ``application`` — ``inventory``, ``scheduler``, ``booking`` (L1–L3).

Каждый шаблон самодостаточен: по спецификации строятся prompt-правила, эталонный
исходник, обязательные граничные операции и случайная часть сценария. Варианты
бизнес-правил выбираются из seed, поэтому seed влияет на спецификацию, а не только
на скрытые данные.
"""

from __future__ import annotations

import random
from typing import Any, Dict, List, Optional

from baselogic.tests.plugins.coding.contracts import (
    Invariant,
    Operation,
    ProblemSpecification,
    ProblemTemplate,
)


class _StatefulTemplate(ProblemTemplate):
    """Общая механика: обвязка персистентности и разбор уровней."""

    def _load_save_source(self, spec: ProblemSpecification) -> str:
        if spec.requires_persistence:
            return (
                "import state_io\n"
                "\n"
                "\n"
                "def _LOAD():\n"
                "    return state_io.load_state(_DEFAULT)\n"
                "\n"
                "\n"
                "def _SAVE(data):\n"
                "    state_io.save_state(data)\n"
            )
        return "def _LOAD():\n    return _DEFAULT\n\n\ndef _SAVE(data):\n    return None\n"

    def _reference_files(self, spec: ProblemSpecification, body: str) -> Dict[str, str]:
        files = {"solution.py": self._load_save_source(spec) + "\n\n" + body}
        if spec.requires_persistence:
            files["state_io.py"] = self._state_io_source()
        return files


# ---------------------------------------------------------------------------
# Component L1: корзина покупок
# ---------------------------------------------------------------------------


    def _restart_prime_op(self, spec: ProblemSpecification):
        """Операция, гарантирующая непустое состояние перед перезапуском."""
        return None

    def _finalize_scenario(
        self, ops: List[Operation], spec: ProblemSpecification
    ) -> List[Operation]:
        """
        Для персистентных шаблонов вставляет snapshot() в начало второго батча.

        Без этого второй запуск может не зависеть от сохранённого состояния, и
        проверка персистентности ничего не доказывает. Индексы операций
        перенумеровываются: модель и хост видят один и тот же сценарий.
        """
        if not spec.requires_persistence or not ops:
            return ops
        chunk = (len(ops) + 1) // 2
        if ops[chunk - 1].args[0] == "snapshot" or (
            chunk < len(ops) and ops[chunk].args[0] == "snapshot"
        ):
            return ops
        inserted: List[Operation] = []
        prime = self._restart_prime_op(spec)
        if prime is not None:
            # Гарантирует непустое состояние на границе батчей: иначе проверка
            # персистентности вырождается в сравнение двух пустых состояний.
            inserted.append(Operation(-1, prime, kind="edge"))
        inserted.append(Operation(-1, ("snapshot",), kind="edge"))
        ops = ops[:chunk] + inserted + ops[chunk:]
        return [
            Operation(index, op.args, kind=op.kind) for index, op in enumerate(ops)
        ]


class CartTemplate(_StatefulTemplate):
    template_id = "cart"
    version = "1.0.0"
    family = "component"
    title = "Корзина интернет-магазина"

    ROUNDING = {"round": "round(x, 2)", "ceil": "math.ceil(x * 100) / 100"}

    def build_spec(self, rng: random.Random, difficulty: str) -> ProblemSpecification:
        rounding = rng.choice(["round", "ceil"])
        rounding_text = (
            "округление до 2 знаков через round(x, 2)"
            if rounding == "round"
            else "округление до 2 знаков вверх: math.ceil(x * 100) / 100"
        )
        rules = {
            "add": "add(sku, price, qty) -> новое количество sku; повторный вызов заменяет цену и складывает количество; qty <= 0 или price < 0 -> 'error'",
            "remove": "remove(sku, qty) -> оставшееся количество; отсутствующий sku или qty <= 0 -> 'error'; ноль удаляет товар",
            "total": f"total() -> сумма price*qty по корзине, {rounding_text}",
            "coupon": "coupon(percent) -> текущая скидка; допустимо 0..50, иначе 'error'",
            "checkout": "checkout() -> {'subtotal','discount','total','items'} с учётом скидки, затем очистка корзины и скидки",
        }
        return ProblemSpecification(
            template_id=self.template_id,
            template_version=f"{self.version}+{difficulty.lower()}",
            family=self.family,
            difficulty="L1",
            title=self.title,
            interface="def solve(command, *args):\n    ...",
            rules=rules,
            edge_rules=(
                "add с qty <= 0 возвращает 'error'",
                "remove отсутствующего товара возвращает 'error'",
                "coupon вне 0..50 возвращает 'error'",
                "checkout очищает корзину: следующий total() == 0",
            ),
            entities={"rounding": rounding},
        )

    def reference_files(self, spec: ProblemSpecification) -> Dict[str, str]:
        rounding = spec.entities["rounding"]
        round_expr = "round(value, 2)" if rounding == "round" else "math.ceil(value * 100) / 100"
        body = f'''"""Корзина: эталонная реализация."""
import math

_DEFAULT = {{"items": {{}}, "discount": 0}}


def _round(value):
    return {round_expr}


class _Cart:
    def __init__(self):
        self.data = _LOAD()

    def add(self, sku, price, qty):
        price = float(price)
        qty = int(qty)
        if qty <= 0 or price < 0:
            return "error"
        item = self.data["items"].get(str(sku))
        if item is None:
            self.data["items"][str(sku)] = {{"price": price, "qty": qty}}
        else:
            item["price"] = price
            item["qty"] += qty
        return self.data["items"][str(sku)]["qty"]

    def remove(self, sku, qty):
        qty = int(qty)
        item = self.data["items"].get(str(sku))
        if item is None or qty <= 0:
            return "error"
        item["qty"] = max(0, item["qty"] - qty)
        remaining = item["qty"]
        if remaining == 0:
            del self.data["items"][str(sku)]
        return remaining

    def total(self):
        return _round(sum(_round(i["price"] * i["qty"]) for i in self.data["items"].values()))

    def coupon(self, percent):
        percent = int(percent)
        if percent < 0 or percent > 50:
            return "error"
        self.data["discount"] = percent
        return percent

    def checkout(self):
        subtotal = self.total()
        discount = _round(subtotal * self.data["discount"] / 100)
        result = {{
            "subtotal": subtotal,
            "discount": discount,
            "total": _round(subtotal - discount),
            "items": sum(i["qty"] for i in self.data["items"].values()),
        }}
        self.data = {{"items": {{}}, "discount": 0}}
        return result


_cart = _Cart()


def solve(command, *args):
    handler = getattr(_cart, command, None)
    if handler is None:
        return "error"
    return handler(*args)
'''
        return self._reference_files(spec, body)

    def build_scenario(self, spec: ProblemSpecification, rng: random.Random, size: int) -> List[Operation]:
        skus = ["apple", "pear", "melon"]
        ops: List[Operation] = []
        edge_cases = [
            ("add", "apple", 10.0, 2),
            ("add", "apple", 12.5, -1),
            ("remove", "ghost", 1),
            ("coupon", 70),
            ("coupon", 10),
            ("total",),
            ("checkout",),
            ("total",),
        ]
        for args in edge_cases:
            ops.append(Operation(op_id=len(ops), args=args, kind="edge"))
        while len(ops) < size:
            kind = rng.random()
            if kind < 0.35:
                args = ("add", rng.choice(skus), round(rng.uniform(1, 40), 2), rng.randint(1, 3))
            elif kind < 0.5:
                args = ("remove", rng.choice(skus), rng.randint(1, 2))
            elif kind < 0.65:
                args = ("coupon", rng.choice([0, 5, 10, 25, 50]))
            elif kind < 0.85:
                args = ("total",)
            else:
                args = ("checkout",)
            ops.append(Operation(op_id=len(ops), args=args))
        return ops

    def invariants(
        self, spec: ProblemSpecification
    ) -> List[Invariant]:
        def checkout_clears(trace: Dict[int, Any], ops, spec: ProblemSpecification) -> Optional[str]:
            checkout_ids = [op.op_id for op in ops if op.args[0] == "checkout"]
            total_ids = [op.op_id for op in ops if op.args[0] == "total"]
            for checkout_id in checkout_ids:
                next_totals = [op_id for op_id in total_ids if op_id > checkout_id]
                if not next_totals:
                    continue
                following = trace.get(next_totals[0])
                if following != 0:
                    return f"после checkout в op {checkout_id} следующий total() = {following!r}, ожидался 0"
            return None

        def items_are_ints(trace: Dict[int, Any], ops, spec: ProblemSpecification) -> Optional[str]:
            for op_id, value in trace.items():
                if isinstance(value, dict) and "items" in value and type(value["items"]) is not int:
                    return f"op {op_id}: items имеет тип {type(value['items']).__name__}"
            return None

        return [
            Invariant("checkout_clears_cart", checkout_clears),
            Invariant("items_are_int", items_are_ints),
        ]


# ---------------------------------------------------------------------------
# Application: управление запасами
# ---------------------------------------------------------------------------


class InventoryTemplate(_StatefulTemplate):
    def _restart_prime_op(self, spec: ProblemSpecification):
        return ("receive", spec.entities["skus"][0], 3, 5.0)

    template_id = "inventory"
    version = "1.0.0"
    family = "application"
    title = "Сервис управления запасами"

    def build_spec(self, rng: random.Random, difficulty: str) -> ProblemSpecification:
        policy = rng.choice(["error", "backorder"])
        skus = sorted(rng.sample(["bolt", "nut", "gear", "shaft", "seal"], k=3))
        if policy == "error":
            issue_rule = "issue(sku, qty) -> доступное количество после списания; если доступно меньше qty -> 'error' без изменения состояния"
            issue_text = "нехватка фиксируется ошибкой без изменения состояния"
        else:
            issue_rule = "issue(sku, qty) -> доступное количество после списания; нехватка допускается (доступное может стать отрицательным)"
            issue_text = "нехватка допускается: доступное количество может стать отрицательным"
        rules = {
            "receive": "receive(sku, qty, unit_cost) -> количество на складе (int); повторный вызов складывает qty и заменяет unit_cost; qty <= 0 или unit_cost < 0 -> 'error'",
            "issue": issue_rule,
            "reserve": "reserve(sku, qty) -> зарезервированное количество; qty <= 0 или доступное меньше qty -> 'error'",
            "release": "release(sku, qty) -> зарезервированное количество; qty <= 0 или qty больше резерва -> 'error'",
            "stock": "stock(sku) -> доступное количество (на складе минус резерв); неизвестный sku -> 0",
            "value": "value() -> стоимость доступных остатков (сумма доступное*unit_cost), round до 2 знаков",
        }
        edges = (
            f"нехватка при issue: {issue_text}",
            "release больше резерва возвращает 'error'",
            "неизвестный sku в stock() возвращает 0",
            "receive с qty <= 0 возвращает 'error'",
        )
        extra: Dict[str, str] = {}
        if difficulty in ("L2", "L3"):
            extra = {
                "set_threshold": "set_threshold(sku, threshold) -> порог; threshold < 0 -> 'error'",
                "low_stock": "low_stock() -> отсортированный список sku, у которых доступное меньше порога",
            }
            edges += (
                "low_stock() не включает sku без порога",
                "set_threshold с отрицательным порогом возвращает 'error'",
            )
        if difficulty == "L3":
            extra["snapshot"] = "snapshot() -> {'items': {sku: {'qty','cost','reserved'}}, 'thresholds': {sku: порог}}"
            edges += ("snapshot() отражает состояние после предыдущих команд",)
        rules.update(extra)
        return ProblemSpecification(
            template_id=self.template_id,
            template_version=f"{self.version}+{difficulty.lower()}",
            family=self.family,
            difficulty=difficulty,
            title=self.title,
            interface="def solve(command, *args):\n    ...",
            rules=rules,
            edge_rules=tuple(edges),
            entities={"policy": policy, "skus": skus},
            requires_multi_file=difficulty == "L3",
            requires_persistence=difficulty == "L3",
        )

    def reference_files(self, spec: ProblemSpecification) -> Dict[str, str]:
        policy = spec.entities["policy"]
        extra_methods = ""
        if spec.difficulty in ("L2", "L3"):
            extra_methods += '''
    def set_threshold(self, sku, threshold):
        threshold = int(threshold)
        if threshold < 0:
            return "error"
        self.data["thresholds"][str(sku)] = threshold
        self._persist()
        return threshold

    def low_stock(self):
        out = []
        for sku, threshold in self.data["thresholds"].items():
            if self._available(sku) < threshold:
                out.append(sku)
        return sorted(out)
'''
        if spec.difficulty == "L3":
            extra_methods += '''
    def snapshot(self):
        # Копия, а не ссылки: иначе значение, полученное в начале сценария,
        # меняется задним числом при последующих операциях.
        import json
        return json.loads(json.dumps({"items": self.data["items"], "thresholds": self.data["thresholds"]}))
'''
        body = f'''"""Управление запасами: эталонная реализация."""
_DEFAULT = {{"items": {{}}, "thresholds": {{}}}}
_POLICY = {policy!r}


def _round(value):
    return round(value, 2)


class _Inventory:
    def __init__(self):
        self.data = _LOAD()

    def _persist(self):
        _SAVE(self.data)

    def _available(self, sku):
        item = self.data["items"].get(str(sku))
        if item is None:
            return 0
        return item["qty"] - item["reserved"]

    def receive(self, sku, qty, unit_cost):
        qty = int(qty)
        unit_cost = float(unit_cost)
        if qty <= 0 or unit_cost < 0:
            return "error"
        item = self.data["items"].get(str(sku))
        if item is None:
            self.data["items"][str(sku)] = {{"qty": qty, "cost": unit_cost, "reserved": 0}}
        else:
            item["qty"] += qty
            item["cost"] = unit_cost
        self._persist()
        return self.data["items"][str(sku)]["qty"]

    def issue(self, sku, qty):
        qty = int(qty)
        if qty <= 0:
            return "error"
        item = self.data["items"].get(str(sku))
        if item is None:
            return "error"
        if _POLICY == "error" and self._available(sku) < qty:
            return "error"
        item["qty"] -= qty
        self._persist()
        return item["qty"] - item["reserved"]

    def reserve(self, sku, qty):
        qty = int(qty)
        if qty <= 0:
            return "error"
        item = self.data["items"].get(str(sku))
        if item is None or self._available(sku) < qty:
            return "error"
        item["reserved"] += qty
        self._persist()
        return item["reserved"]

    def release(self, sku, qty):
        qty = int(qty)
        item = self.data["items"].get(str(sku))
        if item is None or qty <= 0 or qty > item["reserved"]:
            return "error"
        item["reserved"] -= qty
        self._persist()
        return item["reserved"]

    def stock(self, sku):
        return self._available(sku)

    def value(self):
        return _round(sum(self._available(sku) * item["cost"] for sku, item in self.data["items"].items()))
{extra_methods}

_inventory = _Inventory()


def solve(command, *args):
    handler = getattr(_inventory, command, None)
    if handler is None:
        return "error"
    return handler(*args)
'''
        return self._reference_files(spec, body)

    def build_scenario(self, spec: ProblemSpecification, rng: random.Random, size: int) -> List[Operation]:
        skus = spec.entities["skus"]
        ops: List[Operation] = []

        def add(args, kind="random"):
            ops.append(Operation(op_id=len(ops), args=args, kind=kind))

        add(("receive", skus[0], 10, 2.5), "edge")
        add(("receive", skus[0], 0, 1.0), "edge")
        add(("stock", skus[1]), "edge")
        add(("reserve", skus[0], 4), "edge")
        add(("release", skus[0], 10), "edge")
        add(("issue", skus[0], 100), "edge")
        add(("value",), "edge")
        if spec.difficulty in ("L2", "L3"):
            add(("set_threshold", skus[0], 5), "edge")
            add(("low_stock",), "edge")
            add(("set_threshold", skus[1], -1), "edge")
        while len(ops) < size:
            roll = rng.random()
            sku = rng.choice(skus)
            if roll < 0.3:
                add(("receive", sku, rng.randint(1, 8), round(rng.uniform(1, 20), 2)))
            elif roll < 0.5:
                add(("issue", sku, rng.randint(1, 4)))
            elif roll < 0.65:
                add(("reserve", sku, rng.randint(1, 3)))
            elif roll < 0.75:
                add(("release", sku, rng.randint(1, 2)))
            elif roll < 0.88:
                add(("stock", sku))
            else:
                add(("value",))
        if spec.difficulty == "L3":
            add(("snapshot",), "edge")
        return self._finalize_scenario(ops, spec)

    def invariants(
        self, spec: ProblemSpecification
    ) -> List[Invariant]:
        policy = spec.entities["policy"]

        def non_negative_available(trace: Dict[int, Any], ops, spec: ProblemSpecification) -> Optional[str]:
            if policy != "error":
                return None
            for op in ops:
                if op.args[0] != "issue":
                    continue
                value = trace.get(op.op_id)
                if type(value) is int and value < 0:
                    return f"op {op.op_id}: issue вернул отрицательный остаток ({value}) при политике error"
            return None

        def reserved_never_negative(trace: Dict[int, Any], ops, spec: ProblemSpecification) -> Optional[str]:
            for op in ops:
                if op.args[0] not in ("reserve", "release"):
                    continue
                value = trace.get(op.op_id)
                if type(value) is int and value < 0:
                    return f"op {op.op_id}: отрицательный резерв ({value})"
            return None

        return [
            Invariant("available_non_negative", non_negative_available),
            Invariant("reserved_non_negative", reserved_never_negative),
        ]


# ---------------------------------------------------------------------------
# Application: планировщик задач
# ---------------------------------------------------------------------------


class SchedulerTemplate(_StatefulTemplate):
    def _restart_prime_op(self, spec: ProblemSpecification):
        return ("submit", "restart-probe", 0, 1)

    template_id = "scheduler"
    version = "1.0.0"
    family = "application"
    title = "Планировщик задач"

    def build_spec(self, rng: random.Random, difficulty: str) -> ProblemSpecification:
        tie_break = rng.choice(["lexicographic", "fifo"])
        max_priority = rng.choice([5, 9])
        tasks = sorted(rng.sample(["alpha", "beta", "gamma", "delta", "omega", "sigma"], k=4))
        tie_text = (
            "при равном приоритете выбирается лексикографически меньший идентификатор"
            if tie_break == "lexicographic"
            else "при равном приоритете выбирается задача, добавленная раньше"
        )
        rules = {
            "submit": f"submit(task_id, priority, cost) -> количество задач в очереди; дубликат task_id, priority вне 0..{max_priority} или cost <= 0 -> 'error'",
            "cancel": "cancel(task_id) -> количество задач в очереди; неизвестный task_id -> 'error'",
            "run_next": f"run_next() -> идентификатор следующей задачи с максимальным приоритетом ({tie_text}) и её удаление из очереди; пустая очередь -> None",
            "pending": "pending() -> отсортированный список идентификаторов задач в очереди",
        }
        edges = (
            f"повторный submit того же task_id возвращает 'error'",
            f"priority вне 0..{max_priority} возвращает 'error'",
            "cancel неизвестной задачи возвращает 'error'",
            "run_next() на пустой очереди возвращает None",
        )
        extra: Dict[str, str] = {}
        if difficulty in ("L2", "L3"):
            extra = {
                "bump": f"bump(task_id, delta) -> новый приоритет; неизвестный task_id или результат вне 0..{max_priority} -> 'error'",
                "estimate": "estimate() -> суммарная стоимость задач в очереди (int)",
            }
            edges += (
                "bump за пределы диапазона возвращает 'error'",
                "estimate() на пустой очереди возвращает 0",
            )
        if difficulty == "L3":
            extra["snapshot"] = "snapshot() -> {'tasks': {task_id: {'priority','cost','order'}}, 'order': [идентификаторы в порядке добавления]}"
            edges += ("snapshot() сохраняет порядок добавления",)
        rules.update(extra)
        return ProblemSpecification(
            template_id=self.template_id,
            template_version=f"{self.version}+{difficulty.lower()}",
            family=self.family,
            difficulty=difficulty,
            title=self.title,
            interface="def solve(command, *args):\n    ...",
            rules=rules,
            edge_rules=tuple(edges),
            entities={"tie_break": tie_break, "max_priority": max_priority, "tasks": tasks},
            requires_multi_file=difficulty == "L3",
            requires_persistence=difficulty == "L3",
        )

    def reference_files(self, spec: ProblemSpecification) -> Dict[str, str]:
        tie_break = spec.entities["tie_break"]
        max_priority = spec.entities["max_priority"]
        extra = ""
        if spec.difficulty in ("L2", "L3"):
            extra += f'''
    def bump(self, task_id, delta):
        task = self.data["tasks"].get(str(task_id))
        if task is None:
            return "error"
        new_priority = task["priority"] + int(delta)
        if new_priority < 0 or new_priority > {max_priority}:
            return "error"
        task["priority"] = new_priority
        self._persist()
        return new_priority

    def estimate(self):
        return sum(task["cost"] for task in self.data["tasks"].values())
'''
        if spec.difficulty == "L3":
            extra += '''
    def snapshot(self):
        import json
        return json.loads(json.dumps({"tasks": self.data["tasks"], "order": self.data["order"]}))
'''
        tie_key = (
            'lambda name: (-self.data["tasks"][name]["priority"], name)'
            if tie_break == "lexicographic"
            else 'lambda name: (-self.data["tasks"][name]["priority"], self.data["tasks"][name]["order"])'
        )
        body = f'''"""Планировщик: эталонная реализация."""
_DEFAULT = {{"tasks": {{}}, "order": [], "counter": 0}}
_MAX_PRIORITY = {max_priority}


class _Scheduler:
    def __init__(self):
        self.data = _LOAD()

    def _persist(self):
        _SAVE(self.data)

    def submit(self, task_id, priority, cost):
        task_id = str(task_id)
        priority = int(priority)
        cost = int(cost)
        if task_id in self.data["tasks"]:
            return "error"
        if priority < 0 or priority > _MAX_PRIORITY or cost <= 0:
            return "error"
        self.data["tasks"][task_id] = {{
            "priority": priority,
            "cost": cost,
            "order": self.data["counter"],
        }}
        self.data["counter"] += 1
        self.data["order"].append(task_id)
        self._persist()
        return len(self.data["tasks"])

    def cancel(self, task_id):
        task_id = str(task_id)
        if task_id not in self.data["tasks"]:
            return "error"
        del self.data["tasks"][task_id]
        self.data["order"] = [name for name in self.data["order"] if name != task_id]
        self._persist()
        return len(self.data["tasks"])

    def run_next(self):
        if not self.data["tasks"]:
            return None
        best = min(self.data["tasks"], key={tie_key})
        del self.data["tasks"][best]
        self.data["order"] = [name for name in self.data["order"] if name != best]
        self._persist()
        return best

    def pending(self):
        return sorted(self.data["tasks"])
{extra}

_scheduler = _Scheduler()


def solve(command, *args):
    handler = getattr(_scheduler, command, None)
    if handler is None:
        return "error"
    return handler(*args)
'''
        return self._reference_files(spec, body)

    def build_scenario(self, spec: ProblemSpecification, rng: random.Random, size: int) -> List[Operation]:
        tasks = spec.entities["tasks"]
        max_priority = spec.entities["max_priority"]
        ops: List[Operation] = []

        def add(args, kind="random"):
            ops.append(Operation(op_id=len(ops), args=args, kind=kind))

        add(("submit", tasks[0], 1, 10), "edge")
        add(("submit", tasks[0], 2, 10), "edge")
        add(("submit", tasks[1], max_priority + 1, 5), "edge")
        add(("pending",), "edge")
        add(("run_next",), "edge")
        add(("cancel", "ghost"), "edge")
        add(("pending",), "edge")
        if spec.difficulty in ("L2", "L3"):
            add(("bump", tasks[1], 1), "edge")
            add(("bump", tasks[1], 100), "edge")
            add(("estimate",), "edge")
        while len(ops) < size:
            roll = rng.random()
            task = rng.choice(tasks)
            if roll < 0.4:
                add(("submit", task, rng.randint(0, max_priority), rng.randint(1, 20)))
            elif roll < 0.55:
                add(("cancel", task))
            elif roll < 0.75:
                add(("run_next",))
            elif roll < 0.9:
                add(("pending",))
            elif spec.difficulty in ("L2", "L3"):
                add(("estimate",) if rng.random() < 0.5 else ("bump", task, rng.choice([-1, 1])))
            else:
                add(("pending",))
        # финальная разгрузка очереди: run_next до None
        for _ in range(4):
            add(("run_next",), "edge")
        if spec.difficulty == "L3":
            add(("snapshot",), "edge")
        return self._finalize_scenario(ops, spec)

    def invariants(
        self, spec: ProblemSpecification
    ) -> List[Invariant]:
        def pending_is_sorted(trace: Dict[int, Any], ops, spec: ProblemSpecification) -> Optional[str]:
            for op_id, value in trace.items():
                if isinstance(value, list) and value and value != sorted(value):
                    return f"op {op_id}: pending() не отсортирован"
            return None

        def run_next_returns_strategy(trace: Dict[int, Any], ops, spec: ProblemSpecification) -> Optional[str]:
            for op in ops:
                if op.args[0] != "run_next":
                    continue
                value = trace.get(op.op_id)
                if value is not None and not isinstance(value, str):
                    return f"op {op.op_id}: run_next() вернул {type(value).__name__}"
            return None

        return [
            Invariant("pending_sorted", pending_is_sorted),
            Invariant("run_next_type", run_next_returns_strategy),
        ]


# ---------------------------------------------------------------------------
# Application: бронирование ресурсов
# ---------------------------------------------------------------------------


class BookingTemplate(_StatefulTemplate):
    def _restart_prime_op(self, spec: ProblemSpecification):
        return ("book", spec.entities["resources"][0], 1000, 1010, spec.entities["users"][0])

    template_id = "booking"
    version = "1.0.0"
    family = "application"
    title = "Бронирование переговорных"

    def build_spec(self, rng: random.Random, difficulty: str) -> ProblemSpecification:
        overlap = rng.choice(["half_open", "inclusive"])
        resources = sorted(rng.sample(["room-a", "room-b", "room-c", "room-d"], k=2))
        users = sorted(rng.sample(["ivanov", "petrov", "sidorov"], k=2))
        if overlap == "half_open":
            overlap_text = "интервалы полуоткрытые [start, end): конец не пересекается со следующим началом"
        else:
            overlap_text = "интервалы замкнутые [start, end]: конец и начало на одной точке считаются пересечением"
        rules = {
            "book": f"book(resource, start, end, user) -> идентификатор брони (int, монотонно возрастает с 1 и не переиспользуется после cancel); end <= start или start < 0 или пересечение с существующей бронью того же ресурса -> 'error' ({overlap_text})",
            "cancel": "cancel(booking_id) -> количество оставшихся броней; неизвестный id -> 'error'",
            "schedule": "schedule(resource) -> список броней вида [[start, end, user], ...], отсортированный по start; пустой ресурс -> []",
        }
        edges = (
            f"{overlap_text}",
            "end <= start возвращает 'error'",
            "negative start возвращает 'error'",
            "cancel неизвестной брони возвращает 'error'",
            "schedule по свободному ресурсу возвращает []",
        )
        extra: Dict[str, str] = {}
        if difficulty in ("L2", "L3"):
            extra = {
                "extend": f"extend(booking_id, new_end) -> новый конец; new_end <= текущего конца, неизвестный id или пересечение -> 'error' ({overlap_text})",
            }
            edges += ("extend за пределы занятого интервала возвращает 'error'",)
        if difficulty == "L3":
            extra["snapshot"] = "snapshot() -> {'next_id': int, 'bookings': {id: {'resource','start','end','user'}}}"
            edges += ("snapshot() сохраняет брони между запусками",)
        rules.update(extra)
        return ProblemSpecification(
            template_id=self.template_id,
            template_version=f"{self.version}+{difficulty.lower()}",
            family=self.family,
            difficulty=difficulty,
            title=self.title,
            interface="def solve(command, *args):\n    ...",
            rules=rules,
            edge_rules=tuple(edges),
            entities={"overlap": overlap, "resources": resources, "users": users},
            requires_multi_file=difficulty == "L3",
            requires_persistence=difficulty == "L3",
        )

    def reference_files(self, spec: ProblemSpecification) -> Dict[str, str]:
        overlap = spec.entities["overlap"]
        extra = ""
        if spec.difficulty in ("L2", "L3"):
            extra += '''
    def extend(self, booking_id, new_end):
        booking = self.data["bookings"].get(str(booking_id))
        if booking is None:
            return "error"
        new_end = int(new_end)
        if new_end <= booking["end"]:
            return "error"
        if self._conflicts(booking["resource"], booking["start"], new_end, ignore=str(booking_id)):
            return "error"
        booking["end"] = new_end
        self._persist()
        return new_end
'''
        if spec.difficulty == "L3":
            extra += '''
    def snapshot(self):
        import json
        return json.loads(json.dumps({"next_id": self.data["next_id"], "bookings": self.data["bookings"]}))
'''
        body = f'''"""Бронирование: эталонная реализация."""
_DEFAULT = {{"bookings": {{}}, "next_id": 1}}
_OVERLAP = {overlap!r}


def _overlaps(start_a, end_a, start_b, end_b):
    if _OVERLAP == "half_open":
        return start_a < end_b and start_b < end_a
    return start_a <= end_b and start_b <= end_a


class _Booking:
    def __init__(self):
        self.data = _LOAD()

    def _persist(self):
        _SAVE(self.data)

    def _conflicts(self, resource, start, end, ignore=None):
        for booking_id, booking in self.data["bookings"].items():
            if booking_id == ignore:
                continue
            if booking["resource"] != str(resource):
                continue
            if _overlaps(int(start), int(end), booking["start"], booking["end"]):
                return True
        return False

    def book(self, resource, start, end, user):
        start = int(start)
        end = int(end)
        if end <= start or start < 0:
            return "error"
        if self._conflicts(resource, start, end):
            return "error"
        booking_id = self.data["next_id"]
        self.data["next_id"] = booking_id + 1
        self.data["bookings"][str(booking_id)] = {{
            "resource": str(resource),
            "start": start,
            "end": end,
            "user": str(user),
        }}
        self._persist()
        return booking_id

    def cancel(self, booking_id):
        if str(booking_id) not in self.data["bookings"]:
            return "error"
        del self.data["bookings"][str(booking_id)]
        self._persist()
        return len(self.data["bookings"])

    def schedule(self, resource):
        rows = [
            [booking["start"], booking["end"], booking["user"]]
            for booking in self.data["bookings"].values()
            if booking["resource"] == str(resource)
        ]
        return sorted(rows)
{extra}

_booking = _Booking()


def solve(command, *args):
    handler = getattr(_booking, command, None)
    if handler is None:
        return "error"
    return handler(*args)
'''
        return self._reference_files(spec, body)

    def build_scenario(self, spec: ProblemSpecification, rng: random.Random, size: int) -> List[Operation]:
        resources = spec.entities["resources"]
        users = spec.entities["users"]
        ops: List[Operation] = []

        def add(args, kind="random"):
            ops.append(Operation(op_id=len(ops), args=args, kind=kind))

        add(("book", resources[0], 10, 20, users[0]), "edge")
        add(("book", resources[0], 5, 10, users[1]), "edge")
        add(("book", resources[0], 30, 30, users[0]), "edge")
        add(("book", resources[1], -1, 5, users[0]), "edge")
        add(("schedule", resources[0]), "edge")
        add(("cancel", 999), "edge")
        if spec.difficulty in ("L2", "L3"):
            # отдельная бронь под extend: он обязан упереться в пересечение
            add(("book", resources[0], 30, 40, users[0]), "edge")
            add(("extend", 1, 35), "edge")
            add(("extend", 1, 12), "edge")
            add(("extend", 1, 45), "edge")
        while len(ops) < size:
            roll = rng.random()
            if roll < 0.45:
                start = rng.randint(0, 40)
                add(("book", rng.choice(resources), start, start + rng.randint(1, 6), rng.choice(users)))
            elif roll < 0.6:
                add(("cancel", rng.randint(1, 4)))
            elif roll < 0.8:
                add(("schedule", rng.choice(resources)))
            elif spec.difficulty in ("L2", "L3"):
                add(("extend", rng.randint(1, 4), rng.randint(5, 50)))
            else:
                add(("schedule", resources[0]))
        if spec.difficulty == "L3":
            add(("snapshot",), "edge")
        return self._finalize_scenario(ops, spec)

    def invariants(
        self, spec: ProblemSpecification
    ) -> List[Invariant]:
        def ids_are_ints(trace: Dict[int, Any], ops, spec: ProblemSpecification) -> Optional[str]:
            for op in ops:
                if op.args[0] != "book":
                    continue
                value = trace.get(op.op_id)
                if value == "error":
                    continue
                if type(value) is not int or value <= 0:
                    return f"op {op.op_id}: book вернул не положительный int ({value!r})"
            return None

        def schedule_sorted(trace: Dict[int, Any], ops, spec: ProblemSpecification) -> Optional[str]:
            for op_id, value in trace.items():
                if isinstance(value, list) and value and value != sorted(value):
                    return f"op {op_id}: schedule() не отсортирован"
            return None

        return [
            Invariant("booking_ids_positive", ids_are_ints),
            Invariant("schedule_sorted", schedule_sorted),
        ]


#: Реестр шаблонов. Плагином не регистрируется: публичный генератор один.
TEMPLATES: Dict[str, ProblemTemplate] = {
    template.template_id: template
    for template in (
        CartTemplate(),
        InventoryTemplate(),
        SchedulerTemplate(),
        BookingTemplate(),
    )
}

#: Пары (шаблон, уровень), которые генератор обязан уметь построить.
MATRIX = tuple(
    (template_id, difficulty)
    for template_id in TEMPLATES
    for difficulty in (("L1",) if TEMPLATES[template_id].family == "component" else ("L1", "L2", "L3"))
)


def get_template(template_id: str) -> ProblemTemplate:
    if template_id not in TEMPLATES:
        raise KeyError(f"неизвестный шаблон: {template_id}; доступны: {sorted(TEMPLATES)}")
    return TEMPLATES[template_id]
