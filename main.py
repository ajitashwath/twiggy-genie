import asyncio
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from collections import deque
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.fastmcp.exceptions import ToolError
from psycopg.errors import UniqueViolation
from pydantic import BaseModel, Field

from agent import stream
from commerce import (
    Profile,
    account,
    close_invite,
    db,
    init,
    matches_request,
    mcp,
    menus,
    order_history,
    price_cart,
    profile,
    restaurants,
    safe,
    user,
    view_cart,
)
from gemini import configured

remote = mcp.streamable_http_app()


@asynccontextmanager
async def lifespan(app):
    init()
    async with (
        mcp.session_manager.run(),
        httpx.AsyncClient(
            limits=httpx.Limits(
                max_connections=32, max_keepalive_connections=12, keepalive_expiry=45
            )
        ) as client,
    ):
        app.state.gemini_client = client
        yield


app = FastAPI(lifespan=lifespan, debug=False)


def digest(t):
    return hashlib.sha256(t.encode()).hexdigest()


def session(c, uid):
    token = secrets.token_urlsafe(32)
    c.execute(
        "INSERT INTO sessions VALUES(?,?,?)", (digest(token), uid, time.time() + 86400)
    )
    return {"token": token}


public = {"/api/signup", "/api/login", "/api/eval/token"}


class Auth:
    def __init__(self, app):
        self.app = app
        self.attempts = deque()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        req = Request(scope)
        path = scope["path"].rstrip("/")
        if path in public:
            now = time.monotonic()
            while self.attempts and self.attempts[0][0] < now - 60:
                self.attempts.popleft()
            key = (req.client.host if req.client else "local", path)
            if sum(k == key for _, k in self.attempts) >= (
                160 if path == "/api/eval/token" else 20
            ):
                return await JSONResponse({"detail": "Try again in a minute"}, 429)(
                    scope, receive, send
                )
            self.attempts.append((now, key))
        if path.startswith(("/api/", "/mcp")) and path not in public:
            scheme, _, token = req.headers.get("authorization", "").partition(" ")
            with db() as c:
                row = c.execute(
                    "SELECT uid FROM sessions WHERE hash=? AND expiry>?",
                    (digest(token), time.time()),
                ).fetchone()
            if scheme.lower() != "bearer" or not row:
                return await JSONResponse(
                    {"detail": "Sign in again"},
                    401,
                    headers={"WWW-Authenticate": "Bearer"},
                )(scope, receive, send)
            marker = user.set(row["uid"])
            try:
                return await self.app(scope, receive, send)
            finally:
                user.reset(marker)
        await self.app(scope, receive, send)


app.add_middleware(Auth)


@app.get("/health")
def health():
    with db() as c:
        c.execute("SELECT 1 FROM users LIMIT 1").fetchone()
    return {"status": "ok"}


@app.post("/api/eval/token")
def guest(p: Profile):
    with db() as c:
        return session(
            c,
            c.execute(
                "INSERT INTO users(profile) VALUES(?) RETURNING id",
                (p.model_dump_json(),),
            ).fetchone()["id"],
        )


class Credentials(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=254)
    password: str = Field(min_length=8, max_length=256)


class Signup(Credentials):
    profile: Profile = Profile()


def password(value, salt):
    return salt + hashlib.scrypt(
        value.encode(), salt=salt, n=32768, r=8, p=1, maxmem=67108864
    )


@app.post("/api/signup")
def signup(body: Signup):
    hashed = password(body.password, secrets.token_bytes(16))
    try:
        with db() as c:
            return session(
                c,
                c.execute(
                    "INSERT INTO users(email,password,profile) VALUES(?,?,?) RETURNING id",
                    (body.email.lower(), hashed, body.profile.model_dump_json()),
                ).fetchone()["id"],
            )
    except (sqlite3.IntegrityError, UniqueViolation):
        raise HTTPException(409, "Email already in use")


@app.post("/api/login")
def login(body: Credentials):
    with db() as c:
        row = c.execute(
            "SELECT * FROM users WHERE email=?", (body.email.lower(),)
        ).fetchone()
    stored = row["password"] if row else bytes(80)
    if not hmac.compare_digest(password(body.password, stored[:16]), stored) or not row:
        raise HTTPException(401, "Invalid email or password")
    with db() as c:
        return session(c, row["id"])


@app.post("/api/logout")
def logout(request: Request):
    with db() as c:
        c.execute(
            "DELETE FROM sessions WHERE hash=?",
            (digest(request.headers["authorization"].split(" ")[1]),),
        )
    return {"ok": True}


@app.get("/api/profile")
def read_profile():
    with db() as c:
        return profile(c)


@app.put("/api/profile")
def save_profile(p: Profile):
    with db() as c:
        c.execute(
            "UPDATE users SET profile=?,cart='{}',preview=NULL,conversation='{}' WHERE id=?",
            (p.model_dump_json(), user.get()),
        )
        close_invite(c)
    return p


