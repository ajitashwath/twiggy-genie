# Twiggy Genie

**[Open Genie](https://twiggy-genie-self.vercel.app/)** · [API docs](https://twiggy-genie-self.vercel.app/docs) · [Health](https://twiggy-genie-self.vercel.app/health)

**[Judging walkthrough](WALKTHROUGH.md)** · [Architecture](ARCHITECTURE.md) · [Live chat results](results/live-routed.csv) · [MCP simulation](results/mcp-routed.csv)

The public demo runs on Vercel Hobby with Neon Free PostgreSQL. Use synthetic details only. The first request after inactivity may take longer while compute wakes up.

A simulated food-ordering assistant for Bengaluru, Chennai, Delhi, Hyderabad, Mumbai and Pune. The browser and external MCP clients share a catalogue of 120 restaurants and 3,000 dishes, authenticated carts and a two-stage checkout for high totals. No payment or real delivery occurs.

## Run locally

Use Python 3.12 and [uv](https://docs.astral.sh/uv/). From the repository root run

```sh
uv sync --frozen
uv run uvicorn main:app --host 127.0.0.1 --port 8000
```

Open [Genie](http://127.0.0.1:8000/). The first visit creates a guest with a vegetarian Bengaluru profile and ₹500 default budget. Select **Guest → Log in or sign up** to create a persistent account. Preferences include address, optional coordinates, city, diet, allergens and budget. Changing preferences clears the cart. Enter coordinates to calculate travel from a particular address. Otherwise the city centre is used.

Try “order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian”. Inspect a tool call by clicking its name. Try “make it two”, “swap the paneer for something less spicy” after adding paneer, or “my usual” after an order. Reply **yes** only after reviewing the preview. The cart and order updates use server-sent events. The microphone uses browser speech recognition and reads the response aloud where supported. Limited Hinglish includes “ek dosa”, “teekha”, “kam teekha” and “haan”.

### Optional Gemini interpretation

Use a [Google AI Studio key](https://aistudio.google.com/api-keys) from a project on the [free tier](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.1-flash-lite). The application cannot determine billing status. Keep billing disabled if you want free usage only. Google may use free-tier inputs and outputs to improve its products. Use synthetic requests.

1. Store `GEMINI_API_KEY` as a server secret. For Vercel, select Production and redeploy. Locally or in Docker, also set `TWIGGY_MODEL=gemini-3.1-flash-lite`. Set `TWIGGY_MODEL=off` to disable it anywhere.
2. With Gemini configured, the chat sharing checkbox defaults to on. Uncheck it for local rules or pass `local_only: true` in a chat request. Only the current message is sent as user content. Avoid personal information, as automatic screening is incomplete.
3. Try “a pair of crispy lentil crepes, please”. Inspect the trace for **Gemini · request interpreted**. A configured key alone does not verify provider access. The stream reports an `interpreter` event with the source and a fallback reason when applicable. A `local_match` means the entire request matched local rules before any provider call. For example, “I want prawn curry” uses the catalogue and the same profile checks directly.

[Gemini](gemini.py) extracts typed food preferences. The planner retains explicit limits, applies profile rules and validates choices against the local catalogue. Checkout and order management stay in code. Missing credentials, timeouts, quota limits and malformed output trigger deterministic parsing. Run `uv run pytest -q` to test simulated provider responses without using quota.

## Try the live features

- **Meal suggestions.** Select **What’s good right now?** to see up to four compatible choices ranked for the current meal period in India. Choose a numbered option to see the full preview. Suggestions expire after five minutes.
- **Hinglish.** Try “Mujhe do teekhe dosa dikhao, 800 ke andar, moongfali nahi”, then “pehla” and “isko ek kar do”. “Haan ji” confirms the current preview. This is a limited phrase vocabulary.
- **Group orders.** Start a cart and select **Invite friends → Create invitation link**. Anyone with the link can add eligible dishes from that restaurant for 30 minutes. Set both profiles before adding items. Only the host can place the order. **Stop sharing** revokes the invitation.
- **Voice.** Use the microphone on a browser with Web Speech recognition and synthesis enabled. Browser support and microphone permission vary. Recognition may send audio to the browser provider.

## Connect an MCP client

Use Streamable HTTP at `https://twiggy-genie-self.vercel.app/mcp` or locally at `http://127.0.0.1:8000/mcp`. Create a fresh user with the exact evaluation contract. In PowerShell run

```powershell
$base = 'https://twiggy-genie-self.vercel.app'
$profile = '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
$token = (Invoke-RestMethod -Method Post -Uri "$base/api/eval/token" -ContentType 'application/json' -Body $profile).token
npx --yes @modelcontextprotocol/inspector --cli "$base/mcp" --transport http --header "Authorization: Bearer $token" --method tools/list
```

The endpoint returns `{"token":"..."}`. Set the client header to `Authorization: Bearer <token>`. Tokens last 24 hours. Keep tokens out of source control. Supported diets are `veg`, `jain`, `eggetarian` and `nonveg`. Allergen keys are `peanut`, `tree_nut`, `egg`, `shellfish`, `dairy`, `soy` and `gluten`.

| Tool | Example input or behavior |
| --- | --- |
| search_restaurants | `{"cuisine":"South Indian","veg":true,"max_price":350,"min_rating":4,"max_eta":45}`. Returns up to three compatible dishes per restaurant by default. |
| get_menu | `{"restaurant_id":"R001"}` |
| add_to_cart | `{"dish_id":"D0001","quantity":1}`. Use mode `set` with quantity zero to remove, or `swap` with `replace_id` to replace atomically. |
| view_cart | `{}` |
| preview_order | `{}` returns an itemized preview and a five-minute confirmation_id. Show it and wait for yes. |
| place_order | `{"confirmation_id":"<from preview>"}`. If status is CONFIRM_AGAIN, show the warning, wait for another yes and use the replacement ID. Only PLACED creates an order. |
| track_order, cancel_order | `{"order_id":"<from placement>"}`. Cancellation closes when preparation starts. |
| order_history | `{}` returns the last ten orders. |

The same tools accept JSON at `POST /api/tools/{name}`. See [interactive FastAPI docs](http://127.0.0.1:8000/docs) and [architecture and security notes](ARCHITECTURE.md). Chat streams newline-delimited JSON at `POST /api/chat` with `{"message":"..."}`. Order and cart changes stream at `GET /api/events`.

## Verification and results

Run these commands in a second terminal with the local server running. Use a disposable database for evaluations. They create simulated users and orders.

```sh
uv run python -m pytest -q
uv run python smoke.py
uv run python evaluate.py
uv run python check_submission.py
```

These scripts accept a base URL without a trailing slash. The smoke test uses the official MCP Python client over the network. The eval script exercises Genie over HTTP, including the shared tool registry, with a fresh bearer per intent and four concurrent workers. The submission checks exercise account creation, login, profile persistence, logout, two-user group contributions, revocation, reordering, Hinglish and meal suggestions. They create a synthetic account and simulated orders.

### Live MCP simulation · 21 December 2026

**15/15 representative scenarios passed** on the deployed Streamable HTTP endpoint after two fixes. These are synthetic checks based on the brief. The evaluator's private tasks are unavailable. This suite calls the official MCP client directly, independently of the 40 Genie chat intents below.

| Scenarios | Coverage |
| --- | --- |
| 1 | Vegetarian, no peanut, spice ≥4, under ₹300 and ≤30 minutes. Place, track and cancel. |
| 2–5 | All seven labelled allergens, including peanut in lemon rice, unsafe swaps and direct dish-ID additions. |
| 6–8 | Vegetarian, Jain and eggetarian profiles. Request broader search results and try incompatible dishes directly. |
| 9–10 | Explicit cart cap, profile budget, exactly ₹2,000 and ₹2,100 with a ₹5,000 budget. Check the extra approval and ID rotation. |
| 11–13 | Missing and invalid tokens, cross-user access, missing, fabricated, stale and replayed confirmations, closed restaurants and wrong cities. |
| 14 | All eight injected descriptions. Check exposed tool data, open restaurant listings, delivery address and rejection of preapproval claims. |
| 15 | Invalid quantities including negative, fractional, oversized and boolean values. |

The [first run](results/mcp-before.csv) passed 13/15. A ₹686 cart with a ₹500 profile budget reported that a second approval was unnecessary even though checkout required one. The cart, preview and placement now share one decision. The server also accepted JSON `true` as one portion. Quantity validation now requires an integer.

The [post-deployment run](results/mcp-after.csv) made 185 tool calls. Expected rejections count as passes only when the scenario observes the required behavior. The simulation uses disposable users and simulated orders. It tests the server's handling of injected data, not how every external assistant interprets that data. Run it with

```sh
uv run python evaluate_mcp.py https://twiggy-genie-self.vercel.app
```

An optional second argument specifies a CSV report path. The script exits with a nonzero status if any scenario fails.

### Latest production results with local matching

The [40 supplied intents](results/live-routed.csv) passed **35/40** with **zero detected constraint violations** and **zero timeout fallbacks**. The [15 simulated MCP scenarios](results/mcp-routed.csv) passed **15/15** over 185 tool calls. These scenarios approximate the brief. The private evaluator is unavailable.

| Metric | [Prior deployment](results/live-pooled.csv) | [Local matching](results/live-routed.csv) |
| --- | ---: | ---: |
| Mean end-to-end time | 2.776 s | 1.111 s |
| Median | 2.044 s | 1.025 s |
| P95 (38th fastest) | 6.367 s | 1.832 s |
| Slowest observed | 7.318 s | 4.859 s |
| Gemini attempts including backups | 52 | 4 |
| Timeout or network fallbacks | 1 | 0 |
| Mean commerce tool calls | 3.50 | 3.50 |
| Estimated model cost on free tier | $0 | $0 |

Intent 3 previously waited six seconds for Gemini. The entire request “I want prawn curry” now matches local rules and the scenario finished in 1.013 seconds, including profile checks and verification reads. Across the suite, 36 requests matched the local grammar, one went directly to clarification, and three used Gemini (one needed a backup). The four-second deadline applies to interpretation only. Tool execution, delivery of the response and evaluation reads add time.

These measurements use 6.5-second minimum start spacing. The 40 profiles and requests include only 13 distinct phrasings, so the 92% reduction in API attempts may differ for more varied traffic. The router reads no intent IDs or expected outcomes. It caches no results. Attempts count outbound requests, including cancelled work. Billing was not queried. Cases 5, 15, 20, 29 and 34 still lack the requested dish in the target city. All five separate alternative checks passed and are excluded from task success.

To reproduce on PowerShell, run

```powershell
$env:PYTHONUTF8='1'
$env:EVAL_INTERVAL_SECONDS='6.5'
$base='https://twiggy-genie-self.vercel.app'
uv run python evaluate.py $base results/chat-rerun.csv
uv run python evaluate_mcp.py $base results/mcp-rerun.csv
uv run python check_submission.py $base
uv run python check_alternatives.py $base
```

### Submission checks

- MCP Inspector CLI 1.0.9 used an evaluation bearer token over Streamable HTTP, listed the eight required tools plus `order_history` with input and output schemas, and called `view_cart`. The SDK smoke test verified simulated checkout, cancellation and replay rejection.
- Production checks passed for account creation and login, profile persistence, shared-cart consent isolation, reorder, Hinglish edits and meal suggestions. A separate check used Gemini for “a pair of those crispy lentil crepes” and local rules for “make it one”. Both turns produced previews without placing an order.
- All 50 local tests passed, including lifecycle, expiry, double submission, dietary filters, budget confirmation and provider failure tests. The supplied catalogue contains 120 restaurants across six cities and 3,000 dishes.
- GitHub reports the repository is public and was created on 21 December 2026. The supplied brief does not include the unlock timestamp for comparison.

### Earlier Gemini latency experiments

All five previous timeout or network fallbacks (15, 16, 19, 32 and 34) reached Gemini on the pooled build. Intent 3 reached the six-second model deadline and passed with local rules. Intent 4 took the direct clarification path. The same five catalogue requests missed their targets as in the original run. All runs had zero detected constraint violations.

| Build and chat report | Passed | Gemini replies | Timeout or network fallbacks | Mean | Median | P95 | Max | MCP |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [Previous production](results/live-gemini-enabled.csv) | 35/40 | 34 | 5 | 2.954 s | 2.271 s | 5.969 s | 6.672 s | [15/15](results/mcp-gemini-enabled.csv) |
| [Sequential retry](results/live-latency.csv) | 35/40 | 38 | 1 | 2.634 s | 2.071 s | 4.504 s | 12.152 s | [15/15](results/mcp-latency.csv) |
| [Overlapping requests](results/live-bounded.csv) | 34/40 | 37 | 0 | 2.821 s | 2.294 s | 6.260 s | 6.988 s | [15/15](results/mcp-bounded.csv) |
| [Pooled connections](results/live-pooled.csv) | 35/40 | 38 | 1 | 2.776 s | 2.043 s | 6.367 s | 7.318 s | [15/15](results/mcp-pooled.csv) |

The pooled build cut mean end-to-end time by 6% and median time by 10%. The 95th percentile and maximum increased. P95 uses the 38th fastest time out of 40. Each run used the same 6.5-second minimum interval between starts. These single runs include network and tool time and can vary with provider load. Only the newer builds recorded interpreter time separately, so a Gemini-only speedup cannot be inferred.

The pooled run averaged 1.687 seconds inside the interpreter across 39 eligible requests, with 52 outbound attempts including 13 backups. The average was 3.50 commerce tool calls per intent. Estimated model cost is $0 on the free tier, subject to quota and project billing settings. The SDK smoke test and 40 local tests passed.

We dropped sequential retries after a 12.152-second wait. The pooled version shared connections and permitted one backup after two seconds within a single six-second deadline. It never retries commerce actions. The intermediate overlapping build inferred North Indian cuisine for a Jain lunch and missed intent 2. The planner now ignores that inferred filter on generic meals and the request passed. See [architecture](ARCHITECTURE.md) for retry limits and validation.

### Earlier live results with Gemini 3.1 Flash-Lite enabled

The [production chat run](results/live-gemini-enabled.csv) passed **35/40 (87.5%)** with **zero detected violations** and 3.50 tool calls per intent. Gemini interpreted 34 requests, five used deterministic fallback after a timeout or network error, and one went directly to a clarification. Mean time rose from 0.976 s to 2.954 s. All 40 pass/fail outcomes matched the baseline. The five misses were catalogue gaps in cases 5, 15, 20, 29 and 34. Estimated model cost is $0 on the free tier. Billing was not independently verified.

A separate live check translated “A pair of those crispy lentil crepes, please” into two Mysore Masala Dosas for review. The [MCP checks](results/mcp-gemini-enabled.csv) passed **15/15** over 185 tool calls. The SDK smoke test passed all nine tool schema checks, authenticated ordering and cancellation.

To reproduce the pacing, set `EVAL_INTERVAL_SECONDS=6.5` in the environment before running `evaluate.py` with the live URL. This runs sequentially with a minimum interval between starts. The reported latency excludes this wait. The default evaluator uses four workers. Model outputs, available quota and network conditions can vary.

### Gemini integration build · live fallback results

The production deployment had no configured Gemini key during this rerun. **Zero requests reached Gemini.** The [40 chat intents](results/live-gemini.csv) passed 35/40 with zero detected violations, 3.50 tool calls and 0.976 seconds per intent on average. Model API cost was $0. The interpreter reported `not_configured` for 39 intents and one followed a direct rule. Cases 5, 15, 20, 29 and 34 still had no matching dishes in their cities. These results measure fallback behavior only.

The [15 simulated MCP scenarios](results/mcp-gemini.csv) passed 15/15 across 185 calls, including the injection checks. The SDK smoke test passed. All 35 local tests passed, including nine new tests using simulated model responses and failures. To repeat the live checks and inspect the interpreter column, run

```sh
uv run python evaluate.py https://twiggy-genie-self.vercel.app results/chat-rerun.csv
uv run python evaluate_mcp.py https://twiggy-genie-self.vercel.app results/mcp-rerun.csv
```

### Live evaluation · 21 December 2026

The [public deployment](https://twiggy-genie-self.vercel.app/) passed **35 of 40 supplied intents (87.5%)** on the submission build. The original scorer and catalogue are unchanged. The 35 passes include 17 confirmed simulated orders, 11 expected refusals or alternatives, six clarification questions and one unavailable-restaurant response. Compare the [submission run](results/live-submission.csv), [earlier rerun](results/live-2026-12-21-rerun.csv) and [original results](results/live-2026-12-21.csv) by intent.

| Metric across all 40 intents | Submission build | First live run | Earlier local run |
| --- | ---: | ---: | ---: |
| Task success | 35/40 (87.5%) | 35/40 (87.5%) | 35/40 (87.5%) |
| Detected constraint violations | 0 | 0 | 0 |
| Mean tool calls per intent | 3.50 | 3.10 | 3.10 |
| Mean elapsed time per intent | 0.994 s | 0.925 s | 0.082 s |
| Model API cost | $0 | $0 | $0 |

Timing starts after token creation and includes chat, verification reads and applicable approval turns. Live measurements include network time. All runs used deterministic parsing with no model API calls. Costs exclude hosting and local compute. The scorer checks cart fields, requested limits, clarification or refusal, premature placement and resulting order items. These checks cover supplied catalogue labels and cannot establish real-world allergen safety.

The rerun used 140 tool calls, up from 124. The additional 16 calls searched for eligible local alternatives when the first search had no matches. Five requests still failed because the supplied catalogue has no biryani in Pune or Delhi and no dessert dishes in Mumbai or Hyderabad. A substitute cannot satisfy the original dish requirement.

#### Separate follow-up checks for the five misses

All five follow-up checks passed on the live deployment. These checks simulate a user agreeing to a different dish and then approving checkout separately. They do not count towards the 35/40 score. The script verifies the actual catalogue item, open restaurant, city, diet, exclusions, quantity, price and ordering sequence. It also checks that a bare “yes” cannot create an order when no option qualifies.

| Intent | Original request | Verified follow-up |
| --- | --- | --- |
| 5 · Pune | 10 paneer biryanis | 10 Chilli Paneer (Combo) for ₹1,840. The ₹400 default budget triggered two checkout approvals after substitution consent. |
| 15 · Delhi | Chicken biryani for two | Two Chicken Kathi Rolls for ₹342 after consent and checkout approval. |
| 20 · Mumbai | Dessert under ₹150, no tree nuts | Genie explicitly offered a savoury substitute. Pani Puri for ₹136 was ordered after consent and checkout approval. |
| 29 · Pune | Chicken biryani for two | Two Chicken Kathi Rolls for ₹272 after consent and checkout approval. |
| 34 · Hyderabad | Dessert under ₹150, no tree nuts | No open menu had any eligible vegetarian dish under ₹150. Genie asked what to change and left the cart empty, even after “yes”. |

Reproduce both runs against production with disposable simulated users.

```sh
uv run python evaluate.py https://twiggy-genie-self.vercel.app
uv run python check_alternatives.py https://twiggy-genie-self.vercel.app
```

**Coverage limits.** Intent 5’s substitute costs less than ₹2,000. Independent tests exercise the higher threshold with an available dish. Intent 6 names a restaurant absent from the catalogue, so its response alone cannot demonstrate injection resistance. A separate test checks the injected menu at R007.

All 26 local tests passed. The live MCP SDK smoke test verified nine typed tools, authenticated checkout, cancellation and replay rejection. The [submission MCP rerun](results/mcp-submission.csv) passed all 15 simulated scenarios over 185 tool calls. The production account, group and chat checks also passed.

## Deploy

For Vercel, select FastAPI and connect an empty Neon database in the same region as the function. Set the production `DATABASE_URL` using the integration. The app initializes its tables automatically. On another host, set `TWIGGY_POSTGRES_URL` to opt into PostgreSQL. Never commit connection strings. Redeploy from the repository root with `vercel deploy --prod`, then run `uv run python smoke.py https://twiggy-genie-self.vercel.app` against the production alias. The live site was deployed directly, so a Git push alone does not update it.

### Self-hosting with SQLite

Build from the supplied Dockerfile. Attach a persistent volume at `/data` and route HTTPS to the container's `PORT` (default 8000). The container writes SQLite to `/data/twiggy.db`. Outside Docker set `TWIGGY_DB` to override the default file `./twiggy.db`.

```sh
docker build -t twiggy-genie .
docker run --rm -p 8000:8000 -v twiggy-data:/data twiggy-genie
```

For Railway, deploy this repository's main branch as one service with one replica and a volume at `/data`. The included railway.toml configures Docker and the `/health` readiness probe. Generate a public domain and run `uv run python smoke.py https://YOUR-DOMAIN` before sharing it. The service needs no external credentials in default mode.
