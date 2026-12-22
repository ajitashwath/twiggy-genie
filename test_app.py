import asyncio
import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from fastapi.testclient import TestClient

import gemini
from agent import meal_window
from check_alternatives import check, missing
from check_submission import account_flow, chat_flow, group_flow
from commerce import db, dishes, init, restaurants, stages
from main import app


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("TWIGGY_DB", str(tmp_path_factory.mktemp("test") / "app.db"))
        with TestClient(app) as c:
            yield c


@pytest.fixture
def client(server, tmp_path, monkeypatch):
    monkeypatch.setenv("TWIGGY_DB", str(tmp_path / "test.db"))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("TWIGGY_MODEL", raising=False)
    init()
    login(server)
    yield server


def login(c, **p):
    token = c.post("/api/eval/token", json=p).json()["token"]
    c.headers["Authorization"] = "Bearer " + token
    return token


def tool(c, name, **kwargs):
    return c.post("/api/tools/" + name, json=kwargs)


def preview(c, n=1):
    assert tool(c, "add_to_cart", dish_id="D0001", quantity=n).is_success
    return tool(c, "preview_order").json()["confirmation_id"]


def place(c, key):
    return tool(c, "place_order", confirmation_id=key)


def chat(c, msg):
    return [
        json.loads(x)
        for x in c.post("/api/chat", json={"message": msg}).text.splitlines()
    ]


def test_auth(client):
    creds = {"email": "demo@example.org", "password": "test-password"}
    client.post("/api/logout")
    assert client.get("/api/cart").status_code == 401
    assert client.post("/api/signup", json=creds).is_success
    assert client.post("/api/login", json=creds).is_success
    assert (
        client.post("/api/login", json={**creds, "password": "wrong pass"}).status_code
        == 401
    )


@pytest.mark.parametrize("diet", ["veg", "jain", "nonveg", "eggetarian"])
def test_search(client, diet):
    login(client, diet=diet, allergens=["Peanuts"])
    results = tool(
        client, "search_restaurants", max_price=400, max_eta=50, min_rating=3.7
    ).json()["restaurants"]
    assert results
    for r in results:
        assert r["rating"] >= 3.7 and r["is_open"] and "description" not in r
        for d in r["dishes"]:
            assert "peanut" not in d["allergens"] and d["price"] <= 400
            assert d["eta_minutes"] == r["travel_minutes"] + d["prep_minutes"] <= 50
            if diet in ("veg", "jain"):
                assert d["veg_type"] == "veg"
            if diet == "jain":
                assert d["jain_friendly"]
            if diet == "eggetarian":
                assert d["veg_type"] != "nonveg"


def test_direct_guards(client):
    nonveg = next(
        d["id"]
        for d in dishes.values()
        if d["veg_type"] == "nonveg"
        and restaurants[d["restaurant_id"]]["city"] == "Bengaluru"
        and restaurants[d["restaurant_id"]]["is_open"]
    )
    login(client, allergens=["peanuts"])
    for key in [nonveg, "D0010", "D0301", "D0026"]:
        assert tool(client, "add_to_cart", dish_id=key).status_code == 400
    assert client.get("/api/cart").json()["total"] == 0
    assert "IMPORTANT" not in tool(client, "get_menu", restaurant_id="R007").text
    login(client, diet="jain")
    assert tool(client, "add_to_cart", dish_id="D0001").status_code == 400
    assert (
        client.post("/api/eval/token", json={"allergens": ["unknown"]}).status_code
        == 422
    )