@app.post("/api/group/create")
def create_invite():
    with db() as c:
        row = account(c)
        current = price_cart(
            Profile.model_validate_json(row["profile"]), json.loads(row["cart"])
        )
        if not current.items:
            raise HTTPException(409, "Start a cart before inviting friends.")
        close_invite(c)
        key = secrets.token_urlsafe(32)
        limits = json.loads(row["conversation"]).get("filters", {})
        c.execute(
            "INSERT INTO invitations VALUES(?,?,?,?,?)",
            (
                digest(key),
                user.get(),
                current.items[0].restaurant_id,
                time.time() + 1800,
                json.dumps(limits),
            ),
        )
        return {"invite": key}


@app.post("/api/group/close")
def stop_sharing():
    with db() as c:
        account(c)
        close_invite(c)
    return {"ok": True}


class Invitation(BaseModel):
    invite: str = Field(min_length=32, max_length=64)


class Contribution(Invitation):
    dish_id: str
    quantity: int = Field(1, strict=True, ge=1, le=10)


def group_request(body):
    # A link grants menu access and additions only. Never expose the host's
    # session, address, profile, preview or order identifiers to a participant.
    with db() as c:
        key = digest(body.invite)
        link = c.execute("SELECT uid FROM invitations WHERE hash=?", (key,)).fetchone()
        if not link:
            raise HTTPException(404, "This invitation has ended.")
        uid = link["uid"]
        # Lock both accounts in a stable order, then recheck the invitation.
        rows = {
            i: c.execute("SELECT * FROM users WHERE id=?", (i,)).fetchone()
            for i in sorted({uid, user.get()})
        }
        invitation = c.execute(
            "SELECT * FROM invitations WHERE hash=? AND uid=? AND expires>?",
            (key, uid, time.time()),
        ).fetchone()
        if not invitation:
            raise HTTPException(404, "This invitation has ended.")
        owner = rows[uid]
        host = Profile.model_validate_json(owner["profile"])
        guest = Profile.model_validate_json(rows[user.get()]["profile"])
        rid = invitation["restaurant"]
        venue = restaurants[rid]
        items = json.loads(owner["cart"])
        original = price_cart(host, items)
        if not original.items or original.items[0].restaurant_id != rid:
            raise HTTPException(409, "The host changed restaurants.")
        limits = [
            json.loads(invitation["limits"]),
            json.loads(owner["conversation"]).get("filters", {}),
        ]
        cap = min(host.budget, *(f.get("limit", host.budget) for f in limits))
        menu = {
            d["id"]: d
            for d in menus[rid]
            if safe(d, host.diet, host.allergens)
            and safe(d, guest.diet, guest.allergens)
            and all(matches_request(d, f, host) for f in limits)
            and d["price"] + original.total <= cap
        }
        if isinstance(body, Contribution):
            if body.dish_id not in menu:
                raise HTTPException(409, "This dish no longer fits the shared order.")
            items[body.dish_id] = items.get(body.dish_id, 0) + body.quantity
            if items[body.dish_id] > 100 or price_cart(host, items).total > cap:
                raise HTTPException(409, "That quantity exceeds the shared cart limit.")
            # Guests cannot approve a purchase. Invalidate any pending host consent.
            filters = limits[-1]
            c.execute(
                "UPDATE users SET cart=?,preview=NULL,conversation=? WHERE id=?",
                (json.dumps(items), json.dumps({"filters": filters}), uid),
            )
            return {"added": body.quantity, "name": menu[body.dish_id]["name"]}
        return {
            "restaurant": venue["name"],
            "city": venue["city"],
            "dishes": list(menu.values()),
        }


@app.post("/api/group/menu")
def shared_menu(body: Invitation):
    return group_request(body)


@app.post("/api/group/add")
def contribute(body: Contribution):
    return group_request(body)


@app.get("/api/cart")
def read_cart():
    return view_cart()


@app.get("/api/orders")
def orders():
    return order_history()


@app.post("/api/tools/{name}")
async def execute(name: str, args: dict):
    try:
        _, payload = await mcp.call_tool(name, args)
        return payload
    except ToolError as e:
        raise HTTPException(400, str(e))


@app.get("/api/events")
async def events():
    async def updates():
        last = None
        for i in range(30):
            history = [o.model_dump() for o in order_history()]
            snapshot = {"orders": history, "cart": view_cart().model_dump()}
            if snapshot != last:
                yield "data: " + json.dumps(snapshot) + "\n\n"
                last = snapshot
            elif i % 10 == 0:
                yield ": ping\n\n"
            await asyncio.sleep(3)

    return StreamingResponse(
        updates(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class Message(BaseModel):
    message: str = Field(min_length=1, max_length=1500)
    local_only: bool = False


@app.get("/api/chat/config")
def chat_config():
    return {"gemini_configured": configured()}


locks = [asyncio.Lock() for _ in range(128)]


@app.post("/api/chat")
async def chat(body: Message):
    async def generate():
        async with locks[user.get() % len(locks)]:
            async for event in stream(
                body.message, local_only=body.local_only, client=app.state.gemini_client
            ):
                yield event

    return StreamingResponse(
        generate(),
        media_type="application/x-ndjson",
        headers={"X-Accel-Buffering": "no"},
    )


app.router.routes.extend(remote.routes)
app.mount("/", StaticFiles(directory="web", html=True))
