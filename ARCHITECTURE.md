# Twiggy architecture

FastAPI handles accounts, the web UI and JSON commerce calls. The official Python MCP SDK handles Streamable HTTP at `/mcp`. Both paths use the same tool functions and database. The public Vercel deployment uses Neon PostgreSQL. Local development defaults to SQLite.

```mermaid
flowchart LR
  A[External MCP client] -->|Bearer| B[Auth middleware]
  W[Genie browser] -->|Bearer| B
  B -->|/mcp| M[FastMCP]
  B -->|/api/chat| G[Genie planner]
  G -->|call_tool| M
  B -->|/api/tools/name| M
  M --> C[Commerce rules]
  C --> D[(PostgreSQL or SQLite)]
  C --> R[Read-only JSON catalogue]
  D -->|order and cart snapshots| S[SSE]
  S --> W
```

## Identity and storage

- `main.py` issues random 256-bit bearer tokens valid for 24 hours. The database stores token digests. Passwords use scrypt and a fresh 16-byte salt. The middleware checks every protected HTTP request and sets a request-local user ID. Clients cannot select a user ID as a tool parameter.
- `users` stores an optional email and password, validated profile, cart quantities, active preview and small conversation state. Anonymous evaluations create independent rows. `sessions` maps token hashes to users. `orders` stores owner, immutable cart snapshot, creation time and cancellation flag. Ownership checks are part of the lookup.
- `commerce.py` loads the supplied JSON at startup, indexed by original IDs. It removes every restaurant description before indexing menus. No description reaches the planner, MCP output or UI. The optional model sees only the user utterance. The browser uses text nodes for returned data.
- SQLite transactions use BEGIN IMMEDIATE to serialize writes on a single persistent disk. PostgreSQL uses row locks on cart and order lookups, a transaction-level advisory lock during schema initialization and a bounded connection pool. Expiry and creation timestamps use double precision. Chat turns are serialized within each process. Across serverless instances, simultaneous conversations can supersede each other's previews. The database still checks and consumes the current confirmation atomically.

## Cart and delivery

A cart contains one restaurant. The server looks up prices and restaurant IDs from its own catalogue. It enforces city, open status, quantities, diet and allergen exclusions at mutation, preview and checkout. A failed swap rolls back. An explicit chat price ceiling also applies to add, set and swap through external clients. The public max_total argument can tighten this ceiling. A revised price stated in chat is passed using a request-local context variable and stored with a successful edit. Clearing the cart removes the ceiling. Saving a profile clears cart, preview and conversation state. Searches can only narrow profile constraints.

Vegetarian allows veg, Jain also requires the Jain flag, eggetarian allows veg and egg, and nonveg permits all categories. An allergen exclusion always wins. Unknown profile allergens are rejected. Checks are limited to the dataset labels. There is no kitchen cross-contact information.

Travel time is the ceiling of three minutes per kilometre using a local equirectangular distance estimate. Coordinates default to the selected city centre. A dish ETA adds prep minutes. Cart ETA uses the slowest dish, assuming parallel preparation. The catalogue’s is_open flag is authoritative. Prices are rupees with no simulated fees.

The simulator computes status from elapsed wall time at read time, so it survives restarts without a background worker. Every 15 seconds the order advances through PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY and DELIVERED. Cancellation is available during the first two stages. The SSE route compares snapshots every three seconds and emits changes. The browser reconnects after 90 seconds. Simulation time is accelerated independently of the estimated delivery time.

## Consent and planning

A prompt cannot make an order atomic or prevent reuse across clients. Preview stores an opaque ID, five-minute expiry and the exact server-computed cart snapshot for the authenticated user. Every cart change invalidates it. An explicit decline in chat locks the account row and clears both the preview and pending dialogue action in one transaction, including a pending second approval. Placement recomputes the cart, compares it to the snapshot and checks ownership and expiry inside the same transaction that writes an order and clears the cart. A concurrent replay fails. For totals above the default budget or strictly above ₹2,000, the first approval rotates the ID and creates no order. The second ID retains the original deadline. An external MCP client is responsible for actually showing the preview and collecting human consent. The server can verify its ID protocol, but cannot observe a human speaking to a third-party assistant.

