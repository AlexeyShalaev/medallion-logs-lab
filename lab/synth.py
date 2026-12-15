"""Synthetic LLM generations: small facts and heavy bodies in two formats.

The data is made up and deterministic for a given seed. Nothing here comes from a real service.
"""

from __future__ import annotations

import random
import uuid
from dataclasses import dataclass
from datetime import datetime

WORDS = (
    "запрос ответ модель контекст документ пользователь договор счёт оплата доставка заказ клиент "
    "ошибка сервис поддержка тариф карта перевод лимит отчёт таблица функция класс метод тест "
    "релиз ветка ревью база индекс партиция журнал реплика бэкап очередь потребитель архив "
    "request response model context document user invoice payment delivery order customer error "
    "service support plan card transfer limit report table function class method test release "
    "branch review database index partition journal replica backup queue consumer archive the a "
    "and of to in is for on with as by at from this that be are was it not or"
).split()

# name: (weight, prompt length in words, answer length in words)
SERVICES = {
    "support-bot": (5, (200, 1200), (40, 250)),
    "code-review": (1, (2000, 9000), (150, 600)),
    "search": (3, (800, 4000), (60, 300)),
    "classifier": (4, (20, 150), (1, 3)),
}

SYSTEM_PROMPTS = {
    "support-bot": [
        "Ты — вежливый ассистент поддержки. Отвечай кратко и по делу.",
        "Ты — ассистент поддержки. Отвечай только по базе знаний ниже.",
    ],
    "code-review": ["You are a strict code reviewer. Point out bugs first, style last."],
    "search": ["Answer using only the documents below. Cite the document for every claim."],
    "classifier": ["Classify the message as billing, bug, question or other. Reply with one word."],
}

# Made-up price in dollars per one million input and output tokens.
MODELS = {
    "small-model": (0.15, 0.60),
    "large-model": (2.00, 8.00),
    "local-model": (0.00, 0.00),
}

SERVICE_MODELS = {
    "support-bot": ["small-model", "large-model"],
    "code-review": ["large-model", "local-model"],
    "search": ["small-model", "local-model"],
    "classifier": ["local-model"],
}


@dataclass(frozen=True)
class Generation:
    id: str
    created_at: datetime
    pod: str
    service: str
    model: str
    status: str
    in_tokens: int
    out_tokens: int
    cost: float
    request: dict
    response: dict
    provider_request: dict
    provider_response: dict

    def body(self) -> dict:
        return {
            "id": self.id,
            "request": self.request,
            "response": self.response,
            "provider_request": self.provider_request,
            "provider_response": self.provider_response,
        }


class Synth:
    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)

    def seconds(self, n: int) -> list[int]:
        return sorted(self.rng.randint(0, 59) for _ in range(n))

    def make(self, created_at: datetime, pod: str) -> Generation:
        rng = self.rng
        service = rng.choices(list(SERVICES), weights=[v[0] for v in SERVICES.values()])[0]
        _, (p_min, p_max), (a_min, a_max) = SERVICES[service]
        model = rng.choice(SERVICE_MODELS[service])
        system = rng.choice(SYSTEM_PROMPTS[service])
        user_text = " ".join(rng.choices(WORDS, k=rng.randint(p_min, p_max)))

        roll = rng.random()
        status = "success" if roll < 0.97 else ("provider_error" if roll < 0.99 else "client_error")
        answer = " ".join(rng.choices(WORDS, k=rng.randint(a_min, a_max))) if status == "success" else ""

        # Roughly four characters per token.
        in_tokens = max(1, (len(system) + len(user_text)) // 4)
        out_tokens = len(answer) // 4
        price_in, price_out = MODELS[model]
        cost = round((in_tokens * price_in + out_tokens * price_out) / 1_000_000, 8) if status == "success" else 0.0

        gen_id = str(uuid.UUID(int=rng.getrandbits(128), version=4))
        request = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user_text}],
            "max_tokens": 1024,
        }
        provider_request = {
            "model": model,
            "input": [
                {"role": "system", "content": [{"type": "input_text", "text": system}]},
                {"role": "user", "content": [{"type": "input_text", "text": user_text}]},
            ],
            "max_output_tokens": 1024,
        }
        if status == "success":
            response = {
                "choices": [{"message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}],
                "usage": {"input_tokens": in_tokens, "output_tokens": out_tokens},
            }
            provider_response = {
                "output": [{"type": "message", "content": [{"type": "output_text", "text": answer}]}],
                "usage": {"prompt_tokens": in_tokens, "completion_tokens": out_tokens},
            }
        else:
            response = {"error": {"type": status, "message": "the request failed"}}
            provider_response = {"error": {"code": 500 if status == "provider_error" else 400}}

        return Generation(
            id=gen_id,
            created_at=created_at,
            pod=pod,
            service=service,
            model=model,
            status=status,
            in_tokens=in_tokens,
            out_tokens=out_tokens,
            cost=cost,
            request=request,
            response=response,
            provider_request=provider_request,
            provider_response=provider_response,
        )
