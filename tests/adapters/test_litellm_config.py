from pathlib import Path

import yaml


CONFIG_PATH = Path(__file__).parents[2] / "docker" / "litellm" / "config.yaml"


def load_litellm_config():
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))


def test_deepseek_deployments_disable_thinking_mode():
    deployments = {
        deployment["model_name"]: deployment["litellm_params"]
        for deployment in load_litellm_config()["model_list"]
    }

    for model_name in ("albot-cheap-deepseek", "albot-strong-deepseek"):
        assert deployments[model_name]["extra_body"]["thinking"]["type"] == "disabled"


def test_non_deepseek_deployments_do_not_set_thinking_mode():
    deployments = {
        deployment["model_name"]: deployment["litellm_params"]
        for deployment in load_litellm_config()["model_list"]
    }

    for model_name in (
        "albot-cheap",
        "albot-cheap-groq",
        "albot-strong",
        "albot-strong-cerebras",
    ):
        assert "extra_body" not in deployments[model_name]


def test_alias_fallback_order_is_preserved():
    assert load_litellm_config()["router_settings"]["fallbacks"] == [
        {"albot-cheap": ["albot-cheap-groq", "albot-cheap-deepseek"]},
        {"albot-strong": ["albot-strong-cerebras", "albot-strong-deepseek"]},
    ]


def test_router_retry_and_cooldown_settings_are_preserved():
    router_settings = load_litellm_config()["router_settings"]

    assert router_settings["cooldown_time"] == 60
    assert router_settings["num_retries"] == 0
    assert router_settings["allowed_fails"] == 0
