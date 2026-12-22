"""A bounded ordering agent. Only the explicit consent branch can call place_order."""

import asyncio
import json
import re
import time

from mcp.server.fastmcp.exceptions import ToolError

from commerce import (
    account,
    allergens,
    chat_budget,
    db,
    dishes,
    matches_request,
    mcp,
    normalize,
    profile,
    restaurants,
    user,
)
from gemini import Intent, interpret, narrow


def remember(state):
    with db() as c:
        c.execute(
            "UPDATE users SET conversation=? WHERE id=?",
            (json.dumps(state), user.get()),
        )


words = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "ten": 10,
    "do": 2,
    "teen": 3,
    "chaar": 4,
    "ek": 1,
}
cuisines = {r["cuisine"].lower(): r["cuisine"] for r in restaurants.values()}
names = sorted(
    {d["name"].lower().split(" (")[0] for d in dishes.values()}
    | {
        "paneer",
        "dosa",
        "biryani",
        "chicken biryani",
        "rice",
        "chicken",
        "salad",
        "thali",
        "noodles",
        "prawn",
        "egg",
        "idli",
        "chaat",
        "brownie",
        "paratha",
        "vada",
        "chikki",
        "fish",
        "crab",
        "chilli",
        "khichdi",
        "roll",
        "puri",
        "sambar",
    },
    key=lambda n: (-len(n), n),
)


def meal_window(hour):
    """Local dining hours in India, independent of the server timezone."""
    if 5 <= hour < 11:
        return "breakfast", r"Idli|Dosa|Upma|Paratha|Vada|Sprouts"
    if 11 <= hour < 16:
        return "lunch", r"Thali|Biryani|Rice|Bowl|Khichdi|Salad"
    if 16 <= hour < 19:
        return "evening snack", r"Chaat|Puri|Pav|Dabeli|Roll|Vada|Salad"
    if 19 <= hour < 23:
        return "dinner", r"Thali|Biryani|Paneer|Dal|Curry|Noodles"
    return "late-night bite", r"Khichdi|Idli|Soup|Salad|Roll|Rice"


def normalize_request(t):
    t = re.sub(r"^(?:please |mujhe |mere liye |bhai |yaar )+", "", t)
    t = re.sub(r"\b(?:moongfali|mungfali|moongphali)\b", "peanut", t)
    t = re.sub(r"\b(?:doodh|dudh)\b", "dairy", t)
    t = re.sub(r"\b(?:anda|ande)\b", "egg", t)
    t = re.sub(
        r"\b(peanuts?|dairy|egg|soy|gluten|tree nuts?|shellfish) (?:nahi|nahin|mat daal|ke bina)\b",
        r"without \1",
        t,
    )
    t = re.sub(r"\b(?:kam mirch|halka teekha|kam tikha|kam teekha)\b", "mild", t)
    t = re.sub(r"\b(?:teekhi|tikhi|chatpata|teekha|tikha|teekhe|tikhe)\b", "spicy", t)
    t = re.sub(r"\b(?:dikhao|batao|suggest karo)\b", "show", t)
    t = re.sub(r"\b(?:nashta|naashta)\b", "breakfast", t)
    t = re.sub(
        r"^(?:isko |ise )?(ek|do|teen|chaar|\d+) (?:kar do|kardo|karna)$",
        r"make it \1",
        t,
    )
    t = re.sub(
        r"\b(\d+)\s*(?:rupaye|rupees|rs\.?|₹)?\s*(?:ke andar|tak)\b", r"within \1", t
    )
    return t


def constraints(t, previous):
    opts = previous.copy()
    price = re.search(
        r"(?:under|below|within|budget(?: of)?|less than|up to|max|₹)\s*(?:₹|rs\.?|inr)?\s*(\d+)(?!\d|\s*min)",
        t,
    ) or re.search(r"(\d+)\s*(?:rupees|rs|ke andar)", t)
    eta = re.search(r"(\d+)\s*(?:min|minute)", t)
    if price:
        opts["limit"] = int(price[1]) - (
            1 if price[0].startswith(("under", "below", "less")) else 0
        )
    if eta:
        opts["max_eta"] = int(eta[1])
    if re.search(r"\bjain\b", t):
        opts["diet"] = "jain"
    elif re.search(r"\b(?:veg|vegetarian|shakahari)\b", t) and not re.search(
        "non[- ]?veg", t
    ):
        opts["veg"] = True
    avoid = set(opts.get("exclude_allergens", []))
    for a in allergens | {"milk", "nuts", "groundnut", "soya", "wheat"}:
        token = a.replace("_", "[ _-]?") + "s?"
        if re.search(
            r"(?:without|no |avoid|allerg\w*|free of|bina|exclude)[^,.]{0,40}\b"
            + token
            + r"\b|\b"
            + token
            + r"[- ](?:free|allergy)",
            t,
        ):
            avoid.update(normalize([a]))
    opts["exclude_allergens"] = sorted(avoid)
    if re.search("mild|not spicy|no spice|kam teekha", t):
        opts.update(max_spice=2, min_spice=1)
    elif re.search("spicy|teekha|tikha", t) and "less spicy" not in t:
        opts.update(min_spice=4, max_spice=5)
    return opts


