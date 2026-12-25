#!/usr/bin/env python3
"""Standalone latency benchmark for every deployment behind the AlBot LiteLLM aliases.

The benchmark talks directly to the existing LiteLLM Proxy at ``/v1`` and pins each
request to one LiteLLM deployment ID. It does not import AlBot application code,
touch PostgreSQL, or use RabbitMQ/workers. Production alias routing/fallbacks are
left unchanged.

Run with::

    poetry run python scripts/benchmark_llm_latency.py

Outputs (in the repository root by default):
- benchmark_results.csv: raw measured results (warm-up excluded)
- benchmark_summary.csv: alias- and model-level summary metrics
- LLM_PERFORMANCE_REPORT.md: comparison tables and conclusions
"""

from __future__ import annotations

import argparse
import csv
import math
import os
import statistics
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "docker/litellm/config.yaml"
DEFAULT_ENV = ROOT / ".env"
DEFAULT_ENDPOINT = "http://localhost:4000/v1"
PROMPT = "What is 2 + 2? Answer with only the result."
WARMUP_REQUESTS = 1
MEASURED_REQUESTS = 10
MAX_TOKENS = 512

ALIAS_GROUPS = {
    "albot-cheap": "cheap",
    "albot-strong": "strong",
}

CSV_FIELDS = [
    "alias_group",
    "production_alias",
    "configured_model",
    "provider",
    "deployment_order",
    "deployment_id",
    "attempt",
    "actual_response_model",
    "latency_ms",
    "prompt_tokens",
    "completion_tokens",
    "tokens_per_second",
    "success",
    "error",
]


@dataclass(frozen=True)
class Deployment:
    alias_group: str
    production_alias: str
    configured_model: str
    provider: str
    order: int
    deployment_id: str | None = None


def load_env_file(path: Path) -> list[str]:
    """Loads KEY=VALUE entries without overriding the current environment.

    Returns secret values so they can be redacted from error messages.
    """
    secrets: list[str] = []
    if not path.exists():
        return secrets

    for raw_line in path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if not key:
            continue
        os.environ.setdefault(key, value)
        upper_key = key.upper()
        if any(token in upper_key for token in ("KEY", "PASSWORD", "SECRET", "TOKEN")):
            if value:
                secrets.append(value)
    return sorted(set(secrets), key=len, reverse=True)


def redact(text: str, secrets: list[str]) -> str:
    result = text
    for secret in secrets:
        result = result.replace(secret, "[REDACTED]")
    return result


def read_deployments(config_path: Path) -> list[Deployment]:
    payload = yaml.safe_load(config_path.read_text())
    model_list = payload.get("model_list") if isinstance(payload, dict) else None
    if not isinstance(model_list, list):
        raise RuntimeError(f"No model_list found in {config_path}")

    deployments: list[Deployment] = []
    for item in model_list:
        production_alias = item.get("model_name")
        if production_alias not in ALIAS_GROUPS:
            raise RuntimeError(f"Unexpected LiteLLM alias: {production_alias!r}")
        params = item.get("litellm_params") or {}
        configured_model = params.get("model")
        if not isinstance(configured_model, str) or not configured_model:
            raise RuntimeError(f"Missing model for alias {production_alias!r}")
        order = int(params.get("order") or 0)
        provider = configured_model.split("/", 1)[0]
        deployments.append(
            Deployment(
                alias_group=ALIAS_GROUPS[production_alias],
                production_alias=production_alias,
                configured_model=configured_model,
                provider=provider,
                order=order,
            )
        )

    if len(deployments) != 10:
        raise RuntimeError(f"Expected 10 configured deployments, found {len(deployments)}")
    for group in ("cheap", "strong"):
        count = sum(d.alias_group == group for d in deployments)
        if count != 5:
            raise RuntimeError(f"Expected 5 {group} deployments, found {count}")
    return deployments


def auth_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }


