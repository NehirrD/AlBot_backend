# LLM Performance Report

- Generated (UTC): `2026-12-24T20:53:35+00:00`
- Benchmark window (UTC): `2026-12-24T20:45:11+00:00` → `2026-12-24T20:53:35+00:00`
- Proxy endpoint: `http://localhost:4000/v1`
- Prompt (identical for every model): `What is 2 + 2? Answer with only the result.`
- Protocol per model: 1 warm-up + 10 measured requests, sequential, concurrency = 1
- Request settings: `temperature=0`, `max_tokens=512`; latency measured with `time.perf_counter()` around the complete HTTP request
- Routing: each request was pinned to its own LiteLLM deployment ID via `/model/info`; production aliases and fallbacks were not changed
- Statistics: latency metrics use successful measured requests only; warm-up requests are excluded. P50/P95 use linear interpolation.

## Alias summary

| Alias | Attempts | Successes | Success rate | Avg ms | Min ms | Max ms | P50 ms | P95 ms | Avg tok/s |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cheap | 50 | 29 | 58.0% | 1821.0 | 203.3 | 4907.7 | 1232.2 | 4473.5 | 52.19 |
| strong | 50 | 23 | 46.0% | 13756.9 | 197.6 | 76281.6 | 4317.4 | 66214.7 | 46.91 |

## Per-model summary

| Alias | Configured model | Provider | Attempts | Successes | Success rate | Avg ms | Min ms | Max ms | P50 ms | P95 ms | Avg tok/s |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| cheap | `gemini/gemini-3.5-flash-lite` | gemini | 10 | 10 | 100.0% | 1381.7 | 407.1 | 3790.0 | 919.7 | 3416.8 | 1.35 |
| cheap | `groq/openai/gpt-oss-20b` | groq | 10 | 9 | 90.0% | 338.3 | 203.3 | 418.2 | 316.4 | 416.0 | 127.42 |
| cheap | `cloudflare/@cf/meta/llama-3.1-8b-instruct` | cloudflare | 10 | 0 | 0.0% | N/A | N/A | N/A | N/A | N/A | N/A |
| cheap | `zai/glm-4.5-flash` | zai | 10 | 10 | 100.0% | 3594.7 | 2760.0 | 4907.7 | 3124.1 | 4730.0 | 35.32 |
| cheap | `openrouter/openai/gpt-oss-20b:free` | openrouter | 10 | 0 | 0.0% | N/A | N/A | N/A | N/A | N/A | N/A |
| strong | `gemini/gemini-3.8-flash` | gemini | 10 | 4 | 40.0% | 54883.1 | 26154.3 | 76281.6 | 58548.2 | 75059.1 | 1.77 |
| strong | `groq/openai/gpt-oss-120b` | groq | 10 | 9 | 90.0% | 340.8 | 197.6 | 496.3 | 314.0 | 465.8 | 98.07 |
| strong | `nvidia_nim/mistralai/mistral-large-3-675b-instruct-2512` | nvidia_nim | 10 | 0 | 0.0% | N/A | N/A | N/A | N/A | N/A | N/A |
| strong | `zai/glm-4.7-flash` | zai | 10 | 10 | 100.0% | 9380.9 | 2875.0 | 21042.4 | 6966.0 | 20608.6 | 18.93 |
| strong | `openrouter/openai/gpt-oss-120b:free` | openrouter | 10 | 0 | 0.0% | N/A | N/A | N/A | N/A | N/A | N/A |

## Response model verification

Actual response models are read from LiteLLM's `x-litellm-model-name` response header, falling back to the response body. Requests are pinned via deployment ID.

| Alias | Configured model | Actual response model(s) observed | Routed independently |
|---|---|---|---|
| cheap | `gemini/gemini-3.5-flash-lite` | `gemini/gemini-3.5-flash-lite` | yes |
| cheap | `groq/openai/gpt-oss-20b` | `groq/openai/gpt-oss-20b` | yes |
| cheap | `cloudflare/@cf/meta/llama-3.1-8b-instruct` | `N/A (no successful response)` | attempted; no successful response |
| cheap | `zai/glm-4.5-flash` | `zai/glm-4.5-flash` | yes |
| cheap | `openrouter/openai/gpt-oss-20b:free` | `N/A (no successful response)` | attempted; no successful response |
| strong | `gemini/gemini-3.8-flash` | `gemini/gemini-3.8-flash` | yes |
| strong | `groq/openai/gpt-oss-120b` | `groq/openai/gpt-oss-120b` | yes |
| strong | `nvidia_nim/mistralai/mistral-large-3-675b-instruct-2512` | `N/A (no successful response)` | attempted; no successful response |
| strong | `zai/glm-4.7-flash` | `zai/glm-4.7-flash` | yes |
| strong | `openrouter/openai/gpt-oss-120b:free` | `N/A (no successful response)` | attempted; no successful response |

