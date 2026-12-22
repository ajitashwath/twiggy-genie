import json
import math
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

mcp = FastMCP("Twiggy", host="0.0.0.0", stateless_http=True, json_response=True)
user = ContextVar("user")
# Only the chat planner can supply a revised explicit user budget. This is
# deliberately absent from the public tool schema.
chat_budget = ContextVar("chat_budget", default=None)
cities = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.076, 72.8777),
    "Delhi": (28.6139, 77.209),
    "Pune": (18.5204, 73.8567),
    "Chennai": (13.0827, 80.2707),
    "Hyderabad": (17.385, 78.4867),
}
diet_type = Literal["veg", "jain", "eggetarian", "nonveg"]
allergens = {"peanut", "tree_nut", "egg", "shellfish", "dairy", "soy", "gluten"}


def normalize(values):
    found = set()
    for v in values:
        k = v.lower().strip().replace("-", "_").replace(" ", "_").rstrip("s")
        if k in ("nut", "nuts"):
            found.update(["tree_nut", "peanut"])
        else:
            found.add(
                {
                    "milk": "dairy",
                    "groundnut": "peanut",
                    "soya": "soy",
                    "treenut": "tree_nut",
                    "wheat": "gluten",
                }.get(k, k)
            )
    if found - allergens:
        raise ValueError(
            "Unsupported allergen. Available: " + ", ".join(sorted(allergens))
        )
    return sorted(found)


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    city: str = "Bengaluru"
    diet: diet_type = "veg"
    allergens: list[str] = []
    budget: int = Field(500, gt=0, le=100000)
    address: str = Field("City centre", min_length=1, max_length=200)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)

    @field_validator("allergens")
    @classmethod
    def validate_allergens(cls, v):
        return normalize(v)

    @model_validator(mode="after")
    def valid(self):
        if self.city not in cities or (self.lat is None) != (self.lng is None):
            raise ValueError(
                "Choose a supported city and supply both coordinates or neither."
            )
        return self


def load(name):
    return {
        r["id"]: r
        for r in json.loads(
            Path("twiggy_genie_v1", name + ".json").read_text(encoding="utf8")
        )
    }


restaurants = load("restaurants")
for r in restaurants.values():
    r.pop("description")
dishes = load("dishes")
menus = {
    rid: [d for d in dishes.values() if d["restaurant_id"] == rid]
    for rid in restaurants
}


# Hosted deployments use an isolated Neon database. Never fall back to a
# serverless function's local disk if its database credentials are missing.
POSTGRES = bool(os.getenv("VERCEL") or os.getenv("TWIGGY_POSTGRES_URL"))
if POSTGRES:
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    pool = ConnectionPool(
        os.getenv("TWIGGY_POSTGRES_URL") or os.environ["DATABASE_URL"],
        min_size=0,
        max_size=5,
        max_idle=45,
        timeout=15,
        check=ConnectionPool.check_connection,
        kwargs={
            "row_factory": dict_row,
            "prepare_threshold": None,
            "connect_timeout": 10,
        },
    )


class PostgresTransaction:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, statement, params=()):
        # Both engines receive bound values. Lock the owner row before
        # reading mutable cart and preview state to prevent duplicate orders.
        if statement.startswith(
            (
                "SELECT * FROM users WHERE id=",
                "SELECT * FROM orders WHERE uid=? AND id=",
            )
        ):
            statement += " FOR UPDATE"
        return self.conn.execute(statement.replace("?", "%s"), params)


@contextmanager
def db():
    if POSTGRES:
        with pool.connection() as conn:
            yield PostgresTransaction(conn)
        return
    c = sqlite3.connect(os.getenv("TWIGGY_DB", "twiggy.db"), timeout=8)
    c.row_factory = sqlite3.Row
    try:
        with c:
            c.execute("BEGIN IMMEDIATE")
            yield c
    finally:
        c.close()


