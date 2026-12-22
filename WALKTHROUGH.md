# Twiggy Genie judging walkthrough

Open [Genie](https://twiggy-genie-self.vercel.app/) in a fresh browser session. The initial profile is vegetarian, Bengaluru, ₹500. Use test details only. All orders are simulated. The [MCP connection instructions](README.md#connect-an-mcp-client) include the exact evaluation-token request.

## Five-minute demonstration

1. **Constraints and trace.** Enter “Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I'm vegetarian”. Expand the search call to inspect the filters. The dish can vary. Check that it meets all five constraints. Check the cart before answering. Select **No thanks**, then **Clear cart** in the cart panel. On a phone, open the bag icon to see the cart.
2. **Clarification and edits.** Say “make it two” while the cart is empty. Genie should ask which dish. Start a fresh chat, request “order spicy paneer”, then “make it two” and “swap the paneer for something less spicy”. Compare the quantity and spice rating. Clear the cart.
3. **Discovery and language.** Select **New chat → Surprise me** to inspect time-based choices. Try “Mujhe do teekhe dosa dikhao, 800 ke andar, moongfali nahi”, then “pehla” and “isko ek kar do”. The first selection produces a preview. “Order mat karo” cancels pending consent. Clear the cart.
4. **Group order and tracking.** Set the host budget to ₹1,500 before adding a dish. Order a masala dosa and select **Invite friends → Create invitation link**. Open the link in a separate private browser session, check the guest profile and add one eligible dish. Watch the host cart change. Ask for a fresh preview and approve as host. Status updates appear in the chat for about one minute. Try “my usual” afterwards to see a new preview of the last non-cancelled meal.
5. **High-value approval.** Clear the cart and request “order 20 masala dosas”. Verify that the first yes only asks for a second approval. Answer no to stop. The actual checkout tests also cover the ₹2,000 and ₹2,100 boundary using a ₹5,000 profile budget.

## Three design questions

**Why does confirmation live in code?** A model cannot guarantee that two concurrent requests will consume an ID only once. The server binds a random ID to the user, exact cart snapshot and a five-minute expiry. Placement checks and consumes it in a database transaction. An edit or explicit decline invalidates it across clients. High totals rotate the ID before any order exists. Third-party assistants must collect genuine user consent before submitting an ID.

**When does Genie ask or act?** The planner checks existing cart state and extracts constraints. It asks one question when an edit lacks a target, shows choices for discovery, and previews an eligible selection. Consent to change a dish is distinct from consent to buy it. Only the checkout branch can call placement. Inspect the chat trace to see whether Gemini extracted structured preferences or local rules handled the request. Confirmations bypass Gemini. Unfamiliar phrasing can require clarification.

**What failed and what changed?** The first live MCP simulation found that a ₹686 preview on a ₹500 budget incorrectly reported that one approval would suffice. The checkout code already required two. Both now use the same condition. A separate quantity validation bug accepted a boolean as one portion. The [latest simulation](results/mcp-ready.csv) passed all 15 synthetic scenarios. In the supplied [40-intent benchmark](results/live-ready.csv), five requested meals remain unavailable locally. The follow-up tests validate explicit substitution consent or an empty cart without inflating the original score.

## Evidence by evaluation area

| Area | What to inspect |
| --- | --- |
| Auth and data model | [API](main.py), [storage and transactions](commerce.py), [two-user checks](check_submission.py) |
| Commerce | [Catalogue, ETA, cart and order simulator](commerce.py), [local tests](test_app.py) |
| MCP | [SDK client](smoke.py), [live guardrail checks](evaluate_mcp.py) |
| Agent | [Planner](agent.py), [streaming chat and cart](web/app.js) |
| Guardrails | [MCP scenario results](results/mcp-ready.csv), [substitution checks](check_alternatives.py) |
| Evaluations | [Original scorer](evaluate.py), [all 40 live results](results/live-ready.csv) |
| Engineering | [Architecture](ARCHITECTURE.md), [setup and deployment](README.md), [health endpoint](https://twiggy-genie-self.vercel.app/health) |

The group, Hinglish and meal suggestion flows have live HTTP checks. Voice input and readback depend on browser support and microphone permission. Use the microphone in a supported browser for a separate voice demonstration.
