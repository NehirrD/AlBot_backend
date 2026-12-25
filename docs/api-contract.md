# API contract (v0 draft)

The HTTP contract between the Albot backend and the Vue frontend. The frontend can code against this now, using mocks (see section 9).

**Status:** draft, partly implemented. This document uses the target names: `runs`, `run_id`, `/api/runs`. The backend serves the run endpoints under `/agent` without an `/api` prefix:

- `POST /agent/runs`
- `GET /agent/runs/{run_id}`
- `GET /agent/runs/{run_id}/result`
- `GET /agent/runs/{run_id}/events` (SSE)
- `POST /agent/runs/{run_id}/resume`
- `GET /agent/runs/{run_id}/history` (the stored list of public events)

The chat history endpoints are served without the `/api` prefix too:

- `GET /sessions`
- `GET /sessions/{session_id}/messages`

When the backend catches up, it will match this document. If something here must change, we change this document first.
## 1. General rules

- Base path: `/api`.
- Bodies are JSON, UTF-8. Field names are `snake_case`.
- Ids are UUID strings.
- Timestamps are ISO 8601 strings in UTC, e.g. `"2026-12-08T10:15:30Z"`.
- Prices are JSON numbers in the given `currency` (today always `"TRY"`). Format them on the frontend, e.g. `42.999,00 ₺`.

### Authentication

Every endpoint needs a Zitadel access token:

```
Authorization: Bearer <JWT>
```

The browser `EventSource` cannot send headers, so the SSE endpoint is read with a fetch-based client (section 5).

### Errors

All endpoints use the same error body:

```json
{ "detail": "Run not found" }
```

| Status | When |
|---|---|
| `401` | Token missing, expired or invalid. |
| `403` | Token is valid but the role is not allowed (e.g. a `user` calling an admin endpoint). |
| `404` | The resource does not exist **or belongs to another user**. |
| `409` | The request does not fit the current state, e.g. sending a message while the chat still has an active run. |
| `422` | The request body is invalid, or the ingress pipeline rejected the message. |

### Ownership

A user can only see their own runs and sessions. Asking for someone else's `run_id` or `session_id` returns **`404`**, not `403`. This way nobody can find out which ids exist.

## 2. `POST /api/runs`: start a run

Sends one user message and starts an agent run. The run is processed in the background. The response comes back immediately.

**Auth:** Bearer JWT, role `user` or `admin`.

**Request**

```json
{
  "message": "Video kurgu ve biraz oyun için 45.000 TL altında bir laptop arıyorum, en az 16 GB RAM olsun.",
  "session_id": null
}
```

| Field | Type | Notes |
|---|---|---|
| `message` | string | The user's text. Required. |
| `session_id` | UUID or `null` | `null` starts a new chat session. A UUID continues an existing one. |

The message is saved in the chat together with the run. The first message of a chat also becomes its title.

**Response `202 Accepted`**

```json
{
  "run_id": "6f1c2a9e-3b7d-4e21-9a0f-2c8d5b1e7a44",
  "session_id": "b2e4d6f8-1a3c-4e5f-8a9b-0c1d2e3f4a5b",
  "status": "queued"
}
```

Next step for the client: open `GET /api/runs/{run_id}/events`.

**Response `409` (the chat is busy)**

A chat has at most one active (`queued` or `running`) run. Nothing is saved. Show `detail` to the user, and disable the send button while a run is active.

```json
{ "detail": "Bu sohbette devam eden bir arama var. Lütfen bitmesini bekle." }
```

**Response `422` (ingress rejected the message)**

```json
{ "detail": "Mesaj çok uzun. En fazla 2000 karakter gönderebilirsin." }
```

Other example reasons: banned content, daily quota reached, budget exceeded, suspected prompt injection. Show `detail` to the user as is; it is already in Turkish.

| Status | Meaning |
|---|---|
| `202` | Run created and queued. If the queue is down for a moment, the run starts a few minutes later by itself. |
| `401` / `403` | See section 1. |
| `404` | `session_id` given but not found or not yours. |
| `409` | The chat already has an active run. |
| `422` | Invalid body, or rejected by the ingress pipeline. |

## 3. `GET /api/runs/{run_id}`: run status

**Auth:** Bearer JWT. Owner only.

