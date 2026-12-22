# Twiggy Genie

**[Open Genie](https://twiggy-genie-self.vercel.app/)** · [API docs](https://twiggy-genie-self.vercel.app/docs) · [Health](https://twiggy-genie-self.vercel.app/health)

**[Judging walkthrough](WALKTHROUGH.md)** · [Architecture](ARCHITECTURE.md) · [Live chat results](results/live-ready.csv) · [MCP simulation](results/mcp-ready.csv)

The public demo runs on Vercel Hobby with Neon Free PostgreSQL. Use synthetic details only. The first request after inactivity may take longer while compute wakes up.

A simulated food-ordering assistant for Bengaluru, Chennai, Delhi, Hyderabad, Mumbai and Pune. The browser and external MCP clients share a catalogue of 120 restaurants and 3,000 dishes, authenticated carts and a two-stage checkout for high totals. No payment or real delivery occurs.

## Run locally

Use Python 3.12 and [uv](https://docs.astral.sh/uv/). From the repository root run

```sh
uv sync --frozen
uv run uvicorn main:app --host 127.0.0.1 --port 8000
```

Open [Genie](http://127.0.0.1:8000/). The first visit creates a guest with a vegetarian Bengaluru profile and ₹500 default budget. Select the profile icon and **Log in or sign up** to create a persistent account. Preferences include address, optional coordinates, city, diet, allergens and budget. Changing preferences clears the cart. Enter coordinates to calculate travel from a particular address. Otherwise the city centre is used.

Try “order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian”. Inspect a tool call by clicking its name. Try “make it two”, “swap the paneer for something less spicy” after adding paneer, or “my usual” after an order. Reply **yes** only after reviewing the preview. The cart and order updates use server-sent events. The microphone uses browser speech recognition and reads the response aloud where supported. Limited Hinglish includes “ek dosa”, “teekha”, “kam teekha” and “haan”.

### Optional Gemini interpretation

Use a [Google AI Studio key](https://aistudio.google.com/api-keys) from a project on the [free tier](https://ai.google.dev/gemini-api/docs/pricing#gemini-3.1-flash-lite). The application cannot determine billing status. Keep billing disabled if you want free usage only. Google may use free-tier inputs and outputs to improve its products. Use synthetic requests.

1. Store `GEMINI_API_KEY` as a server secret. For Vercel, select Production and redeploy. Locally or in Docker, also set `TWIGGY_MODEL=gemini-3.1-flash-lite`. Set `TWIGGY_MODEL=off` to disable it anywhere.
2. With Gemini configured, the chat sharing checkbox defaults to on. Uncheck it for local rules or pass `local_only: true` in a chat request. Only the current message is sent as user content. Avoid personal information, as automatic screening is incomplete.
3. Try “a pair of crispy lentil crepes, please”. Inspect the trace for **Gemini · request interpreted**. A configured key alone does not verify provider access. The stream reports an `interpreter` event with the source and a fallback reason when applicable. A `local_match` means the entire request matched local rules before any provider call. For example, “I want prawn curry” uses the catalogue and the same profile checks directly.

[Gemini](gemini.py) extracts typed food preferences. The planner retains explicit limits, applies profile rules and validates choices against the local catalogue. Checkout and order management stay in code. Missing credentials, timeouts, quota limits and malformed output trigger deterministic parsing. Run `uv run pytest -q` to test simulated provider responses without using quota.

The quick-pick photos are AI-generated illustrations of meal categories. Prices and times on the cards are search criteria. The preview shows the actual catalogue match. DM Sans and DM Serif Display are bundled under their respective [font](web/dm-OFL.txt) [licenses](web/serif-OFL.txt).

## Try the live features

- **Meal suggestions.** Select **Surprise me** to see up to four compatible choices ranked for the current meal period in India. Choose a numbered option to see the full preview. Suggestions expire after five minutes.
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

### Final production audit

The [40 supplied chat intents](results/live-ready.csv) passed **35/40 (87.5%)** with **zero detected constraint violations**. The [15 simulated MCP scenarios](results/mcp-ready.csv) passed **15/15** across 185 calls.

| Metric across 40 chat intents | Result |
| --- | ---: |
| Average tool calls | 3.50 |
| Mean end-to-end time | 1.148 s |
| Median | 1.169 s |
| P95 (38th fastest) | 1.480 s |
| Slowest observed | 4.063 s |
| Gemini attempts including backups | 3 |
| Timeout or network fallbacks | 0 |
| Model API cost assuming free-tier quota | $0 |

Timing includes chat, tool execution, verification reads and approvals after token creation. It excludes the minimum two-second interval between starts. The interpreter recorded 37 local matches, 1 direct clarification and 2 successful Gemini interpretations. Attempts include backups that may have been cancelled. Provider billing was not queried. Costs exclude hosting and local compute.

All five original misses (5, 15, 20, 29, 34) involve biryani in Pune or Delhi or dessert in Mumbai or Hyderabad. The five separate [follow-up checks](check_alternatives.py) passed. Four accepted alternatives required separate checkout approval. For the fifth, the cart stayed empty. These checks do not count towards the original score. The dataset and scoring logic are unchanged.

### What was verified

- **Auth and commerce** — Production checks cover sign-up, login, logout, profile persistence, user isolation and a real SSE stream through all five order states. MCP tracking confirmed delivery and rejected late cancellation.
- **MCP** — Inspector CLI 1.0.9 listed all eight required tools and `order_history` with input and output schemas. The SDK smoke test covers anonymous rejection, authenticated ordering, cancellation and replay. The 15 scenarios are simulations based on the brief. The evaluator's hidden cases are unavailable.
- **Redesigned web app** — Tested the production site in a desktop browser and at mobile viewport sizes including 375×812 and 812×375. Checks included a guest profile with four exclusions, suggestions, multi-turn edits, quantity changes, simulated placement and cancellation, New chat and a second tab clearing the cart. Removing the last item now clears obsolete approval buttons. Cart changes disable competing actions until the refresh finishes.
- **Chat and safety** — A browser session showed tool calls, a ₹272 preview and the live cart. Increasing the quantity above a ₹350 cap failed. After declining, a later yes required a new preview. [Cross-client checks](check_checkout.py) confirmed that declining in chat revokes either MCP approval stage and that a higher caller-supplied ceiling cannot override the chat budget.
- **Bonus** — Live tests covered a shared cart, invite revocation, meal suggestions, past orders and Hinglish. Speech recognition and readback depend on browser and microphone support. Voice was not verified during this audit.
- **Scope** — All 66 local tests passed. The original 40 intents contain 13 distinct phrasings, so real-world model usage can vary. Allergen checks reflect the supplied labels only. See the [walkthrough](WALKTHROUGH.md) and [earlier evaluations](EVALUATION_HISTORY.md).

### Reproduce the production audit

Use PowerShell from the repository root. These scripts use synthetic profiles and create simulated orders. The last check observes approximately one minute of delivery updates.

```powershell
$env:PYTHONUTF8='1'
$env:EVAL_INTERVAL_SECONDS='2'
$base='https://twiggy-genie-self.vercel.app'
uv run python evaluate.py $base results/chat-rerun.csv
uv run python evaluate_mcp.py $base results/mcp-rerun.csv
uv run python smoke.py $base
uv run python check_submission.py $base
uv run python check_alternatives.py $base
uv run python check_checkout.py $base
```

## Deploy

For Vercel, select FastAPI and connect an empty Neon database in the same region as the function. Set the production `DATABASE_URL` using the integration. The app initializes its tables automatically. On another host, set `TWIGGY_POSTGRES_URL` to opt into PostgreSQL. Never commit connection strings. Redeploy from the repository root with `vercel deploy --prod`, then run `uv run python smoke.py https://twiggy-genie-self.vercel.app` against the production alias. The live site was deployed directly, so a Git push alone does not update it.

### Self-hosting with SQLite

Build from the supplied Dockerfile. Attach a persistent volume at `/data` and route HTTPS to the container's `PORT` (default 8000). The container writes SQLite to `/data/twiggy.db`. Outside Docker set `TWIGGY_DB` to override the default file `./twiggy.db`.

```sh
docker build -t twiggy-genie .
docker run --rm -p 8000:8000 -v twiggy-data:/data twiggy-genie
```

For Railway, deploy this repository's main branch as one service with one replica and a volume at `/data`. The included railway.toml configures Docker and the `/health` readiness probe. Generate a public domain and run `uv run python smoke.py https://YOUR-DOMAIN` before sharing it. The service needs no external credentials in default mode.
