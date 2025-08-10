import asyncio
import sys
import json
from typing import Optional, Any, Dict, List
from contextlib import AsyncExitStack

from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

load_dotenv()  # load environment variables from .env


# ----- helpers ---------------------------------------------------------------


def block_text(block: Any) -> str:
    """Extract text from either a pydantic content object or a dict."""
    t = getattr(block, "type", None)
    if t == "text":
        return getattr(block, "text", "")
    if isinstance(block, dict) and block.get("type") == "text":
        return block.get("text", "")
    return ""


def join_blocks_to_text(blocks: List[Any]) -> str:
    return "".join(block_text(b) for b in (blocks or []))


def parse_int_flag(
    tokens: List[str], name: str, default: Optional[int]
) -> Optional[int]:
    """supports --flag=123 or --flag 123"""
    if f"--{name}=" in " ".join(tokens):
        for tok in tokens:
            if tok.startswith(f"--{name}="):
                try:
                    return int(tok.split("=", 1)[1])
                except ValueError:
                    pass
    if f"--{name}" in tokens:
        idx = tokens.index(f"--{name}")
        if idx + 1 < len(tokens):
            try:
                return int(tokens[idx + 1])
            except ValueError:
                pass
    return default


def pretty_json_stream(text: str) -> str:
    """
    The server may return multiple JSON objects back-to-back.
    This splits them by brace balancing and pretty-prints each object.
    Falls back to raw text if JSON parsing fails.
    """
    chunks = []
    depth = 0
    start = None
    for i, ch in enumerate(text):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start is not None:
                obj = text[start : i + 1]
                try:
                    chunks.append(json.dumps(json.loads(obj), indent=2))
                except Exception:
                    chunks.append(obj)  # keep raw if not valid JSON object
                start = None
    return "\n\n".join(chunks) if chunks else text


async def read_all(session: ClientSession, url: str, max_len: int = 12000) -> str:
    """
    Fetch a long doc in chunks using start_index until completion.
    """
    buf: List[str] = []
    start = 0
    while True:
        rd = await session.call_tool(
            "read_documentation",
            {"url": url, "max_length": max_len, "start_index": start},
        )
        chunk = join_blocks_to_text(rd.content)
        if not chunk:
            break
        buf.append(chunk)
        if len(chunk) < max_len:
            break
        start += len(chunk)
    return "".join(buf)


HELP_TEXT = """\
Commands:
  read <URL> [--max N] [--start N]      Fetch AWS doc as markdown (read_documentation)
  readall <URL> [--max N]               Fetch an entire long doc in chunks
  search <phrase> [--limit N]           Search AWS docs (search_documentation)
  recommend <URL>                       Recommend related pages (recommend)
  services                              (aws-cn only) List available services if tool exists
  help                                  Show this help
  quit                                  Exit
Examples:
  read https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucketnamingrules.html --max 8000
  readall https://docs.aws.amazon.com/AmazonS3/latest/userguide/bucketnamingrules.html --max 12000
  search "AWS Lambda function URLs" --limit=2
  recommend https://docs.aws.amazon.com/lambda/latest/dg/lambda-invocation.html
"""


# ----- client ---------------------------------------------------------------


