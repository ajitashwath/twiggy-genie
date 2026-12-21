"""Exercise opt-in substitutions separately from the exact-request benchmark."""

import json
import sys
from pathlib import Path

import httpx


def catalogue(name):
    rows = json.loads(
        Path("twiggy_genie_v1", name + ".json").read_text(encoding="utf8")
    )
    return {row["id"]: row for row in rows}


cases = catalogue("intents")
restaurants = catalogue("restaurants")
dishes = catalogue("dishes")
missing = (5, 15, 20, 29, 34)


def check(client, case_id):
    case = cases[case_id]
    profile = case["profile"]
    token = (
        client.post("/api/eval/token", json=profile).raise_for_status().json()["token"]
    )
    client.headers["Authorization"] = "Bearer " + token

    def send(text):
        lines = (
            client.post("/api/chat", json={"message": text})
            .raise_for_status()
            .text.splitlines()
        )
        return [json.loads(line) for line in lines]

    def get(path):
        return client.get("/api/" + path).raise_for_status().json()

    events = send(case["text"])
    assert not get("cart")["items"] and not get("orders")
    assert not any(e["event"] == "preview" for e in events)
    offers = [e["data"] for e in events if e["event"] == "alternative"]
    reply = "".join(e["data"] for e in events if e["event"] == "text")
    assert reply.count("?") == 1 and profile["city"] in reply
    if case_id == 34:
        assert not offers and any(e["event"] == "unavailable" for e in events)
        assert not any(
            restaurants[d["restaurant_id"]]["city"] == profile["city"]
            and restaurants[d["restaurant_id"]]["is_open"]
            and d["price"] < 150
            and d["veg_type"] == "veg"
            and "tree_nut" not in d["allergens"]
            for d in dishes.values()
        )
        send("yes")
        assert not get("cart")["items"] and not get("orders")
        return "No eligible item. Cart stayed empty after yes."

    (offer,) = offers
    dish = dishes[offer["dish"]["id"]]
    venue = restaurants[dish["restaurant_id"]]
    assert venue["city"] == profile["city"] and venue["is_open"]
    assert set(dish["allergens"]).isdisjoint(profile["allergens"])
    assert profile["diet"] != "veg" or dish["veg_type"] == "veg"
    count = 10 if case_id == 5 else 2 if case_id in (15, 29) else 1
    assert offer["quantity"] == count and offer["total"] == count * dish["price"]
    assert dish["name"] in reply and str(offer["total"]) in reply
    if case_id == 20:
        assert offer["total"] < 150 and "savoury" in reply
    else:
        assert ("paneer" if case_id == 5 else "chicken") in dish["name"].lower()
    if case_id == 5:
        # The cheapest paneer substitute can fall below ₹2,000. It still
        # exceeds this profile's default budget and needs two approvals.
        assert offer["total"] > profile["budget"] and "two approvals" in reply

    # Accept only the change of dish, then check the exact quote before checkout.
    events = send("yes")
    assert any(e["event"] == "preview" for e in events) and not get("orders")
    cart = get("cart")
    (line,) = cart["items"]
    assert (
        line["id"] == dish["id"]
        and line["quantity"] == count
        and cart["total"] == offer["total"]
    )
    send("yes")
    extra = offer["total"] > profile.get("budget", 500) or offer["total"] > 2000
    if extra:
        assert not get("orders")
        send("yes")
    (order,) = get("orders")
    assert order["items"] == cart["items"] and order["total"] == cart["total"]
    return f"{count} x {dish['name']}, INR {offer['total']}, {1 + int(extra)} checkout approval(s)"


if __name__ == "__main__":
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    with httpx.Client(base_url=base, timeout=60) as client:
        for case_id in missing:
            print(case_id, check(client, case_id))