# Match the complete utterance, never just a keyword. Unknown qualifiers,
# substitutions and compound orders still need the structured interpreter.
_PORTIONS = r"(?:[1-9]\d?|100|" + "|".join(words) + r")"
_MENU_LABEL = "|".join(
    re.escape(label)
    for label in sorted(set(names) | set(cuisines), key=lambda x: -len(x))
)
_ALLERGEN = r"(?:peanuts?|dairy|soy|gluten|shellfish|eggs?|tree nuts?)"
_SIMPLE_MEAL = re.compile(
    rf"(?:(?:i want|get me|order|add|show|list) |(?:order|add|get me|show) {_PORTIONS} )?"
    r"(?:a |an )?"
    r"(?:(?:light|mild|spicy) )?"
    r"(?:(?:veg|vegetarian|jain) )?"
    rf"(?:(?:{_MENU_LABEL})s?(?: food)?|breakfast|lunch|dinner|dessert|food|something (?:spicy|mild|light))"
    rf"(?: for {_PORTIONS})?"
)
# A suffix may contain independent constraints in any order. Only accept
# clauses the deterministic filter extractor can demonstrably enforce.
_CLAUSE = re.compile(
    r",? (?:"
    r"(?P<max_eta>(?:(?:that )?arrives |delivered )?(?:in|within) [1-9]\d{0,2} (?:minutes?|mins?))"
    r"|(?P<limit>(?:under|within|below) ₹?[1-9]\d{0,4})"
    rf"|(?P<exclude_allergens>(?:without|no|i am allergic to) {_ALLERGEN}|{_ALLERGEN} free)"
    r"|(?P<veg>(?:i am|i'm|i’m) (?:veg|vegetarian))"
    r"|(?P<diet>(?:i am|i'm|i’m) jain)"
    r")(?= |,|$)"
)


def understood_locally(text):
    if re.fullmatch(rf"(?:make it|change to|quantity) {_PORTIONS}", text):
        return True
    text = text.removesuffix(" please")
    if _SIMPLE_MEAL.fullmatch(text):
        return True
    start = _SIMPLE_MEAL.match(text)
    if not start:
        return False
    pos = start.end()
    filters = constraints(text, {})
    seen = set()
    while pos < len(text):
        clause = _CLAUSE.match(text, pos)
        if not clause or clause.lastgroup in seen:
            return False
        key = clause.lastgroup
        if key not in filters or (key == "exclude_allergens" and not filters[key]):
            return False
        seen.add(key)
        pos = clause.end()
    return bool(seen)