Genie uses a bounded planner in `agent.py`. It resolves the current cart, keeps quantity and filters across turns, searches compatible local menus, ranks candidates and calls the MCP registry directly. A missing referent such as “make it two” with an empty cart prompts one question. For an unavailable dish or cuisine with an empty cart, Genie can search open local menus again with the same diet, allergen, quantity, timing, spice and explicit price constraints. It prefers a shared main ingredient and identifies a change from dessert to savoury food. A quote expires after five minutes. Accepting it adds the quoted item for review, subject to an atomic empty-cart and maximum-total check. A separate yes is required for checkout. If the second search returns nothing, Genie asks what to change and issues no offer or confirmation. A yes attached to a pending checkout can call place_order. Generated model text has no access to this branch. The planner first checks the entire normalized message against a grammar built from menu labels, cuisines, explicit quantities, meal terms, exclusions and prices. A request can combine price, time, diet and exclusion clauses in different orders. Each suffix must be fully consumed and its filter present. Unsupported or repeated clauses go to structured interpretation when enabled. Matching requests use the same deterministic planner and emit `local_match` with zero model attempts. No user data or model responses are cached across requests. Unknown qualifiers keep a request out of this path. For remaining eligible messages, `gemini.py` calls Gemini 3.1 Flash-Lite with a JSON schema. A strict Pydantic model rejects extra keys, invalid quantities and actions outside the food intent vocabulary. For generic meal requests the planner ignores model-inferred cuisines when no cuisine was explicitly recognized. The planner unions allergen exclusions and takes the lower price and ETA caps. Stored diet checks remain in commerce. No API tool, order identifier, cart, profile or history is supplied to Gemini. Each application worker reuses an HTTPX connection pool for Gemini. No chat result is cached. A four-second deadline covers up to two Gemini requests. After 2.2 seconds without a response, Genie starts one backup and accepts the first non-503 HTTP response, cancelling outstanding work. An early transient transport failure permits one retry after 100 ms. Both paths use the same schema and validation. An early 503 without Retry-After permits a single retry after 300 ms. Other HTTP errors (including 429) and invalid output trigger fallback without starting another request. A backup can consume an additional quota unit even if cancelled. The retry scope excludes all tool execution. The interpreter event includes elapsed milliseconds, attempt count and the first retry cause. Provider HTTP failures trigger a short per-worker cooldown. Requests with local-only mode, common sensitive patterns or more than 600 characters skip the model. Deterministic parsing can miss compound requests, unusual spellings or multiple simultaneous edits.

## Shared carts and meal suggestions

The host starts a group with a nonempty cart. The service stores the digest of a random 256-bit invitation, a host ID, the restaurant, an expiry and the request filters. The invitation travels in the URL fragment. Guests send it in a POST body with their own bearer. A guest sees the restaurant, city and compatible dishes. The group API never returns an address, confirmation ID, order history or owner token.

For additions, the server locks both user rows in stable ID order, checks the invitation again, and applies both profiles, the initial and current request filters, and the lower of the host budget and any explicit total cap. Guest additions invalidate the host preview. Checkout, an empty cart, a change of restaurant or profile, revocation and link rotation close the invitation. A link expires after 30 minutes. Each guest's restrictions protect their own selection. Hosts should set any whole-group exclusions on the host profile before starting.

Meal suggestions use Indian Standard Time. The planner ranks breakfast, lunch, evening snack, dinner or late-night dishes after filtering eligible options. It retains the selected IDs, quantity and filters for five minutes. Selecting an option goes through the same cart and preview tools as a typed dish request. The browser can also transcribe a request and read a response aloud using the Web Speech APIs.

## Operations

This is simulated commerce. For a public production service, move guest issuance behind abuse controls, expire inactive guest data, use an external identity provider or hardened browser sessions, and replace process-local limits with shared rate limits. The demo keeps a bearer token in browser local storage. Use TLS and avoid storing sensitive real addresses in public demos. The current service has no payment or dispatch integration.
