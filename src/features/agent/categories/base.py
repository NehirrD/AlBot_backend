"""Categories: one product category (laptop, phone, ...) = one file in this folder.

A CategoryProfile holds everything that is specific to one kind of product:
what the user can require, which specs we read from a product page, extra
guidance for the PLAN and RANK prompts, and plain-code rules that check a
product against the requirements.

How to add a new category
-------------------------
1. Create ``categories/<slug>.py``::

       class PhoneRequirements(BaseRequirements):    # adds min_price / max_price
           min_storage_gb: int | None = None

       class PhoneSpecs(BaseSpecs):                  # adds price
           storage_gb: int | None = None             # None = not found on the page

       def min_storage(requirements, specs) -> Verdict:
           ...

       class PhoneProfile(CategoryProfile):
           slug = "phone"
           display_name = "Telefon"
           description = "Smartphones."
           Requirements = PhoneRequirements
           Specs = PhoneSpecs
           plan_guidance = "..."
           rank_guidance = "..."
           rules = [price_within_budget, min_storage]   # order matters: checked top to bottom

2. Add ``PhoneProfile`` to the ``CATEGORIES`` list in ``registration.py``.

Writing a rule
--------------
A rule is a plain function ``(requirements, specs) -> Verdict``:
- ``PASS``: the product meets this requirement (or the user did not ask for it).
- ``FAIL``: the product clearly does not meet it.
- ``UNKNOWN``: the spec is missing on the product page. Never guess; UNKNOWN
  will later trigger extra research instead of dropping the product.
"""

from collections.abc import Callable
from decimal import Decimal
from enum import StrEnum
from typing import ClassVar

from pydantic import BaseModel


class Verdict(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    UNKNOWN = "unknown"


class BaseRequirements(BaseModel):
    """Requirements every category has. Category profiles subclass this."""

    min_price: Decimal | None = None
    max_price: Decimal | None = None


class BaseSpecs(BaseModel):
    """Specs every product has. ``None`` means the value was not found on the page."""

    price: Decimal | None = None


# A rule checks one requirement against one product's specs.
Rule = Callable[[BaseRequirements, BaseSpecs], Verdict]


def price_within_budget(requirements: BaseRequirements, specs: BaseSpecs) -> Verdict:
    """Common rule: the price is between min_price and max_price (when given)."""
    if requirements.min_price is None and requirements.max_price is None:
        return Verdict.PASS
    if specs.price is None:
        return Verdict.UNKNOWN
    if requirements.max_price is not None and specs.price > requirements.max_price:
        return Verdict.FAIL
    if requirements.min_price is not None and specs.price < requirements.min_price:
        return Verdict.FAIL
    return Verdict.PASS


class CategoryProfile:
    """Base class for a category. Subclasses only set class attributes."""

    slug: ClassVar[str]  # stable id, e.g. "laptop"
    display_name: ClassVar[str]  # shown to the user (Turkish)
    description: ClassVar[str]  # one line
    Requirements: ClassVar[type[BaseRequirements]]
    Specs: ClassVar[type[BaseSpecs]]
    plan_guidance: ClassVar[str]  # extra text for the PLAN prompt
    rank_guidance: ClassVar[str]  # extra text for the RANK prompt
    rules: ClassVar[list[Rule]]  # checked in list order

    @classmethod
    def check(cls, requirements: BaseRequirements, specs: BaseSpecs) -> Verdict:
        """Runs every rule. Any FAIL -> FAIL; otherwise any UNKNOWN -> UNKNOWN; otherwise PASS."""
        verdicts = [rule(requirements, specs) for rule in cls.rules]
        if Verdict.FAIL in verdicts:
            return Verdict.FAIL
        if Verdict.UNKNOWN in verdicts:
            return Verdict.UNKNOWN
        return Verdict.PASS