def resolve_deployment_ids(
    client: httpx.Client,
    deployments: list[Deployment],
    api_key: str,
) -> tuple[list[Deployment], list[dict[str, Any]]]:
    """Maps configured deployments to LiteLLM deployment IDs via /model/info."""
    response = client.get("/model/info", headers=auth_headers(api_key))
    response.raise_for_status()
    payload = response.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        raise RuntimeError("Unexpected /model/info response")

    available: list[dict[str, Any]] = []
    for entry in data:
        params = entry.get("litellm_params") or {}
        info = entry.get("model_info") or {}
        available.append(
            {
                "model_name": entry.get("model_name"),
                "model": params.get("model"),
                "order": params.get("order"),
                "model_id": info.get("id"),
            }
        )

    resolved: list[Deployment] = []
    unresolved: list[dict[str, Any]] = []
    for deployment in deployments:
        matches = [
            item
            for item in available
            if item["model_name"] == deployment.production_alias
            and item["model"] == deployment.configured_model
        ]
        if len(matches) > 1:
            matches = [m for m in matches if m["order"] == deployment.order] or matches
        if len(matches) == 1 and isinstance(matches[0]["model_id"], str):
            resolved.append(
                Deployment(
                    alias_group=deployment.alias_group,
                    production_alias=deployment.production_alias,
                    configured_model=deployment.configured_model,
                    provider=deployment.provider,
                    order=deployment.order,
                    deployment_id=matches[0]["model_id"],
                )
            )
        else:
            resolved.append(deployment)
            unresolved.append(
                {
                    "alias_group": deployment.alias_group,
                    "configured_model": deployment.configured_model,
                    "matches": len(matches),
                }
            )
    return resolved, unresolved


def extract_error(response: httpx.Response, secrets: list[str]) -> str:
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("detail")
            if message:
                return redact(str(message), secrets)
        if isinstance(error, str):
            return redact(error, secrets)
        detail = payload.get("detail")
        if detail:
            return redact(str(detail), secrets)
    text = response.text.strip() or f"HTTP {response.status_code}"
    return redact(text[:1000], secrets)


def extract_success(response: httpx.Response) -> tuple[str | None, int | None, int | None]:
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Response JSON is not an object")

    body_model = payload.get("model")
    header_model = response.headers.get("x-litellm-model-name")
    actual_model = header_model or (body_model if isinstance(body_model, str) else None)

    usage = payload.get("usage") or {}
    prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
    completion_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
    if not isinstance(prompt_tokens, int):
        prompt_tokens = None
    if not isinstance(completion_tokens, int):
        completion_tokens = None
    return actual_model, prompt_tokens, completion_tokens


def request_once(
    client: httpx.Client,
    deployment: Deployment,
    attempt: int,
    api_key: str,
    secrets: list[str],
) -> dict[str, Any]:
    payload = {
        "model": deployment.deployment_id,
        "messages": [{"role": "user", "content": PROMPT}],
        "temperature": 0,
        "max_tokens": MAX_TOKENS,
    }

    started = time.perf_counter()
    actual_model: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    success = False
    error = ""
    try:
        response = client.post(
            "/chat/completions",
            headers=auth_headers(api_key),
            json=payload,
        )
        latency_ms = (time.perf_counter() - started) * 1000.0
        if response.status_code == 200:
            actual_model, prompt_tokens, completion_tokens = extract_success(response)
            served_id = response.headers.get("x-litellm-model-id")
            if served_id and served_id != deployment.deployment_id:
                error = (
                    "Deployment routing mismatch: requested "
                    f"{deployment.deployment_id}, served {served_id}"
                )
            else:
                success = True
        else:
            error = extract_error(response, secrets)
    except Exception as exc:  # noqa: BLE001 - benchmark must record every failure
        latency_ms = (time.perf_counter() - started) * 1000.0
        error = redact(f"{type(exc).__name__}: {exc}", secrets)

    tokens_per_second: float | None = None
    if success and completion_tokens is not None and latency_ms > 0:
        tokens_per_second = completion_tokens / (latency_ms / 1000.0)

    return {
        "alias_group": deployment.alias_group,
        "production_alias": deployment.production_alias,
        "configured_model": deployment.configured_model,
        "provider": deployment.provider,
        "deployment_order": deployment.order,
        "deployment_id": deployment.deployment_id or "",
        "attempt": attempt,
        "actual_response_model": actual_model or "",
        "latency_ms": round(latency_ms, 3),
        "prompt_tokens": prompt_tokens if prompt_tokens is not None else "",
        "completion_tokens": completion_tokens if completion_tokens is not None else "",
        "tokens_per_second": (round(tokens_per_second, 3) if tokens_per_second is not None else ""),
        "success": success,
        "error": error[:1000],
    }