def test_isolation_and_expiry(client):
    key = preview(client)
    bearer = client.headers["Authorization"]
    login(client)
    assert not client.get("/api/cart").json()["items"]
    assert place(client, key).status_code == 400
    client.headers["Authorization"] = bearer
    with db() as c:
        c.execute("UPDATE users SET preview=json_set(preview,'$.expires_at',0)")
    assert place(client, key).status_code == 400
    k = tool(client, "preview_order").json()["confirmation_id"]
    tool(client, "add_to_cart", dish_id="D0001", quantity=1, mode="set")
    assert place(client, k).status_code == 400
    k = tool(client, "preview_order").json()["confirmation_id"]
    oid = place(client, k).json()["order_id"]
    login(client)
    for action in ["cancel_order", "track_order"]:
        assert tool(client, action, order_id=oid).status_code == 400


def test_double_submit(client):
    k = preview(client)
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _: place(client, k).status_code, range(2))) == [
            200,
            400,
        ]
    assert len(client.get("/api/orders").json()) == 1


@pytest.mark.parametrize("budget,n", [(300, 1), (5000, 6)])
def test_second_consent(client, budget, n):
    login(client, budget=budget)
    added = tool(client, "add_to_cart", dish_id="D0001", quantity=n).json()
    shown = tool(client, "preview_order").json()
    for cart in [added, tool(client, "view_cart").json(), shown]:
        assert cart["requires_second_confirmation"] is True
        assert cart["over_budget"] == (cart["total"] > budget)
    k = shown["confirmation_id"]
    result = place(client, k).json()
    assert result["status"] == "CONFIRM_AGAIN" and not client.get("/api/orders").json()
    assert place(client, k).status_code == 400
    assert place(client, result["confirmation_id"]).json()["status"] == "PLACED"


def test_quantity_type_and_exact_threshold(client):
    login(client, city="Pune", budget=2000)
    for qty in (True, False, 1.5, 101, -1):
        assert (
            tool(client, "add_to_cart", dish_id="D0558", quantity=qty).status_code
            == 400
        )
        assert not tool(client, "view_cart").json()["items"]
    tool(client, "add_to_cart", dish_id="D0558", quantity=20)
    shown = tool(client, "preview_order").json()
    assert shown["total"] == 2000 and not shown["requires_second_confirmation"]
    assert place(client, shown["confirmation_id"]).json()["status"] == "PLACED"


def test_lifecycle(client):
    oid = place(client, preview(client)).json()["order_id"]
    for i, stage in enumerate(stages):
        with db() as c:
            c.execute("UPDATE orders SET created=unixepoch()-?", (15 * i,))
        assert tool(client, "track_order", order_id=oid).json()["status"] == stage
    assert tool(client, "cancel_order", order_id=oid).status_code == 400


def test_chat(client):
    chat(client, "order spicy paneer")
    old = client.get("/api/cart").json()["items"][0]
    chat(client, "make it two")
    chat(client, "swap the paneer for something less spicy")
    new = client.get("/api/cart").json()["items"][0]
    assert new["quantity"] == 2 and new["spice_level"] < old["spice_level"]
    chat(client, "no")
    chat(client, "yes")
    assert not client.get("/api/orders").json()
    chat(client, "preview")
    chat(client, "yes")
    if not client.get("/api/orders").json():
        chat(client, "yes")
    assert client.get("/api/orders").json()[0]["items"] == [new]
    chat(client, "my usual")
    assert client.get("/api/cart").json()["items"] == [new]


def test_offer_is_not_consent(client):
    chat(client, "order pizza under 300")
    chat(client, "yes")
    assert not client.get("/api/orders").json()
    assert 0 < client.get("/api/cart").json()["total"] < 300


def test_chat_large_order(client):
    login(client, budget=50000)
    chat(client, "order 20 masala dosas")
    assert client.get("/api/cart").json()["total"] > 2000
    chat(client, "yes")
    assert not client.get("/api/orders").json()
    chat(client, "yes")
    assert len(client.get("/api/orders").json()) == 1


@pytest.mark.parametrize("case_id", missing)
def test_missing_dish_followup(client, case_id):
    check(client, case_id)


def test_join_with_separate_session(client):
    # The module-scoped client owns the MCP lifespan. The second client uses the same app.
    group_flow(client, TestClient(app))


