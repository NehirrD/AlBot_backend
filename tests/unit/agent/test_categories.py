from features.agent.categories.base import Verdict, price_within_budget
from features.agent.categories.laptop import (
    LaptopProfile,
    LaptopRequirements,
    LaptopSpecs,
    dedicated_gpu_if_required,
    min_ram,
)


def test_min_ram_rule():
    req = LaptopRequirements(min_ram_gb=16)
    assert min_ram(req, LaptopSpecs(ram_gb=16)) == Verdict.PASS
    assert min_ram(req, LaptopSpecs(ram_gb=8)) == Verdict.FAIL
    assert min_ram(req, LaptopSpecs()) == Verdict.UNKNOWN
    assert min_ram(LaptopRequirements(), LaptopSpecs()) == Verdict.PASS  # not required


def test_dedicated_gpu_rule():
    req = LaptopRequirements(gpu="dedicated")
    assert dedicated_gpu_if_required(req, LaptopSpecs(gpu="RTX 4050")) == Verdict.PASS
    assert dedicated_gpu_if_required(req, LaptopSpecs(gpu="integrated")) == Verdict.FAIL
    assert dedicated_gpu_if_required(req, LaptopSpecs()) == Verdict.UNKNOWN
    assert dedicated_gpu_if_required(LaptopRequirements(gpu="any"), LaptopSpecs()) == Verdict.PASS


def test_price_rule():
    req = LaptopRequirements(max_price=50000)
    assert price_within_budget(req, LaptopSpecs(price=42000)) == Verdict.PASS
    assert price_within_budget(req, LaptopSpecs(price=55000)) == Verdict.FAIL
    assert price_within_budget(req, LaptopSpecs()) == Verdict.UNKNOWN
    assert (
        price_within_budget(LaptopRequirements(min_price=30000), LaptopSpecs(price=20000))
        == Verdict.FAIL
    )


def test_profile_combines_rules():
    req = LaptopRequirements(min_ram_gb=16, gpu="dedicated", max_price=50000)
    assert (
        LaptopProfile.check(req, LaptopSpecs(price=42000, ram_gb=16, gpu="RTX 4050"))
        == Verdict.PASS
    )
    assert LaptopProfile.check(req, LaptopSpecs(price=42000, ram_gb=16)) == Verdict.UNKNOWN
    # FAIL wins over UNKNOWN
    assert LaptopProfile.check(req, LaptopSpecs(price=42000, ram_gb=8)) == Verdict.FAIL


def test_profile_attributes():
    assert LaptopProfile.slug == "laptop"
    assert LaptopProfile.display_name
    assert "dedicated GPU" in LaptopProfile.plan_guidance
    assert LaptopProfile.rank_guidance
    assert LaptopProfile.rules == [price_within_budget, min_ram, dedicated_gpu_if_required]