def percentile_linear(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def latency_metrics(
    rows: list[dict[str, Any]],
) -> dict[str, float | int | None]:
    successes = [row for row in rows if row["success"]]
    latencies = [float(row["latency_ms"]) for row in successes]
    tps_values = [
        float(row["tokens_per_second"]) for row in successes if row["tokens_per_second"] != ""
    ]
    return {
        "attempts": len(rows),
        "successes": len(successes),
        "success_rate_pct": (len(successes) / len(rows) * 100.0) if rows else 0.0,
        "avg_latency_ms": statistics.fmean(latencies) if latencies else None,
        "min_latency_ms": min(latencies) if latencies else None,
        "max_latency_ms": max(latencies) if latencies else None,
        "p50_latency_ms": percentile_linear(latencies, 0.50),
        "p95_latency_ms": percentile_linear(latencies, 0.95),
        "avg_tokens_per_second": statistics.fmean(tps_values) if tps_values else None,
    }


def build_summary(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    by_alias: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_model: dict[tuple[str, str, str, int, str], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        by_alias[row["alias_group"]].append(row)
        key = (
            row["alias_group"],
            row["production_alias"],
            row["configured_model"],
            int(row["deployment_order"]),
            row["provider"],
        )
        by_model[key].append(row)

    alias_summary: list[dict[str, Any]] = []
    for alias_group in ("cheap", "strong"):
        metrics = latency_metrics(by_alias.get(alias_group, []))
        alias_summary.append({"alias_group": alias_group, **metrics})

    model_summary: list[dict[str, Any]] = []
    order = {"cheap": 0, "strong": 1}
    for key, group_rows in sorted(
        by_model.items(),
        key=lambda item: (order.get(item[0][0], 9), item[0][3], item[0][2]),
    ):
        alias_group, production_alias, configured_model, deployment_order, provider = key
        metrics = latency_metrics(group_rows)
        actual_models = sorted(
            {
                str(row["actual_response_model"])
                for row in group_rows
                if row["success"] and row["actual_response_model"]
            }
        )
        model_summary.append(
            {
                "alias_group": alias_group,
                "production_alias": production_alias,
                "configured_model": configured_model,
                "provider": provider,
                "deployment_order": deployment_order,
                "actual_response_models": ", ".join(actual_models),
                **metrics,
            }
        )
    return alias_summary, model_summary


def write_raw_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row[field] for field in CSV_FIELDS})


def write_summary_csv(
    path: Path,
    alias_summary: list[dict[str, Any]],
    model_summary: list[dict[str, Any]],
) -> None:
    fields = [
        "scope",
        "alias_group",
        "configured_model",
        "provider",
        "attempts",
        "successes",
        "success_rate_pct",
        "avg_latency_ms",
        "min_latency_ms",
        "max_latency_ms",
        "p50_latency_ms",
        "p95_latency_ms",
        "avg_tokens_per_second",
    ]

    def fmt(value: Any) -> Any:
        if isinstance(value, float):
            return round(value, 3)
        return value

    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for item in alias_summary:
            writer.writerow(
                {
                    "scope": "alias",
                    "alias_group": item["alias_group"],
                    "configured_model": "",
                    "provider": "",
                    **{key: fmt(item[key]) for key in fields if key in item},
                }
            )
        for item in model_summary:
            writer.writerow(
                {
                    "scope": "model",
                    **{key: fmt(item[key]) for key in fields if key in item},
                }
            )


def fmt_number(value: float | None, decimals: int = 1) -> str:
    if value is None:
        return "N/A"
    return f"{value:.{decimals}f}"


def fmt_pct(value: float | None) -> str:
    if value is None:
        return "N/A"
    return f"{value:.1f}%"


def write_report(
    path: Path,
    rows: list[dict[str, Any]],
    alias_summary: list[dict[str, Any]],
    model_summary: list[dict[str, Any]],
    unresolved: list[dict[str, Any]],
    started_at: datetime,
    finished_at: datetime,
    endpoint: str,
) -> None:
    successes = [row for row in rows if row["success"]]
    failures = [row for row in rows if not row["success"]]

    lines: list[str] = []
    lines.append("# LLM Performance Report")
    lines.append("")
    lines.append(f"- Generated (UTC): `{finished_at.isoformat(timespec='seconds')}`")
    lines.append(
        f"- Benchmark window (UTC): `{started_at.isoformat(timespec='seconds')}` → "
        f"`{finished_at.isoformat(timespec='seconds')}`"
    )
    lines.append(f"- Proxy endpoint: `{endpoint}`")
    lines.append(f"- Prompt (identical for every model): `{PROMPT}`")
    lines.append(
        f"- Protocol per model: {WARMUP_REQUESTS} warm-up + {MEASURED_REQUESTS} measured requests, "
        "sequential, concurrency = 1"
    )
    lines.append(
        f"- Request settings: `temperature=0`, `max_tokens={MAX_TOKENS}`; latency measured "
        "with `time.perf_counter()` around the complete HTTP request"
    )
    lines.append(
        "- Routing: each request was pinned to its own LiteLLM deployment ID via `/model/info`; "
        "production aliases and fallbacks were not changed"
    )
    lines.append(
        "- Statistics: latency metrics use successful measured requests only; warm-up requests "
        "are excluded. P50/P95 use linear interpolation."
    )
    lines.append("")
    lines.append("## Alias summary")
    lines.append("")
    lines.append(
        "| Alias | Attempts | Successes | Success rate | Avg ms | Min ms | Max ms | P50 ms | "
        "P95 ms | Avg tok/s |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for item in alias_summary:
        lines.append(
            "| {alias} | {attempts} | {successes} | {rate} | {avg} | {min_v} | {max_v} | "
            "{p50} | {p95} | {tps} |".format(
                alias=item["alias_group"],
                attempts=item["attempts"],
                successes=item["successes"],
                rate=fmt_pct(item["success_rate_pct"]),
                avg=fmt_number(item["avg_latency_ms"]),
                min_v=fmt_number(item["min_latency_ms"]),
                max_v=fmt_number(item["max_latency_ms"]),
                p50=fmt_number(item["p50_latency_ms"]),
                p95=fmt_number(item["p95_latency_ms"]),
                tps=fmt_number(item["avg_tokens_per_second"], 2),
            )
        )
    lines.append("")
    lines.append("## Per-model summary")
    lines.append("")
    lines.append(
        "| Alias | Configured model | Provider | Attempts | Successes | Success rate | "
        "Avg ms | Min ms | Max ms | P50 ms | P95 ms | Avg tok/s |"
    )
    lines.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for item in model_summary:
        lines.append(
            "| {alias} | `{model}` | {provider} | {attempts} | {successes} | {rate} | {avg} | "
            "{min_v} | {max_v} | {p50} | {p95} | {tps} |".format(
                alias=item["alias_group"],
                model=item["configured_model"],
                provider=item["provider"],
                attempts=item["attempts"],
                successes=item["successes"],
                rate=fmt_pct(item["success_rate_pct"]),
                avg=fmt_number(item["avg_latency_ms"]),
                min_v=fmt_number(item["min_latency_ms"]),
                max_v=fmt_number(item["max_latency_ms"]),
                p50=fmt_number(item["p50_latency_ms"]),
                p95=fmt_number(item["p95_latency_ms"]),
                tps=fmt_number(item["avg_tokens_per_second"], 2),
            )
        )
    lines.append("")
    lines.append("## Response model verification")
    lines.append("")
    lines.append(
        "Actual response models are read from LiteLLM's `x-litellm-model-name` response "
        "header, falling back to the response body. Requests are pinned via deployment ID."
    )
    lines.append("")
    lines.append(
        "| Alias | Configured model | Actual response model(s) observed | Routed independently |"
    )
    lines.append("|---|---|---|---|")
    for item in model_summary:
        actual = item["actual_response_models"] or "N/A (no successful response)"
        routed = "yes" if item["successes"] > 0 else "attempted; no successful response"
        lines.append(
            f"| {item['alias_group']} | `{item['configured_model']}` | `{actual}` | {routed} |"
        )
    lines.append("")
    if unresolved:
        lines.append("### Deployments without a resolvable deployment ID")
        lines.append("")
        for item in unresolved:
            lines.append(
                f"- `{item['configured_model']}` ({item['alias_group']}): "
                f"{item['matches']} matching /model/info entries"
            )
        lines.append("")
    else:
        lines.append(
            "All 10 configured deployments were resolved to distinct deployment IDs in "
            "`/model/info` and called individually."
        )
        lines.append("")

    lines.append("## Failure details")
    lines.append("")
    if not failures:
        lines.append("No failures occurred during the measured requests.")
    else:
        failures_by_model: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in failures:
            failures_by_model[(row["alias_group"], row["configured_model"])].append(row)
        lines.append("| Alias | Configured model | Failed attempts | Error detail (sanitized) |")
        lines.append("|---|---|---:|---|")
        for (alias_group, configured_model), model_failures in failures_by_model.items():
            error_detail = model_failures[-1]["error"].replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {alias_group} | `{configured_model}` | {len(model_failures)} | "
                f"{error_detail[:300]} |"
            )
    lines.append("")

    lines.append("## Conclusions")
    lines.append("")
    successful_models = [item for item in model_summary if item["avg_latency_ms"] is not None]
    failed_completely = [item for item in model_summary if item["successes"] == 0]
    partial_failures = [item for item in model_summary if 0 < item["successes"] < item["attempts"]]
    if successful_models:
        fastest = min(successful_models, key=lambda item: item["avg_latency_ms"])
        slowest = max(successful_models, key=lambda item: item["avg_latency_ms"])
        lines.append(
            f"- Fastest successfully measured deployment: `{fastest['configured_model']}` "
            f"({fastest['alias_group']}) at {fmt_number(fastest['avg_latency_ms'])} ms average "
            f"latency ({fastest['successes']}/{fastest['attempts']} successful)."
        )
        lines.append(
            f"- Slowest successfully measured deployment: `{slowest['configured_model']}` "
            f"({slowest['alias_group']}) at {fmt_number(slowest['avg_latency_ms'])} ms average "
            f"latency ({slowest['successes']}/{slowest['attempts']} successful)."
        )
        for alias_group in ("cheap", "strong"):
            alias_models = [
                item for item in successful_models if item["alias_group"] == alias_group
            ]
            if alias_models:
                fastest_alias = min(alias_models, key=lambda item: item["avg_latency_ms"])
                lines.append(
                    f"- Fastest `{alias_group}` deployment: `{fastest_alias['configured_model']}` "
                    f"at {fmt_number(fastest_alias['avg_latency_ms'])} ms average."
                )
    else:
        lines.append("- No deployment completed a measured request successfully.")

    alias_by_group = {item["alias_group"]: item for item in alias_summary}
    cheap_avg = alias_by_group.get("cheap", {}).get("avg_latency_ms")
    strong_avg = alias_by_group.get("strong", {}).get("avg_latency_ms")
    if cheap_avg is not None and strong_avg is not None:
        relation = "faster" if cheap_avg < strong_avg else "slower"
        lines.append(
            f"- Aggregate successful-request average latency: cheap {fmt_number(cheap_avg)} ms "
            f"vs strong {fmt_number(strong_avg)} ms; cheap was {relation} on average."
        )
        if cheap_avg == strong_avg:
            lines.append("- Aggregate cheap and strong averages were equal.")

    if failed_completely:
        names = ", ".join(f"`{item['configured_model']}`" for item in failed_completely)
        lines.append(
            f"- Deployments with no successful measured calls (could not be benchmarked): {names}."
        )
    else:
        lines.append("- Every configured deployment produced at least one successful response.")

    if partial_failures:
        names = ", ".join(
            f"`{item['configured_model']}` ({item['successes']}/{item['attempts']} ok)"
            for item in partial_failures
        )
        lines.append(f"- Deployments with partial failures: {names}.")
    lines.append(
        f"- Total measured requests: {len(rows)}; successful: {len(successes)}; "
        f"failed: {len(failures)}."
    )
    lines.append("")
    lines.append("## Outputs")
    lines.append("")
    lines.append("- Raw measured data: `benchmark_results.csv`")
    lines.append("- Summary data: `benchmark_summary.csv`")
    lines.append("- This report: `LLM_PERFORMANCE_REPORT.md`")
    lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    parser.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    parser.add_argument(
        "--api-key-env",
        default="LITELLM_MASTER_KEY",
        help=(
            "Environment variable containing the proxy key. Master key is the default "
            "because it can address individual deployment IDs."
        ),
    )
    parser.add_argument("--timeout-seconds", type=float, default=180.0)
    parser.add_argument("--output-dir", type=Path, default=ROOT)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    secrets = load_env_file(args.env_file)
    api_key = os.environ.get(args.api_key_env)
    if not api_key:
        raise SystemExit(f"{args.api_key_env} is not set in the environment or {args.env_file}")

    secrets.append(api_key)
    deployments = read_deployments(args.config)
    endpoint = args.endpoint.rstrip("/")

    started_at = datetime.now(UTC)
    with httpx.Client(base_url=endpoint, timeout=args.timeout_seconds) as client:
        deployments, unresolved = resolve_deployment_ids(client, deployments, api_key)

        rows: list[dict[str, Any]] = []
        for deployment in deployments:
            if not deployment.deployment_id:
                for attempt in range(1, MEASURED_REQUESTS + 1):
                    rows.append(
                        {
                            "alias_group": deployment.alias_group,
                            "production_alias": deployment.production_alias,
                            "configured_model": deployment.configured_model,
                            "provider": deployment.provider,
                            "deployment_order": deployment.order,
                            "deployment_id": "",
                            "attempt": attempt,
                            "actual_response_model": "",
                            "latency_ms": "",
                            "prompt_tokens": "",
                            "completion_tokens": "",
                            "tokens_per_second": "",
                            "success": False,
                            "error": "Deployment ID not found in /model/info; request not sent",
                        }
                    )
                print(
                    f"[{deployment.alias_group}] {deployment.configured_model}: "
                    "SKIPPED (no deployment ID)"
                )
                continue

            for _ in range(WARMUP_REQUESTS):
                warmup = request_once(
                    client, deployment, attempt=0, api_key=api_key, secrets=secrets
                )
                if not warmup["success"]:
                    print(
                        f"[{deployment.alias_group}] {deployment.configured_model}: "
                        f"warm-up failed: {warmup['error']}"
                    )

            for attempt in range(1, MEASURED_REQUESTS + 1):
                rows.append(
                    request_once(
                        client, deployment, attempt=attempt, api_key=api_key, secrets=secrets
                    )
                )

            model_rows = [
                row
                for row in rows
                if row["configured_model"] == deployment.configured_model
                and row["deployment_order"] == deployment.order
            ]
            successes = sum(1 for row in model_rows if row["success"])
            print(
                f"[{deployment.alias_group}] {deployment.configured_model}: "
                f"{successes}/{len(model_rows)} successful"
            )

    finished_at = datetime.now(UTC)
    alias_summary, model_summary = build_summary(rows)
    output_dir = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_path = output_dir / "benchmark_results.csv"
    summary_path = output_dir / "benchmark_summary.csv"
    report_path = output_dir / "LLM_PERFORMANCE_REPORT.md"
    write_raw_csv(raw_path, rows)
    write_summary_csv(summary_path, alias_summary, model_summary)
    write_report(
        report_path,
        rows,
        alias_summary,
        model_summary,
        unresolved,
        started_at,
        finished_at,
        endpoint,
    )
    print(f"Wrote {raw_path}")
    print(f"Wrote {summary_path}")
    print(f"Wrote {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
