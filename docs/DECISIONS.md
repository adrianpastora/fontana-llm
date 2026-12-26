English | [Español](DECISIONS.es.md)

# Decision models

> TypeSafe System One compatible decision endpoint behind the same quota,
> fallback and analytics pipeline as the rest of Fontana. See
> [docs/API.md § Decisions](API.md#decisions-typesafev1) for the HTTP
> reference and [docs/API.md § Admin — decisions](API.md#admin--decisions-apidecisions)
> for the panel API. This page covers the conceptual model, provider
> trade-offs and operational guidance.

## What it is

A **decision model** does not write text. It answers closed questions
(does this offer qualify? which of these options? what score from 1 to 10?)
with numbers between 0 and 1. The TypeSafe System One API
(`POST /v1/systemone`) is the reference wire format: you send a `state`
(string, object or array) and a set of `questions`, and you get back one
answer per question with its probabilities.

Fontana serves that same wire format and adds three things on top:

1. **Several providers behind one endpoint**, with per-user keys, quotas,
   quarantine and fallback, like chat and embeddings.
2. **A chain of models.** The first model is the *principal*; the rest are
   *backups* that can answer when the principal has no quota or fails.
3. **Equivalence maps.** Every model has its own scale, so a backup's number
   is only used after Fontana has measured, per question, what it means on the
   principal's scale and you have approved it.

Decisions have their own quota counters (`kind = 'decision'`), so decision
traffic through OpenRouter does not spend the 50 daily requests of the chat
`:free` models, and a quarantine on one kind does not stop the other.

### Pointing the TypeSafe SDK at Fontana

The compatible API lives under the `/typesafe` prefix, because
`GET /v1/models` is already taken by the OpenAI format. Change only the base
URL of the SDK and use a Fontana client key (`fai_...`, the same as for
`/v1/*`) instead of a TypeSafe key:

```
base_url = https://<freeai>/typesafe
api_key  = fai_xxxxxxxxxxxx
```

The SDK then calls `POST https://<freeai>/typesafe/v1/systemone` and
`GET https://<freeai>/typesafe/v1/models`. Raw example:

```bash
curl -s https://<freeai>/typesafe/v1/systemone \
  -H "Authorization: Bearer fai_xxxxxxxxxxxx" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "freeai",
    "state": "Offer: 40% off a pair of running shoes",
    "questions": {
      "interest": {"type": "noul", "instructions": "Is this offer attractive?"}
    }
  }'
```

The `model` field picks the principal for that request:

| `model` | Principal |
|---|---|
| empty, `freeai`, `freeai-decide` | The first model of the chain you configured in the panel (or the automatic default, see [The chain](#the-chain)). |
| `jev-latest` | The first `jev-*` model in your chain, or `jev-1.14` if there is none. |
| A canonical id (`jev-1.14`, `clef-flash`, `d1.2`...) | That model, through the **free** routes you have a key for. A model with no free route in the catalog (for example `jev-1.14`) may use any route you have a key for. The paid OpenRouter route of a model that also has a free one is never used from this form. |
| An OpenRouter route id (`typesafe/jev-1.14`, `cloudflare/clef-flash`, `liquid/d1.2`, `inception/mercury-decide`) | The same as its canonical id (`jev-1.14`, `clef-flash`, `d1.2`, `mercury-decide`): free routes first, nothing pinned. `cloudflare/clef-flash` goes to the free Cloudflare route when you have its key. |
| `openrouter/<route id>` (`openrouter/cloudflare/clef-flash`) | That model, pinned to the (paid) OpenRouter route. This is the explicit way to choose OpenRouter from `model`. |
| `<provider>/<model>` (`cloudflare/clef`, `liquid/d1.3`) | That model, pinned to that direct provider. |

Anything else is a `400 unknown model: ...`.

Supported question types are `noul` (one probability), `choice` (one
probability per option) and `score` (one probability per level, 1 to 10
levels). Any other type (for example `box`) is passed through to the
principal untouched, and the request is then **not normalizable**: it never
goes to a backup and is never converted. Requests with `assets` are also not
normalizable.

## Supported providers

| Provider | Models (canonical id) | Free tier | Paid? | Question limit | Extra field |
|---|---|---|---|---|---|
| `cloudflare` | `clef-flash`, `clef` | 10,000 Neurons/day, no card, shared across models, reset 00:00 UTC | free | 64 | `account_id` |
| `liquid` | `d1.2`, `d1.3`, `d1.3-ultra` | $2 of credit once at sign-up | catalog marks it free (see note) | 128 | none |
| `perplexity` | `pplx-decider-flash-v1.3`, `pplx-decider-v1.3` | none (about $0.02 per million tokens) | paid | none verified | none |
| `typesafe` | `jev-1.14` | none ($0.042 per million input tokens, prepaid) | paid | none verified | none |
| `openrouter` | `typesafe/jev-1.14`, `cloudflare/clef-flash`, `liquid/d1.2`, `inception/mercury-decide`, `nemotron-3.5-decision-8b` (route `nvidia/nemotron-3.5-decision-8b:free`) | Nemotron 3.5 Decision only (OpenRouter free-model limits) | paid routes, except Nemotron | none verified | none (uses your OpenRouter key) |

Notes:

- The catalog declares `images=False` for every decision model, and routes
  that do not support images are skipped for a request with `assets`. Today
  that means such a request is skipped by every route and ends in a 503 whose
  `attempts` say "the model does not accept images".
- Liquid: the catalog does not model the $2 credit as a balance. Fontana treats
  Liquid routes as free (so they can enter automatic choices and shadow
  sampling) and has no way to know when the credit is gone: when it is, calls
  fail like any other provider error and the route goes to quarantine. The
  panel shows the credit only as a note.
- OpenRouter decision routes share your existing OpenRouter key and card
  (`kinds = chat + decision`). They are paid, except
  `nvidia/nemotron-3.5-decision-8b:free`.
- `nemotron-3.5-decision-8b` (NVIDIA, served by NVIDIA, 131,072 tokens of
  context, text only) is free through OpenRouter, but NVIDIA logs what you
  send to that free endpoint. Its route carries a data-use notice (see
  [Data-use notices](#data-use-notices)), so it is **never chosen
  automatically**: you use it only by putting it in your chain or naming it
  in a request's `model`.
- `inception/mercury-decide` is the only model that has OpenRouter as its only
  route.

A model is the underlying model with its version, not the route.
`jev-1.14` through TypeSafe and `typesafe/jev-1.14` through OpenRouter are
**the same model**: they replace each other with no equivalence map and no
approval, and in the answer only `freeai.provider` changes. Changing the
version (`jev-1.13` to `jev-1.14`) *is* a different model.

### Getting each key

All of them are added in the panel under **Providers > DECISION > PROVIDERS** (the
cards open a guided wizard). The wizard saves the key and makes one real,
minimal `noul` call to prove it works (`POST /api/decisions/providers/{name}/test`),
reporting for example "key is valid, model clef-flash answers".

**Cloudflare Workers AI (free, no card)**
1. Sign up at <https://dash.cloudflare.com/sign-up>.
2. Open **Workers AI** and copy your **Account ID** (it is also in the
   dashboard URL).
3. At <https://dash.cloudflare.com/profile/api-tokens> choose **Create Token**
   and use the **Workers AI** template.
4. Paste the token and the Account ID in the wizard. The Account ID is stored
   encrypted next to the key (`user_providers.extra_encrypted`).

Cloudflare counts in Neurons, not requests: 10,000 per day, shared between
models, with the day cut at 00:00 UTC. Fontana estimates the cost from the
input size (`clef-flash` 3,455 Neurons per million input tokens, `clef`
21,818) and reserves it atomically before the call, then adjusts to the real
usage. A request that would go over the budget skips Cloudflare and tries the
next candidate.

**Liquid AI ($2 credit once)**
1. Sign up at <https://www.liquid.ai/>.
2. Create an API key in the keys section of the console.
3. Paste it in the wizard.

**Perplexity (paid)**
1. Go to <https://www.perplexity.ai/account/api> and add balance.
2. Create an API key.
3. Paste it in the wizard.

**TypeSafe (paid, prepaid)**
1. Create an account at <https://typesafe.ai/> and top up the balance.
2. Create an API key.
3. Paste it in the wizard.

**OpenRouter** needs nothing new if you already added your OpenRouter key for
chat: the decision card says "usa la clave de OpenRouter que ya tienes".

Adapter notes (what each one sends): TypeSafe and OpenRouter
(`/api/v1/systemone`) get the body as-is, minus `freeai`. Liquid renames
`assets` to `images`. Perplexity posts to `/v1/decisions`. Cloudflare posts to
`/client/v4/accounts/{account_id}/ai/run/@cf/cloudflare/{model}` and unwraps
the `result` envelope (`account_id` must be 32 lowercase hex characters; anything else fails as an
auth error before any request). Liquid's and Perplexity's host and response shape and
Cloudflare's `result` envelope are marked as assumptions in the adapter source
(the specification gave no path for them): run
`scripts/check_decision_providers.py` with a real key before trusting them
(see [OPERATIONS.md](OPERATIONS.md#decision-models)).

## The chain

The chain is an ordered list of canonical models, stored per user in
`decision_settings.chain`. The first is the principal, the others are backups.
Each entry may restrict its routes with `providers` (for example only
`["cloudflare"]`).

Edit it in **Providers > DECISION > CHAIN** or with `PUT /api/decisions/settings`.
Fontana validates that every model is known, that no model is repeated and that
each has at least one route with a key you configured.

**Automatic default.** If you never configured a chain, Fontana uses a
single-model chain: the first model in the catalog order for which you have a
keyed **free** route with no data-use notice. A paid-only model, or one whose
only keyed free routes carry a data-use notice (such as
`nemotron-3.5-decision-8b`), is never chosen automatically.

**Which routes a chain entry may use.** In catalog order, free routes first,
then paid, direct providers before OpenRouter inside each group. A paid route
is used only when the entry names it in `providers`, or when the model has no
free route at all in the catalog (you picked a paid-only model such as
`jev-1.14`). The direct Cloudflare and Liquid routes are free, so the plain canonical id
(`clef-flash`, `d1.2`) already reaches them. The paid route of those models is
OpenRouter's. To use it, add `openrouter` to the entry's `providers` list, or
send `openrouter/<route id>` (`openrouter/cloudflare/clef-flash`) as `model`
(principal only). The bare route id (`cloudflare/clef-flash`) is read as the
canonical id and stays free-first. `providers: ["cloudflare"]` or `["liquid"]` only restricts the
entry to the free direct route. Without `openrouter` named, a user whose only key
is OpenRouter and who sends `model: "clef-flash"` gets a `503` with empty
`attempts`.

**How a request is served.**
1. Controls and the body are validated (`400`/`422` before any provider is
   called).
2. The principal is resolved from `model`.
3. Each route of the principal is tried in order: capability check (question
   types, max number of questions, images), quota reservation, provider call,
   answer validation. A failed route goes to quarantine and the next one is
   tried. A `CLIENT_ERROR` (the request itself is bad) stops the loop and
   returns `400`.
4. Only when the principal's routes are exhausted, and only for normalizable
   requests with `fallback` not `none`, the backups are tried one at a time. A
   backup enters only if **every** question of the request has an approved,
   valid equivalence map for that backup (or `fallback: "any"`, see below). An
   answer always comes whole from one model: questions of one request are
   never mixed across models.
5. If a backup's answer cannot be converted (a deterministic failure), the
   other routes of the same backup are skipped for that request.
6. If nobody answers: `503` with `detail.message` and the list of `attempts`.

Changing the principal leaves every equivalence of the old principal without
effect (maps are measured against the principal), and calibration starts again
in shadow. The panel and the API ask for confirmation first
(`409` with `approvals_lost` unless `confirm_principal_change` is true).

## Equivalence

Different models speak different scales. The same offer may get 0.40 from one
model and 0.55 from another. Using the second model's number as if it were the
first's would change your thresholds silently.

> Jev says 0.40 and Clef says 0.55 for the same offer. After seeing 412 cases,
> Fontana knows that Clef's 0.55 is equivalent to Jev's 0.40. When Jev runs out
> of quota, Clef answers and you receive 0.40, flagged as "converted".

That is the example shown at the top of the panel tab. In Fontana terms:

- **Question fingerprint.** An equivalence is only valid for the question it
  was fitted on. The fingerprint is `sha256` of the canonical JSON of
  `{type, instructions, criteria}` (keys sorted, whitespace collapsed, `choice`
  options order-independent, score levels order-preserving). The question `id`
  is **not** part of it: the same question with another id is the same question,
  and two different questions with the same id are not. Change the text and the
  fingerprint changes: the question starts again, uncalibrated, with no
  backups until re-approved. The panel links the new fingerprint to the
  previous one with the same `id` and `profile` ("this question changed") and
  lets you **copy the old map as a starting point** in shadow
  (`seed-from`), never as an approval: the copied map carries `n_samples = 0`
  so it cannot pass the requirements.
- **Samples.** A sample is a pair (principal's answer, backup's answer) to the
  same question and the same `state`. Only the answers are stored, never the
  `state`. 20 % of the samples are reserved at random (`holdout`) to measure,
  and are not used to fit. The last 5,000 samples per pair are kept.
- **Fit.** Isotonic regression (PAV, pure Python, no numpy) per question, model
  pair and option. For `noul` one curve; for `choice` and `score` one curve per
  option or level, rescaled to sum 1 when applied, with `choice`, `score` (as an
  expected value) and `confidence` recomputed from the converted
  probabilities. Curves are monotone, so they keep order: if the backup saw A as
  more likely than B, it still does after converting. Curves are stored as knot
  points and applied by linear interpolation, clipped to [0, 1].
- **Metrics per version**, over the holdout: `n` (all samples), `n_holdout`,
  `agreement` (for `noul`, the fraction of times principal and converted backup
  fall on the same side of 0.5 and of every cut point you declared for the
  question; for `choice` and `score`, the fraction where the winning option
  matches), `mae` (mean absolute error after converting) and `rank_corr`
  (Spearman before converting; if it is low the backup orders things
  differently and no curve fixes that).
- **Cut points.** Optional values in (0, 1) per question (for example `0.4`)
  that count towards `agreement` for `noul` questions
  (`PUT /api/decisions/questions/{fp}/cut-points`).

### Requirements and validity

To approve an equivalence the latest version must have all of:

| Requirement | Default | Setting |
|---|---|---|
| samples `n` | 200 or more | `approve_min_n` |
| `rank_corr` | 0.8 or more | `approve_min_rank_corr` |
| `agreement` | 85 % or more | `approve_min_agreement` |

Below that, the approve button is disabled and the panel says what is missing
("38 more samples needed (162/200)"); the API returns `409` with `reasons`.

- Each fit creates a new version in `decision_maps`. An approval belongs to the
  pair (fingerprint, principal, backup) and is tied to the approved version.
- A new version replaces the approved one **automatically** only if it still
  meets the requirements **and** `agreement` does not fall by `max_agreement_drop`
  (default 3 points) or more. Otherwise the approval becomes **suspended** (by
  `system`, with the reason) and the backup stops being used for that question
  until you review it.
- You can suspend or revoke any pair by hand with a reason. Only `approved`
  maps are ever used.

### Controls: `X-FreeAI-Decision` and `freeai`

Optional, and they never break compatibility. Send them as a JSON object in the
`X-FreeAI-Decision` header, or in a `freeai` field in the body (removed before
anything is forwarded). When both are present the body wins field by field.
Unknown fields, wrong types or invalid JSON give a `400`, never a `500`.

| Field | Default | Meaning |
|---|---|---|
| `normalize` | `true` | When `false`, a backup's answer is served raw, without conversion. |
| `fallback` | `approved` | `approved`: only backups with approved maps. `none`: never use backups. `any`: also let backups **without** approved maps answer, unconverted and flagged `unapproved`. |
| `profile` | none | Free-text name to group questions in the panel (for example `product-v2`). |

```bash
curl -s https://<freeai>/typesafe/v1/systemone \
  -H "Authorization: Bearer fai_xxxxxxxxxxxx" \
  -H 'X-FreeAI-Decision: {"fallback":"none","profile":"product-v2"}' \
  -H "Content-Type: application/json" \
  -d '{"model":"freeai","state":"...","questions":{"q":{"type":"noul","instructions":"..."}}}'
```

`normalize: false` does not stop a backup from being chosen: it only skips the
conversion, so the backup's raw answer is served (with `normalized: false`).
Use `fallback: "none"` to forbid backups altogether.

### The `freeai` block of the response

The response has the TypeSafe shape (`model`, `answers`, `usage`) plus a
`freeai` block that clients unaware of it ignore. The top-level `model` is the
one that really answered, never the one requested.

```json
{
  "model": "clef-flash",
  "answers": {"interest": {"type": "noul", "noul": 0.40}},
  "usage": {"input_tokens": 850, "output_tokens": 0},
  "freeai": {
    "provider": "cloudflare",
    "reference_model": "jev-1.14",
    "normalized": true,
    "fallback_position": 2,
    "maps": {"interest": {"version": 7, "fingerprint": "q_3f9a..."}},
    "raw_answers": {"interest": {"type": "noul", "noul": 0.55}}
  }
}
```

| Field | Meaning |
|---|---|
| `provider` | The route that answered. |
| `reference_model` | The principal the request was measured against. |
| `normalized` | `true` if the answers were converted through maps. |
| `fallback_position` | How many routes were tried before this one (0 for the first one tried, which is a backup if the principal has no usable route). |
| `maps` | Per question, the map `version` and `fingerprint` used (empty if not converted). |
| `raw_answers` | The backup's answers before conversion (`null` if not converted). |
| `unapproved` | Present and `true` only when `fallback: "any"` let an unapproved backup answer. |

For clients that drop fields they do not know, the essentials are also sent as
response headers: `X-FreeAI-Provider`, `X-FreeAI-Model` and
`X-FreeAI-Normalized` (`true` or `false`).

Because of this you can always tell **which model answered and whether the
value is converted**.

## Paid providers and the cap

Paid routes are `typesafe`, `perplexity` and the OpenRouter decision routes.
Rules:

- **Paid routes are never used unless the model has no free route, or the
  caller names it explicitly.** They never enter a chain on their own: not the
  automatic default and not an entry without a `providers` list, unless the
  model has no free route in the catalog (for example `jev-1.14`). Naming a
  paid route in a request's `model` (`openrouter/typesafe/jev-1.14`) or in a chain entry's
  `providers` is the explicit choice.
- Real traffic you send to a paid model you chose is always served.
- Cards and chain entries show a "de pago" tag with the price per million
  input tokens.
- **Shadow sampling and batches only spend on a paid route if you set a
  monthly cap.** `paid_calibration_cap_usd` defaults to `0`, which means never.
  The spend is the sum of `cost_usd` of `usage_events` with
  `strategy = 'decision_shadow'` in the current UTC calendar month. The check
  is on the route a candidate would actually use (free routes first), before
  each candidate, so one call can overshoot the cap by its own cost.
  - With the cap at `0`, a backup that could only run on a paid route is not
    even put into a shadow job.
  - When the month's spend reaches the cap, that backup is skipped in the job
    (`skipped: {"<model>": "paid_cap"}`) and the other backups still run.
  - A paid route with no price on file (the OpenRouter decision routes, unless
    you add one in the price table) is never used for calibration: its cost
    would be recorded as unknown and the cap could not see it. The backup is
    skipped with `"paid_unpriced"`.
  - A batch item whose **principal** can only run on a paid route is deferred
    to the first day of the next month ("paid cap reached") while the cap is
    reached, and closed as `dead` when the cap is `0` or the route has no price.
- Only calibration traffic is subject to the cap. Real traffic is not.

## Data-use notices

Some free tiers let the provider log your prompts or train on them. The
catalog marks those providers and routes with a `data_use` policy:

| Policy | Meaning | Panel tag |
|---|---|---|
| `trains_by_default` | The provider may train on what you send unless you turn it off. | `trains on your data` |
| `logged` | The free tier logs what you send; do not send personal or confidential data. | `logged` |

A route's own notice overrides its provider's. Today Gemini, NVIDIA and the
free Nemotron routes on OpenRouter are `logged`; Mistral and Cohere are
`trains_by_default`. The key wizard shows the notice (with a "Turn it off"
link when the provider has an opt-out page), and the provider cards and the
chain rows show the tag, with the full note on hover.

A decision route with a notice is never part of the automatic default chain.
It still works when you choose it by hand.

## Shadow sampling and batches

**Shadow.** After a good answer from the **principal** (with at least one
backup in your **configured** chain, so the automatic default never samples,
and no `assets`), Fontana may enqueue a copy of the request
to collect samples from the backups. For each backup, independently:

- while that backup has fewer than `shadow_target` samples (default 500) for
  any question of the request: probability `shadow_rate` (default 10 %);
- once all of them are above the target: `shadow_maintenance_rate` (default
  1 %), to detect drift.

One `shadow` job covers all the backups picked for that request. The job
payload holds the client's `state` and questions; it is the **only** place the
`state` is ever stored, and the payload is deleted when the job closes.
Questions that are not `noul`, `choice` or `score` are skipped.

**Real traffic keeps priority.** Shadow reserves through
`freeai_try_reserve_shadow`, atomically: it grants only if a share is left for
real traffic. By default shadow uses at most `shadow_max_share` (50 %) of what
is left of the daily requests (RPD) or of the daily budget (Neurons), never
more than `shadow_daily_cap` (1,000) per provider and day, and never reserves
when the provider is in quarantine. With no quota, the job is **deferred** 15
minutes, not lost, and the attempt is not spent. A job is never deferred past
35 days after it was created: it goes `dead` instead ("deferred too
long"), and its payload is deleted.

Shadow and batch calls are recorded in `usage_events` with
`strategy = 'decision_shadow'`; real traffic with `strategy = 'decision'`.

**Batches.** In **Providers > DECISION > SHADOW & BATCHES** you can upload a JSONL file for
on-demand calibration (`POST /api/decisions/calibration/batches`): one
`{"state": ..., "questions": {...}}` per line, at most 1,000 lines and 5 MB, UTF-8, no
empty lines, only `noul`, `choice` and `score` questions, no `assets`. A bad
line rejects the whole batch (`400` naming the line). Each line becomes a
`batch_item` job: it calls the principal under the shadow reservation rules,
registers the batch's questions (so they appear in the panel and can be
refitted), then samples **all** backups of the chain like a shadow job (with
`source = 'batch'`). The panel polls the progress (`queued`, `done`, `failed`)
every two seconds.

**Refits.** Fitting is another job (`refit`). It is scheduled for a pair when 50
new samples have arrived since its latest map version, and once an hour for any
pair that has a sample newer than its latest version. A unique index on the
pair guarantees there are never two live refits for it.

## The worker

The queue is a Postgres table, `decision_jobs`, with no Redis or other
service. Workers claim jobs with `FOR UPDATE SKIP LOCKED`, so several can run
at once.

| Concept | Behaviour |
|---|---|
| Statuses | `queued`, `running`, `done`, `dead` (the purge also covers a `failed` status, but the code never writes it) |
| Lease | 60 seconds, renewed between candidates. A `running` job whose lease expired goes back to the queue. |
| Retries | Exponential backoff `30 * 2^(attempt-1)` seconds, capped at 3,600. |
| Dead letter | After **5** attempts the job becomes `dead` (visible in the panel). A job whose lease expires on its fifth attempt is also killed. |
| Defer | No quota, paid cap or worker shutdown: back to `queued` without spending an attempt. |
| Payload | Deleted when the job closes (done or dead). |
| Purge | The hourly purge deletes closed jobs older than 7 days. |

**Inline (default).** The API process runs the worker loop itself
(`FREEAI_DECISION_WORKER=inline`).

**Standalone, to scale.** Set `FREEAI_DECISION_WORKER=off` on the API and run
one or more workers with the same image and
`python -m app.decisions.worker`. In `docker-compose.yml` there is a
commented-out `freeai-worker` service for this (set `FREEAI_AUTO_MIGRATE` to
`"false"` on workers: the API migrates). Workers stop on SIGTERM or SIGINT and
hand back any job they had claimed without spending an attempt. See
[OPERATIONS.md](OPERATIONS.md#decision-models).

## The panel

Decision providers live in the **Providers** tab. A type switch at the top
(**CHAT** / **DECISION**) picks the view; the choice is remembered in the
browser. The **DECISION** view has, top to bottom:

1. A short, always visible "WHAT IS THIS?" text with the Jev/Clef example.
2. **PROVIDERS**: cards for decision providers only, with the free tier, the
   paid tag, the data-use tag where there is one, today's quota (real
   requests, shadow requests, and Neurons where they apply) and the key wizard.
3. **CHAIN**: sortable list; the first one is marked "primary". Changing
   the primary asks for confirmation and says how many approvals are lost.
4. **QUESTIONS**: one row per fingerprint (short hash, last id, profile,
   request count, type) and, for each backup, its status: `no data`,
   `calibrating` (n/minimum), `ready to approve`, `approved vN`, `suspended`
   or `revoked`, with the metrics.
5. **Pair detail**: the calibration curve (x = backup, y = primary, sample
   points and the fitted curve), metrics per version, approve, suspend and
   revoke buttons (approve disabled with the missing requirements) and the
   question's cut points.
6. **SHADOW & BATCHES**: the shadow settings and the JSONL batch upload with
   progress, followed by **STUCK JOBS** (stuck and `dead` jobs).

The panel and the API error messages are in English. The pair status values
the API returns (`sin_datos`, `calibrando`, …) are identifiers and keep their
names.

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `400 unknown model` | `model` is not an alias, a canonical id, a route id or `<provider>/<model>`. `GET /typesafe/v1/models` lists what you can use. |
| `503 no decision provider could answer` | Look at `detail.attempts`: each entry has the provider, the model, the error kind and why it was skipped (no quota, budget, capability). |
| `503` with empty `attempts` right at the start | Nothing in the chain, and the default has no keyed free model: add a key or choose a model in the chain. |
| A backup never answers | Check the question's status in the panel: it needs an approved map for **every** question of the request, on the same principal. |
| Approval turned `suspendido` | A new version no longer met the requirements or `agreement` fell 3 points or more. The reason is on the pair. |
| Shadow samples do not grow | The principal must be the one answering; check jobs for "no shadow quota" or "paid cap reached" deferrals, a result with `skipped` `paid_cap` / `paid_unpriced`, and that a worker is running. |
| `422 malformed decision chain in settings` | The stored chain was edited by hand and is not a list of `{model, providers}`. Save a valid chain in the panel (`PUT /api/decisions/settings`). |
| Jobs stuck in `dead` | See [OPERATIONS.md](OPERATIONS.md#dead-jobs). |