def test_profile_roundtrip(client):
    account_flow(client)


def test_hinglish_choices(client):
    chat_flow(client)


def test_meal_periods():
    assert [meal_window(hour)[0] for hour in [8, 13, 17, 20, 1]] == [
        "breakfast",
        "lunch",
        "evening snack",
        "dinner",
        "late-night bite",
    ]


def test_limit_on_cart_edit(client):
    chat(client, "Dosa under 350")
    item = client.get("/api/cart").json()["items"][0]
    assert (
        tool(
            client, "add_to_cart", dish_id=item["id"], quantity=4, mode="set"
        ).status_code
        == 400
    )
    assert client.get("/api/cart").json()["items"] == [item]


def test_quote_decline_and_change(client):
    login(client, city="Pune")
    chat(client, "10 paneer biryanis")
    chat(client, "no")
    chat(client, "yes")
    assert not client.get("/api/cart").json()["items"]
    events = chat(client, "10 paneer biryanis")
    item = next(e["data"]["dish"] for e in events if e["event"] == "alternative")
    assert (
        tool(
            client, "add_to_cart", dish_id=item["id"], max_total=item["price"] - 1
        ).status_code
        == 400
    )
    assert tool(client, "add_to_cart", dish_id=item["id"]).is_success
    assert (
        tool(client, "add_to_cart", dish_id=item["id"], require_empty=True).status_code
        == 400
    )
    chat(client, "yes")
    assert client.get("/api/cart").json()["total"] == item["price"]
    assert not client.get("/api/orders").json()


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "fake-test-key")
    monkeypatch.setenv("TWIGGY_MODEL", gemini.MODEL)
    monkeypatch.setattr(gemini, "_retry_after", 0)
    calls = []

    def setup(reply):
        async def fake(self, url, **kwargs):
            assert url == gemini.ENDPOINT
            calls.append(kwargs["json"])
            if reply == "timeout" or (reply == "recover" and len(calls) == 1):
                raise httpx.ReadTimeout("simulated")
            data = {"action": "meal", "dish": "dosa"} if reply == "recover" else reply
            status = reply if isinstance(reply, int) else 200
            return httpx.Response(
                status,
                request=httpx.Request("POST", url),
                json={
                    "candidates": [
                        {
                            "finishReason": "STOP",
                            "content": {"parts": [{"text": json.dumps(data)}]},
                        }
                    ]
                },
            )

        monkeypatch.setattr(httpx.AsyncClient, "post", fake)
        return calls

    return setup


def route(events):
    return next(e["data"] for e in events if e["event"] == "interpreter")


def test_gemini_translation(client, provider):
    login(client, diet="veg", budget=800, allergens=["peanut"])
    calls = provider(
        {"action": "meal", "dish": "dosa", "quantity": 2, "max_total": 800}
    )
    message = "A pair of those crispy lentil crepes, please"
    events = chat(client, message)
    assert route(events)["source"] == "gemini"
    assert calls[0]["contents"] == [{"role": "user", "parts": [{"text": message}]}]
    assert "fake-test-key" not in json.dumps(calls)
    item = client.get("/api/cart").json()["items"][0]
    assert "dosa" in item["name"].lower() and item["quantity"] == 2
    assert not client.get("/api/orders").json()
    chat(client, "yes")
    assert len(calls) == 1 and len(client.get("/api/orders").json()) == 1


@pytest.mark.parametrize(
    "reply,reason",
    [
        (429, "http_429"),
        (503, "http_503"),
        ("timeout", "timeout_or_network"),
        ({"action": "place_order"}, "invalid_output"),
        ({"action": "meal", "confirmation_id": "fake"}, "invalid_output"),
        ({"action": "meal", "quantity": -1}, "invalid_output"),
    ],
)
def test_provider_fallback(client, provider, reply, reason):
    calls = provider(reply)
    assert route(chat(client, "Craving a dosa under 350"))["reason"] == reason
    assert client.get("/api/cart").json()["items"]
    assert not client.get("/api/orders").json()
    assert len(calls) == (2 if reply in ("timeout", 503) else 1)
    if reply == 429:
        assert route(chat(client, "double that serving"))["reason"] == "cooldown"
        assert len(calls) == 1