**Response `200`**

```json
{
  "run_id": "6f1c2a9e-3b7d-4e21-9a0f-2c8d5b1e7a44",
  "session_id": "b2e4d6f8-1a3c-4e5f-8a9b-0c1d2e3f4a5b",
  "status": "running",
  "current_step": "validate",
  "created_at": "2026-12-08T10:15:30Z",
  "started_at": "2026-12-08T10:15:31Z",
  "updated_at": "2026-12-08T10:15:38Z",
  "finished_at": null
}
```

| Field | Values |
|---|---|
| `status` | `queued`, `running`, `completed`, `failed`, `cancelled` |
| `current_step` | `plan`, `collect`, `validate`, `research`, `rank`, `done`, `failed`. Treat unknown values as "working". |
| `started_at` | `null` while `queued`. |
| `finished_at` | `null` until `completed`, `failed` or `cancelled`. |

Status codes: `200`, `401`, `404`.

## 4. `GET /api/runs/{run_id}/result`: final result

**Auth:** Bearer JWT. Owner only.

Call this after the SSE `result` event, or any time later. To reopen a whole chat, use section 7 instead: it already contains the recommendations. The result is stored, so the answer is always the same.

**Response `200`**

```json
{
  "run_id": "6f1c2a9e-3b7d-4e21-9a0f-2c8d5b1e7a44",
  "status": "completed",
  "recommendations": [
    {
      "rank": 1,
      "score": 92,
      "reason": "RTX 4060 ve 16 GB RAM ile video kurgu ve oyun için en dengeli seçenek. Bütçenin altında kalıyor.",
      "product": {
        "id": "0a7e3c51-9d2b-4f6e-8c1a-5b4d3e2f1a09",
        "title": "Lenovo LOQ 15IAX9 Intel Core i5-12450HX 16GB 512GB SSD RTX 4060",
        "price": 42999.0,
        "currency": "TRY",
        "url": "https://www.example-magaza.com/lenovo-loq-15iax9-rtx-4060",
        "image_url": "https://cdn.example-magaza.com/img/lenovo-loq-15iax9.jpg",
        "specs": { "ram_gb": 16, "gpu": "RTX 4060", "vram_gb": 8, "cpu": "Intel Core i5-12450HX", "storage_gb": 512, "screen_inch": 15.6 }
      }
    },
    {
      "rank": 2,
      "score": 85,
      "reason": "RTX 4050 ile kurgu programlarında rahat çalışır. Birinciden biraz daha zayıf ama 4.000 TL daha ucuz.",
      "product": {
        "id": "4c9b1e72-6a3d-4b8f-9e0c-7d2a1f5b3c68",
        "title": "MSI Thin GF63 12VE Intel Core i7-12650H 16GB 512GB SSD RTX 4050",
        "price": 38999.0,
        "currency": "TRY",
        "url": "https://www.example-magaza.com/msi-thin-gf63-12ve",
        "image_url": "https://cdn.example-magaza.com/img/msi-gf63.jpg",
        "specs": { "ram_gb": 16, "gpu": "RTX 4050", "vram_gb": 6, "cpu": "Intel Core i7-12650H", "storage_gb": 512, "screen_inch": 15.6 }
      }
    },
    {
      "rank": 3,
      "score": 74,
      "reason": "En uygun fiyatlı seçenek. RTX 3050 hafif oyun ve 1080p kurgu için yeterli, ağır projelerde yavaşlayabilir.",
      "product": {
        "id": "9e2d4a17-3c5b-4d8e-a1f0-6b7c8d9e0f12",
        "title": "Asus TUF Gaming F15 FX507ZC4 Intel Core i5-12500H 16GB 512GB SSD RTX 3050",
        "price": 34499.0,
        "currency": "TRY",
        "url": "https://www.example-magaza.com/asus-tuf-f15-fx507zc4",
        "image_url": null,
        "specs": { "ram_gb": 16, "gpu": "RTX 3050", "vram_gb": 4, "cpu": "Intel Core i5-12500H", "storage_gb": 512, "screen_inch": 15.6 }
      }
    }
  ]
}
```

