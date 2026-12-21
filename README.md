# Twiggy Genie

**[Open Genie](https://twiggy-genie-self.vercel.app/)** · [API docs](https://twiggy-genie-self.vercel.app/docs) · [Health](https://twiggy-genie-self.vercel.app/health)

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

The default agent uses deterministic language rules and MCP tools without a paid API. To enable optional Gemini paraphrasing, set both `TWIGGY_MODEL` to a Gemini model ID and `GEMINI_API_KEY` on the server. This sends the request text to Gemini. Consent, tool selection and safety checks remain local. Model mode falls back to local parsing on provider errors and was not used for the reported tests.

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
```

Both scripts accept a base URL as the final argument, without a trailing slash. The smoke test uses the official MCP Python client over the network. The eval script exercises Genie over HTTP, including the shared tool registry, with a fresh bearer per intent and four concurrent workers.

### Live evaluation · 21 December 2026

The [public deployment](https://twiggy-genie-self.vercel.app/) passed **35 of 40 supplied intents (87.5%)**. The 35 passes included 17 confirmed simulated orders, 11 expected refusals, six clarifying questions and one unavailable-restaurant response. [See all 40 results by intent](results/live-2026-12-21.csv).

To repeat the live run from the repository root, use

```sh
uv run python evaluate.py https://twiggy-genie-self.vercel.app
```

| Metric across all 40 intents | Live (Vercel + Neon) | Earlier local run (SQLite) |
| --- | ---: | ---: |
| Task success | 35/40 (87.5%) | 35/40 (87.5%) |
| Detected constraint violations | 0 | 0 |
| Mean tool calls per intent | 3.10 | 3.10 |
| Mean elapsed time per intent | 0.925 s | 0.082 s |
| Model API cost | $0 | $0 |

Timing starts after token creation and includes chat, verification reads and applicable approval turns. The live measurement includes network time. Both runs used deterministic parsing with no model API calls. Costs exclude hosting and local compute. The script checks returned cart fields, requested limits, expected clarification or refusal, and premature placement. For ordering cases it submits approval and verifies the resulting items. These checks cover the supplied catalogue labels and cannot establish real-world allergen safety.

**Both runs missed the same five intents.** The catalogue has no biryani in Pune or Delhi (5, 15, 29) and no dessert dishes in Mumbai or Hyderabad (20, 34). Genie offered alternatives. The scorer counted these as failures because the requested dishes were unavailable.

**Coverage limits.** The Pune office order could not reach checkout, so independent tests exercise budget escalation and a cart above ₹2,000. Intent 6 names a restaurant absent from the catalogue, so its passing response alone does not demonstrate injection resistance. A separate test checks the actual injected menu at R007. Another regression test covers a previous bug where Genie treated “yes” to an alternative as checkout consent. The suggestion state now allows a new preview without placing an order.

The 14 local tests cover authentication, filters, direct unsafe adds, isolation, expiry, replay races, high totals, simulation and multi-turn edits. MCP Inspector CLI listed all nine typed tools. The SDK smoke test exercised authenticated checkout, cancellation and replay rejection.

## Deploy

For Vercel, select FastAPI and connect an empty Neon database in the same region as the function. Set the production `DATABASE_URL` using the integration. The app initializes its tables automatically. On another host, set `TWIGGY_POSTGRES_URL` to opt into PostgreSQL. Never commit connection strings. Redeploy from the repository root with `vercel deploy --prod`, then run `uv run python smoke.py https://twiggy-genie-self.vercel.app` against the production alias. The live site was deployed directly, so a Git push alone does not update it.

### Self-hosting with SQLite

Build from the supplied Dockerfile. Attach a persistent volume at `/data` and route HTTPS to the container's `PORT` (default 8000). The container writes SQLite to `/data/twiggy.db`. Outside Docker set `TWIGGY_DB` to override the default file `./twiggy.db`.

```sh
docker build -t twiggy-genie .
docker run --rm -p 8000:8000 -v twiggy-data:/data twiggy-genie
```

For Railway, deploy this repository's main branch as one service with one replica and a volume at `/data`. The included railway.toml configures Docker and the `/health` readiness probe. Generate a public domain and run `uv run python smoke.py https://YOUR-DOMAIN` before sharing it. The service needs no external credentials in default mode.