class MCPClient:
    def __init__(self):
        self.session: Optional[ClientSession] = None
        self.exit_stack = AsyncExitStack()

    async def connect_to_server(
        self,
        mode: str,
        server_script_path: Optional[str] = None,
        partition: str = "aws",
    ):
        """
        Connect to an MCP server.

        mode:
          - "docker": run the AWS Documentation MCP inside Docker (recommended)
          - "script": run a local .py or .js server (stdio)
        server_script_path:
          - required if mode == "script" (path to .py or .js)
        partition:
          - "aws" (global docs) or "aws-cn" (China docs)
        """
        if mode == "docker":
            server_params = StdioServerParameters(
                command="docker",
                args=[
                    "run",
                    "--rm",
                    "--interactive",
                    "--env",
                    "FASTMCP_LOG_LEVEL=ERROR",
                    "--env",
                    f"AWS_DOCUMENTATION_PARTITION={partition}",
                    "mcp/aws-documentation:latest",
                ],
                env=None,
            )
        elif mode == "script":
            if not server_script_path or not (
                server_script_path.endswith(".py") or server_script_path.endswith(".js")
            ):
                raise ValueError(
                    "When mode='script', server_script_path must be a .py or .js file"
                )
            command = "python" if server_script_path.endswith(".py") else "node"
            server_params = StdioServerParameters(
                command=command, args=[server_script_path], env=None
            )
        else:
            raise ValueError("mode must be 'docker' or 'script'")

        stdio_transport = await self.exit_stack.enter_async_context(
            stdio_client(server_params)
        )
        self.stdio, self.write = stdio_transport
        self.session = await self.exit_stack.enter_async_context(
            ClientSession(self.stdio, self.write)
        )
        await self.session.initialize()

        resp = await self.session.list_tools()
        print("✅ Connected. Tools:", [t.name for t in resp.tools])
        print("\n" + HELP_TEXT)

    async def process_query(self, query: str) -> str:
        """Parse the command and call MCP tools directly (no Anthropic)."""
        if not self.session:
            raise RuntimeError("Session not initialized")

        q = query.strip()
        if not q:
            return ""
        if q.lower() in ("help", "/help", "?"):
            return HELP_TEXT

        tokens = q.split()
        cmd = tokens[0].lower()

        # read <URL> [--max N] [--start N]
        if cmd == "read":
            if len(tokens) < 2:
                return "Usage: read <URL> [--max N] [--start N]"
            url = tokens[1]
            max_len = parse_int_flag(tokens[2:], "max", None)
            start = parse_int_flag(tokens[2:], "start", None)

            payload: Dict[str, Any] = {"url": url}
            if max_len is not None:
                payload["max_length"] = max_len
            if start is not None:
                payload["start_index"] = start

            result = await self.session.call_tool("read_documentation", payload)
            text = join_blocks_to_text(result.content)
            return text if text else "[no text content returned]"

        # readall <URL> [--max N]
        if cmd == "readall":
            if len(tokens) < 2:
                return "Usage: readall <URL> [--max N]"
            url = tokens[1]
            max_len = parse_int_flag(tokens[2:], "max", 12000)
            text = await read_all(self.session, url, max_len)
            return text if text else "[no text content returned]"

        # search <phrase> [--limit N]
        if cmd == "search":
            if len(tokens) < 2:
                return 'Usage: search <phrase> [--limit N]\nExample: search "AWS Lambda function URLs" --limit 3'
            # keep the original phrase (minus the command), then strip any flags at end
            rest = q[len("search") :].strip()
            parts = rest.split()
            # find where flags start
            flag_start = len(parts)
            for i, p in enumerate(parts):
                if p.startswith("--"):
                    flag_start = i
                    break
            phrase = " ".join(parts[:flag_start]).strip().strip('"').strip("'")
            limit = parse_int_flag(parts[flag_start:], "limit", 5)

            payload = {"search_phrase": phrase, "limit": limit}
            result = await self.session.call_tool("search_documentation", payload)
            text = join_blocks_to_text(result.content)
            return pretty_json_stream(text) or "[no text content returned]"

        # recommend <URL>
        if cmd == "recommend":
            if len(tokens) < 2:
                return "Usage: recommend <URL>"
            url = tokens[1]
            result = await self.session.call_tool("recommend", {"url": url})
            text = join_blocks_to_text(result.content)
            return pretty_json_stream(text) or "[no text content returned]"

        # services (China-only tool; available when partition=aws-cn)
        if cmd == "services":
            tools = [t.name for t in (await self.session.list_tools()).tools]
            if "get_available_services" not in tools:
                return "get_available_services is unavailable in this partition."
            res = await self.session.call_tool("get_available_services", {})
            return join_blocks_to_text(res.content) or "[no text content returned]"

        return "Unknown command. Type `help` for usage."

    async def chat_loop(self):
        print("MCP Client ready. Type commands, or 'quit' to exit.")
        while True:
            q = input("\n> ").strip()
            if q.lower() in ("quit", "exit"):
                break
            try:
                out = await self.process_query(q)
                if out:
                    # truncate huge output for terminal readability
                    MAX = 4000
                    print(
                        "\n"
                        + (out if len(out) <= MAX else out[:MAX] + "\n... [truncated]")
                    )
            except Exception as e:
                print(f"\nError: {e}")

    async def cleanup(self):
        await self.exit_stack.aclose()


# ----- main -----------------------------------------------------------------


async def main():
    # Usage:
    #   python client.py docker            # use Docker mode (recommended)
    #   python client.py docker aws-cn     # China docs
    #   python client.py script path/to/server.py
    if len(sys.argv) < 2:
        print(
            "Usage:\n  python client.py docker [aws|aws-cn]\n  python client.py script <server.py|server.js>"
        )
        sys.exit(1)

    mode = sys.argv[1]
    partition = "aws"
    server_path = None

    if mode == "docker":
        if len(sys.argv) >= 3:
            partition = sys.argv[2]  # "aws" or "aws-cn"
    elif mode == "script":
        if len(sys.argv) < 3:
            print(
                "When mode='script', provide the path to the server script (.py or .js)."
            )
            sys.exit(1)
        server_path = sys.argv[2]

    client = MCPClient()
    try:
        await client.connect_to_server(
            mode=mode, server_script_path=server_path, partition=partition
        )
        await client.chat_loop()
    finally:
        await client.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