All 10 configured deployments were resolved to distinct deployment IDs in `/model/info` and called individually.

## Failure details

| Alias | Configured model | Failed attempts | Error detail (sanitized) |
|---|---|---:|---|
| cheap | `groq/openai/gpt-oss-20b` | 1 | litellm.RateLimitError: RateLimitError: GroqException - Rate limit reached for model `openai/gpt-oss-20b` in organization `org_01ks0ze45bfptb0y4ahp8psmg8` service tier `on_demand` on requests per minute (RPM): Limit 10, Used 10, Requested 1. Please try again in 6s. Need more tokens? Upgrade to Dev T |
| cheap | `cloudflare/@cf/meta/llama-3.1-8b-instruct` | 10 | litellm.BadRequestError: CloudflareException - {"errors":[{"message":"AiError: Model has been deprecated: @cf/meta/infire-llama-3.1-8b-instruct was deprecated on 2026-05-30. See the model catalog for alternatives: https://developers.cloudflare.com/workers-ai/models/ (579d9907-9556-4d64-bd03-cb0bd085 |
| cheap | `openrouter/openai/gpt-oss-20b:free` | 10 | litellm.NotFoundError: NotFoundError: OpenrouterException - This model is unavailable for free. The paid version is available now - use this slug instead: openai/gpt-oss-20b  LiteLLM: model group '3f3db9ec1aecd0db73d4290cb4ad3a62579478f2fd14801de0de5293b3a65fea' failed with the error above. No fallb |
| strong | `gemini/gemini-3.8-flash` | 6 | litellm.APIConnectionError: GeminiException - [Errno 104] Connection reset by peer  LiteLLM: model group '3481e0d3d80a7c404b0fa864ce1e15e9ce55f075bd3b297fe12263597dd6843b' failed with the error above. No fallback was attempted. |
| strong | `groq/openai/gpt-oss-120b` | 1 | litellm.RateLimitError: RateLimitError: GroqException - Rate limit reached for model `openai/gpt-oss-120b` in organization `org_01ks0ze45bfptb0y4ahp8psmg8` service tier `on_demand` on requests per minute (RPM): Limit 10, Used 10, Requested 1. Please try again in 6s. Need more tokens? Upgrade to Dev  |
| strong | `nvidia_nim/mistralai/mistral-large-3-675b-instruct-2512` | 10 | litellm.AuthenticationError: AuthenticationError: Nvidia_nimException - The api_key client option must be set either by passing api_key to the client or by setting the NVIDIA_NIM_API_KEY environment variable  LiteLLM: model group 'fb455db2d540294004a6d41f34992cfea65d6f4c3e94d2f0164cf88b52158a10' fai |
| strong | `openrouter/openai/gpt-oss-120b:free` | 10 | litellm.NotFoundError: NotFoundError: OpenrouterException - This model is unavailable for free. The paid version is available now - use this slug instead: openai/gpt-oss-120b  LiteLLM: model group 'b24dd62b0e26a72e337d25179d9ff9b50106d2ba250dcbf45a2b5a43e919be7f' failed with the error above. No fall |

## Conclusions

- Fastest successfully measured deployment: `groq/openai/gpt-oss-20b` (cheap) at 338.3 ms average latency (9/10 successful).
- Slowest successfully measured deployment: `gemini/gemini-3.8-flash` (strong) at 54883.1 ms average latency (4/10 successful).
- Fastest `cheap` deployment: `groq/openai/gpt-oss-20b` at 338.3 ms average.
- Fastest `strong` deployment: `groq/openai/gpt-oss-120b` at 340.8 ms average.
- Aggregate successful-request average latency: cheap 1821.0 ms vs strong 13756.9 ms; cheap was faster on average.
- Deployments with no successful measured calls (could not be benchmarked): `cloudflare/@cf/meta/llama-3.1-8b-instruct`, `openrouter/openai/gpt-oss-20b:free`, `nvidia_nim/mistralai/mistral-large-3-675b-instruct-2512`, `openrouter/openai/gpt-oss-120b:free`.
- Deployments with partial failures: `groq/openai/gpt-oss-20b` (9/10 ok), `gemini/gemini-3.8-flash` (4/10 ok), `groq/openai/gpt-oss-120b` (9/10 ok).
- Total measured requests: 100; successful: 52; failed: 48.

## Outputs

- Raw measured data: `benchmark_results.csv`
- Summary data: `benchmark_summary.csv`
- This report: `LLM_PERFORMANCE_REPORT.md`
