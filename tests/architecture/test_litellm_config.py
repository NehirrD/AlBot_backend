from pathlib import Path

import yaml

CONFIG_PATH = Path(__file__).parents[2] / "docker" / "litellm" / "config.yaml"


def load_litellm_config():
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))


def deployments_by_alias():
    deployments: dict[str, list[dict]] = {}
    for deployment in load_litellm_config()["model_list"]:
        deployments.setdefault(deployment["model_name"], []).append(deployment)

    return {
        alias: sorted(
            alias_deployments,
            key=lambda deployment: deployment["litellm_params"]["order"],
        )
        for alias, alias_deployments in deployments.items()
    }


def test_only_expected_aliases_are_configured():
    assert set(deployments_by_alias()) == {"albot-cheap", "albot-strong"}


def test_alias_priority_chains_are_configured_in_order():
    deployments = deployments_by_alias()

    assert [
        (deployment["litellm_params"]["order"], deployment["litellm_params"]["model"])
        for deployment in deployments["albot-cheap"]
    ] == [
        (1, "anthropic/claude-haiku-5-5"),
        (2, "cloudflare/@cf/openai/gpt-oss-20b"),
        (3, "zai/glm-4.5-flash"),
        (4, "openrouter/nvidia/nemotron-3.5-super-vl:free"),
    ]

    assert [
        (deployment["litellm_params"]["order"], deployment["litellm_params"]["model"])
        for deployment in deployments["albot-strong"]
    ] == [
        (1, "anthropic/claude-haiku-5-5"),
        (2, "cloudflare/@cf/openai/gpt-oss-120b"),
        (3, "zai/glm-4.5-flash"),
        (4, "openrouter/nvidia/nemotron-3.5-super-vl:free"),
    ]


def test_claude_deployments_drop_temperature():
    # Claude Haiku 5.5 rejects a non-default temperature with HTTP 400.
    for deployments in deployments_by_alias().values():
        claude = deployments[0]["litellm_params"]
        assert claude["model"].startswith("anthropic/")
        assert claude["additional_drop_params"] == ["temperature"]


def test_every_deployment_has_a_timeout():
    for deployments in deployments_by_alias().values():
        for deployment in deployments:
            assert deployment["litellm_params"]["timeout"] > 0


def test_only_the_last_resort_is_exempt_from_cooldown():
    for deployments in deployments_by_alias().values():
        cooldowns = [
            deployment["litellm_params"].get("cooldown_time") for deployment in deployments
        ]
        assert cooldowns == [None] * (len(deployments) - 1) + [0]


def test_provider_api_keys_are_read_from_environment():
    for deployments in deployments_by_alias().values():
        for deployment in deployments:
            api_key = deployment["litellm_params"]["api_key"]
            assert api_key.startswith("os.environ/")


def test_router_retry_and_cooldown_settings_are_preserved():
    router_settings = load_litellm_config()["router_settings"]

    assert router_settings["routing_strategy"] == "simple-shuffle"
    assert router_settings["cooldown_time"] == 30
    assert router_settings["num_retries"] == 0
    assert router_settings["allowed_fails"] == 0