- `recommendations` has 0 to 3 items, sorted by `rank` (1 = best).
- `score` is an integer from 0 to 100.
- `image_url` may be `null`.
- `specs` keys depend on the product category. Show them as a key/value list; do not hard-code laptop keys.
- If the run is not `completed` yet, the response is `200` with the current `status` and `"recommendations": []`.
- If the run `failed`, `status` is `"failed"` and `recommendations` is `[]`.

Status codes: `200`, `401`, `404`.

### `POST /api/runs/{run_id}/resume`: try a failed run again

**Auth:** Bearer JWT. Owner only. No request body.

Puts a failed run back in the queue. A worker continues it from the step that failed. Like `POST /api/runs`, it does not wait for the run: the response is `202` with the same body (`run_id`, `session_id`, `status: "queued"`). Next step for the client: open `GET /api/runs/{run_id}/events` again.

| Status | Meaning |
|---|---|
| `202` | Queued again. |
| `401` / `404` | See section 1. |
| `409` | The run is queued, running or already completed, or another run of the same chat is active. |

## 5. `GET /api/runs/{run_id}/events`: live progress (SSE)

**Auth:** Bearer JWT (`Authorization` header, like every other endpoint). Owner only.

Today served at `GET /agent/runs/{run_id}/events`.

A Server-Sent Events stream (`Content-Type: text/event-stream`). The server sends progress messages while the run works, then exactly one `result` or `failed` event, then closes the stream.

### Event types

| `event:` | `data` | Meaning |
|---|---|---|
| `progress` | `{ "seq": 3, "step": "collect", "message": "..." }` | A short Turkish status line to show in the chat. |
| `result` | `{ "run_id": "..." }` | The run finished successfully. **Fetch the result now** with `GET /api/runs/{run_id}/result`. |
| `failed` | `{ "reason": "..." }` | The run failed. `reason` is a Turkish sentence for the user. |

Every event has an `id:` line equal to its `seq` (a number that only goes up within one run). Gaps in `seq` are normal: internal journal entries are not sent.

### Reconnecting

If the connection drops, the client reconnects and sends the header `Last-Event-ID: <last seq it saw>` (`fetch-event-source` does this by itself). The server then sends **only the events after that seq**. Opening the stream without `Last-Event-ID` sends all events of the run from the start. Opening it for a finished run sends the stored events and the final `result`/`failed`, then closes.

### Wire format

```
HTTP/1.1 200 OK
Content-Type: text/event-stream
Cache-Control: no-cache

id: 2
event: progress
data: {"seq": 2, "step": "plan", "message": "İsteğini analiz ettim: video kurgu ve hafif oyun, en az 16 GB RAM, 45.000 TL altı."}

id: 4
event: progress
data: {"seq": 4, "step": "collect", "message": "Mağazalarda arama yapıyorum..."}

id: 6
event: progress
data: {"seq": 6, "step": "collect", "message": "38 laptop buldum, kriterlerine uyup uymadığını kontrol ediyorum..."}

id: 8
event: progress
data: {"seq": 8, "step": "validate", "message": "7 laptop kriterlerine uyuyor, en uygun olanları sıralıyorum..."}

id: 10
event: progress
data: {"seq": 10, "step": "rank", "message": "Seçenekleri karşılaştırıyorum..."}

id: 11
event: result
data: {"run_id": "6f1c2a9e-3b7d-4e21-9a0f-2c8d5b1e7a44"}

```

Each event ends with an empty line. The server may also send comment lines (`: ping`) when nothing happened for 15 seconds, to keep the connection open; SSE clients ignore them.

### Token: use a fetch-based SSE client

**Decided:** the SSE endpoint uses the normal `Authorization: Bearer <JWT>` header. There is no token in the query string (it would end up in proxy and server logs).

The browser's built-in `EventSource` cannot send headers, so **do not use `EventSource`**. Use a fetch-based SSE client such as [`@microsoft/fetch-event-source`](https://www.npmjs.com/package/@microsoft/fetch-event-source). It sends headers, parses `id:` / `event:` / `data:`, ignores `: ping` comments, and sends `Last-Event-ID` when it reconnects.

Keep it behind one small wrapper (like below) so only one file knows about the library.

### TypeScript usage example

