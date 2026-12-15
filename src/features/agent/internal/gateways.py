from dataclasses import dataclass
from typing import Protocol
import json

from adapters.llm.dtos.llm_request_dto import LLMRequestDto, Message
from adapters.llm.llm_base import BaseLLMAdapter
from features.agent.internal.prompts import PLAN_SYSTEM_PROMPT, RANK_SYSTEM_PROMPT, REPLAN_SYSTEM_PROMPT

class LLMGateway(Protocol):
    async def plan(self, query: str) -> dict: ...
    async def replan(self, query: str, filters: dict, passed: int, total: int) -> dict: ...
    async def rank(self, query: str, filters: dict, products: list[dict]) -> dict: ...


class DatasetGateway(Protocol):
    async def all(self) -> list[dict]: ...
    async def get_many(self, ids: list[str]) -> list[dict]: ...

class _NonObjectJSONError(ValueError):
    """Raised when valid JSON has a top-level value other than an object."""


class RealLLM:
    MAX_ATTEMPTS = 2
    PLAN_MODEL = "albot-cheap"
    RANK_MODEL = "albot-strong"
    MAX_TOKENS = 4096

    def __init__(self, adapter: BaseLLMAdapter):
        self.adapter = adapter

    async def plan(self, query: str) -> dict:
        return await self._ask_json(
            PLAN_SYSTEM_PROMPT,
            query,
            model=self.PLAN_MODEL,
            temperature=0.2,
        )

    async def replan(self, query: str, filters: dict, passed: int, total: int) -> dict:
        payload = {
            "user_request": query,
            "previous_filters": filters,
            "result": {"passed": passed, "total": total},
        }
        return await self._ask_json(
            REPLAN_SYSTEM_PROMPT,
            json.dumps(payload, ensure_ascii=False),
            model=self.PLAN_MODEL,
            temperature=0.2,
        )

    async def rank(self, query: str, filters: dict, products: list[dict]) -> dict:
        payload = {
            "user_request": query,
            "requirements": filters.get("requirements", {}),
            "candidates": products,
        }
        return await self._ask_json(
            RANK_SYSTEM_PROMPT,
            json.dumps(payload, ensure_ascii=False),
            model=self.RANK_MODEL,
            temperature=0.3,
        )

    async def _ask_json(
        self, system_prompt: str, user_content: str, model: str, temperature: float
    ) -> dict:
        last_error: Exception | None = None
        for _ in range(self.MAX_ATTEMPTS):
            request = LLMRequestDto(
                model=model,
                messages=[
                    Message(role="system", content=system_prompt),
                    Message(role="user", content=user_content),
                ],
                temperature=temperature,
                max_tokens=self.MAX_TOKENS,
                response_format={"type": "json_object"},
            )
            response = await self.adapter.generate(request)
            try:
                return self._parse_json(response.content)
            except (json.JSONDecodeError, _NonObjectJSONError) as error:
                last_error = error
        raise ValueError(
            f"LLM geçerli JSON döndürmedi ({self.MAX_ATTEMPTS} deneme): {last_error}"
        )

    @staticmethod
    # def _parse_json(text: str) -> dict:
    #     start, end = text.find("{"), text.rfind("}")
    #     if start == -1 or end <= start:
    #         raise json.JSONDecodeError("JSON object not found", text, 0)
    #     return json.loads(text[start : end + 1])

    def _parse_json(text: str) -> dict:
        result = json.loads(text)

        if not isinstance(result, dict):
            raise _NonObjectJSONError("LLM JSON yanıtı bir JSON object olmalıdır.")

        return result


class FakeDataset:
    _ROWS = [
        {
            "id": "1",
            "title": "Asus TUF F15 RTX 3050",
            "price": 38000,
            "ram_gb": 16,
            "gpu": "RTX 3050",
        },
        {
            "id": "2",
            "title": "Lenovo LOQ RTX 4050",
            "price": 42000,
            "ram_gb": 16,
            "gpu": "RTX 4050",
        },
        {
            "id": "3",
            "title": "MSI Katana RTX 4060",
            "price": 55000,
            "ram_gb": 32,
            "gpu": "RTX 4060",
        },
        {
            "id": "4",
            "title": "HP 250 G9 ofis",
            "price": 18000,
            "ram_gb": 8,
            "gpu": "integrated",
        },
        {
            "id": "5",
            "title": "Acer Aspire 5",
            "price": 25000,
            "ram_gb": 16,
            "gpu": "integrated",
        },
        {
            "id": "6",
            "title": "Monster Abra A5 RTX 3050",
            "price": 36000,
            "ram_gb": 8,
            "gpu": "RTX 3050",
        },
    ]

    # Listenin kopyasını döner
    async def all(self) -> list[dict]:
        return list(self._ROWS)

    async def get_many(self, ids: list[str]) -> list[dict]:
        wanted = set(ids)
        return [p for p in await self.all() if str(p["id"]) in wanted]

@dataclass
class StepContext:
    llm: LLMGateway
    dataset: DatasetGateway
