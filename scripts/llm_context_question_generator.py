import argparse
import random
from pathlib import Path
import requests


DEFAULT_GENERATION_RESERVE = 8000
DEFAULT_PROMPT_FILL_RATIO = 0.80
FALLBACK_CHARS_PER_TOKEN = 2.2


def parse_context(value: str) -> int:
    s = value.strip().upper()
    if s.endswith("K"):
        return int(float(s[:-1]) * 1024)
    return int(s)


class TokenCounter:
    def __init__(self, server_url: str | None = None):
        self.server_url = server_url.rstrip("/") if server_url else None
        self.exact_available = False

        if self.server_url:
            try:
                self._probe()
                self.exact_available = True
            except Exception:
                self.exact_available = False

    def _probe(self) -> None:
        url = f"{self.server_url}/health"
        r = requests.get(url, timeout=5)
        r.raise_for_status()

    def apply_template(self, messages: list[dict]) -> str:
        url = f"{self.server_url}/apply-template"
        r = requests.post(url, json={"messages": messages}, timeout=60)
        r.raise_for_status()
        return r.json()["prompt"]

    def tokenize_text(self, text: str) -> int:
        url = f"{self.server_url}/tokenize"
        r = requests.post(
            url,
            json={
                "content": text,
                "add_special": False,
                "parse_special": True,
            },
            timeout=60,
        )
        r.raise_for_status()
        return len(r.json()["tokens"])

    def count_chat_tokens(self, user_prompt: str, system_prompt: str | None = None) -> int:
        if self.exact_available:
            messages = []
            if system_prompt:
                messages.append({"role": "system", "content": system_prompt})
            messages.append({"role": "user", "content": user_prompt})
            rendered_prompt = self.apply_template(messages)
            return self.tokenize_text(rendered_prompt)

        # fallback-оценка без сервера
        extra_chat_overhead = 200
        return int(len(user_prompt) / FALLBACK_CHARS_PER_TOKEN) + extra_chat_overhead


def generate_record(index: int, rng: random.Random) -> dict:
    groups = ["A", "B", "C", "D"]
    flags = ["Y", "N"]
    return {
        "id": f"R{index:06d}",
        "group": rng.choice(groups),
        "flag": rng.choice(flags),
        "value": rng.randint(10, 9999),
        "score": rng.randint(1, 1000),
    }


def record_to_line(rec: dict) -> str:
    return (
        f"ID={rec['id']}; "
        f"GROUP={rec['group']}; "
        f"FLAG={rec['flag']}; "
        f"VALUE={rec['value']}; "
        f"SCORE={rec['score']}"
    )


def choose_matching_records(records: list[dict]) -> list[dict]:
    matched = []
    for rec in records:
        if rec["group"] == "A" and rec["flag"] == "Y" and rec["value"] % 7 == 0:
            matched.append(rec)
    matched.sort(key=lambda x: (-x["score"], x["id"]))
    return matched


def build_expected_answer(records: list[dict]) -> str:
    matched = choose_matching_records(records)
    ids = [r["id"] for r in matched[:20]]
    total = sum(r["value"] for r in matched)
    count = len(matched)
    return f"RESULT={ids}; COUNT={count}; SUM={total}"


def build_question_text(records: list[dict], context_tokens: int, seed: int, prompt_budget: int) -> str:
    header = f"""LLM CONTEXT TASK

Context size: {context_tokens} tokens
Prompt budget: {prompt_budget} tokens
Seed: {seed}

TASK:
Below is a list of records.

You must:
1. Select only records where GROUP=A
2. Select only records where FLAG=Y
3. Select only records where VALUE is divisible by 7
4. Sort matching records by SCORE descending
5. If SCORE is equal, sort by ID ascending
6. Return only the first 20 IDs
7. Also return total COUNT of all matching records
8. Also return SUM of VALUE over all matching records

OUTPUT FORMAT:
RESULT=[id1,id2,...]; COUNT=<number>; SUM=<number>

Do not explain anything.
Return only one final line in the exact format above.

RECORDS:
"""
    body = "\n".join(record_to_line(r) for r in records)
    return header + body + "\n"


def build_fitted_task(
        context_str: str,
        seed: int,
        token_counter: TokenCounter,
        generation_reserve: int,
        fill_ratio: float,
        system_prompt: str | None = None,
) -> tuple[str, str, int, int]:
    context_tokens = parse_context(context_str)
    prompt_budget = context_tokens - generation_reserve
    if prompt_budget < 1000:
        raise ValueError("Слишком маленький доступный prompt budget.")

    hard_limit = int(prompt_budget * fill_ratio)

    rng = random.Random(seed)
    records: list[dict] = []

    best_question = None
    best_tokens = 0
    idx = 1

    while True:
        records.append(generate_record(idx, rng))
        idx += 1

        question = build_question_text(records, context_tokens, seed, hard_limit)
        tokens = token_counter.count_chat_tokens(question, system_prompt=system_prompt)

        if tokens <= hard_limit:
            best_question = question
            best_tokens = tokens
            continue

        records.pop()
        break

    if best_question is None:
        raise RuntimeError("Не удалось уместить даже минимальную задачу.")

    expected_answer = build_expected_answer(records)
    combined = best_question + "\n[EXPECTED_ANSWER]\n" + expected_answer + "\n"
    return combined, expected_answer, best_tokens, hard_limit


def save_one_file(text: str, out_dir: str, context_str: str) -> str:
    path = Path(out_dir)
    path.mkdir(parents=True, exist_ok=True)
    safe_context = context_str.lower().replace(" ", "").replace("/", "_")
    file_path = path / f"task_{safe_context}.txt"
    file_path.write_text(text, encoding="utf-8")
    return str(file_path)


def parse_args():
    parser = argparse.ArgumentParser(description="Генератор одной задачи под размер контекста")
    parser.add_argument("--context", type=str, default="32K")
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--out-dir", type=str, default="generated_tasks")
    parser.add_argument("--server-url", type=str, default="")
    parser.add_argument("--generation-reserve", type=int, default=16000)
    parser.add_argument("--fill-ratio", type=float, default=0.80)
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    server_url = args.server_url.strip() or None
    counter = TokenCounter(server_url=server_url)

    combined_text, expected_answer, final_tokens, hard_limit = build_fitted_task(
        context_str=args.context,
        seed=args.seed,
        token_counter=counter,
        generation_reserve=args.generation_reserve,
        fill_ratio=args.fill_ratio,
        system_prompt=None,
    )

    saved_path = save_one_file(combined_text, args.out_dir, args.context)

    print("=" * 80)
    print("Готово")
    print(f"Контекст:             {parse_context(args.context)}")
    print(f"Лимит prompt:         {hard_limit}")
    print(f"Оценка prompt:        {final_tokens}")
    print(f"Точный режим:         {counter.exact_available}")
    print(f"Seed:                 {args.seed}")
    print(f"Файл:                 {saved_path}")
    print("=" * 80)
    print("\nEXPECTED ANSWER:")
    print(expected_answer)

    if not counter.exact_available:
        print("\n[WARNING] llama.cpp server недоступен. Использована грубая fallback-оценка.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())