```ts
import { fetchEventSource } from "@microsoft/fetch-event-source";
import type { ProgressEvent, ResultEvent, FailedEvent } from "@/types/api";

class StopStream extends Error {}

export function watchRun(
  runId: string,
  getToken: () => string,
  handlers: {
    onProgress: (e: ProgressEvent) => void;
    onResult: (e: ResultEvent) => void;
    onFailed: (e: FailedEvent) => void;
  },
): () => void {
  const controller = new AbortController();

  fetchEventSource(`/api/runs/${runId}/events`, {
    headers: { Authorization: `Bearer ${getToken()}` },
    signal: controller.signal,
    openWhenHidden: true, // keep streaming when the tab is in the background
    onmessage(msg) {
      const data = JSON.parse(msg.data);
      if (msg.event === "progress") handlers.onProgress(data);
      if (msg.event === "result") { handlers.onResult(data); controller.abort(); } // then GET /api/runs/{runId}/result
      if (msg.event === "failed") { handlers.onFailed(data); controller.abort(); }
    },
    async onopen(response) {
      if (!response.ok) throw new StopStream(`${response.status}`); // 401/404: do not retry
    },
    onerror(err) {
      if (err instanceof StopStream) throw err; // stop
      // any other error: return nothing and the library retries with Last-Event-ID
    },
  }).catch(() => {});

  return () => controller.abort(); // call on component unmount
}
```

Status codes (before the stream starts): `200`, `401`, `404`.

## 6. `GET /api/sessions`: chat list

**Auth:** Bearer JWT. Returns only the caller's sessions, newest first (by `updated_at`, which changes with every new message). Sessions without messages are left out.

| Query parameter | Default | Notes |
|---|---|---|
| `limit` | 50 | 1 to 100. |
| `offset` | 0 | How many sessions to skip. |

**Response `200`**

```json
[
  { "id": "b2e4d6f8-1a3c-4e5f-8a9b-0c1d2e3f4a5b", "title": "Kurgu için laptop arıyorum", "updated_at": "2026-12-08T10:15:45Z" },
  { "id": "e1d2c3b4-a596-4877-8a9b-cadbecfd0e1f", "title": "Çalışma masası önerir misin?", "updated_at": "2026-12-05T19:02:11Z" }
]
```

`title` is the first message of the chat on one line, at most 80 characters (a longer one ends with "…").

Status codes: `200`, `401`, `422` (invalid `limit` or `offset`).

## 7. `GET /api/sessions/{session_id}/messages`: messages of one chat

**Auth:** Bearer JWT. Owner only. Oldest message first.

**Response `200`**

```json
[
  {
    "id": "1f2e3d4c-5b6a-4798-8a7b-6c5d4e3f2a1b",
    "role": "user",
    "content": "Video kurgu ve biraz oyun için 45.000 TL altında bir laptop arıyorum, en az 16 GB RAM olsun.",
    "run_id": "6f1c2a9e-3b7d-4e21-9a0f-2c8d5b1e7a44",
    "run_status": "completed",
    "recommendations": [],
    "created_at": "2026-12-08T10:15:30Z"
  },
  {
    "id": "7a8b9c0d-1e2f-4a3b-8c4d-5e6f7a8b9c0d",
    "role": "assistant",
    "content": "İşte sana en uygun 3 laptop:",
    "run_id": "6f1c2a9e-3b7d-4e21-9a0f-2c8d5b1e7a44",
    "run_status": "completed",
    "recommendations": [ { "rank": 1, "score": 92, "reason": "...", "product": { "id": "...", "title": "..." } } ],
    "created_at": "2026-12-08T10:15:45Z"
  }
]
```

- `run_id` is the run that the user message started, or that wrote the assistant message.
- `run_status` is the status of that run right now.
- `recommendations` holds the product cards of an assistant message, with the same item shape as section 4. It is `[]` on user messages. One request is enough to reopen a chat.
- The assistant message is saved when the run completes. Until then, look at `run_status` of the user message:

| `run_status` | What the client does |
|---|---|
| `queued`, `running` | Follow the run with `GET /api/runs/{run_id}/events`. |
| `failed` | There is no assistant message. Offer "try again" (`POST /api/runs/{run_id}/resume`). |
| `completed` | The assistant message is in the list. |

Status codes: `200`, `401`, `404`.

## 8. TypeScript types

