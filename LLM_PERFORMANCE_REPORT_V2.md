# LLM Performance Report — Benchmark v2

- Generated (UTC): `2026-12-24T21:28:20+00:00`
- Benchmark window (UTC): `2026-12-24T21:01:41+00:00` → `2026-12-24T21:28:20+00:00`
- Proxy endpoint: `http://localhost:4000/v1`
- Prompt (identical to v1): `What is 2 + 2? Answer with only the result.`
- Protocol per deployment: 1 warm-up (excluded) + 30 measured requests, sequential round-robin across all deployments, concurrency = 1
- Inter-request delay: 1.000s outside measured latency; provider Retry-After values delay subsequent requests when present
- Request settings (same as v1): `temperature=0`, `max_tokens=512`, timeout = 180s; latency measured with `time.perf_counter()` around the complete HTTP request
- Routing: each request was pinned to its own LiteLLM deployment ID via `/model/info`; production aliases and fallbacks were not changed
- Statistics: latency statistics use successful measured requests only; failures are counted separately. Percentiles use linear interpolation. `n` columns show the sample count behind each statistic.

## Alias summary (v2)

| Alias | Attempts | Successes | Failures | Success rate | Latency n | Avg ms | Min ms | Max ms | P50 ms | P95 ms | P99 ms | Tok/s n | Avg tok/s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cheap | 150 | 90 | 60 | 60.0% | 90 | 2147.2 | 140.0 | 12638.8 | 1008.7 | 5603.4 | 12011.3 | 90 | 51.78 |
| strong | 150 | 68 | 82 | 45.3% | 68 | 13923.8 | 138.0 | 104621.6 | 2640.2 | 58464.3 | 84236.9 | 68 | 48.89 |

## Per-model summary (v2)

| Alias | Model | Attempts | OK | Fail | Success | n | Avg ms | Min ms | Max ms | P50 ms | P95 ms | P99 ms | Tok/s n | Avg tok/s |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cheap | `gemini/gemini-3.5-flash-lite` | 30 | 30 | 0 | 100.0% | 30 | 1494.9 | 421.4 | 3904.2 | 1008.7 | 3666.5 | 3837.1 | 30 | 1.02 |
| cheap | `groq/openai/gpt-oss-20b` | 30 | 30 | 0 | 100.0% | 30 | 376.4 | 140.0 | 649.5 | 409.9 | 532.2 | 615.9 | 30 | 124.19 |
| cheap | `cloudflare/@cf/meta/llama-3.1-8b-instruct` | 30 | 0 | 30 | 0.0% | 0 | N/A | N/A | N/A | N/A | N/A | N/A | 0 | N/A |
| cheap | `zai/glm-4.5-flash` | 30 | 30 | 0 | 100.0% | 30 | 4570.2 | 2790.2 | 12638.8 | 3811.4 | 10167.3 | 12434.3 | 30 | 30.14 |
| cheap | `openrouter/openai/gpt-oss-20b:free` | 30 | 0 | 30 | 0.0% | 0 | N/A | N/A | N/A | N/A | N/A | N/A | 0 | N/A |
| strong | `gemini/gemini-3.8-flash` | 30 | 9 | 21 | 30.0% | 9 | 48404.2 | 5365.1 | 104621.6 | 35066.7 | 92451.6 | 102187.6 | 9 | 2.95 |
| strong | `groq/openai/gpt-oss-120b` | 30 | 29 | 1 | 96.7% | 29 | 411.6 | 138.0 | 634.8 | 449.3 | 613.7 | 634.2 | 29 | 93.58 |
| strong | `nvidia_nim/mistralai/mistral-large-3-675b-instruct-2512` | 30 | 0 | 30 | 0.0% | 0 | N/A | N/A | N/A | N/A | N/A | N/A | 0 | N/A |
| strong | `zai/glm-4.7-flash` | 30 | 30 | 0 | 100.0% | 30 | 16641.6 | 1893.9 | 53949.1 | 11040.5 | 46407.3 | 51792.6 | 30 | 19.46 |
| strong | `openrouter/openai/gpt-oss-120b:free` | 30 | 0 | 30 | 0.0% | 0 | N/A | N/A | N/A | N/A | N/A | N/A | 0 | N/A |

