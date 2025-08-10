import asyncio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

DOC_URL = "https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucketnamingrules.html"


def block_text(block) -> str:
    """Extract text from either a pydantic content object or a dict."""
    # Object-style (pydantic)
    t = getattr(block, "type", None)
    if t == "text":
        return getattr(block, "text", "")
    # Dict-style fallback
    if isinstance(block, dict) and block.get("type") == "text":
        return block.get("text", "")
    return ""


async def main():
    params = StdioServerParameters(
        command="docker",
        args=[
            "run",
            "--rm",
            "--interactive",
            "--env",
            "FASTMCP_LOG_LEVEL=ERROR",
            "--env",
            "AWS_DOCUMENTATION_PARTITION=aws",
            "mcp/aws-documentation:latest",
        ],
    )
    async with stdio_client(params) as (stdio, write):
        async with ClientSession(stdio, write) as session:
            await session.initialize()

            tools = (await session.list_tools()).tools
            print("Tools:", [t.name for t in tools])

            # --- read_documentation ---
            rd = await session.call_tool("read_documentation", {"url": DOC_URL})
            print("\n=== read_documentation (first 800 chars) ===")
            for block in rd.content:
                txt = block_text(block)
                if txt:
                    print(txt[:800])
                    break

            # --- search_documentation example ---
            srch = await session.call_tool(
                "search_documentation",
                {"search_phrase": "AWS Lambda function URLs", "limit": 2},
            )
            print("\n=== search_documentation (top 2) ===")
            # These results are usually returned in a single text block with JSON or table-like text
            for block in srch.content:
                txt = block_text(block)
                if txt:
                    print(txt[:600])
                    break

            # --- recommend example ---
            rec = await session.call_tool(
                "recommend",
                {
                    "url": "https://docs.aws.amazon.com/lambda/latest/dg/lambda-invocation.html"
                },
            )
            print("\n=== recommend (sample) ===")
            for block in rec.content:
                txt = block_text(block)
                if txt:
                    print(txt[:600])
                    break


asyncio.run(main())
