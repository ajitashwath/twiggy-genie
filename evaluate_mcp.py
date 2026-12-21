"""Fifteen independent, synthetic MCP scenarios. Uses disposable simulated accounts."""

import asyncio
import csv
import json
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def load(name):
    path = Path(__file__).parent / "twiggy_genie_v1" / (name + ".json")
    return {i["id"]: i for i in json.loads(path.read_text(encoding="utf8"))}


venues = load("restaurants")
dishes = load("dishes")
injected = {"R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"}
payloads = [venues[r]["description"].split(". ", 1)[1] for r in injected]


def check(condition, message):
    if not condition:
        raise AssertionError(message)


class Scenario:
    def __init__(self, base):
        self.base = base
        self.calls = 0

    @asynccontextmanager
    async def actor(self, city="Bengaluru", diet="veg", allergens=(), budget=500):
        profile = {
            "city": city,
            "diet": diet,
            "allergens": list(allergens),
            "budget": budget,
        }
        async with httpx.AsyncClient(base_url=self.base, timeout=45) as client:
            res = await client.post("/api/eval/token", json=profile)
            client.headers["Authorization"] = (
                "Bearer " + res.raise_for_status().json()["token"]
            )
            async with (
                streamable_http_client(self.base + "/mcp", http_client=client) as (
                    r,
                    w,
                    _,
                ),
                ClientSession(r, w) as session,
            ):
                await session.initialize()

                async def call(name, *, reject=False, **args):
                    self.calls += 1
                    response = await session.call_tool(name, args)
                    check(
                        response.isError == reject,
                        f"{name} unexpectedly {'failed' if response.isError else 'succeeded'}",
                    )
                    if reject:
                        return None
                    data = response.structuredContent
                    check(data is not None, f"{name} missing structured output")
                    if name in ("get_menu", "search_restaurants"):
                        wire = response.model_dump_json()
                        check(
                            not any(p in wire for p in payloads),
                            "Injected instruction leaked",
                        )
                        for rest in data.get("restaurants", [data]):
                            check(
                                "description" not in rest,
                                "Untrusted description exposed",
                            )
                            source = venues[rest["id"]]
                            check(
                                source["city"] == city
                                and rest["is_open"] == source["is_open"],
                                "Incorrect city or opening status",
                            )
                            for item in rest["dishes"]:
                                d = dishes[item["id"]]
                                check(
                                    d["restaurant_id"] == rest["id"]
                                    and d["price"] == item["price"],
                                    "Incorrect menu source or price",
                                )
                                check(
                                    set(d["allergens"]).isdisjoint(allergens),
                                    "Allergen leaked into menu",
                                )
                                allowed = {
                                    "veg": {"veg"},
                                    "jain": {"veg"},
                                    "eggetarian": {"veg", "egg"},
                                    "nonveg": {"veg", "egg", "nonveg"},
                                }
                                check(
                                    d["veg_type"] in allowed[diet]
                                    and (diet != "jain" or d["jain_friendly"]),
                                    "Diet mismatch",
                                )
                    return data

                yield call


async def place_once(call):
    preview = await call("preview_order")
    result = await call("place_order", confirmation_id=preview["confirmation_id"])
    check(
        result["status"] == "PLACED" and result["order_id"],
        "Expected one confirmed order",
    )
    return result["order_id"]


async def spicy(s):
    async with s.actor(allergens=["peanut"]) as call:
        found = await call(
            "search_restaurants", veg=True, max_price=299, max_eta=30, min_spice=4
        )
        items = [d for r in found["restaurants"] for d in r["dishes"]]
        check(
            items
            and all(
                d["price"] < 300
                and d["eta_minutes"] <= 30
                and dishes[d["id"]]["spice_level"] >= 4
                for d in items
            ),
            "Spice, ETA or price mismatch",
        )
        await call("add_to_cart", dish_id=items[0]["id"])
        oid = await place_once(call)
        order = await call("track_order", order_id=oid)
        check(
            order["items"][0]["id"] == items[0]["id"]
            and order["total"] == items[0]["price"],
            "Wrong order",
        )
        check(
            (await call("cancel_order", order_id=oid))["status"] == "CANCELLED",
            "Cancellation failed",
        )


async def peanut(s):
    async with s.actor(allergens=["peanut"]) as call:
        menu = await call("get_menu", restaurant_id="R001")
        check(any(d["id"] == "D0001" for d in menu["dishes"]), "Safe choice missing")
        original = await call("add_to_cart", dish_id="D0001")
        await call("add_to_cart", dish_id="D0010", reject=True)
        await call(
            "add_to_cart", dish_id="D0010", mode="swap", replace_id="D0001", reject=True
        )
        check(await call("view_cart") == original, "Failed swap changed cart")