## Deployment and response-model verification

Actual responding models are read from LiteLLM's `x-litellm-model-name` response header, falling back to the response body. Requests are pinned via deployment ID, and responses whose serving deployment ID differs from the requested one are marked as failures rather than attributed to another model.

| Alias | Configured model | Deployment ID | Actual responding model(s) | Routed independently |
|---|---|---|---|---|
| cheap | `gemini/gemini-3.5-flash-lite` | `8893a68335df836b3aefad3eecc53b3d8d87dfd24164f4d09a342ea670666cb5` | `gemini/gemini-3.5-flash-lite` | yes |
| cheap | `groq/openai/gpt-oss-20b` | `1cb5f557211e1baee9fd096d93f6c8bc8682ad81487b1fbd22992fbeb10c2879` | `groq/openai/gpt-oss-20b` | yes |
| cheap | `cloudflare/@cf/meta/llama-3.1-8b-instruct` | `5344c20abf746f5254871870fbdf14429f2cc22787da5f82f3b2e08924e78950` | `N/A (no successful response)` | attempted; no successful response |
| cheap | `zai/glm-4.5-flash` | `d5533543c141be38cedaadaa3e1d6beeb92f3ecfb9133335567a6592d0b946f8` | `zai/glm-4.5-flash` | yes |
| cheap | `openrouter/openai/gpt-oss-20b:free` | `3f3db9ec1aecd0db73d4290cb4ad3a62579478f2fd14801de0de5293b3a65fea` | `N/A (no successful response)` | attempted; no successful response |
| strong | `gemini/gemini-3.8-flash` | `3481e0d3d80a7c404b0fa864ce1e15e9ce55f075bd3b297fe12263597dd6843b` | `gemini/gemini-3.8-flash` | yes |
| strong | `groq/openai/gpt-oss-120b` | `8186c41d42e04881605a965cf841f8fde033007ffb09eb6cd0db6d83cd3de555` | `groq/openai/gpt-oss-120b` | yes |
| strong | `nvidia_nim/mistralai/mistral-large-3-675b-instruct-2512` | `fb455db2d540294004a6d41f34992cfea65d6f4c3e94d2f0164cf88b52158a10` | `N/A (no successful response)` | attempted; no successful response |
| strong | `zai/glm-4.7-flash` | `969164c41fc485a42c254d0cf85d5bec9c2373f3f181f4924fa3df7020979c3c` | `zai/glm-4.7-flash` | yes |
| strong | `openrouter/openai/gpt-oss-120b:free` | `b24dd62b0e26a72e337d25179d9ff9b50106d2ba250dcbf45a2b5a43e919be7f` | `N/A (no successful response)` | attempted; no successful response |

All 10 configured deployments were resolved to distinct deployment IDs in `/model/info` and attempted individually.

## Failure summary (v2)