Copy into `src/types/api.ts`.

```ts
export type UUID = string;
export type ISODateTime = string;

export type RunStatus = "queued" | "running" | "completed" | "failed" | "cancelled";
export type RunStep = "plan" | "collect" | "validate" | "research" | "rank" | "done" | "failed";

export interface ApiError {
  detail: string;
}

// POST /api/runs
export interface CreateRunRequest {
  message: string;
  session_id: UUID | null;
}
export interface CreateRunResponse {
  run_id: UUID;
  session_id: UUID;
  status: "queued";
}

// GET /api/runs/{run_id}
export interface RunResponse {
  run_id: UUID;
  session_id: UUID;
  status: RunStatus;
  current_step: RunStep | string;
  created_at: ISODateTime;
  started_at: ISODateTime | null;
  updated_at: ISODateTime;
  finished_at: ISODateTime | null;
}

// GET /api/runs/{run_id}/result
export interface Product {
  id: UUID;
  title: string;
  price: number;
  currency: string; // "TRY"
  url: string;
  image_url: string | null;
  specs: Record<string, string | number | boolean | null>;
}
export interface Recommendation {
  rank: number;  // 1 = best
  score: number; // 0-100
  reason: string;
  product: Product;
}
export interface RunResultResponse {
  run_id: UUID;
  status: RunStatus;
  recommendations: Recommendation[];
}

// GET /api/runs/{run_id}/events (SSE "data" payloads)
export interface ProgressEvent {
  seq: number;
  step: RunStep | string;
  message: string;
}
export interface ResultEvent {
  run_id: UUID;
}
export interface FailedEvent {
  reason: string;
}

// GET /api/sessions
export interface SessionSummary {
  id: UUID;
  title: string;
  updated_at: ISODateTime;
}

// GET /api/sessions/{session_id}/messages
export interface ChatMessage {
  id: UUID;
  role: "user" | "assistant";
  content: string;
  run_id: UUID | null;
  run_status: RunStatus | null;
  recommendations: Recommendation[]; // [] on user messages
  created_at: ISODateTime;
}
```

## 9. Mocking

Until the backend serves these endpoints, simulate one run on the frontend with this timeline. Times are from the moment `POST /api/runs` returns.

| Time | What happens |
|---|---|
| 0.0 s | `POST /api/runs` returns `202 { run_id, session_id, status: "queued" }` |
| 1.5 s | `progress` seq 2, step `plan`: "İsteğini analiz ettim: video kurgu ve hafif oyun, en az 16 GB RAM, 45.000 TL altı." |
| 3.0 s | `progress` seq 4, step `collect`: "Mağazalarda arama yapıyorum..." |
| 4.5 s | `progress` seq 6, step `collect`: "38 laptop buldum, kriterlerine uyup uymadığını kontrol ediyorum..." |
| 6.0 s | `progress` seq 8, step `validate`: "7 laptop kriterlerine uyuyor, en uygun olanları sıralıyorum..." |
| 7.5 s | `progress` seq 10, step `rank`: "Seçenekleri karşılaştırıyorum..." |
| 9.0 s | `result` seq 11: `{ "run_id": "..." }` |
| after | `GET /api/runs/{run_id}/result` returns the 3-laptop example from section 4 |

Also mock these cases, because they will happen:

- **Failure:** after the second progress event, send `failed` with `{ "reason": "Şu anda mağazalara ulaşamıyorum. Lütfen birkaç dakika sonra tekrar dene." }`.
- **Rejection:** `POST /api/runs` with a message longer than 2000 characters returns `422 { "detail": "Mesaj çok uzun. En fazla 2000 karakter gönderebilirsin." }`.
- **Busy chat:** `POST /api/runs` with the `session_id` of a chat whose run is still active returns `409 { "detail": "Bu sohbette devam eden bir arama var. Lütfen bitmesini bekle." }`.
- **No match:** `result`, then the result endpoint returns `"recommendations": []`. Show a "nothing matched, try changing your request" message.
- **Reconnect:** drop the stream after seq 6 and reopen with `Last-Event-ID: 6`; the mock should continue from seq 8.

A simple mock is a `setTimeout` chain that calls the same handlers as `watchRun()` in section 5, so swapping in the real backend only replaces the wrapper.
