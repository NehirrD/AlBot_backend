"""Laptop category: the laptop-specific logic of the demo in CategoryProfile form."""

# Not wired yet: steps/plan.py, steps/validate.py and steps/rank.py still use their own
# laptop logic and internal/prompts.py. A teammate will switch them to this profile.
from typing import Literal

from features.agent.categories.base import (
    BaseRequirements,
    BaseSpecs,
    CategoryProfile,
    Verdict,
    price_within_budget,
)


class LaptopRequirements(BaseRequirements):
    min_ram_gb: int | None = None
    gpu: Literal["dedicated", "any"] = "any"
    min_vram_gb: int | None = None
    min_cpu_cores: int | None = None


class LaptopSpecs(BaseSpecs):
    ram_gb: int | None = None
    gpu: str | None = None  # e.g. "RTX 4050" or "integrated"


def min_ram(requirements: LaptopRequirements, specs: LaptopSpecs) -> Verdict:
    if requirements.min_ram_gb is None:
        return Verdict.PASS
    if specs.ram_gb is None:
        return Verdict.UNKNOWN
    return Verdict.PASS if specs.ram_gb >= requirements.min_ram_gb else Verdict.FAIL


def dedicated_gpu_if_required(requirements: LaptopRequirements, specs: LaptopSpecs) -> Verdict:
    if requirements.gpu != "dedicated":
        return Verdict.PASS
    if specs.gpu is None:
        return Verdict.UNKNOWN
    return Verdict.FAIL if specs.gpu.strip().lower() == "integrated" else Verdict.PASS


class LaptopProfile(CategoryProfile):
    slug = "laptop"
    display_name = "Dizüstü bilgisayar"
    description = "Laptops for gaming, office, study and creative work."
    Requirements = LaptopRequirements
    Specs = LaptopSpecs
    # Copied from PLAN_SYSTEM_PROMPT in internal/prompts.py.
    plan_guidance = (
        "- Rendering, 3D, video editing: dedicated GPU, at least 16 GB RAM (32 GB for heavy work), "
        "at least 6 GB VRAM.\n"
        "- Gaming: dedicated GPU, at least 16 GB RAM.\n"
        "- Office, browsing, study: integrated GPU is enough, 8 to 16 GB RAM."
    )
    # Copied from RANK_SYSTEM_PROMPT in internal/prompts.py.
    rank_guidance = (
        "Weigh how well the specs fit the use case, and the price relative to what the user wants "
        "(if they asked for an affordable laptop, value for money matters)."
    )
    # Order matters: rules are checked top to bottom.
    rules = [price_within_budget, min_ram, dedicated_gpu_if_required]
