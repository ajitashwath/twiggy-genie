"""Verify chat and external MCP consent together, then follow a real SSE stream."""

import asyncio
import json
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def check(base):
    async with httpx.AsyncClient(base_url=base, timeout=90) as client:
        res = await client.post(
            "/api/eval/token",
            json={
                "city": "Bengaluru",
                "allergens": ["peanut"],
                "diet": "veg",
                "budget": 500,
            },
        )
        client.headers["Authorization"] = (
            "Bearer " + res.raise_for_status().json()["token"]
        )

        async def chat(text):
            response = await client.post(
                "/api/chat", json={"message": text, "local_only": True}
            )
            return [
                json.loads(line)
                for line in response.raise_for_status().text.splitlines()
            ]

        async with (
            streamable_http_client(base + "/mcp", http_client=client) as (
                reader,
                writer,
                _,
            ),
            ClientSession(reader, writer) as session,
        ):
            await session.initialize()

            async def call(name, reject=False, **args):
                result = await session.call_tool(name, args)
                assert result.isError == reject, name
                return result.structuredContent

            assert any(e["event"] == "preview" for e in await chat("Dosa under 350"))
            original = await call("view_cart")
            dish = original["items"][0]["id"]
            for mode in ("add", "set", "swap"):
                await call(
                    "add_to_cart",
                    reject=True,
                    mode=mode,
                    dish_id=dish,
                    replace_id=dish,
                    quantity=5,
                    max_total=10000,
                )
            assert await call("view_cart") == original
            key = (await call("preview_order"))["confirmation_id"]
            await chat("No thanks")
            await call("place_order", reject=True, confirmation_id=key)
            await chat("clear cart")
            await call("add_to_cart", dish_id=dish, quantity=20)
            key = (await call("preview_order"))["confirmation_id"]
            second = await call("place_order", confirmation_id=key)
            assert second["status"] == "CONFIRM_AGAIN"
            await chat("no")
            await call(
                "place_order", reject=True, confirmation_id=second["confirmation_id"]
            )
            assert (await client.get("/api/orders")).json() == []
            print(
                "PASS chat cap and revocation of both MCP approval stages", flush=True
            )

            await chat("clear cart")
            await chat("dosa")
            await chat("yes")
            orders = (await client.get("/api/orders")).raise_for_status().json()
            assert len(orders) == 1
            oid = orders[0]["order_id"]
            expected = [
                "PLACED",
                "ACCEPTED",
                "PREPARING",
                "OUT_FOR_DELIVERY",
                "DELIVERED",
            ]
            seen = []
            async with (
                asyncio.timeout(95),
                client.stream("GET", "/api/events") as events,
            ):
                events.raise_for_status()
                async for line in events.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    order = json.loads(line[6:])["orders"][0]
                    assert order["order_id"] == oid
                    status = order["status"]
                    if not seen or status != seen[-1]:
                        seen.append(status)
                        print(status, flush=True)
                    if status == "DELIVERED":
                        break
            assert seen == expected
            assert (await call("track_order", order_id=oid))["status"] == "DELIVERED"
            await call("cancel_order", reject=True, order_id=oid)
            print("PASS delivery lifecycle and late cancellation rejection")


if __name__ == "__main__":
    asyncio.run(
        check(sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000")
    )
