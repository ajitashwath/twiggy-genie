import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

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