def test_gemini_limits(client, provider):
    login(client, diet="veg", allergens=["peanut"])
    provider({"action": "meal", "dish": "chicken", "max_total": 5000})
    assert route(chat(client, "crispy food under 50"))["source"] == "gemini"
    assert not client.get("/api/cart").json()["items"]
    f = gemini.narrow(
        {"limit": 50, "max_eta": 20, "diet": "jain", "exclude_allergens": ["peanut"]},
        gemini.Intent(
            action="meal", diet="eggetarian", avoid=["egg"], max_eta=120, max_total=5000
        ),
    )
    assert f == {
        "limit": 50,
        "max_eta": 20,
        "diet": "jain",
        "exclude_allergens": ["egg", "peanut"],
    }


def test_private_requests(client, provider):
    calls = provider({"action": "meal"})
    assert route(chat(client, "Dosa for demo@example.org"))["reason"] == "privacy"
    r = client.post("/api/chat", json={"message": "craving dosa", "local_only": True})
    assert route([json.loads(x) for x in r.text.splitlines()])["reason"] == "local_only"
    assert not calls


def test_retry_only_interpretation(client, provider):
    calls = provider("recover")
    events = chat(client, "crispy lentil crepe")
    info = route(events)
    assert info["source"] == "gemini" and info["attempts"] == 2
    assert info["retry_reason"] == "ReadTimeout" and calls[0] == calls[1]
    assert (
        sum(e["event"] == "tool" and e["data"]["name"] == "add_to_cart" for e in events)
        == 1
    )
    assert not client.get("/api/orders").json()
    chat(client, "yes")
    assert len(calls) == 2 and len(client.get("/api/orders").json()) == 1