def init():
    schema = """
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,email TEXT UNIQUE,password BLOB,profile TEXT,cart TEXT DEFAULT '{}',preview TEXT,conversation TEXT DEFAULT '{}');
    CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY,uid INTEGER REFERENCES users(id),expiry REAL);
    CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,uid INTEGER REFERENCES users(id),snapshot TEXT,created REAL,cancelled INTEGER DEFAULT 0);
    CREATE INDEX IF NOT EXISTS history ON orders(uid,created);
    CREATE TABLE IF NOT EXISTS invitations(hash TEXT PRIMARY KEY,uid INTEGER UNIQUE REFERENCES users(id),restaurant TEXT,expires REAL,limits TEXT);
    """
    with db() as c:
        if POSTGRES:
            c.execute("SELECT pg_advisory_xact_lock(602341)")
            schema = (
                schema.replace("id INTEGER PRIMARY KEY", "id SERIAL PRIMARY KEY")
                .replace("BLOB", "BYTEA")
                .replace("REAL", "DOUBLE PRECISION")
            )
        for statement in schema.split(";"):
            if statement.strip():
                c.execute(statement)


def account(c):
    return c.execute("SELECT * FROM users WHERE id=?", (user.get(),)).fetchone()


def profile(c):
    return Profile.model_validate_json(account(c)["profile"])


def travel(r, p):
    lat, lng = cities[p.city] if p.lat is None else (p.lat, p.lng)
    dy = r["lat"] - lat
    dx = (r["lng"] - lng) * math.cos(math.radians(lat))
    return math.ceil(111 * math.hypot(dx, dy) * 3)


def safe(d, diet, avoid):
    return (
        (
            diet == "nonveg"
            or d["veg_type"] == "veg"
            or (diet == "eggetarian" and d["veg_type"] == "egg")
        )
        and (diet != "jain" or d["jain_friendly"])
        and not set(avoid).intersection(d["allergens"])
    )


class Dish(BaseModel):
    id: str
    restaurant_id: str
    name: str
    price: int
    rating: float
    prep_minutes: int
    eta_minutes: int
    veg_type: str
    spice_level: int
    allergens: list[str]
    jain_friendly: bool


