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

A cart contains one restaurant. The server looks up prices and restaurant IDs from its own catalogue. It enforces city, open status, quantities, diet and allergen exclusions at mutation, preview and checkout. A failed swap rolls back. Saving a profile clears cart, preview and conversation state. Searches can only narrow profile constraints.

Vegetarian allows veg, Jain also requires the Jain flag, eggetarian allows veg and egg, and nonveg permits all categories. An allergen exclusion always wins. Unknown profile allergens are rejected. Checks are limited to the dataset labels. There is no kitchen cross-contact information.

Travel time is the ceiling of three minutes per kilometre using a local equirectangular distance estimate. Coordinates default to the selected city centre. A dish ETA adds prep minutes. Cart ETA uses the slowest dish, assuming parallel preparation. The catalogue’s is_open flag is authoritative. Prices are rupees with no simulated fees.

The simulator computes status from elapsed wall time at read time, so it survives restarts without a background worker. Every 15 seconds the order advances through PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY and DELIVERED. Cancellation is available during the first two stages. The SSE route compares snapshots every three seconds and emits changes. The browser reconnects after 90 seconds. Simulation time is accelerated independently of the estimated delivery time.

## Consent and planning

A prompt cannot make an order atomic or prevent reuse across clients. Preview stores an opaque ID, five-minute expiry and the exact server-computed cart snapshot for the authenticated user. Every cart change invalidates it. Placement recomputes the cart, compares it to the snapshot and checks ownership and expiry inside the same transaction that writes an order and clears the cart. A concurrent replay fails. For totals above the default budget or strictly above ₹2,000, the first approval rotates the ID and creates no order. The second ID retains the original deadline. An external MCP client is responsible for actually showing the preview and collecting human consent. The server can verify its ID protocol, but cannot observe a human speaking to a third-party assistant.

Genie uses a bounded planner in `agent.py`. It resolves the current cart, keeps quantity and filters across turns, searches compatible local menus, ranks candidates and calls the MCP registry directly. A missing referent such as “make it two” with an empty cart prompts one question. For an unavailable dish or cuisine with an empty cart, Genie can search open local menus again with the same diet, allergen, quantity, timing, spice and explicit price constraints. It prefers a shared main ingredient and identifies a change from dessert to savoury food. A quote expires after five minutes. Accepting it adds the quoted item for review, subject to an atomic empty-cart and maximum-total check. A separate yes is required for checkout. If the second search returns nothing, Genie asks what to change and issues no offer or confirmation. A yes attached to a pending checkout can call place_order. Generated model text has no access to this branch. An optional Gemini paraphrase helps with unfamiliar phrasing. Deterministic parsing can miss compound requests, unusual spellings or multiple simultaneous edits.

## Operations

This is simulated commerce. For a public production service, move guest issuance behind abuse controls, expire inactive guest data, use an external identity provider or hardened browser sessions, and replace process-local limits with shared rate limits. The demo keeps a bearer token in browser local storage. Use TLS and avoid storing sensitive real addresses in public demos. The current service has no payment or dispatch integration.