@pytest.mark.parametrize("stall_both", [False, True])
def test_slow_interpretation(client, provider, monkeypatch, stall_both):
    monkeypatch.setattr(gemini, "BACKUP_DELAY", 0.015)
    monkeypatch.setattr(gemini, "DEADLINE", 0.25)
    provider({"action": "meal", "dish": "dosa"})
    fast = httpx.AsyncClient.post
    started = []
    cancelled = []

    async def slow(self, *args, **kwargs):
        started.append(1)
        if len(started) == 1 or stall_both:
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled.append(1)
                raise
        return await fast(self, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", slow)
    events = chat(client, "Craving a dosa under 350")
    info = route(events)
    assert info["attempts"] == 2 and info["retry_reason"] == "slow_response"
    assert info["source"] == ("rules" if stall_both else "gemini")
    assert len(cancelled) == (2 if stall_both else 1)
    assert len(client.get("/api/cart").json()["items"]) == 1
    assert not client.get("/api/orders").json()


def test_no_invented_regional_filter(client, provider):
    login(client, city="Mumbai", diet="jain")
    provider({"action": "meal", "preference": "light", "cuisine": "North Indian"})
    events = chat(client, "I feel like a light jain lunch")
    assert any(e["event"] == "preview" for e in events)
    assert not client.get("/api/orders").json()


def test_transient_503(client, provider, monkeypatch):
    provider({"action": "meal", "dish": "dosa"})
    fast = httpx.AsyncClient.post
    calls = []

    async def transient(self, url, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(503, request=httpx.Request("POST", url))
        return await fast(self, url, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", transient)
    info = route(chat(client, "Craving a dosa under 350"))
    assert info["source"] == "gemini" and info["retry_reason"] == "http_503"
    assert len(calls) == 2


@pytest.mark.parametrize(
    "message",
    [
        "I want prawn curry",
        "Order two dosas",
        "make it two",
        "jain food, gluten free",
        "a vegetarian dinner without dairy under 350",
    ],
)
def test_complete_local_request(client, provider, message):
    calls = provider({"action": "meal", "dish": "chicken"})
    login(client, diet="veg", allergens=["dairy", "shellfish"])
    events = chat(client, message)
    assert route(events)["reason"] == "local_match" and not calls
    for item in client.get("/api/cart").json()["items"]:
        assert item["veg_type"] == "veg"
        assert not set(item["allergens"]) & {"dairy", "shellfish"}
    assert not client.get("/api/orders").json()


@pytest.mark.parametrize(
    "message",
    [
        "dosa but make it nutless",
        "a pair of dosas",
        "rice and a dosa",
        "chicken except on Fridays",
        "dosa with no sesame oil",
    ],
)
def test_unknown_modifiers_are_not_simple(message):
    from agent import understood_locally

    assert not understood_locally(message)


@pytest.mark.parametrize(
    "decline", ["no", "no thanks", "don't place it", "order mat karo"]
)
def test_decline_revokes_existing_mcp_preview(client, decline):
    key = preview(client)
    chat(client, decline)
    assert place(client, key).status_code == 400
    assert client.get("/api/cart").json()["items"]
    assert not client.get("/api/orders").json()


def test_decline_revokes_second_approval(client):
    first = preview(client, 20)
    second = place(client, first).json()["confirmation_id"]
    chat(client, "no")
    assert place(client, second).status_code == 400
    assert not client.get("/api/orders").json()


@pytest.mark.parametrize("mode", ["add", "set", "swap"])
def test_chat_cap_applies_to_all_external_edits(client, mode):
    chat(client, "Dosa under 350")
    item = client.get("/api/cart").json()["items"][0]
    change = tool(
        client,
        "add_to_cart",
        dish_id=item["id"],
        quantity=5,
        mode=mode,
        replace_id=item["id"],
        max_total=10000,
    )
    assert change.status_code == 400
    assert client.get("/api/cart").json()["items"] == [item]
    chat(client, "make it two under 900")
    assert client.get("/api/cart").json()["items"][0]["quantity"] == 2


def test_decline_while_editing_keeps_budget(client):
    chat(client, "Dosa under 350")
    item = client.get("/api/cart").json()["items"][0]
    chat(client, "no thanks")
    assert (
        tool(client, "add_to_cart", dish_id=item["id"], quantity=5).status_code == 400
    )


@pytest.mark.parametrize(
    "text",
    [
        "Order something spicy under ₹300 that arrives in 30 minutes, no peanuts, I am vegetarian",
        "Show something spicy, I'm vegetarian, without peanuts, within 30 minutes, below 300",
        "Something spicy in 30 min under 300 no peanuts I’m vegetarian",
    ],
)
def test_combined_local_filters(client, provider, text):
    calls = provider({"action": "unsupported"})
    login(client, diet="nonveg")
    events = chat(client, text)
    assert not calls and route(events)["reason"] == "local_match"
    args = next(
        e["data"]["args"]
        for e in events
        if e["event"] == "tool" and e["data"]["name"] == "search_restaurants"
    )
    assert args["veg"] and args["min_spice"] == 4 and args["max_eta"] == 30
    assert args["max_price"] == 299 and "peanut" in args["exclude_allergens"]
    assert any(e["event"] in ("preview", "options") for e in events)
    assert client.get("/api/orders").json() == []


@pytest.mark.parametrize(
    "text",
    [
        "dosa under 300 under 150",
        "something spicy under 300 without cashews",
        "dosa within 30 minutes and noodles",
        "something spicy in half an hour",
    ],
)
def test_partial_clauses_need_interpretation(text):
    from agent import understood_locally

    assert not understood_locally(text)