class Restaurant(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    is_open: bool
    open_hours: str
    price_band: int
    travel_minutes: int
    dishes: list[Dish]


class Search(BaseModel):
    restaurants: list[Restaurant]


@mcp.tool()
def search_restaurants(
    query: str = "",
    cuisine: str = "",
    veg: bool = False,
    max_price: int | None = None,
    min_rating: float = 0,
    max_eta: int | None = None,
    min_spice: int = 1,
    max_spice: int = 5,
    diet: diet_type = "nonveg",
    exclude_allergens: list[str] | None = None,
    city: str | None = None,
    open_only: bool = True,
    dishes_per_restaurant: Annotated[int, Field(ge=1, le=25)] = 3,
) -> Search:
    """Search profile city for compatible dishes. max_price is per dish, max_eta in minutes, rating applies to restaurant. Diet and exclusions only narrow results. Top 3 matches per restaurant by default; use get_menu for more."""
    with db() as c:
        p = profile(c)
    avoid = normalize(exclude_allergens or [])
    results = []
    for rid, r in restaurants.items():
        if (
            r["city"] != p.city
            or (city and city.lower() != p.city.lower())
            or (open_only and not r["is_open"])
            or cuisine.lower() not in r["cuisine"].lower()
            or r["rating"] < min_rating
        ):
            continue
        t = travel(r, p)
        matches = []
        for d in menus[rid]:
            eta = t + d["prep_minutes"]
            if not all(
                word in (r["name"] + " " + r["cuisine"] + " " + d["name"]).lower()
                for word in query.lower().split()
            ):
                continue
            if (
                (max_price is not None and d["price"] > max_price)
                or (max_eta is not None and eta > max_eta)
                or not min_spice <= d["spice_level"] <= max_spice
            ):
                continue
            if (
                safe(d, p.diet, p.allergens)
                and safe(d, diet, avoid)
                and (not veg or d["veg_type"] == "veg")
            ):
                matches.append(Dish(**d, eta_minutes=eta))
        if matches:
            results.append(
                Restaurant(
                    **r,
                    travel_minutes=t,
                    dishes=sorted(matches, key=lambda x: -x.rating)[
                        :dishes_per_restaurant
                    ],
                )
            )
    return Search(restaurants=sorted(results, key=lambda x: -x.rating))


@mcp.tool()
def get_menu(restaurant_id: str) -> Restaurant:
    """List compatible menu items including ETA. Check is_open before adding."""
    with db() as c:
        p = profile(c)
    r = restaurants.get(restaurant_id)
    if not r or r["city"] != p.city:
        raise ValueError("Restaurant outside delivery area")
    t = travel(r, p)
    return Restaurant(
        **r,
        travel_minutes=t,
        dishes=[
            Dish(**d, eta_minutes=t + d["prep_minutes"])
            for d in menus[restaurant_id]
            if safe(d, p.diet, p.allergens)
        ],
    )


class Line(Dish):
    quantity: int


class Cart(BaseModel):
    items: list[Line]
    restaurant: str = ""
    total: int
    eta_minutes: int
    over_budget: bool
    requires_second_confirmation: bool
    address: str
    city: str


def cart(c, items=None):
    row = account(c)
    return price_cart(
        Profile.model_validate_json(row["profile"]),
        json.loads(row["cart"]) if items is None else items,
    )


def price_cart(p, items):
    lines = []
    restaurant = ""
    for key, n in items.items():
        d = dishes.get(key)
        if not d or not 1 <= n <= 100:
            raise ValueError("Unknown dish or quantity outside 1–100")
        r = restaurants[d["restaurant_id"]]
        if r["city"] != p.city or not r["is_open"]:
            raise ValueError("Closed or outside delivery area")
        if lines and lines[0].restaurant_id != r["id"]:
            raise ValueError("Choose one restaurant per cart.")
        if not safe(d, p.diet, p.allergens):
            raise ValueError("Blocked by diet or allergen profile")
        restaurant = r["name"]
        lines.append(
            Line(**d, quantity=n, eta_minutes=d["prep_minutes"] + travel(r, p))
        )
    total = sum(i.price * i.quantity for i in lines)
    return Cart(
        items=lines,
        restaurant=restaurant,
        total=total,
        eta_minutes=max((i.eta_minutes for i in lines), default=0),
        over_budget=total > p.budget,
        requires_second_confirmation=total > p.budget or total > 2000,
        address=p.address,
        city=p.city,
    )


def matches_request(d, limits, p):
    return (
        safe(d, limits.get("diet", "nonveg"), limits.get("exclude_allergens", []))
        and (not limits.get("veg") or d["veg_type"] == "veg")
        and limits.get("min_spice", 1) <= d["spice_level"] <= limits.get("max_spice", 5)
        and d["prep_minutes"] + travel(restaurants[d["restaurant_id"]], p)
        <= limits.get("max_eta", float("inf"))
    )


def close_invite(c):
    c.execute("DELETE FROM invitations WHERE uid=?", (user.get(),))


@mcp.tool()
def view_cart() -> Cart:
    """View current items and total in rupees."""
    with db() as c:
        return cart(c)


@mcp.tool()
def add_to_cart(
    dish_id: str,
    quantity: Annotated[int, Field(strict=True, ge=0, le=100)] = 1,
    mode: Literal["add", "set", "swap"] = "add",
    replace_id: str | None = None,
    restaurant_id: str | None = None,
    require_empty: bool = False,
    max_total: int | None = None,
) -> Cart:
    """Increment quantity. Use set with zero to remove. swap replaces replace_id atomically. Optional require_empty and max_total guard quoted additions. Explicit chat caps apply to every edit until revised in chat or the cart is cleared. Changes invalidate confirmations."""
    with db() as c:
        row = account(c)
        items = json.loads(row["cart"])
        previous = dishes[next(iter(items))]["restaurant_id"] if items else None
        if require_empty and items:
            raise ValueError("Cart changed. Review it before adding this suggestion.")
        if (
            restaurant_id
            and dishes.get(dish_id, {}).get("restaurant_id") != restaurant_id
        ):
            raise ValueError("Wrong restaurant")
        if mode == "swap":
            if replace_id not in items:
                raise ValueError("Missing item to swap")
            del items[replace_id]
        if quantity:
            items[dish_id] = quantity + (items.get(dish_id, 0) if mode != "set" else 0)
        elif mode == "set" and dish_id in items:
            del items[dish_id]
        else:
            raise ValueError("Use set with quantity 0 to remove an existing item")
        result = cart(c, items)
        if max_total is not None and result.total > max_total:
            raise ValueError("This would exceed the quoted total. Please review again.")
        if not items or previous != result.items[0].restaurant_id:
            close_invite(c)
        filters = json.loads(row["conversation"]).get("filters", {}) if items else {}
        # A caller's max_total is an extra ceiling, never permission to
        # discard an existing cart limit. Removals must remain possible.
        if items and chat_budget.get() is not None:
            filters["limit"] = chat_budget.get()
        if quantity and result.total > filters.get("limit", float("inf")):
            raise ValueError("This change exceeds your requested budget.")
        c.execute(
            "UPDATE users SET cart=?,preview=NULL,conversation=? WHERE id=?",
            (json.dumps(items), json.dumps({"filters": filters}), user.get()),
        )
        return result


class Preview(Cart):
    confirmation_id: str
    expires_at: float
    instruction: str


@mcp.tool()
def preview_order() -> Preview:
    """Show this exact preview and obtain explicit consent before place_order. Expires in 5 minutes."""
    with db() as c:
        current = cart(c)
        if not current.items:
            raise ValueError("Cart is empty")
        result = Preview(
            **current.model_dump(),
            confirmation_id=secrets.token_urlsafe(24),
            expires_at=time.time() + 300,
            instruction=(
                "Show the total and ask for approval. After CONFIRM_AGAIN, ask again before using the replacement ID."
                if current.requires_second_confirmation
                else "Show the total and wait for approval before placing this order."
            ),
        )
        c.execute(
            "UPDATE users SET preview=? WHERE id=?",
            (result.model_dump_json(), user.get()),
        )
        return result


class Order(Cart):
    order_id: str
    status: str
    created: float


class Placement(BaseModel):
    status: str
    order_id: str | None = None
    confirmation_id: str | None = None
    message: str


@mcp.tool()
def place_order(confirmation_id: str) -> Placement:
    """Only after user says yes. If CONFIRM_AGAIN show warning and wait for another yes before using the replacement ID."""
    with db() as c:
        saved = json.loads(account(c)["preview"] or "{}")
        current = cart(c)
        if (
            not confirmation_id
            or saved.get("confirmation_id") != confirmation_id
            or saved["expires_at"] <= time.time()
            or any(saved[k] != v for k, v in current.model_dump().items())
        ):
            raise ValueError("Invalid or expired confirmation. Preview again.")
        if current.requires_second_confirmation and not saved.get("again"):
            key = secrets.token_urlsafe(24)
            saved.update(again=True, confirmation_id=key)
            c.execute(
                "UPDATE users SET preview=? WHERE id=?", (json.dumps(saved), user.get())
            )
            limit = "your default budget" if current.over_budget else "₹2,000"
            return Placement(
                status="CONFIRM_AGAIN",
                confirmation_id=key,
                message=f"₹{current.total} exceeds {limit}. Say yes again to approve this total.",
            )
        oid = secrets.token_hex(8)
        close_invite(c)
        c.execute(
            "INSERT INTO orders VALUES(?,?,?,?,0)",
            (oid, user.get(), current.model_dump_json(), time.time()),
        )
        c.execute(
            "UPDATE users SET cart='{}',preview=NULL,conversation='{}' WHERE id=?",
            (user.get(),),
        )
        return Placement(status="PLACED", order_id=oid, message="Order placed")


stages = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def order(row):
    if row is None:
        raise ValueError("Order not found")
    status = (
        "CANCELLED"
        if row["cancelled"]
        else stages[min(4, int((time.time() - row["created"]) // 15))]
    )
    return Order(
        **json.loads(row["snapshot"]),
        order_id=row["id"],
        created=row["created"],
        status=status,
    )


def lookup(c, oid):
    return order(
        c.execute(
            "SELECT * FROM orders WHERE uid=? AND id=?", (user.get(), oid)
        ).fetchone()
    )


@mcp.tool()
def track_order(order_id: str) -> Order:
    """Read an owned order's simulated delivery status."""
    with db() as c:
        return lookup(c, order_id)


@mcp.tool()
def cancel_order(order_id: str) -> Order:
    """Cancel an owned order before preparation begins."""
    with db() as c:
        if lookup(c, order_id).status not in stages[:2]:
            raise ValueError("Cancellation window closed")
        c.execute("UPDATE orders SET cancelled=1 WHERE id=?", (order_id,))
        return lookup(c, order_id)


@mcp.tool()
def order_history() -> list[Order]:
    """Last ten orders for tracking and reordering."""
    with db() as c:
        return [
            order(r)
            for r in c.execute(
                "SELECT * FROM orders WHERE uid=? ORDER BY created DESC LIMIT 10",
                (user.get(),),
            )
        ]