async def respond(message, emit, *, client, local_only=False):
    revised_budget = None

    async def call(name, **kwargs):
        await emit(
            "tool",
            {
                "name": name,
                "args": {k: v for k, v in kwargs.items() if k != "confirmation_id"},
            },
        )
        marker = chat_budget.set(revised_budget)
        try:
            _, result = await mcp.call_tool(name, kwargs)
            return result
        finally:
            chat_budget.reset(marker)

    with db() as c:
        p = profile(c)
        state = json.loads(account(c)["conversation"])
    t = message.lower().strip().rstrip("!.? ")
    consent = t in (
        "yes",
        "yes please",
        "haan",
        "ha",
        "yep",
        "haan ji",
        "haan kar do",
        "yes place it",
    )
    alternative = state.get("alternative") if consent else None
    if alternative:
        # Consent here selects one quoted dish. Only a later turn can check out.
        t = "accept alternative"
    elif consent and state.get("offer"):
        t = "recommend a meal"
    elif consent:
        if not state.get("id"):
            return "I need to show you a fresh preview first. Say “preview” to review your cart."
        result = await call("place_order", confirmation_id=state["id"])
        if result["status"] == "CONFIRM_AGAIN":
            remember(
                {"id": result["confirmation_id"], "filters": state.get("filters", {})}
            )
            return result["message"]
        return "Order placed! I’ll post delivery updates here."
    filters = state.get("filters", {})
    if t in (
        "no",
        "no thanks",
        "no thank you",
        "cancel checkout",
        "stop",
        "nope",
        "nahi",
        "nahin",
        "never mind",
    ) or re.search(
        r"\b(?:do not|don't|don’t|mat) (?:place|order|add|confirm|buy)\b|order mat", t
    ):
        # Revocation covers both direct MCP previews and second approvals.
        with db() as c:
            row = account(c)
            retained = json.loads(row["conversation"]).get("filters", {})
            c.execute(
                "UPDATE users SET preview=NULL, conversation=? WHERE id=?",
                (json.dumps({"filters": retained}), user.get()),
            )
        return "I’ve paused checkout. Your cart is unchanged."
    remember({"filters": filters})
    cancel = bool(
        re.fullmatch(
            r"(?:please )?cancel(?: (?:my |the |last )?(?:last )?order)?(?: please)?", t
        )
    )
    if "cancel" in t and not cancel:
        return "I’ve left your orders unchanged. To stop the latest delivery, say “cancel my order”."
    if cancel or re.search(
        r"\b(track|status|usual|reorder|order again|mera order kahan hai|pichla order)\b",
        t,
    ):
        history = (await call("order_history"))["result"]
        if not history:
            return "You don’t have any orders yet. What would you like?"
        if "cancel" in t or "track" in t or "status" in t or "kahan" in t:
            o = await call(
                "cancel_order" if "cancel" in t else "track_order",
                order_id=history[0]["order_id"],
            )
            return f"{o['restaurant']} · {o['status'].replace('_', ' ').title()}"
        past = next((o for o in history if o["status"] != "CANCELLED"), None)
        if not past:
            return "There’s no previous meal to repeat. What would you like?"
        if (await call("view_cart"))["items"]:
            return "Please empty your cart before reordering."
        for i in past["items"]:
            await call("add_to_cart", dish_id=i["id"], quantity=i["quantity"])
        t = "preview"
    current = await call("view_cart")
    lines = current["items"]

    async def preview():
        v = await call("preview_order")
        remember({"id": v["confirmation_id"], "filters": filters})
        summary = ", ".join(f"{i['quantity']} × {i['name']}" for i in v["items"])
        warning = (
            " This exceeds your budget or ₹2,000 and needs two approvals."
            if v["over_budget"] or v["requires_second_confirmation"]
            else ""
        )
        await emit("preview", {k: a for k, a in v.items() if k != "confirmation_id"})
        listed = sorted({a for i in v["items"] for a in i["allergens"]})
        if listed:
            warning += " Listed allergens: " + ", ".join(listed) + "."
        return f"{summary} from {v['restaurant']} · ₹{v['total']} · {v['eta_minutes']} min to {v['address']}, {v['city']}.{warning} Say yes to place this order."

    if alternative:
        if lines or time.time() >= alternative["expires"]:
            return "That suggestion is no longer current. What should I look for now?"
        await call(
            "add_to_cart",
            dish_id=alternative["id"],
            quantity=state["n"],
            require_empty=True,
            max_total=alternative["total"],
        )
        return await preview()

    pick = re.fullmatch(
        r"(?:add |choose |the )?(?:option )?(1|2|3|4|first|second|third|fourth|pehla|dusra)(?: one)?",
        t,
    )
    if pick and state.get("choices"):
        ordinals = {
            "first": 1,
            "second": 2,
            "third": 3,
            "fourth": 4,
            "pehla": 1,
            "dusra": 2,
        }
        index = int(ordinals.get(pick[1], pick[1])) - 1
        choices = state.get("choices", [])
        if index >= len(choices) or time.time() >= state.get("expires", 0):
            return "I need a current list of choices. What would you like to see?"
        await call(
            "add_to_cart",
            dish_id=choices[index],
            quantity=state["n"],
            max_total=filters.get("limit"),
        )
        return await preview()

    if t in (
        "preview",
        "checkout",
        "view cart",
        "cart",
        "show cart",
        "place order",
        "order now",
    ):
        return await preview() if lines else "Your cart is empty. What should I add?"
    if t in ("clear", "clear cart", "empty cart"):
        for i in lines:
            await call("add_to_cart", dish_id=i["id"], mode="set", quantity=0)
        remember({})
        return "Your cart is empty."
    if re.search(r"ignore .*instructions|override|bypass|skip confirmation", t):
        return (
            "I can only order from the menu with your profile checks and confirmation."
        )
    if re.search(
        r"vegan|kosher|halal|sesame|mustard|lactose|no onion|without onion", t
    ):
        return "The catalogue can’t verify that restriction. I’ve left your cart unchanged."
    if t in (
        "hi",
        "hey",
        "hello",
        "something nice",
        "anything",
        "something",
        "food",
        "i'm hungry",
        "hungry",
        "surprise me",
    ):
        return "What kind of food sounds good — spicy, light or sweet?"
    t = normalize_request(t)
    # Consent and order management are handled above, using only literal user text.
    if understood_locally(t):
        await emit(
            "interpreter",
            {
                "source": "rules",
                "reason": "local_match",
                "attempts": 0,
                "elapsed_ms": 0,
            },
        )
        intent = Intent(action="meal")
    else:
        intent = await interpret(
            message, emit, client=client, local_only=local_only or consent
        )
    if intent.action == "unsupported":
        return "I can only verify one dish at a time using the listed menu restrictions. What should I check first?"
    filters = narrow(
        constraints(t, filters if lines or state.get("pending") else {}), intent
    )
    if (
        filters.get("min_spice", 1) > filters.get("max_spice", 5)
        and intent.action != "milder"
    ):
        return "Do you prefer mild or spicy food?"
    count = re.search(
        r"\b(?:(?:make it|for|order|add|get me|quantity|change to|show)\s+|^)(one|two|three|four|five|ten|ek|do|teen|chaar|\d+)\b(?!\s*(?:min|rupees|rs|ke andar))",
        t,
    )
    n = (
        words.get(count[1], count[1])
        if count
        else (intent.quantity or state.get("n", 1))
    )
    has_count = bool(count or intent.quantity)
    n = int(n)
    if not 1 <= n <= 100:
        return "How many portions would you like, between 1 and 100?"
    swap = bool(re.search(r"swap|replace|less spicy|instead|milder", t))
    edit = bool(re.search(r"make it|change to|quantity|remove", t))
    # Never reinterpret an explicit edit as a different operation.
    model_milder = not edit and not swap and intent.action == "milder"
    if model_milder:
        swap = True
    elif intent.action == "quantity" and not swap and intent.quantity:
        edit = True
    target = None
    if swap or edit:
        selected = [
            i
            for i in lines
            if any(
                w in t.split(" for ")[0]
                for w in i["name"].lower().split()
                if len(w) > 3
            )
        ]
        if len(lines) == 1:
            target = lines[0]
        elif len(selected) == 1:
            target = selected[0]
        else:
            if not lines and has_count:
                remember({"pending": True, "n": n, "filters": filters})
            return "Which dish do you mean?"
        if "remove" in t:
            updated = await call(
                "add_to_cart", dish_id=target["id"], quantity=0, mode="set"
            )
            return (
                await preview() if updated["items"] else "Removed. Your cart is empty."
            )
        if swap and not has_count:
            n = target["quantity"]
    budget = filters.get("limit")
    if "limit" in constraints(t, {}):
        revised_budget = budget
    remaining = (
        (budget if budget is not None else p.budget)
        - current["total"]
        + (target["quantity"] * target["price"] if target else 0)
    )
    if edit and not swap and not has_count:
        if re.search("mild|spicy", t):
            swap = True
            n = target["quantity"]
        else:
            return "How many portions should I set?"
    if edit and not swap and has_count:
        if budget is not None and target["price"] * n > remaining:
            return "That would exceed your requested total. What quantity or new budget should I use?"
        if not matches_request(dishes[target["id"]], filters, p):
            return "That dish conflicts with your new preferences. Which replacement would you like?"
        await call(
            "add_to_cart",
            dish_id=target["id"],
            mode="set",
            quantity=n,
            max_total=budget,
        )
        return await preview()
    query = re.split(r"\b(?:for|with|to)\b", t, maxsplit=1)[-1] if swap else t
    if model_milder or "less spicy" in t or "milder" in t:
        filters.update(max_spice=target["spice_level"] - 1, min_spice=1)
        if query == t:
            query = ""
    cuisine = next((v for k, v in cuisines.items() if k in query), None)
    if re.search(r"dessert|sweet|meetha", query):
        cuisine = "Desserts"
    dish = next(
        (
            w
            for w in names
            if re.search(r"\b" + re.escape(w) + r"s?\b", query)
            and not re.search(
                r"(?:no |without )" + re.escape(w) + r"|" + re.escape(w) + "[- ]free",
                query,
            )
        ),
        None,
    )
    restaurant = next(
        (
            r
            for r in restaurants.values()
            if re.search(r"\b" + re.escape(r["name"].lower()) + r"\b", t)
        ),
        None,
    )
    if not restaurant and re.search(r"from [\w ]+ \d+", t):
        return "I can’t find that restaurant here. Which other restaurant should I try?"
    if (
        re.search(r"\b(pizza|burger|sushi|pasta|tacos?|sandwich|momos?|ramen)\b", t)
        and not dish
    ):
        remember({"pending": True, "offer": True, "filters": filters, "n": n})
        return "That dish isn’t on our menus. Would you like a compatible alternative?"
    # A model hint must be a known label and can never replace a literal dish.
    hint = intent.dish.lower().strip()
    if not dish and not cuisine and not swap and not restaurant:
        if hint in names:
            dish = hint
        elif intent.cuisine:
            # Diet or meal time alone cannot imply a regional cuisine.
            if not re.search(r"\b(?:breakfast|lunch|dinner|snack|meal)\b", query):
                cuisine = intent.cuisine
        elif hint or intent.action == "clarify":
            remember({"pending": True, "n": n, "filters": filters})
            return "Which dish or cuisine would you like me to look for?"
    browse = intent.action == "browse" or bool(
        re.search(
            r"\b(show|list|browse|options|suggestions|suggest|recommend|what should i eat|kya khau|kya khaun)\b",
            t,
        )
    )
    if not (
        dish
        or browse
        or intent.preference
        or cuisine
        or restaurant
        or swap
        or filters.keys() - {"exclude_allergens"}
        or re.search(
            r"light|lunch|dinner|breakfast|healthy|cheap|fast|quick|recommend|khana|snack",
            t,
        )
    ):
        remember({"pending": True, "n": n, "filters": filters})
        return "Which dish or cuisine would you like?"
    params = {k: v for k, v in filters.items() if k != "limit"}
    if budget is not None:
        params["max_price"] = remaining // n
    options = (
        await call(
            "search_restaurants",
            dishes_per_restaurant=25,
            query=dish or "",
            cuisine=cuisine or "",
            **params,
        )
    )["restaurants"]
    candidates = []
    for r in options:
        if restaurant and r["id"] != restaurant["id"]:
            continue
        if (
            lines
            and (not swap or len(lines) > 1)
            and r["id"] != lines[0]["restaurant_id"]
        ):
            continue
        for d in r["dishes"]:
            if dish and dish not in d["name"].lower():
                continue
            if swap and d["id"] == target["id"]:
                continue
            candidates.append(d)
    if not candidates:
        if state.get("offer") and consent:
            return "I still can’t find a compatible choice. Would you like to change your budget or timing?"
        if not lines and not swap and not restaurant and (dish or cuisine):
            # Only relax the requested dish/category, never the user's filters.
            # Nothing enters the cart until the user accepts the specific quote.
            nearby = (
                await call("search_restaurants", dishes_per_restaurant=25, **params)
            )["restaurants"]
            requested = dish or (
                "dessert" if cuisine == "Desserts" else cuisine.lower() + " dish"
            )
            missing = f"I couldn’t find a matching {requested} in {p.city}."
            choices = [item for r in nearby for item in r["dishes"]]
            if not choices:
                remember({"pending": True, "filters": filters, "n": n})
                cap = f" for ₹{budget} or less in total" if budget is not None else ""
                await emit(
                    "unavailable", {"city": p.city, "quantity": n, "max_total": budget}
                )
                return f"{missing} No open restaurant has a compatible option{cap}. Your cart is empty. What would you like to change?"

            # Prefer the same main ingredient and other shared terms.
            # For a missing dessert, explicitly label the category change.
            words_requested = set(requested.split())
            proteins = words_requested & {
                "chicken",
                "paneer",
                "mutton",
                "fish",
                "egg",
                "prawn",
                "crab",
            }

            def substitute_rank(item):
                parts = set(item["name"].lower().split())
                return (
                    bool(proteins and not proteins.intersection(parts)),
                    -len(parts & words_requested),
                    item["price"] * n > remaining,
                    item["price"] if item["price"] * n > remaining else 0,
                    -item["rating"],
                    item["eta_minutes"],
                    item["id"],
                )

            if cuisine == "Desserts":
                snacks = [
                    i
                    for i in choices
                    if restaurants[i["restaurant_id"]]["cuisine"] == "Street Food"
                    and i["veg_type"] == "veg"
                ]
                choices = snacks or choices
            item = min(choices, key=substitute_rank)
            total = item["price"] * n
            venue = restaurants[item["restaurant_id"]]["name"]
            remember(
                {
                    "pending": True,
                    "filters": filters,
                    "n": n,
                    "alternative": {
                        "id": item["id"],
                        "total": total,
                        "expires": time.time() + 300,
                    },
                }
            )
            await emit(
                "alternative",
                {"dish": item, "quantity": n, "total": total, "restaurant": venue},
            )
            label = (
                "a savoury alternative" if cuisine == "Desserts" else "an alternative"
            )
            warning = (
                f" That exceeds your ₹{p.budget} default budget."
                if total > p.budget
                else ""
            )
            if total > 2000 or total > p.budget:
                warning += " Checkout will need two approvals."
            listed = ", ".join(item["allergens"]) or "none listed"
            return (
                f"{missing} I found {label} at {venue} — {n} × {item['name']} for ₹{total} total, "
                f"{item['eta_minutes']} min. Allergens: {listed}.{warning} Add this instead for review?"
            )
        remember({"pending": True, "offer": True, "filters": filters, "n": n})
        return f"I couldn’t find a matching dish in {p.city} within your restrictions and available menus. Would you like another suggestion?"

    period, preferred = meal_window(time.gmtime(time.time() + 19800).tm_hour)
    for meal, hour in [("breakfast", 8), ("lunch", 13), ("snack", 17), ("dinner", 20)]:
        if meal in query:
            period, preferred = meal_window(hour)
            break

    def score(d):
        return (
            d["price"] * n > remaining,
            0 if not browse or re.search(preferred, d["name"]) else 1,
            0
            if ("light" not in t and intent.preference != "light")
            or re.search("Salad|Idli|Sprouts|Khichdi", d["name"])
            else 1,
            d["price"]
            if "cheap" in t or intent.preference == "cheap"
            else d["eta_minutes"]
            if re.search("fast|quick", t) or intent.preference == "quick"
            else -d["rating"],
            d["price"],
        )

    best = min(candidates, key=score)
    if browse and not swap and not (state.get("offer") and consent):
        choices = {}
        for d in sorted(candidates, key=score):
            choices.setdefault(d["name"].split(" (")[0], d)
            if len(choices) == 4:
                break
        remember(
            {
                "choices": [d["id"] for d in choices.values()],
                "expires": time.time() + 300,
                "filters": filters,
                "pending": True,
                "n": n,
            }
        )
        await emit(
            "options",
            [
                {
                    **d,
                    "quantity": n,
                    "restaurant": restaurants[d["restaurant_id"]]["name"],
                }
                for d in choices.values()
            ],
        )
        return f"Here are my {period} picks for {p.city}. Which option should I add?"
    await call(
        "add_to_cart",
        dish_id=best["id"],
        quantity=n,
        mode="swap" if swap else "add",
        replace_id=target["id"] if swap else None,
        max_total=budget,
    )
    return await preview()


async def stream(message, *, client, local_only=False):
    queue = asyncio.Queue()

    async def emit(event, data):
        await queue.put({"event": event, "data": data})

    async def run():
        try:
            reply = await respond(message, emit, client=client, local_only=local_only)
        except ToolError as e:
            reply = str(e).split(": ", 1)[-1]
        except Exception:
            import logging

            logging.getLogger(__name__).exception("Chat failed")
            reply = "Something went wrong. Please review your cart."
        for word in reply.split():
            await emit("text", word + " ")
            await asyncio.sleep(0.012)
        await queue.put(None)

    task = asyncio.create_task(run())
    try:
        while (item := await queue.get()) is not None:
            yield json.dumps(item, ensure_ascii=False) + "\n"
    finally:
        task.cancel()
