"""End-to-end checks for the bonus features and core web account flow."""

import json
import secrets
import sys

import httpx


def post(client, path, **data):
    return client.post("/api/" + path, json=data).raise_for_status().json()


def chat(client, text):
    response = client.post("/api/chat", json={"message": text}).raise_for_status()
    return [json.loads(line) for line in response.text.splitlines()]


def auth(client, token):
    client.headers["Authorization"] = "Bearer " + token


def account_flow(client):
    credentials = {
        "email": secrets.token_hex(10) + "@example.invalid",
        "password": secrets.token_hex(16),
    }
    auth(client, post(client, "signup", **credentials)["token"])
    profile = {
        "diet": "jain",
        "city": "Mumbai",
        "address": "Example delivery gate",
        "budget": 600,
        "allergens": ["peanut"],
    }
    client.put("/api/profile", json=profile).raise_for_status()
    post(client, "logout")
    assert client.get("/api/cart").status_code == 401
    auth(client, post(client, "login", **credentials)["token"])
    saved = client.get("/api/profile").json()
    assert all(saved[k] == v for k, v in profile.items())
    post(client, "logout")


def group_flow(host, friend):
    auth(
        host,
        post(
            host,
            "eval/token",
            diet="veg",
            allergens=["peanut"],
            budget=700,
            address="Private test gate",
        )["token"],
    )
    auth(
        friend, post(friend, "eval/token", diet="nonveg", allergens=["gluten"])["token"]
    )
    post(host, "tools/add_to_cart", dish_id="D0001")
    old = post(host, "tools/preview_order")["confirmation_id"]
    link = post(host, "group/create")
    shared = post(friend, "group/menu", **link)
    assert set(shared) == {"restaurant", "city", "dishes"}
    allowed = {i["id"] for i in shared["dishes"]}
    assert "D0001" in allowed and allowed.isdisjoint({"D0002", "D0003", "D0010"})
    for key, n in [
        ("D0002", 1),
        ("D0003", 1),
        ("D0010", 1),
        ("D0001", 2),
        ("D2114", 1),
    ]:
        assert (
            friend.post(
                "/api/group/add", json={**link, "dish_id": key, "quantity": n}
            ).status_code
            == 409
        )
    post(friend, "group/add", **link, dish_id="D0001")
    assert friend.get("/api/cart").json()["items"] == []
    assert host.get("/api/cart").json()["total"] == 686
    assert (
        host.post("/api/tools/place_order", json={"confirmation_id": old}).status_code
        == 400
    )
    fresh = post(host, "tools/preview_order")
    assert (
        friend.post(
            "/api/tools/place_order", json={"confirmation_id": fresh["confirmation_id"]}
        ).status_code
        == 400
    )
    assert (
        post(host, "tools/place_order", confirmation_id=fresh["confirmation_id"])[
            "status"
        ]
        == "PLACED"
    )
    assert friend.post("/api/group/menu", json=link).status_code == 404
    chat(host, "my usual")
    assert host.get("/api/cart").json()["total"] == 686
    invite = post(host, "group/create")
    post(host, "group/close")
    assert friend.post("/api/group/menu", json=invite).status_code == 404


def chat_flow(client):
    auth(client, post(client, "eval/token", diet="veg", budget=900)["token"])
    events = chat(client, "Mujhe do teekhe dosa dikhao, 800 ke andar, moongfali nahi")
    options = next(e["data"] for e in events if e["event"] == "options")
    assert options and all(
        d["quantity"] == 2
        and d["price"] * 2 <= 800
        and d["spice_level"] >= 4
        and "peanut" not in d["allergens"]
        for d in options
    )
    assert client.get("/api/cart").json()["total"] == 0
    chat(client, "pehla")
    chosen = client.get("/api/cart").json()["items"][0]
    assert chosen["quantity"] == 2 and chosen["id"] == options[0]["id"]
    chat(client, "isko ek kar do")
    assert client.get("/api/cart").json()["items"][0]["quantity"] == 1
    chat(client, "order mat karo")
    chat(client, "haan")
    assert not client.get("/api/orders").json()
    chat(client, "preview")
    chat(client, "haan ji")
    assert len(client.get("/api/orders").json()) == 1
    events = chat(client, "Show suggestions for right now")
    assert any(e["event"] == "options" for e in events)
    assert not client.get("/api/cart").json()["items"]


if __name__ == "__main__":
    base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    with (
        httpx.Client(base_url=base, timeout=60) as host,
        httpx.Client(base_url=base, timeout=60) as friend,
    ):
        account_flow(host)
        print("PASS account creation, profile persistence, revocation and login")
        group_flow(host, friend)
        print(
            "PASS group invite, menu filtering, cart and consent isolation, reorder and revocation"
        )
        chat_flow(host)
        print(
            "PASS Hinglish selection, edits, refusal, approval and time-based suggestions"
        )
