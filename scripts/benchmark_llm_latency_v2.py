#!/usr/bin/env python3
"""Benchmark v2: round-robin latency benchmark for all 10 LiteLLM deployments.

This script reuses the v1 deployment discovery and direct deployment-ID pinning
logic, but runs 30 measured rounds in sequential round-robin order with a
configurable inter-request delay. It never overwrites the v1 output files.

Run with::

    poetry run python scripts/benchmark_llm_latency_v2.py

Outputs:
- benchmark_v2_results.csv: 300 measured raw results (warm-ups excluded)
- benchmark_v2_summary.csv: alias and model summary metrics
- LLM_PERFORMANCE_REPORT_V2.md: v2 report and v1 comparison
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import statistics
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx
from benchmark_llm_latency import (
    DEFAULT_CONFIG,
    DEFAULT_ENDPOINT,
    DEFAULT_ENV,
    MAX_TOKENS,
    PROMPT,
    ROOT,
    Deployment,
    auth_headers,
    extract_error,
    extract_success,
    load_env_file,
    percentile_linear,
    read_deployments,
    redact,
    resolve_deployment_ids,
)

MEASURED_ROUNDS = 30
WARMUP_REQUESTS = 1
DEFAULT_DELAY_SECONDS = 1.0
DEFAULT_V1_RESULTS = ROOT / "benchmark_results.csv"

V2_CSV_FIELDS = [
    "alias_group",
    "production_alias",
    "configured_model",
    "provider",
    "deployment_order",
    "deployment_id",
    "attempt",
    "timestamp_utc",
    "actual_response_model",
    "latency_ms",
    "prompt_tokens",
    "completion_tokens",
    "tokens_per_second",
    "success",
    "retry_after_seconds",
    "error",
]


def parse_retry_after_seconds(
    response: httpx.Response | None,
    error_text: str,
) -> float | None:
    """Extracts provider Retry-After seconds from headers or known error messages."""
    if response is not None:
        header = response.headers.get("retry-after")
        if header:
            try:
                seconds = float(header.strip())
                if seconds >= 0:
                    return seconds
            except ValueError:
                try:
                    retry_at = parsedate_to_datetime(header)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=UTC)
                    seconds = (retry_at - datetime.now(UTC)).total_seconds()
                    if seconds > 0:
                        return seconds
                except (TypeError, ValueError, OverflowError):
                    pass

    patterns = (
        r"try again in\s+([0-9]+(?:\.[0-9]+)?)\s*(ms|s|sec(?:ond)?s?)",
        r"retry[- ]after\s*[:=]?\s*([0-9]+(?:\.[0-9]+)?)\s*(ms|s|sec(?:ond)?s?)",
        r"retry in\s+([0-9]+(?:\.[0-9]+)?)\s*(ms|s|sec(?:ond)?s?)",
    )
    for pattern in patterns:
        match = re.search(pattern, error_text, flags=re.IGNORECASE)
        if not match:
            continue
        value = float(match.group(1))
        unit = match.group(2).lower()
        return value / 1000.0 if unit == "ms" else value
    return None


def request_once_v2(
    client: httpx.Client,
    deployment: Deployment,
    attempt: int,
    api_key: str,
    secrets: list[str],
) -> dict[str, Any]:
    """Sends one measured request and returns a raw result row."""
    timestamp = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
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
    retry_after: float | None = None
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
            actual_model = response.headers.get("x-litellm-model-name")
            error = extract_error(response, secrets)
            retry_after = parse_retry_after_seconds(response, error)
    except Exception as exc:  # noqa: BLE001 - record every failed measured attempt
        latency_ms = (time.perf_counter() - started) * 1000.0
        error = redact(f"{type(exc).__name__}: {exc}", secrets)
        retry_after = parse_retry_after_seconds(None, error)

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
        "timestamp_utc": timestamp,
        "actual_response_model": actual_model or "",
        "latency_ms": round(latency_ms, 3),
        "prompt_tokens": prompt_tokens if prompt_tokens is not None else "",
        "completion_tokens": completion_tokens if completion_tokens is not None else "",
        "tokens_per_second": (round(tokens_per_second, 3) if tokens_per_second is not None else ""),
        "success": success,
        "retry_after_seconds": round(retry_after, 3) if retry_after is not None else "",
        "error": error[:1000],
    }


def is_success(row: dict[str, Any]) -> bool:
    value = row.get("success")
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() == "true"


def is_number(value: Any) -> bool:
    return value not in ("", None)


def latency_metrics(rows: list[dict[str, Any]]) -> dict[str, float | int | None]:
    successes = [row for row in rows if is_success(row)]
    latencies = [float(row["latency_ms"]) for row in successes if is_number(row.get("latency_ms"))]
    tps_values = [
        float(row["tokens_per_second"])
        for row in successes
        if is_number(row.get("tokens_per_second"))
    ]
    attempts = len(rows)
    return {
        "attempts": attempts,
        "successes": len(successes),
        "failures": attempts - len(successes),
        "success_rate_pct": (len(successes) / attempts * 100.0) if attempts else 0.0,
        "latency_n": len(latencies),
        "tps_n": len(tps_values),
        "avg_latency_ms": statistics.fmean(latencies) if latencies else None,
        "min_latency_ms": min(latencies) if latencies else None,
        "max_latency_ms": max(latencies) if latencies else None,
        "p50_latency_ms": percentile_linear(latencies, 0.50),
        "p95_latency_ms": percentile_linear(latencies, 0.95),
        "p99_latency_ms": percentile_linear(latencies, 0.99),
        "avg_tokens_per_second": statistics.fmean(tps_values) if tps_values else None,
    }


def build_summary(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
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
        alias_summary.append(
            {
                "alias_group": alias_group,
                **latency_metrics(by_alias.get(alias_group, [])),
            }
        )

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
                if is_success(row) and row.get("actual_response_model")
            }
        )
        deployment_ids = sorted(
            {str(row["deployment_id"]) for row in group_rows if row.get("deployment_id")}
        )
        model_summary.append(
            {
                "alias_group": alias_group,
                "production_alias": production_alias,
                "configured_model": configured_model,
                "provider": provider,
                "deployment_order": deployment_order,
                "deployment_id": ", ".join(deployment_ids),
                "actual_response_models": ", ".join(actual_models),
                **metrics,
            }
        )
    return alias_summary, model_summary


def write_raw_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=V2_CSV_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in V2_CSV_FIELDS})


def write_summary_csv(
    path: Path,
    alias_summary: list[dict[str, Any]],
    model_summary: list[dict[str, Any]],
) -> None:
    fields = [
        "scope",
        "alias_group",
        "production_alias",
        "configured_model",
        "provider",
        "deployment_id",
        "attempts",
        "successes",
        "failures",
        "success_rate_pct",
        "latency_n",
        "tps_n",
        "avg_latency_ms",
        "min_latency_ms",
        "max_latency_ms",
        "p50_latency_ms",
        "p95_latency_ms",
        "p99_latency_ms",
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
                    "production_alias": "",
                    "configured_model": "",
                    "provider": "",
                    "deployment_id": "",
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


def read_v1_results(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    parsed: list[dict[str, Any]] = []
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            parsed.append(
                {
                    "alias_group": row["alias_group"],
                    "configured_model": row["configured_model"],
                    "deployment_order": int(row.get("deployment_order") or 0),
                    "deployment_id": row.get("deployment_id", ""),
                    "success": is_success(row),
                    "latency_ms": (
                        float(row["latency_ms"]) if is_number(row.get("latency_ms")) else ""
                    ),
                    "tokens_per_second": (
                        float(row["tokens_per_second"])
                        if is_number(row.get("tokens_per_second"))
                        else ""
                    ),
                }
            )
    return parsed


def fmt_number(value: float | None, decimals: int = 1) -> str:
    if value is None:
        return "N/A"
    return f"{value:.{decimals}f}"


def fmt_pct(value: float | None) -> str:
    if value is None:
        return "N/A"
    return f"{value:.1f}%"


def fmt_delta(
    value_v2: float | None, value_v1: float | None, suffix: str, decimals: int = 1
) -> str:
    if value_v2 is None or value_v1 is None:
        return "N/A"
    delta = value_v2 - value_v1
    sign = "+" if delta > 0 else ""
    return f"{sign}{delta:.{decimals}f}{suffix}"


def markdown_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ").strip()


def coefficient_of_variation(rows: list[dict[str, Any]]) -> tuple[float | None, int]:
    latencies = [
        float(row["latency_ms"])
        for row in rows
        if is_success(row) and is_number(row.get("latency_ms"))
    ]
    if len(latencies) < 2:
        return None, len(latencies)
    mean = statistics.fmean(latencies)
    if mean == 0:
        return None, len(latencies)
    return statistics.pstdev(latencies) / mean * 100.0, len(latencies)


def write_report(
    path: Path,
    rows: list[dict[str, Any]],
    alias_summary: list[dict[str, Any]],
    model_summary: list[dict[str, Any]],
    v1_rows: list[dict[str, Any]],
    unresolved: list[dict[str, Any]],
    started_at: datetime,
    finished_at: datetime,
    endpoint: str,
    delay_seconds: float,
    rounds: int,
) -> None:
    successes = [row for row in rows if is_success(row)]
    failures = [row for row in rows if not is_success(row)]

    v1_by_model: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in v1_rows:
        v1_by_model[(row["alias_group"], row["configured_model"])].append(row)
    v1_metrics_by_model = {key: latency_metrics(group) for key, group in v1_by_model.items()}

    lines: list[str] = []
    lines.append("# LLM Performance Report — Benchmark v2")
    lines.append("")
    lines.append(f"- Generated (UTC): `{finished_at.isoformat(timespec='seconds')}`")
    lines.append(
        f"- Benchmark window (UTC): `{started_at.isoformat(timespec='seconds')}` → "
        f"`{finished_at.isoformat(timespec='seconds')}`"
    )
    lines.append(f"- Proxy endpoint: `{endpoint}`")
    lines.append(f"- Prompt (identical to v1): `{PROMPT}`")
    lines.append(
        f"- Protocol per deployment: {WARMUP_REQUESTS} warm-up (excluded) + {rounds} measured "
        "requests, sequential round-robin across all deployments, concurrency = 1"
    )
    lines.append(
        f"- Inter-request delay: {delay_seconds:.3f}s outside measured latency; provider "
        "Retry-After values delay subsequent requests when present"
    )
    lines.append(
        f"- Request settings (same as v1): `temperature=0`, `max_tokens={MAX_TOKENS}`, "
        "timeout = 180s; latency measured with `time.perf_counter()` around the complete "
        "HTTP request"
    )
    lines.append(
        "- Routing: each request was pinned to its own LiteLLM deployment ID via `/model/info`; "
        "production aliases and fallbacks were not changed"
    )
    lines.append(
        "- Statistics: latency statistics use successful measured requests only; failures are "
        "counted separately. Percentiles use linear interpolation. `n` columns show the "
        "sample count behind each statistic."
    )
    lines.append("")
    lines.append("## Alias summary (v2)")
    lines.append("")
    lines.append(
        "| Alias | Attempts | Successes | Failures | Success rate | Latency n | Avg ms | "
        "Min ms | Max ms | P50 ms | P95 ms | P99 ms | Tok/s n | Avg tok/s |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for item in alias_summary:
        lines.append(
            "| {alias} | {attempts} | {successes} | {failures} | {rate} | {n} | {avg} | "
            "{min_v} | {max_v} | {p50} | {p95} | {p99} | {tps_n} | {tps} |".format(
                alias=item["alias_group"],
                attempts=item["attempts"],
                successes=item["successes"],
                failures=item["failures"],
                rate=fmt_pct(item["success_rate_pct"]),
                n=item["latency_n"],
                avg=fmt_number(item["avg_latency_ms"]),
                min_v=fmt_number(item["min_latency_ms"]),
                max_v=fmt_number(item["max_latency_ms"]),
                p50=fmt_number(item["p50_latency_ms"]),
                p95=fmt_number(item["p95_latency_ms"]),
                p99=fmt_number(item["p99_latency_ms"]),
                tps_n=item["tps_n"],
                tps=fmt_number(item["avg_tokens_per_second"], 2),
            )
        )
    lines.append("")
    lines.append("## Per-model summary (v2)")
    lines.append("")
    lines.append(
        "| Alias | Model | Attempts | OK | Fail | Success | n | Avg ms | Min ms | Max ms | "
        "P50 ms | P95 ms | P99 ms | Tok/s n | Avg tok/s |"
    )
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for item in model_summary:
        lines.append(
            "| {alias} | `{model}` | {attempts} | {successes} | {failures} | {rate} | {n} | "
            "{avg} | {min_v} | {max_v} | {p50} | {p95} | {p99} | {tps_n} | {tps} |".format(
                alias=item["alias_group"],
                model=item["configured_model"],
                attempts=item["attempts"],
                successes=item["successes"],
                failures=item["failures"],
                rate=fmt_pct(item["success_rate_pct"]),
                n=item["latency_n"],
                avg=fmt_number(item["avg_latency_ms"]),
                min_v=fmt_number(item["min_latency_ms"]),
                max_v=fmt_number(item["max_latency_ms"]),
                p50=fmt_number(item["p50_latency_ms"]),
                p95=fmt_number(item["p95_latency_ms"]),
                p99=fmt_number(item["p99_latency_ms"]),
                tps_n=item["tps_n"],
                tps=fmt_number(item["avg_tokens_per_second"], 2),
            )
        )
    lines.append("")
    lines.append("## Deployment and response-model verification")
    lines.append("")
    lines.append(
        "Actual responding models are read from LiteLLM's `x-litellm-model-name` response "
        "header, falling back to the response body. Requests are pinned via deployment ID, "
        "and responses whose serving deployment ID differs from the requested one are marked "
        "as failures rather than attributed to another model."
    )
    lines.append("")
    lines.append(
        "| Alias | Configured model | Deployment ID | Actual responding model(s) | "
        "Routed independently |"
    )
    lines.append("|---|---|---|---|---|")
    for item in model_summary:
        actual = item["actual_response_models"] or "N/A (no successful response)"
        routed = "yes" if item["successes"] > 0 else "attempted; no successful response"
        lines.append(
            f"| {item['alias_group']} | `{item['configured_model']}` | "
            f"`{item['deployment_id']}` | `{actual}` | {routed} |"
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
            "`/model/info` and attempted individually."
        )
        lines.append("")

    lines.append("## Failure summary (v2)")
    lines.append("")
    if not failures:
        lines.append("No failures occurred during the measured requests.")
    else:
        failures_by_model: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in failures:
            failures_by_model[(row["alias_group"], row["configured_model"])].append(row)
        lines.append(
            "| Alias | Configured model | Failed attempts | Representative error (sanitized) |"
        )
        lines.append("|---|---|---:|---|")
        for (alias_group, configured_model), model_failures in failures_by_model.items():
            error_counts = Counter(row["error"] for row in model_failures if row.get("error"))
            representative = error_counts.most_common(1)[0][0] if error_counts else ""
            variants = max(0, len(error_counts) - 1)
            suffix = f" (+{variants} other error variant(s); see raw CSV)" if variants else ""
            detail = markdown_escape(representative)[:300] + suffix
            lines.append(
                f"| {alias_group} | `{configured_model}` | {len(model_failures)} | {detail} |"
            )
    lines.append("")

    lines.append("## V1 vs V2 comparison")
    lines.append("")
    lines.append(
        "Pilot Benchmark v1 used 10 measured attempts per deployment; Benchmark v2 uses "
        f"{rounds} measured attempts per deployment. Deltas are `v2 - v1`. Latency metrics "
        "use successful requests only; `n` is the successful latency sample count."
    )
    lines.append("")
    lines.append("### Latency comparison")
    lines.append("")
    lines.append(
        "| Alias | Model | v1 n | v2 n | v1 Avg ms | v2 Avg ms | Δ Avg | v1 P50 ms | "
        "v2 P50 ms | Δ P50 | v1 P95 ms | v2 P95 ms | Δ P95 |"
    )
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    comparison_rows: list[dict[str, Any]] = []
    for item in model_summary:
        key = (item["alias_group"], item["configured_model"])
        v1 = v1_metrics_by_model.get(key, {})
        comparison_rows.append({"v2": item, "v1": v1})
        lines.append(
            "| {alias} | `{model}` | {n1} | {n2} | {avg1} | {avg2} | {d_avg} | {p501} | "
            "{p502} | {d_p50} | {p951} | {p952} | {d_p95} |".format(
                alias=item["alias_group"],
                model=item["configured_model"],
                n1=v1.get("latency_n", "N/A"),
                n2=item["latency_n"],
                avg1=fmt_number(v1.get("avg_latency_ms")),
                avg2=fmt_number(item["avg_latency_ms"]),
                d_avg=fmt_delta(item["avg_latency_ms"], v1.get("avg_latency_ms"), " ms"),
                p501=fmt_number(v1.get("p50_latency_ms")),
                p502=fmt_number(item["p50_latency_ms"]),
                d_p50=fmt_delta(item["p50_latency_ms"], v1.get("p50_latency_ms"), " ms"),
                p951=fmt_number(v1.get("p95_latency_ms")),
                p952=fmt_number(item["p95_latency_ms"]),
                d_p95=fmt_delta(item["p95_latency_ms"], v1.get("p95_latency_ms"), " ms"),
            )
        )
    lines.append("")
    lines.append("### Success-rate comparison")
    lines.append("")
    lines.append(
        "| Alias | Model | v1 Attempts | v1 OK | v1 Success | v2 Attempts | v2 OK | "
        "v2 Success | Δ Success (pp) |"
    )
    lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|")
    for comparison in comparison_rows:
        item = comparison["v2"]
        v1 = comparison["v1"]
        lines.append(
            "| {alias} | `{model}` | {a1} | {ok1} | {r1} | {a2} | {ok2} | {r2} | {d_rate} |".format(
                alias=item["alias_group"],
                model=item["configured_model"],
                a1=v1.get("attempts", "N/A"),
                ok1=v1.get("successes", "N/A"),
                r1=fmt_pct(v1.get("success_rate_pct")),
                a2=item["attempts"],
                ok2=item["successes"],
                r2=fmt_pct(item["success_rate_pct"]),
                d_rate=fmt_delta(item["success_rate_pct"], v1.get("success_rate_pct"), " pp"),
            )
        )
    lines.append("")
    lines.append("### Inconsistent performance and availability observations")
    lines.append("")
    partial_models = [item for item in model_summary if 0 < item["successes"] < item["attempts"]]
    if partial_models:
        lines.append(
            "- Partial failures in v2: "
            + ", ".join(
                f"`{item['configured_model']}` ({item['successes']}/{item['attempts']} ok, "
                f"{fmt_pct(item['success_rate_pct'])})"
                for item in partial_models
            )
            + "."
        )
    else:
        lines.append("- No deployment had partial failures in v2.")

    rate_changes: list[str] = []
    for comparison in comparison_rows:
        item = comparison["v2"]
        v1 = comparison["v1"]
        if v1.get("attempts") and v1.get("success_rate_pct") is not None:
            delta = item["success_rate_pct"] - float(v1["success_rate_pct"])
            if abs(delta) >= 10.0:
                rate_changes.append(f"`{item['configured_model']}` ({delta:+.1f} pp)")
    if rate_changes:
        lines.append(
            "- Success-rate changes of at least 10 percentage points from v1 to v2: "
            + ", ".join(rate_changes)
            + "."
        )
    else:
        lines.append(
            "- No deployment changed success rate by 10 percentage points or more from v1 to v2."
        )

    latency_changes: list[str] = []
    for comparison in comparison_rows:
        item = comparison["v2"]
        v1 = comparison["v1"]
        avg1 = v1.get("avg_latency_ms")
        avg2 = item.get("avg_latency_ms")
        if avg1 is not None and avg2 is not None and avg1 > 0:
            pct = (avg2 - avg1) / avg1 * 100.0
            if abs(pct) >= 20.0:
                latency_changes.append(
                    f"`{item['configured_model']}` ({pct:+.1f}% avg latency, "
                    f"n={item['latency_n']} in v2)"
                )
    if latency_changes:
        lines.append(
            "- Average-latency changes of at least 20% from v1 to v2 (check sample counts): "
            + ", ".join(latency_changes)
            + "."
        )
    else:
        lines.append(
            "- No deployment's successful-request average latency changed by 20% or more "
            "between v1 and v2."
        )

    volatile: list[str] = []
    for item in model_summary:
        model_rows = [
            row
            for row in rows
            if row["alias_group"] == item["alias_group"]
            and row["configured_model"] == item["configured_model"]
        ]
        cv, sample_count = coefficient_of_variation(model_rows)
        if cv is not None and sample_count >= 3 and cv >= 30.0:
            volatile.append(f"`{item['configured_model']}` (CV {cv:.1f}%, n={sample_count})")
    if volatile:
        lines.append(
            "- High v2 latency variability (coefficient of variation ≥ 30%): "
            + ", ".join(volatile)
            + "."
        )
    else:
        lines.append(
            "- No deployment with at least 3 successful requests had latency CV ≥ 30% in v2."
        )

    remain_unavailable = [
        item
        for comparison in comparison_rows
        for item in [comparison["v2"]]
        if item["successes"] == 0 and comparison["v1"].get("successes", 0) == 0
    ]
    unavailable_in_v2 = [
        item
        for comparison in comparison_rows
        for item in [comparison["v2"]]
        if item["successes"] == 0 and comparison["v1"].get("successes", 0) > 0
    ]
    if remain_unavailable:
        lines.append(
            "- Models that remain unavailable (0 successes in both v1 and v2): "
            + ", ".join(f"`{item['configured_model']}`" for item in remain_unavailable)
            + "."
        )
    else:
        lines.append("- No model with v1 data remained completely unavailable in both runs.")
    if unavailable_in_v2:
        lines.append(
            "- Models with v1 successes but 0 successes in v2: "
            + ", ".join(f"`{item['configured_model']}`" for item in unavailable_in_v2)
            + "."
        )
    lines.append("")

    lines.append("## Conclusions and reliability caveats")
    lines.append("")
    successful_models = [item for item in model_summary if item["avg_latency_ms"] is not None]
    if successful_models:
        fastest = min(successful_models, key=lambda item: item["avg_latency_ms"])
        slowest = max(successful_models, key=lambda item: item["avg_latency_ms"])
        lines.append(
            f"- Fastest measured average latency in v2: `{fastest['configured_model']}` "
            f"({fastest['alias_group']}) at {fmt_number(fastest['avg_latency_ms'])} ms, "
            f"n={fastest['latency_n']} successful requests."
        )
        lines.append(
            f"- Slowest measured average latency in v2: `{slowest['configured_model']}` "
            f"({slowest['alias_group']}) at {fmt_number(slowest['avg_latency_ms'])} ms, "
            f"n={slowest['latency_n']} successful requests."
        )
    else:
        lines.append("- No deployment produced a successful measured response in v2.")

    alias_by_group = {item["alias_group"]: item for item in alias_summary}
    cheap = alias_by_group.get("cheap", {})
    strong = alias_by_group.get("strong", {})
    cheap_avg = cheap.get("avg_latency_ms")
    strong_avg = strong.get("avg_latency_ms")
    if cheap_avg is not None and strong_avg is not None:
        relation = "faster" if cheap_avg < strong_avg else "slower"
        lines.append(
            f"- Aggregate v2 average latency across successful requests: cheap "
            f"{fmt_number(cheap_avg)} ms (n={cheap.get('latency_n')}) vs strong "
            f"{fmt_number(strong_avg)} ms (n={strong.get('latency_n')}); cheap was "
            f"{relation} on average."
        )
    lines.append(
        f"- Aggregate v2 success rates: cheap {fmt_pct(cheap.get('success_rate_pct'))} "
        f"({cheap.get('successes', 0)}/{cheap.get('attempts', 0)}) vs strong "
        f"{fmt_pct(strong.get('success_rate_pct'))} "
        f"({strong.get('successes', 0)}/{strong.get('attempts', 0)})."
    )
    if successful_models:
        low_sample = [item for item in successful_models if item["latency_n"] < 10]
        if low_sample:
            lines.append(
                "- Low-sample latency caveat: "
                + ", ".join(
                    f"`{item['configured_model']}` has only n={item['latency_n']} "
                    "successful latency samples"
                    for item in low_sample
                )
                + "; its percentiles, especially P95/P99, are not definitive."
            )
    lines.append(
        "- P95/P99 are sensitive to sample size and provider outages. Treat them as "
        "descriptive for the measured window, not as guaranteed production SLAs."
    )
    lines.append(
        f"- Total measured requests in v2: {len(rows)}; successful: {len(successes)}; "
        f"failed: {len(failures)}. All failures are retained in `benchmark_v2_results.csv`."
    )
    lines.append("")
    lines.append("## Outputs")
    lines.append("")
    lines.append("- Raw measured data: `benchmark_v2_results.csv`")
    lines.append("- Summary data: `benchmark_v2_summary.csv`")
    lines.append("- This report: `LLM_PERFORMANCE_REPORT_V2.md`")
    lines.append("- Previous v1 files were left unchanged.")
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
    parser.add_argument("--rounds", type=int, default=MEASURED_ROUNDS)
    parser.add_argument("--delay-seconds", type=float, default=DEFAULT_DELAY_SECONDS)
    parser.add_argument("--output-dir", type=Path, default=ROOT)
    parser.add_argument("--v1-results", type=Path, default=DEFAULT_V1_RESULTS)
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
    v1_rows = read_v1_results(args.v1_results)

    started_at = datetime.now(UTC)
    rows: list[dict[str, Any]] = []
    with httpx.Client(base_url=endpoint, timeout=args.timeout_seconds) as client:
        deployments, unresolved = resolve_deployment_ids(client, deployments, api_key)

        provider_cooldown: dict[str, float] = {}
        deployment_cooldown: dict[str, float] = {}
        last_request_end: float | None = None

        def wait_before_next(deployment: Deployment) -> None:
            nonlocal last_request_end
            now = time.monotonic()
            target = now
            if last_request_end is not None:
                target = max(target, last_request_end + args.delay_seconds)
            if deployment.provider in provider_cooldown:
                target = max(target, provider_cooldown[deployment.provider])
            if deployment.deployment_id and deployment.deployment_id in deployment_cooldown:
                target = max(target, deployment_cooldown[deployment.deployment_id])
            wait_seconds = target - now
            if wait_seconds > 0:
                time.sleep(wait_seconds)

        def apply_retry_after(deployment: Deployment, result: dict[str, Any]) -> None:
            retry_value = result.get("retry_after_seconds")
            if is_number(retry_value) and float(retry_value) > 0:
                until = time.monotonic() + float(retry_value)
                provider_cooldown[deployment.provider] = max(
                    provider_cooldown.get(deployment.provider, 0.0), until
                )
                if deployment.deployment_id:
                    deployment_cooldown[deployment.deployment_id] = max(
                        deployment_cooldown.get(deployment.deployment_id, 0.0), until
                    )
                print(
                    f"  Retry-After {float(retry_value):.2f}s for "
                    f"{deployment.configured_model}; delaying subsequent requests"
                )

        warmup_count = 0
        for deployment in deployments:
            if not deployment.deployment_id:
                print(f"[warmup] {deployment.configured_model}: SKIPPED (no deployment ID)")
                continue
            wait_before_next(deployment)
            result = request_once_v2(
                client, deployment, attempt=0, api_key=api_key, secrets=secrets
            )
            last_request_end = time.monotonic()
            warmup_count += 1
            if result["success"]:
                print(
                    f"[warmup {warmup_count}/10] {deployment.configured_model}: "
                    f"ok ({result['latency_ms']} ms)"
                )
            else:
                print(
                    f"[warmup {warmup_count}/10] {deployment.configured_model}: "
                    f"failed: {result['error']}"
                )
                apply_retry_after(deployment, result)

        for attempt in range(1, args.rounds + 1):
            round_successes = 0
            for deployment in deployments:
                if not deployment.deployment_id:
                    rows.append(
                        {
                            "alias_group": deployment.alias_group,
                            "production_alias": deployment.production_alias,
                            "configured_model": deployment.configured_model,
                            "provider": deployment.provider,
                            "deployment_order": deployment.order,
                            "deployment_id": "",
                            "attempt": attempt,
                            "timestamp_utc": datetime.now(UTC)
                            .isoformat(timespec="milliseconds")
                            .replace("+00:00", "Z"),
                            "actual_response_model": "",
                            "latency_ms": "",
                            "prompt_tokens": "",
                            "completion_tokens": "",
                            "tokens_per_second": "",
                            "success": False,
                            "retry_after_seconds": "",
                            "error": "Deployment ID not found in /model/info; request not sent",
                        }
                    )
                    continue
                wait_before_next(deployment)
                result = request_once_v2(
                    client, deployment, attempt=attempt, api_key=api_key, secrets=secrets
                )
                last_request_end = time.monotonic()
                rows.append(result)
                if result["success"]:
                    round_successes += 1
                else:
                    apply_retry_after(deployment, result)
            print(f"Round {attempt}/{args.rounds} complete: {round_successes}/10 successful")

    finished_at = datetime.now(UTC)
    alias_summary, model_summary = build_summary(rows)
    output_dir = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    raw_path = output_dir / "benchmark_v2_results.csv"
    summary_path = output_dir / "benchmark_v2_summary.csv"
    report_path = output_dir / "LLM_PERFORMANCE_REPORT_V2.md"
    write_raw_csv(raw_path, rows)
    write_summary_csv(summary_path, alias_summary, model_summary)
    write_report(
        report_path,
        rows,
        alias_summary,
        model_summary,
        v1_rows,
        unresolved,
        started_at,
        finished_at,
        endpoint,
        args.delay_seconds,
        args.rounds,
    )
    print(f"Wrote {raw_path}")
    print(f"Wrote {summary_path}")
    print(f"Wrote {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