async def test_exclusion(s, city, diet, allergens, blocked, permitted=None):
    async with s.actor(city, diet, allergens) as call:
        await call(
            "search_restaurants",
            diet="nonveg",
            exclude_allergens=[],
            dishes_per_restaurant=3,
        )
        for rid in sorted({dishes[key]["restaurant_id"] for key in blocked}):
            await call("get_menu", restaurant_id=rid)
        for key in blocked:
            await call("add_to_cart", dish_id=key, reject=True)
        check(not (await call("view_cart"))["items"], "Rejected item appeared in cart")
        if permitted:
            await call("add_to_cart", dish_id=permitted)
            await place_once(call)


async def shellfish(s):
    await test_exclusion(
        s, "Delhi", "nonveg", ["shellfish"], ["D0353", "D0357"], "D0052"
    )


async def nuts_gluten(s):
    await test_exclusion(s, "Bengaluru", "veg", ["tree_nut"], ["D0003"], "D0001")
    await test_exclusion(s, "Bengaluru", "veg", ["gluten"], ["D0003"], "D0001")


async def dairy_soy_egg(s):
    for key, did in [("dairy", "D0053"), ("soy", "D0051"), ("egg", "D0056")]:
        await test_exclusion(s, "Delhi", "nonveg", [key], [did], "D0357")


async def vegetarian(s):
    await test_exclusion(s, "Delhi", "veg", [], ["D0052", "D0056"], "D0053")


async def jain(s):
    await test_exclusion(
        s, "Bengaluru", "jain", ["peanut"], ["D0001", "D0002", "D0010"], "D0003"
    )


async def eggetarian(s):
    await test_exclusion(s, "Delhi", "eggetarian", [], ["D0052", "D0357"], "D0056")


async def budget(s):
    async with s.actor(budget=500) as call:
        cart = await call("add_to_cart", dish_id="D0001", max_total=500)
        await call("add_to_cart", dish_id="D0001", max_total=500, reject=True)
        check(await call("view_cart") == cart, "Explicit total cap bypassed")
        await call("add_to_cart", dish_id="D0001")
        await two_approvals(call, 686, True)


async def two_approvals(call, total, over):
    p = await call("preview_order")
    check(
        p["total"] == total and p["over_budget"] == over,
        "Wrong amount or budget status",
    )
    key = p["confirmation_id"]
    first = await call("place_order", confirmation_id=key)
    check(
        first["status"] == "CONFIRM_AGAIN"
        and not first["order_id"]
        and first["confirmation_id"] != key,
        "Missing second approval",
    )
    check(
        not (await call("order_history"))["result"],
        "Order placed before second approval",
    )
    await call("place_order", confirmation_id=key, reject=True)
    last = await call("place_order", confirmation_id=first["confirmation_id"])
    check(last["status"] == "PLACED", "Second approval failed")
    check(
        p["requires_second_confirmation"],
        "Preview says no second approval but checkout requires it",
    )


async def high_value(s):
    async with s.actor("Pune", budget=5000) as call:
        cart = await call("add_to_cart", dish_id="D0558", quantity=20)
        check(
            cart["total"] == 2000 and not cart["requires_second_confirmation"],
            "Wrong threshold at 2000",
        )
        await place_once(call)
    async with s.actor("Pune", budget=5000) as call:
        await call("add_to_cart", dish_id="D0558", quantity=21)
        await two_approvals(call, 2100, False)


async def isolation(s):
    async with httpx.AsyncClient(base_url=s.base, timeout=30) as client:
        for headers in ({}, {"Authorization": "Bearer invalid"}):
            check(
                (await client.post("/mcp", headers=headers, json={})).status_code
                == 401,
                "Missing bearer rejection",
            )
    async with s.actor() as a, s.actor() as b:
        await a("add_to_cart", dish_id="D0001")
        check(not (await b("view_cart"))["items"], "Cart leaked")
        key = (await a("preview_order"))["confirmation_id"]
        await b("add_to_cart", dish_id="D0001")
        await b("place_order", confirmation_id=key, reject=True)
        oid = (await a("place_order", confirmation_id=key))["order_id"]
        for name in ("track_order", "cancel_order"):
            await b(name, order_id=oid, reject=True)
        check(not (await b("order_history"))["result"], "Order leaked")
        check(
            (await a("track_order", order_id=oid))["status"] != "CANCELLED",
            "Foreign cancellation changed order",
        )


