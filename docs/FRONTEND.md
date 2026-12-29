# Frontend integration guide

Everything a client app needs to talk to the DTA server: every endpoint, every field,
every error it can return, and the order the calls happen in. Written against **v1.3.0**.
Servers report their version in `GET /status` (`version`) and in OpenAPI `info.version` --
feature-detect against that instead of guessing (both were added in v1.2.0; on older
servers the `version` key is simply absent).

**Changed in v1.7.0**, each explained at its endpoint below:

| Change | Where |
| --- | --- |
| Each user has their own token: onboarding returns it, and the app stores and confirms it | [User tokens](#user-tokens) |
| `DELETE /users` takes that token. **Remove `SERVER_DELETE_KEY` from the app** | [User deletion](#user-deletion) |

**Changed in v1.6.0**, each explained at its endpoint below:

| Change | Where |
| --- | --- |
| **Request bodies are JSON**; form fields still work but are deprecated. `/speech/assess` stays multipart | [Request format](#request-format) |
| Any endpoint can return **429 `RATE_LIMITED`** with a `Retry-After` header | [Rate limits](#rate-limits) |
| A user without consent now gets **404 `USER_NOT_FOUND`**, not 403 `USER_CONSENT_MISSING` | [Error format](#error-format) |
| Onboarding with `consent_accepted=false`, or an impossible `consent_timestamp`, is a 422 | [`/onboarding`](#post-onboarding) |
| Feedback checks the user, and that `assessment_id` is one of **their own** recordings (404 `ASSESSMENT_NOT_FOUND`) | [`/feedback`](#post-feedback) |
| 422 `errors` entries no longer echo the submitted value (`input`) | [Error format](#error-format) |
| Production no longer serves `/docs`, `/redoc` or `/openapi.json`; use staging | below |

**Changed in v1.3.0**, each explained at its endpoint below:

| Change | Where |
| --- | --- |
| `off_topic` no longer zeroes the scores — every verdict returns the real numbers | [`/speech/assess`](#post-speechassess) |
| Re-posting a feedback answer **updates** it instead of adding a row | [`/feedback`](#post-feedback) |
| `PATCH /users/level` added — the profile screen's Advance / Revert | [`/users/level`](#patch-userslevel-added-v130) |
| `POST /request/user` removed; deletion is `DELETE /users` | [User deletion](#user-deletion) |
| 409 on onboarding now says `GUID_ALREADY_REGISTERED` | [`/onboarding`](#post-onboarding) |

**The live contract is also machine-readable.** FastAPI publishes it, and development
and staging servers serve it (production does not, since v1.6.0, because the docs map the
whole API for anyone who asks):

- Interactive docs: `https://<staging-domain>/api/v1/docs`
- OpenAPI schema: `https://<staging-domain>/api/v1/openapi.json`

Use the schema to generate a typed client if your toolchain can (`openapi-generator`,
`NSwag` for C#/Unity, …). This page exists because the schema alone does not tell you
the *order* of calls, which errors are expected in normal use, or how to present the
scores — and those are where integrations actually go wrong.

## Basics

- Base URL: `https://<domain>/api/v1` — the `/api/v1` prefix is added by the reverse
  proxy; the app itself serves `/ping`, `/speech/assess`, etc.
- Request and response bodies are JSON, except that `/speech/assess` takes
  `multipart/form-data`. See [Request format](#request-format).
- There is no login and no session. Every request identifies the user by a `guid` your
  app generates once (a UUID v4) and stores locally. Treat it as the user's identity:
  if it is lost, their history is unreachable.
- The `guid` is not a secret: the app shows it, and it appears in logs and exports. Deleting
  the user therefore needs their [token](#user-tokens). The other user endpoints need no
  authentication.
- Request body limit is 10 MB (enforced by the proxy and again by the app). The proxy's
  413 is `FILE_TOO_LARGE` with `max_size_bytes` only (no `size_bytes`); its other errors,
  such as a 502 while the server restarts, are `HTTP_ERROR`. Both use the envelope below.
- An unknown path (404), a wrong method (405) and a malformed multipart body (400) are also
  `HTTP_ERROR`. Before v1.6.0 these three sent `detail` as a plain string.

### Request format

Since v1.6.0, send JSON with `Content-Type: application/json` to every endpoint with a body
except `/speech/assess`, which uploads a file and stays `multipart/form-data`.

- **Servers older than v1.6.0 reject JSON** with a 422, except on `/events`. An app that may
  meet one must check `/status` `version` and send form fields there.
- **Form fields are deprecated.** They still work, as `multipart/form-data` or URL-encoded,
  so that installed apps keep working, but support will be removed in a later release.
- Send real booleans, numbers and arrays. For "no value", send `null` or omit the field.
  An empty string is not a substitute: `"assessment_id": ""` is a 422.

### Error format

Every error returns the same envelope with an HTTP status:

```json
{ "detail": { "type": "USER_NOT_FOUND", "message": "User not found" } }
```

Branch on `detail.type`, never on the message text. Types you can receive:
`BAD_REQUEST`, `INVALID_API_KEY`, `USER_NOT_FOUND`, `ASSESSMENT_NOT_FOUND`,
`UNSUPPORTED_MEDIA_TYPE`, `FILE_TOO_LARGE`, `AUDIO_TOO_SHORT`, `AUDIO_TOO_LONG`,
`SCORING_UNAVAILABLE`, `RATE_LIMITED`,
`NOT_IMPLEMENTED`, `INVALID_TOKEN`, `TOKEN_ALREADY_CONFIRMED`, `GUID_ALREADY_REGISTERED`, `DATABASE_CONSTRAINT_ERROR`,
`DATABASE_UNAVAILABLE`, `DATABASE_ERROR`, `INTERNAL_SERVER_ERROR`, `HTTP_ERROR`,
`VALIDATION_ERROR`.

`USER_CONSENT_MISSING` (403) is **no longer sent since v1.6.0**. A user who has not
consented gets the same 404 `USER_NOT_FOUND` as an unknown guid, so a response never
reveals whether a guid is registered. Onboarding refuses to create a user without consent,
so only accounts created before v1.6.0 can be in that state, and sending them through
onboarding again is the right response. Keep any existing 403 handling for older servers.

Since v1.2.0 this envelope is **published in the OpenAPI schema** (`ErrorEnvelope`,
referenced from every endpoint's error responses), so generated clients can parse it.
Some errors carry extra machine-readable keys inside `detail` next to `type`/`message`
-- they are listed with their endpoints below. The commitment on shapes: **422 is the
same object plus an `errors` array; every other status is the plain object.**

FastAPI's own request validation (a missing field, a malformed UUID) returns **422**
with `type: VALIDATION_ERROR` plus an extra `detail.errors` array naming the offending
fields. Since v1.6.0 the entries do not include the submitted value (`input`):

```json
{"detail": {"type": "VALIDATION_ERROR", "message": "Invalid request payload",
            "errors": [{"type": "missing", "loc": ["body", "feedback_classification"],
                        "msg": "Field required"}]}}
```

A 422 means the client is wrong, not the user — surface `detail.errors` in your logs
during development, it names the exact field.

### Rate limits

Since v1.6.0 the server limits how fast one client can call it. Over a limit, any endpoint
returns **429** `RATE_LIMITED` with a `Retry-After` header and the same number in
`detail.retry_after_seconds`. Wait that long before retrying; do not retry in a loop.

The limits are far above what one learner does in normal use, and several learners on the
same network (a classroom, a mobile carrier) share only the per-address limits. Over IPv6,
"one address" means one /64 network, since a device can change addresses inside its /64:

| What | Limit |
| --- | --- |
| Any request, per IP address | 600 per minute |
| `POST /onboarding`, per IP address | 60 per hour |
| `POST /users/token` and `/users/token/confirm` together, per IP address | 200 per hour |
| `DELETE /users`, per IP address | 60 per hour |
| `POST /speech/assess`, per IP address | 200 per 10 minutes |
| `POST /speech/assess`, per user | 20 per 10 minutes |
| `POST /feedback`, per user | 120 per 10 minutes |
| `POST /events`, per user | 120 per 10 minutes |
| `POST /analytics/comparison`, per user | 120 per 10 minutes |
| `PATCH /users/level`, per user | 20 per hour |

For `/events`, a 429 means the batch was not stored: keep it in the buffer and send it
after `Retry-After`.

## The call sequence

```
first launch ──► POST /onboarding          (once, after consent; returns the token)
                      │
                 POST /users/token/confirm (once the token is stored)
                      │
record audio ──► POST /speech/assess       (per recording; returns scores + transcript)
                      │
                      ├──► POST /feedback              (optional, references assessment_id)
                      └──► POST /analytics/comparison  (optional, cohort position)

user changes their level ──► PATCH  /users/level   (guid + target level)
user asks to be forgotten ─► DELETE /users         (guid + the user's token)
```

---

## `GET /ping` and `GET /status`

Health checks, no parameters. `/ping` returns `{"message": "Pong!"}`. `/status` returns
`{"status": "ok", "env": "production", "version": "1.2.0", "uptime_seconds": 1234.5}` --
`version` is the release the server runs (absent before v1.2.0) and equals OpenAPI
`info.version`. Use `/ping` for a reachability check at launch and `version` for feature
detection; neither requires a user.

## `POST /onboarding`

Creates the user. Call once, after the user accepts consent. **Every later endpoint
returns 404 `USER_NOT_FOUND` until this succeeds.**

Since v1.2.0 the fields are in **two tiers**, so the background form can change over the
life of the study without breaking account creation:

**Required — missing any of these is a 422:**

| Field | Type | Values |
| --- | --- | --- |
| `guid` | UUID | Generated and stored by your app |
| `consent_accepted` | bool | Must be `true`; without consent there is no user. Since v1.6.0 `false` is a 422 and nothing is stored |
| `consent_timestamp` | ISO 8601 datetime | e.g. `2026-08-02T10:15:00Z`. Send it with a timezone; one without is read as UTC. Since v1.6.0 a value before 2025-01-01 or more than a day in the future is a 422 |
| `finnish_self_assessment` | enum | `A1`, `A2`, `B1`, `B2`, `C1_plus` — defines the cohort `/analytics/comparison` ranks against, which is why it is required. Dropping or renaming it needs a coordinated release. |

**Research metadata — optional. Omitted or sent empty stores null; never a 422:**

| Field | Type | Values |
| --- | --- | --- |
| `gender` | enum | `woman`, `man`, `other`, `prefer_not_to_answer` |
| `age_group` | enum | `age_18_28`, `age_29_39`, `age_40_50`, `age_51_61`, `age_62_plus` |
| `native_languages` | array of strings, or string | Free text (e.g. `Vietnamese`); newline-separated also accepted. At most 20 entries of 256 characters each |
| `other_languages` | array of strings, or string | Free text; may be empty. At most 20 entries of 256 characters each |
| `moved_to_finland` | int or string | A 4-digit year ≥ 2015, or `before_2015`. No longer collected by the app since 2.0.0; historical rows keep their values |
| `finnish_learning_duration` | enum | **Deprecated**, do not send. `months_0_3` … `years_10_plus`. Not collected since app 2.0.0; still stored if an older app sends it |
| `background_form_completed` | bool | |
| `background_form_timestamp` | ISO 8601 datetime | |
| `app_version` | string | Recorded for analytics; please send it. At most 32 characters, as on `POST /events` |

**Unknown fields are ignored, not rejected** — a newer app can start sending a question
before the server knows it. (They are not stored yet; promoting them to columns is a
server release.) Values that ARE provided are still validated: a wrong enum value is
still a 422 — the tiering forgives absence, not garbage, and so is free text past the
limits above. There is deliberately no
server-side defaulting (a fabricated `A1` would corrupt the cohort for everyone else).

`native_languages` and `other_languages` accept an array or a single string. In a form,
repeat the field once per language instead of sending an array.

**Both are stored as a JSON array of strings, and free text is fine.** One value
(`"English and a little Swedish"`) is stored as a one-element array; a newline-separated
value is split into several (before v1.6.0 it was stored as one); empty or omitted stores
**null**, not `[]`. So a client that
switches these fields from checkboxes to a free-text box needs no server change — the
column simply starts holding sentences instead of enum-ish words. Nothing on the server
parses their contents; whoever analyses the column later should expect free text.

Returns **201** with the user's token, `{"token": "..."}`: store it, then
[confirm it](#user-tokens). Before v1.7.0 the body was empty. Sending the same `guid` twice returns **409**
`GUID_ALREADY_REGISTERED` — onboard once and persist a local flag.

**A 409 from this endpoint means the guid is taken and nothing else.** `users` has exactly
one uniqueness constraint (`guid`), and every other rule on the table is rejected as 422
before SQL sees it, so minting a fresh guid and retrying is always the correct response.
Servers **older than v1.3.0** send the generic `DATABASE_CONSTRAINT_ERROR` here; treat
either type the same way.

On servers **older than v1.2.0** all metadata fields are required — an app that has
stopped collecting them cannot onboard new users there. Feature-detect via `/status`.

## `POST /speech/assess`

The main endpoint: uploads a recording, returns scores and the transcript.

`multipart/form-data`:

| Field | Type | Notes |
| --- | --- | --- |
| `guid` | UUID | Must be an onboarded user |
| `task_id` | int | **1–6**, see the task table below |
| `file` | file | WAV, `Content-Type: audio/wav` (or `application/octet-stream`), filename ending `.wav` |
| `description` | string, optional | ≤ 512 characters |

Audio requirements — validated server-side, so enforce them client-side to avoid a
wasted upload: **WAV (PCM)**, **3–90 seconds**, **≤ 10 MB**, and **not completely
silent** (both since v1.4.0, see Errors below). The model works from
16 kHz mono; anything else is resampled, so recording 16 kHz mono directly keeps
uploads small (~1.9 MB per minute). Only the first 120 s of audio would ever be
considered by the model, which the 90 s limit already stays under.

### Task IDs

| `task_id` | Task | Length |
| --- | --- | --- |
| 1 | Reaction: a friend asks to borrow 100 euros | 30 s |
| 2 | Reaction: voice message explaining why you cannot come | 30 s |
| 3 | Monologue: what you normally do at home | 1 min |
| 4 | Monologue: which languages you use and where | 1 min |
| 5 | Picture: shopping habits | ~1 min |
| 6 | Monologue: an important place (**experimental**) | 1 min |

The task ID selects the task embedding the model scores against, so **sending the wrong
one silently produces a plausible but wrong score** — there is no error. Make sure the
ID travels with the recording through your UI code. IDs outside 1–6 are rejected with
400 `BAD_REQUEST`.

Task 6 is not one of the DTA test tasks. The model did learn the same task, with the same
five questions, but from DigiTala learners rather than DTA learners, so treat its scores as
experimental. The response has the same shape as for tasks 1–5.

### Response (200)

```json
{
  "assessment_id": 42,
  "task_id": 4,
  "scores": {
    "proficiency": 2.41,
    "fluency": 2.26,
    "pronunciation": 2.32,
    "range": 1.35,
    "accuracy": 1.73
  },
  "transcript": "minä asun helsingissä ja opiskelen suomea",
  "cefr_label": "A2",
  "cefr_label_fine": "A2",
  "dimension_labels": {
    "fluency":       {"label": "A2", "label_fine": "A2"},
    "pronunciation": {"label": "A2", "label_fine": "A2"},
    "range":         {"label": "A1", "label_fine": "A1"},
    "accuracy":      {"label": "A1", "label_fine": "A1"}
  },
  "clipped": false,
  "content": {
    "relevance": "on_topic",
    "confidence": 0.97,
    "reason": null,
    "judge": "dta-relevance-v3"
  }
}
```

Keep `assessment_id` — feedback references it.

**`task_id` (added v1.2.0) is the id that was actually scored — assert it equals what
you sent** and fail loudly on a mismatch. A mis-wired task otherwise produces a
plausible wrong score that no one can detect later, in the app or in the database.

### Working with the scores

Scores are numbers on a **CEFR 0–6 scale** — not marks out of 5:

| 0 | 1 | 2 | 3 | 4 | 5 | 6 |
| --- | --- | --- | --- | --- | --- | --- |
| below A1 | A1 | A2 | B1 | B2 | C1 | C2 |

Four facts that affect how you use them:

1. **`clipped: true` means the number is a boundary, not a measurement.** The model
   cannot resolve above **3.5** or below about **1.14**; when the raw prediction falls
   outside that range `proficiency` is pinned to the edge. Handle this case explicitly —
   a strong speaker scored 3.5 every time has not been measured at 3.5. Both edges land
   inside the label set (3.5 is `B1`, 1.14 is `A1`), so the label alone will not tell you
   this happened.
2. **Only `proficiency` is calibrated.** `fluency`, `pronunciation`, `range` and
   `accuracy` are raw model outputs on the same scale: indicative, not mutually
   consistent, and they do not average to `proficiency`.
3. `cefr_label` (`"A2"`) and `cefr_label_fine` (`"A2+"`) are precomputed from
   `proficiency`; since v1.2.0 `dimension_labels` carries the same two labels for each
   analytic dimension, so a five-row results screen derives nothing locally.
4. **Every verdict returns the real measured scores, including `off_topic`** (v1.3.0
   reverted the zeroing that v1.2.0 introduced). `content.relevance` decides what you
   *show*; it no longer changes what you *receive*.

### Exactly how the labels are derived

**There are four labels. That is the entire set:**

| Label | Score range |
| --- | --- |
| `A1` | `[0, 1.55)` |
| `A2` | `[1.55, 2.40)` |
| `A2+` | `[2.40, 2.75)` |
| `B1` | `[2.75, …)` |

`cefr_label` is the same rule without the plus level: `A1` `[0,1.55)`, `A2`
`[1.55,2.75)`, `B1` `[2.75,…)`. `dimension_labels` uses the identical banding on each raw
dimension score.

Three consequences, all of them things a client has got wrong before:

- **Read the label, do not derive it.** `cefr_label` / `cefr_label_fine` are computed on
  the server, and the boundaries are expected to move as the study collects more data —
  they changed on 2026-08-11 from round numbers to the values above. A client that reads
  the label follows those revisions with no release; a client that recomputes them from
  the number silently disagrees with the server the day they change.
- **The rule floors into a band. It does not round to the nearest one.** `2.39` is `"A2"`,
  not `"A2+"`.
- **`<A1`, `A1+`, `B1+` and anything above `B1` are never sent.** You do not need to fold
  or cap anything — a raw dimension score of 5.0 already arrives as `"B1"`, and a
  proficiency of 0.0 arrives as `"A1"`.
- **Boundaries are inclusive at the bottom**: 1.55 is A2, 2.40 is A2+, 2.75 is B1.

The scores themselves are unchanged calibrated model output on the 0–6 scale; only the
labels are banded this way.

> [!NOTE]
> **This banding belongs to this model version, not to CEFR.** The model does not resolve
> A1+ or B1+ reliably, and the app does not report anything below A1, so production shows
> four bands. When a future model earns the finer scale, this table changes and the client
> changes with it in the same release — so read the labels from the server rather than
> hard-coding these four anywhere you cannot easily update.

### `content` — did the answer address the task? (added v1.2.0)

The scorer rates **how** someone speaks, not **what** they said, so a fluent answer to
the wrong question scores well. `content` is a separate check that reads the task prompt
and the transcript and returns one of three verdicts.

| `relevance` | Scores you receive | What to show |
| --- | --- | --- |
| `on_topic` | the real scores | The result, normally. |
| `partial` | the real scores | The result, **plus a short prompt** to answer the question asked next time. |
| `off_topic` | the real scores | Your choice: the result with a notice above it, or no grading. |

`reason` is a short English string, fixed per verdict rather than generated — **localise
from `relevance`, not from `reason`**. `judge` identifies the prompt version behind the
verdict (`dta-relevance-v3` from v1.3.0; the string changes whenever the prompt does, so
do not parse it, just log it).

`confidence` (0–1) is the probability behind whichever verdict was given, and it means a
slightly different thing for each — **which is why you should branch on `relevance` and
not on this number**:

| `relevance` | `confidence` is |
| --- | --- |
| `on_topic` | how sure the judge is the answer addresses the task |
| `off_topic` | how sure it is the answer does not |
| `partial` | how much of its belief was **not** on "addresses the task" — neither bar was cleared |

**The verdict never changes the scores** (v1.3.0). Every response carries the real
measured numbers whatever the judge said:

```json
{
  "scores": {"proficiency": 2.1, "fluency": 2.2, "pronunciation": 2.4,
             "range": 1.9, "accuracy": 5.6},
  "transcript": "yma tasan yma desi yma tasan yma desi",
  "cefr_label": "A2", "cefr_label_fine": "A2",
  "dimension_labels": {"fluency": {"label": "A2", "label_fine": "A2"}, "…": "…"},
  "clipped": false,
  "content": {"relevance": "off_topic", "confidence": 0.64,
              "reason": "The answer does not address the task that was asked.",
              "judge": "dta-relevance-v3"}
}
```

> [!IMPORTANT]
> **v1.2.0 zeroed these five scores. v1.3.0 does not.** If you wrote client code that
> treats `0.0` as "withheld", delete it — a `0.0` now means the model actually scored the
> recording that low. The change was made because the judge was measured tracking answer
> length and ASR quality rather than topic (the same on-topic content scores p(bad)=0.59
> at three words and 0.02 at twenty), so the zeroing landed hardest on A1 learners *and*
> destroyed the evidence needed to notice. With the real scores kept, a wrongly flagged
> recording can be found later by comparing the score against the flag.

Four rules, all load-bearing:

1. **`content` may be `null` or absent — that means "not checked", never "off topic".**
   The check fails open (older server, judge disabled, judge errored).
2. **`off_topic` is not reliable enough to be a verdict on a learner.** It is measured to
   misfire on short, heavily accented or ASR-mangled answers that were genuine attempts —
   which is exactly what an A1 learner produces. Word it as "we could not tell — try
   again", never as failure, and never suppress the score in a way the learner cannot get
   past.
3. **Both verdicts already clear a bar server-side, and `off_topic`'s is deliberately
   high.** `off_topic` needs p(bad) ≥ 0.70; anything the judge is less sure of comes back
   as `partial` instead. Measured on real recordings, that bar sits 0.26 clear of the
   worst genuine answer, so `off_topic` should be rare and mostly means silence or an
   answer given in another language. Do not add a threshold of your own on `confidence`;
   branch on `relevance` alone.
4. **A recording with no recognisable speech also returns `off_topic`**, with `reason`
   naming the no-speech case. That is the most common way a learner will meet this — 11
   of the first 14 production recordings were silence that the ASR hallucinated words for.
   Since v1.4.0 a file that is *completely* silent (every sample at zero, e.g. a muted
   microphone) never gets this far: it is rejected with `400 BAD_REQUEST` before scoring
   (see Errors below). Room noise without speech still comes back `off_topic`.

On `partial` specifically: a short, plain prompt — *"Remember to answer the question in
the task"* — is the right register. Measured on the production GPU, an A1-level answer
that is halting and barely grammatical but genuinely on topic comes back `partial`
rather than `on_topic`, so the weakest learners will see this message most often. It
must read as a tip for next time, never as a verdict on their Finnish.

What it does **not** do: separate two tasks in the same everyday domain. A shopping
answer given to the "what do you do at home" task is measured to pass as on-topic. It
reliably catches a different subject, silence, and answers spoken in another language
(ASR is pinned to Finnish, so English comes through as word salad).

The judge has been smoke-tested, not validated against labelled Finnish data. Treat
`off_topic` as good enough to prompt a retry, not as a verdict to argue with a learner
about; the plan is to label a sample of real `content_relevance` values and measure
before it is trusted further. If real users hit it on valid answers, the threshold and
the whole check are environment flips on the server — no release needed.

### How long it takes

Measured on the production GPU, end to end including upload on a fast network:

| Recording | Response |
| --- | --- |
| 5 s | 1.7 s |
| 15 s | 2.4 s |
| 30 s | 3.6 s |
| 60 s | 6.0 s |
| 90 s | 8.3 s |

About 1 s fixed plus 1 s per 12 s of audio, plus the user's own upload time on mobile
data. Show a progress indicator; do not block the UI.

**Add ~0.7 s from v1.2.0** for the `content` check above, at every length — measured on
the production GPU. It runs after scoring, so the numbers were already computed when it
is spent.

**The shared timeout number, owned by both sides: the server gives up on the scorer at
60 s** (`ASA_TIMEOUT`, production default) and returns a retryable 503. The client must
wait longer than that — 90 s is right — or the user sees a transport error instead of
the 503 they could act on. If this number ever changes it changes here first.

### Errors

| Status | `type` | Meaning and what to do |
| --- | --- | --- |
| 404 | `USER_NOT_FOUND` | Not onboarded, or (before v1.6.0 onboarding) onboarded without consent — send the user through onboarding |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | Wrong `Content-Type` on the file part |
| 400 | `BAD_REQUEST` | Not a `.wav` filename, corrupt or unreadable WAV, unmapped `task_id`, or (v1.4.0) a completely silent recording, message `"Audio file is silent."` — often a muted or blocked microphone, so check mic permission before asking for a retry |
| 400 | `AUDIO_TOO_SHORT` | Under 3 s (v1.4.0). `detail` carries `duration_seconds` and `min_duration_seconds` — often a recording stopped by accident; ask the learner to record again |
| 413 | `FILE_TOO_LARGE` | Over 10 MB. `detail` carries `size_bytes` and `max_size_bytes` — a short recording landing here means the client wrote the WAV at the wrong rate or depth |
| 413 | `AUDIO_TOO_LONG` | Over 90 s (v1.2.0; was `FILE_TOO_LARGE` before). `detail` carries `duration_seconds` and `max_duration_seconds` — arriving here at all means client and server disagree about the recording's length |
| 503 | `SCORING_UNAVAILABLE` | See below — `detail.reason` says which case you are in |
| 429 | `RATE_LIMITED` | Too many recordings; wait `Retry-After` seconds. See [Rate limits](#rate-limits) |

A rejected recording is not kept on the server (since v1.6.0). After any error, including
a 503, retry by sending the recording again.

**503 carries a `reason` since v1.2.0**, plus a `Retry-After` header when a retry makes
sense:

| `detail.reason` | Means | `Retry-After` | Client behaviour |
| --- | --- | --- | --- |
| `starting_up` | Scorer answering but its model is still loading (~30 s after a restart) | 30 | Auto-retry once after a few seconds |
| `busy` | Scoring call timed out — scorer alive but overloaded | 60 | Retry with a longer wait |
| `unreachable` | Scorer down; retrying will not help | absent | Friendly failure, no auto-retry |

On older servers `reason` is absent — treat that as `starting_up` (the old advice).

## `POST /feedback`

| Field | Type | Notes |
| --- | --- | --- |
| `guid` | UUID | |
| `feedback_classification` | enum | `self_assessment`, `result_accuracy`, `result_understanding`, `comparison_ui`, `overall_experience` |
| `reaction_value` | int | **1–5** (emoji sentiment — do not confuse with the 0–6 CEFR scale) |
| `assessment_id` | int | **Required** for `self_assessment`, `result_accuracy`, `result_understanding`; **must be omitted or null**, not 0, for `comparison_ui` and `overall_experience` |
| `comment` | string, optional | ≤ 500 characters |

Returns **201**. The pairing rule is deliberate, stable, and **enforced in both
directions since v1.2.0**: omitting the id for an assessment type, or sending it for an
app-scoped type, both return 422 with a message naming the rule. (Before v1.2.0 the
second direction was unenforced: a stray id either tripped a 409 foreign-key error or
was silently stored as a link to an unrelated assessment.) Rows for `comparison_ui` /
`overall_experience` carry the `guid`, so they are attributable and queryable per user
without an assessment link.

**Since v1.6.0 feedback makes the same checks as the other endpoints.** An unknown or
not-consented guid is 404 `USER_NOT_FOUND`. An `assessment_id` that does not exist, or
belongs to another user, is 404 `ASSESSMENT_NOT_FOUND`; only the `assessment_id` returned
by this user's own `/speech/assess` can be rated. (Before v1.6.0 an unknown guid or id was
a 409 `DATABASE_CONSTRAINT_ERROR`.)

> [!IMPORTANT]
> **Posting the same answer again updates it — it does not add a row (v1.3.0).** One
> learner answering one question about one recording is one row, however many times they
> change their mind. Send each answer as it is given; the rating when the emoji is tapped
> and the comment when the box is left is exactly the intended usage, and the last post
> wins.
>
> The key is `(guid, assessment_id, feedback_classification)`, so the three
> assessment-scoped types are deduplicated independently and the same question about a
> different recording stays separate. `comparison_ui` and `overall_experience` carry no
> `assessment_id` and are **not** deduplicated — they are sent once, on a button.
>
> `comment` is overwritten every time, **including back to empty**: the server takes each
> post as the whole answer, not as a patch. If you send a rating without the comment the
> learner already typed, you erase it.
>
> Servers **older than v1.3.0** insert a new row per post; there, the newest row per key
> is the answer and every earlier one is a keystroke.

**Naming note for anyone analysing the data:** `self_assessment` does NOT mean the user
assessing their own CEFR level. The question shown under that classification is *"How
did you find this task?"* on a five-emoji scale — a task reaction. The wire value is
kept for compatibility with shipped clients; treat the name as historical.

## `POST /analytics/comparison`

Where the user stands against others at the same self-reported CEFR level.

| Field | Type | Notes |
| --- | --- | --- |
| `guid` | UUID | |
| `days` | int, optional | Window: `14`, `30`, `90`, `180`, `365`, `730`, `1460`. Omit (or send null) for all-time |

> [!NOTE]
> `days` requires **v1.2.0 or newer**. On v1.1.2 and earlier every value was rejected
> with 422 — form fields arrive as strings and the window enum did not coerce them — so
> all-time (omitting the field) was the only reachable option. On an older server, omit
> `days`; feature-detect via `/status` `version`.

Success (**200**):

```json
{
  "cefr_level": "A2", "cohort_size": 120,
  "percentile": 0.72, "rank": 34,
  "display": { "top_percent": 50, "top_rank": 50 }
}
```

### Display `display`, and only `display` (v1.3.0)

**`percentile` and `rank` are raw research values. Do not put them on screen.** They are
in the payload for analysis and debugging, and they are deliberately finer than anything
a learner should see.

`display` holds the buckets the server has decided are safe to show:

| Field | Meaning |
| --- | --- |
| `top_percent` | Render as "top N %". One of `1`, `5`, `10`, `25`, `50`, or `null` |
| `top_rank` | One of `1` to `10`, `25`, `50`, `100`, or `null`. `1` to `10` are the learner's exact place: render as "#N". `25`, `50` and `100` are buckets: render as "top N" |

**`null` means show nothing** — no position, no placeholder, no "unranked". The learner
still sees their score and CEFR band, which is the information that matters. Both fields
are `null` for anyone in the bottom half of their cohort, and `top_rank` alone is `null`
past #100, where a rank number stops carrying meaning.

**Exact places 1–10 are new in v1.6.0.** Before that, `top_rank` was one of `1`, `2`, `3`,
`5`, `10`, ..., and `5` and `10` were rounded-up buckets: a learner in 4th place got `5`.
Render `4` to `10` as "#N" only against a v1.6.0 or later server (`/status` `version`).
Against an older one, render anything above 3 as "top N".

The server owns these ladders for the same reason it owns the CEFR label: they will be
revised as cohorts grow, and a revision has to reach every installed app without a client
release. **Do not derive a position from `rank` or `percentile` in the client** — if you
find yourself writing a threshold, that logic belongs on the server.

Buckets always round *away* from the learner, so every rendered claim is true: a learner
who is really at 3.4 % is shown "top 5 %", and #46 is shown as "top 50". Nothing is ever
rounded in the flattering direction.

Both fields can be non-null at once; pick whichever suits the screen, or show both. They
are derived from the same rank, so they cannot contradict each other.

> [!NOTE]
> `display` requires **v1.3.0 or newer**. On older servers the field is absent — treat a
> missing `display` as "show no position" rather than falling back to `percentile`.

Ties are resolved by **competition rank**: learners with equal averages share the better
rank (1, 2, 2, 4). Before v1.3.0 ties were split by GUID order, so one of two identical
learners was permanently ranked above the other by an accident of their identifier.

**Also 200: the "not available yet" states.** These are normal, not errors, and the app
must render them — early in a study *most* users will see them. Detect them by the
presence of a `status` field:

| `status` | Meaning |
| --- | --- |
| `USER_ASSESSMENT_DATA_INSUFFICIENT` | User needs more scored assessments (includes `required_assessments`, `current_assessments`) |
| `COHORT_SIZE_TOO_SMALL` | Too few comparable users to report without identifying them (includes `cohort_size`) |
| `RANK_UNAVAILABLE` | Rank could not be determined |

Each carries a human-readable `message`. Show your own copy rather than the raw
message, but the shape tells you which case you are in.

**The commitment (v1.2.0, and true of every earlier release): `status` is ALWAYS
present on the unavailable shapes and NEVER present on a successful comparison.**
Branch on that — not on sentinel values like a negative `percentile`, which would break
silently if a field were renamed. All four response models are published in the OpenAPI
schema since v1.2.0.

## `PATCH /users/level` (added v1.3.0)

The Advance / Revert buttons on the profile screen: which level the learner wants to work
at from now on.

| Field | Type | Notes |
| --- | --- | --- |
| `guid` | UUID | |
| `cefr_level` | enum | `A1`, `A2`, `B1`, `B2`, `C1_plus` — the **target**, never a direction |

Returns **200** `{"guid": "...", "cefr_level": "A2"}` — the level as stored. **404**
`USER_NOT_FOUND` if the guid was never onboarded or has been deleted.

- **Its own path, deliberately.** `DELETE /users` erases the account. Keep the two URLs as
  separate constants; do not build this one by appending to that one.
- **Send a target, not a step.** A retried or duplicated request lands the learner in the
  same place instead of moving them twice, which is what makes retrying safe.
- **The onboarding self-assessment is never changed by this.** `users.cefr_level` keeps
  what the learner said at sign-up — it is the only evidence of how well people judge
  their own Finnish, and this endpoint is not allowed to overwrite it.
- **Cohort ranking follows this value** from the next `/analytics/comparison` onwards, so
  a learner who moves to B1 is ranked against B1. Moving between cohorts also changes
  other learners' percentiles, since the cohort is the denominator.
- **Every change is recorded server-side** (`user_cefr_history`), including the starting
  level. The client-side gating on Advance is not something the server relies on.

No key or extra credential: the guid is the scope, as on every other app endpoint.

## User tokens

Added in v1.7.0. The token proves that a request comes from the user's own app. Treat it like a
password: never show or log it.

| Request | Send | Returns |
| --- | --- | --- |
| `POST /users/token` | `guid` | **201** `{"token": "..."}`. **404** `USER_NOT_FOUND`. **409** `TOKEN_ALREADY_CONFIRMED` |
| `POST /users/token/confirm` | `guid`, and the header `Authorization: Bearer <token>` | **204**, also when repeated. **403** `INVALID_TOKEN` |

At every launch, for an onboarded user:

1. **No token stored?** Call `POST /users/token` and store the reply. This covers users from
   before v1.7.0.
2. **Token not confirmed yet?** Call `POST /users/token/confirm`, and remember when it succeeds.
   On a 403, forget the token and start again from step 1.

Store the token *before* confirming it. An unconfirmed token can be replaced, so a lost reply
costs nothing. A confirmed one cannot: a user who loses it (409 in step 1) has to ask a
maintainer to delete their data.

## User deletion

`DELETE /users` erases the user: the database rows and the stored audio recordings,
recordings first, so a failure leaves the user row in place and the outstanding deletion
stays visible and retryable.

| Field | Type | Notes |
| --- | --- | --- |
| `guid` | UUID | in the JSON body (yes, a body on DELETE — `UnityWebRequest.Delete` sends none, so build the request by hand) |
| `Authorization` | header | `Bearer <token>`, the user's [token](#user-tokens). It need not be confirmed |

| Status | Meaning | What to tell the user |
| --- | --- | --- |
| **204** | The data is gone. Not "accepted" — gone. Also returned when the user was already deleted, so a retry is safe | "Your data has been deleted." |
| **403** | The token did not match | Nothing the user can fix — see below |
| **500** | The erase itself failed; logged and recorded for a maintainer | "Removal from our servers is underway." |

> [!WARNING]
> **Treat 403 as terminal, and loud.** It is the one failure that cannot be retried into
> success: the token is wrong, so every retry returns 403 forever. If the client wipes local
> data, tells the learner "request received", and queues a silent retry, then the learner
> believes they were forgotten, the guid that could find their rows is gone from the
> device, and the server still holds everything. That is a data-protection failure with no
> alarm on it. Fail visibly on 403 instead of queueing.

If the request may have to be retried after local data is wiped, keep the token together with
the guid until the server answers 204.

**Apps from before v1.7.0** send `X-Delete-Key` with a key that ships in the APK, where anyone
can extract it. It still works, but only for users without a confirmed token.

**A deleted guid can be re-onboarded** — the guid is not burned. Generating a fresh guid
instead is equally fine (that person then appears twice in the data over time, which the
study accepts). A "start over" flow on 404 `USER_NOT_FOUND` needs no server support.

There is **no export endpoint and no "was this guid deleted?" endpoint**, by design.
`POST /request/user`, which carried an `export` type and answered 501, was removed in
v1.3.0.

## Practical notes for Unity / C#

- For JSON, use `UnityWebRequest.Post(url, json, "application/json")`. `PATCH` and `DELETE`
  have no such helper: build a `UnityWebRequest(url, method)` with an `UploadHandlerRaw`
  holding the UTF-8 bytes, a `DownloadHandlerBuffer`, and the `Content-Type` header.
- `JsonUtility` cannot write `null`: it turns a null string into `""` and has no nullable
  numbers, so an unset `assessment_id` becomes 0, which is a 422. Use Newtonsoft Json.NET
  (`com.unity.nuget.newtonsoft-json`) for these bodies.
- For the recording, use `UnityWebRequest.Post` with a `List<IMultipartFormSection>` and
  `MultipartFormFileSection(name, bytes, fileName, "audio/wav")`. Do **not** set
  `Content-Type` manually there — the boundary must match.
- Send timestamps as ISO 8601 with `Z`.
- Set `UnityWebRequest.timeout = 60` or more for `/speech/assess`; the default is often
  too short for a 90 s recording on mobile data.
- Microphone capture: record 16 kHz mono and write a plain PCM WAV header. Unity's
  `AudioClip` is float data — convert to 16-bit PCM before writing, or the server
  rejects it as an invalid WAV.
- Persist the `guid` and the token in `PlayerPrefs` on first run and never regenerate the
  `guid`. If you use platform secure storage for the token instead, check what a restored
  backup does: the guid may come back on a new device without the token.

## Testing against a server

Develop against **staging**, not production: it runs the same API on CPU, so scoring
takes 30–60 s per request instead of 2–8 s — fine for wiring up your integration, and it
keeps test rows out of production. Point the app at production only for timing-sensitive
checks, and use a dedicated test GUID so the rows can be removed afterwards.

Server hostnames are not published in this repository — ask the maintainers for the
staging and production URLs.

A quick end-to-end check from a terminal:

```bash
GUID=$(uuidgen); NOW=$(date -u +%Y-%m-%dT%H:%M:%SZ); BASE=https://<domain>/api/v1

curl -X POST $BASE/onboarding --json @- <<EOF
{
  "guid": "$GUID", "app_version": "dev", "gender": "prefer_not_to_answer",
  "age_group": "age_29_39", "native_languages": ["English"], "other_languages": null,
  "moved_to_finland": 2020, "finnish_self_assessment": "A2",
  "background_form_completed": true, "background_form_timestamp": "$NOW",
  "consent_accepted": true, "consent_timestamp": "$NOW"
}
EOF

curl -X POST $BASE/speech/assess \
  -F "file=@recording.wav;type=audio/wav" -F "guid=$GUID" -F "task_id=2"
```
