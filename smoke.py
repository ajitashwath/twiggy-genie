"""Exercise the actual Streamable HTTP transport with the official SDK."""

import asyncio
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def smoke(base):
    async with httpx.AsyncClient(base_url=base, timeout=30) as client:
        assert (await client.post("/mcp", json={})).status_code == 401
        token = (
            (
                await client.post(
                    "/api/eval/token",
                    json={
                        "diet": "veg",
                        "city": "Bengaluru",
                        "allergens": ["peanut"],
                        "budget": 500,
                    },
                )
            )
            .raise_for_status()
            .json()["token"]
        )
        client.headers["Authorization"] = "Bearer " + token
        async with streamable_http_client(base + "/mcp", http_client=client) as (
            read,
            write,
            _,
        ):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = (await session.list_tools()).tools
                assert len(tools) >= 8 and all(
                    t.inputSchema and t.outputSchema for t in tools
                )

                async def call(name, **args):
                    response = await session.call_tool(name, args)
                    assert not response.isError, response.content
                    return response.structuredContent

                assert (await session.call_tool("place_order", {})).isError
                result = await call("search_restaurants", query="dosa", max_price=350)
                assert result["restaurants"]
                menu = await call("get_menu", restaurant_id="R001")
                assert "description" not in menu
                await call("add_to_cart", dish_id="D0001")
                assert (await call("view_cart"))["total"] == 343
                confirm = (await call("preview_order"))["confirmation_id"]
                oid = (await call("place_order", confirmation_id=confirm))["order_id"]
                assert (await call("track_order", order_id=oid))["status"] == "PLACED"
                assert (await call("cancel_order", order_id=oid))[
                    "status"
                ] == "CANCELLED"
                assert (
                    await session.call_tool("place_order", {"confirmation_id": confirm})
                ).isError
                print(
                    "PASS:",
                    len(tools),
                    "typed tools, authenticated ordering and cancellation",
                )


if __name__ == "__main__":
    asyncio.run(smoke(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"))