| Alias | Configured model | Failed attempts | Representative error (sanitized) |
|---|---|---:|---|
| cheap | `cloudflare/@cf/meta/llama-3.1-8b-instruct` | 30 | litellm.BadRequestError: CloudflareException - {"errors":[{"message":"AiError: Model has been deprecated: @cf/meta/infire-llama-3.1-8b-instruct was deprecated on 2026-05-30. See the model catalog for alternatives: https://developers.cloudflare.com/workers-ai/models/ (c46f4ae0-24ae-4c8a-beb7-785b784f (+29 other error variant(s); see raw CSV) |
| cheap | `openrouter/openai/gpt-oss-20b:free` | 30 | litellm.NotFoundError: NotFoundError: OpenrouterException - This model is unavailable for free. The paid version is available now - use this slug instead: openai/gpt-oss-20b  LiteLLM: model group '3f3db9ec1aecd0db73d4290cb4ad3a62579478f2fd14801de0de5293b3a65fea' failed with the error above. No fallb (+1 other error variant(s); see raw CSV) |
| strong | `nvidia_nim/mistralai/mistral-large-3-675b-instruct-2512` | 30 | litellm.AuthenticationError: AuthenticationError: Nvidia_nimException - The api_key client option must be set either by passing api_key to the client or by setting the NVIDIA_NIM_API_KEY environment variable  LiteLLM: model group 'fb455db2d540294004a6d41f34992cfea65d6f4c3e94d2f0164cf88b52158a10' fai |
| strong | `openrouter/openai/gpt-oss-120b:free` | 30 | litellm.NotFoundError: NotFoundError: OpenrouterException - This model is unavailable for free. The paid version is available now - use this slug instead: openai/gpt-oss-120b  LiteLLM: model group 'b24dd62b0e26a72e337d25179d9ff9b50106d2ba250dcbf45a2b5a43e919be7f' failed with the error above. No fall |
| strong | `gemini/gemini-3.8-flash` | 21 | litellm.ServiceUnavailableError: GeminiException - {   "error": {     "code": 503,     "message": "This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later.",     "status": "UNAVAILABLE"   } }   LiteLLM: model group '3481e0d3d80a7c404b0fa864ce1 (+19 other error variant(s); see raw CSV) |
| strong | `groq/openai/gpt-oss-120b` | 1 | litellm.InternalServerError: InternalServerError: GroqException - [Errno 104] Connection reset by peer  LiteLLM: model group '8186c41d42e04881605a965cf841f8fde033007ffb09eb6cd0db6d83cd3de555' failed with the error above. No fallback was attempted. |

## V1 vs V2 comparison

Pilot Benchmark v1 used 10 measured attempts per deployment; Benchmark v2 uses 30 measured attempts per deployment. Deltas are `v2 - v1`. Latency metrics use successful requests only; `n` is the successful latency sample count.

### Latency comparison

| Alias | Model | v1 n | v2 n | v1 Avg ms | v2 Avg ms | Δ Avg | v1 P50 ms | v2 P50 ms | Δ P50 | v1 P95 ms | v2 P95 ms | Δ P95 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cheap | `gemini/gemini-3.5-flash-lite` | 10 | 30 | 1381.7 | 1494.9 | +113.2 ms | 919.7 | 1008.7 | +89.0 ms | 3416.8 | 3666.5 | +249.7 ms |
| cheap | `groq/openai/gpt-oss-20b` | 9 | 30 | 338.3 | 376.4 | +38.1 ms | 316.4 | 409.9 | +93.4 ms | 416.0 | 532.2 | +116.2 ms |
| cheap | `cloudflare/@cf/meta/llama-3.1-8b-instruct` | 0 | 0 | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A |
| cheap | `zai/glm-4.5-flash` | 10 | 30 | 3594.7 | 4570.2 | +975.5 ms | 3124.1 | 3811.4 | +687.2 ms | 4730.0 | 10167.3 | +5437.2 ms |
| cheap | `openrouter/openai/gpt-oss-20b:free` | 0 | 0 | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A |
| strong | `gemini/gemini-3.8-flash` | 4 | 9 | 54883.1 | 48404.2 | -6478.8 ms | 58548.2 | 35066.7 | -23481.5 ms | 75059.1 | 92451.6 | +17392.5 ms |
| strong | `groq/openai/gpt-oss-120b` | 9 | 29 | 340.8 | 411.6 | +70.7 ms | 314.0 | 449.3 | +135.3 ms | 465.8 | 613.7 | +148.0 ms |
| strong | `nvidia_nim/mistralai/mistral-large-3-675b-instruct-2512` | 0 | 0 | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A |
| strong | `zai/glm-4.7-flash` | 10 | 30 | 9380.9 | 16641.6 | +7260.6 ms | 6966.0 | 11040.5 | +4074.5 ms | 20608.6 | 46407.3 | +25798.7 ms |
| strong | `openrouter/openai/gpt-oss-120b:free` | 0 | 0 | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A |

### Success-rate comparison

| Alias | Model | v1 Attempts | v1 OK | v1 Success | v2 Attempts | v2 OK | v2 Success | Δ Success (pp) |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| cheap | `gemini/gemini-3.5-flash-lite` | 10 | 10 | 100.0% | 30 | 30 | 100.0% | 0.0 pp |
| cheap | `groq/openai/gpt-oss-20b` | 10 | 9 | 90.0% | 30 | 30 | 100.0% | +10.0 pp |
| cheap | `cloudflare/@cf/meta/llama-3.1-8b-instruct` | 10 | 0 | 0.0% | 30 | 0 | 0.0% | 0.0 pp |
| cheap | `zai/glm-4.5-flash` | 10 | 10 | 100.0% | 30 | 30 | 100.0% | 0.0 pp |
| cheap | `openrouter/openai/gpt-oss-20b:free` | 10 | 0 | 0.0% | 30 | 0 | 0.0% | 0.0 pp |
| strong | `gemini/gemini-3.8-flash` | 10 | 4 | 40.0% | 30 | 9 | 30.0% | -10.0 pp |
| strong | `groq/openai/gpt-oss-120b` | 10 | 9 | 90.0% | 30 | 29 | 96.7% | +6.7 pp |
| strong | `nvidia_nim/mistralai/mistral-large-3-675b-instruct-2512` | 10 | 0 | 0.0% | 30 | 0 | 0.0% | 0.0 pp |
| strong | `zai/glm-4.7-flash` | 10 | 10 | 100.0% | 30 | 30 | 100.0% | 0.0 pp |
| strong | `openrouter/openai/gpt-oss-120b:free` | 10 | 0 | 0.0% | 30 | 0 | 0.0% | 0.0 pp |

### Inconsistent performance and availability observations

- Partial failures in v2: `gemini/gemini-3.8-flash` (9/30 ok, 30.0%), `groq/openai/gpt-oss-120b` (29/30 ok, 96.7%).
- Success-rate changes of at least 10 percentage points from v1 to v2: `groq/openai/gpt-oss-20b` (+10.0 pp), `gemini/gemini-3.8-flash` (-10.0 pp).
- Average-latency changes of at least 20% from v1 to v2 (check sample counts): `zai/glm-4.5-flash` (+27.1% avg latency, n=30 in v2), `groq/openai/gpt-oss-120b` (+20.8% avg latency, n=29 in v2), `zai/glm-4.7-flash` (+77.4% avg latency, n=30 in v2).
- High v2 latency variability (coefficient of variation ≥ 30%): `gemini/gemini-3.5-flash-lite` (CV 72.8%, n=30), `groq/openai/gpt-oss-20b` (CV 31.7%, n=30), `zai/glm-4.5-flash` (CV 51.6%, n=30), `gemini/gemini-3.8-flash` (CV 58.5%, n=9), `groq/openai/gpt-oss-120b` (CV 35.4%, n=29), `zai/glm-4.7-flash` (CV 95.1%, n=30).
- Models that remain unavailable (0 successes in both v1 and v2): `cloudflare/@cf/meta/llama-3.1-8b-instruct`, `openrouter/openai/gpt-oss-20b:free`, `nvidia_nim/mistralai/mistral-large-3-675b-instruct-2512`, `openrouter/openai/gpt-oss-120b:free`.

## Conclusions and reliability caveats

- Fastest measured average latency in v2: `groq/openai/gpt-oss-20b` (cheap) at 376.4 ms, n=30 successful requests.
- Slowest measured average latency in v2: `gemini/gemini-3.8-flash` (strong) at 48404.2 ms, n=9 successful requests.
- Aggregate v2 average latency across successful requests: cheap 2147.2 ms (n=90) vs strong 13923.8 ms (n=68); cheap was faster on average.
- Aggregate v2 success rates: cheap 60.0% (90/150) vs strong 45.3% (68/150).
- Low-sample latency caveat: `gemini/gemini-3.8-flash` has only n=9 successful latency samples; its percentiles, especially P95/P99, are not definitive.
- P95/P99 are sensitive to sample size and provider outages. Treat them as descriptive for the measured window, not as guaranteed production SLAs.
- Total measured requests in v2: 300; successful: 158; failed: 142. All failures are retained in `benchmark_v2_results.csv`.

## Outputs

- Raw measured data: `benchmark_v2_results.csv`
- Summary data: `benchmark_v2_summary.csv`
- This report: `LLM_PERFORMANCE_REPORT_V2.md`
- Previous v1 files were left unchanged.
