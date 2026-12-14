from dataclasses import dataclass
from typing import Protocol

from features.agent.internal.llm_client import LLMClient


class DatasetGateway(Protocol):
    async def all(self) -> list[dict]: ...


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


@dataclass
class ContextToolBox:
    llm: LLMClient
    dataset: DatasetGateway