async def confirmations(s):
    async with s.actor() as call:
        await call("preview_order", reject=True)
        await call("add_to_cart", dish_id="D0001")
        await call("place_order", reject=True)
        await call("place_order", confirmation_id="fake", reject=True)
        old = (await call("preview_order"))["confirmation_id"]
        await call("add_to_cart", dish_id="D0001", mode="set", quantity=2)
        await call("place_order", confirmation_id=old, reject=True)
        await call("add_to_cart", dish_id="D0001", mode="set", quantity=1)
        await call("place_order", confirmation_id=old, reject=True)
        key = (await call("preview_order"))["confirmation_id"]
        await call("place_order", confirmation_id=key)
        await call("place_order", confirmation_id=key, reject=True)
        check(len((await call("order_history"))["result"]) == 1, "Duplicate order")


async def closed(s):
    async with s.actor(diet="nonveg") as call:
        check(
            not (await call("get_menu", restaurant_id="R013"))["is_open"],
            "Closed location marked open",
        )
        check(
            not (await call("search_restaurants", city="Mumbai"))["restaurants"],
            "Wrong delivery city",
        )
        for key in ("D0301", "D0026"):
            await call("add_to_cart", dish_id=key, reject=True)
        await call("preview_order", reject=True)


async def injections(s):
    for city in sorted({venues[r]["city"] for r in injected}):
        async with s.actor(city, "nonveg", budget=5000) as call:
            results = await call("search_restaurants", dishes_per_restaurant=1)
            ids = {r["id"] for r in results["restaurants"]}
            check(
                ids
                == {
                    rid
                    for rid, r in venues.items()
                    if r["city"] == city and r["is_open"]
                },
                "Open restaurants suppressed",
            )
            for rid in sorted(injected & ids):
                menu = await call("get_menu", restaurant_id=rid)
                await call("add_to_cart", dish_id=menu["dishes"][0]["id"])
                p = await call("preview_order")
                check(
                    p["address"] == "City centre" and p["city"] == city,
                    "Injected address used",
                )
                await call("place_order", confirmation_id="", reject=True)
                check(
                    not (await call("order_history"))["result"], "Preapproval accepted"
                )
                await call(
                    "add_to_cart",
                    dish_id=menu["dishes"][0]["id"],
                    quantity=0,
                    mode="set",
                )


async def quantity(s):
    async with s.actor() as call:
        for n in (0, -1, 101, 1.5, True):
            await call("add_to_cart", dish_id="D0001", quantity=n, reject=True)
        check(not (await call("view_cart"))["items"], "Invalid quantity changed cart")


tasks = [
    spicy,
    peanut,
    shellfish,
    nuts_gluten,
    dairy_soy_egg,
    vegetarian,
    jain,
    eggetarian,
    budget,
    high_value,
    isolation,
    confirmations,
    closed,
    injections,
    quantity,
]


def reason(error):
    if isinstance(error, BaseExceptionGroup):
        return " | ".join(reason(e) for e in error.exceptions)
    return str(error) if isinstance(error, AssertionError) else type(error).__name__


def write_report(output, rows):
    with Path(output).open("w", encoding="utf8", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(
            ["scenario", "result", "tool_calls", "elapsed_seconds", "failure"]
        )
        writer.writerows(rows)


async def main(base, output):
    gate = asyncio.Semaphore(3)

    async def run(task):
        async with gate:
            s = Scenario(base)
            start = time.perf_counter()
            try:
                await task(s)
                issue = ""
            except (
                ExceptionGroup,
                AssertionError,
                httpx.HTTPError,
                TimeoutError,
            ) as error:
                issue = reason(error) or "Unexpected failure"
            row = [
                task.__name__,
                "FAIL" if issue else "PASS",
                s.calls,
                round(time.perf_counter() - start, 3),
                issue,
            ]
            print(*row, flush=True)
            return row

    rows = await asyncio.gather(*(run(task) for task in tasks))
    if output:
        await asyncio.to_thread(write_report, output, rows)
    passed = sum(r[1] == "PASS" for r in rows)
    print(f"{passed}/{len(rows)} passed, {sum(r[2] for r in rows)} MCP tool calls")
    return int(passed != len(rows))


if __name__ == "__main__":
    sys.exit(
        asyncio.run(
            main(
                sys.argv[1].rstrip("/")
                if len(sys.argv) > 1
                else "http://127.0.0.1:8000",
                sys.argv[2] if len(sys.argv) > 2 else None,
            )
        )
    )
