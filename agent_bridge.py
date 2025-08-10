import os
import json
from typing import Any, Dict, List, Optional
from contextlib import AsyncExitStack

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

AWS_DOCUMENTATION_PARTITION = os.getenv("AWS_DOCUMENTATION_PARTITION", "aws")
MCP_DOCKER_IMAGE = "mcp/aws-documentation:latest"

# Hard map (defensive: what the Agent might send)
ACTION_TO_TOOL = {
    "read_documentation": "read_documentation",
    "/read_documentation": "read_documentation",
    "search_documentation": "search_documentation",
    "/search_documentation": "search_documentation",
    "recommend": "recommend",
    "/recommend": "recommend",
}


def _block_text(block: Any) -> str:
    t = getattr(block, "type", None)
    if t == "text":
        return getattr(block, "text", "")
    if isinstance(block, dict) and block.get("type") == "text":
        return block.get("text", "")
    return ""


def _join(blocks: List[Any]) -> str:
    return "".join(_block_text(b) for b in (blocks or []))


def _normalize(name: str) -> str:
    return "".join(ch for ch in name.lower() if ch.isalnum())


class BedrockAgentMCPBridge:
    """
    NOTE: This class is now MCP-only. It DOES NOT talk to Bedrock.
    It connects to the AWS docs MCP server and exposes list + call.
    """

    def __init__(self, partition: str = "aws"):
        self.partition = partition
        self.exit_stack = AsyncExitStack()
        self.session: Optional[ClientSession] = None
        self.tool_name_map: Dict[str, str] = {}  # normalized -> actual

    async def connect_mcp(self, mode: str = "direct", partition: str = "aws"):
        if mode == "direct":
            # use pip-installed server inside the same container
            params = StdioServerParameters(
                command="awslabs.aws-documentation-mcp-server",
                args=[],
                env={
                    "AWS_DOCUMENTATION_PARTITION": partition,
                    "FASTMCP_LOG_LEVEL": "ERROR",
                },
            )
        elif mode == "docker":
            params = StdioServerParameters(
                command="docker",
                args=[
                    "run",
                    "--rm",
                    "--interactive",
                    "--env",
                    "FASTMCP_LOG_LEVEL=ERROR",
                    "--env",
                    f"AWS_DOCUMENTATION_PARTITION={partition}",
                    MCP_DOCKER_IMAGE,
                ],
            )
        else:
            # fallback: uvx (if you ever want it)
            params = StdioServerParameters(
                command="uvx",
                args=["awslabs.aws-documentation-mcp-server@latest"],
                env={
                    "AWS_DOCUMENTATION_PARTITION": partition,
                    "FASTMCP_LOG_LEVEL": "ERROR",
                },
            )

        stdio, write = await self.exit_stack.enter_async_context(stdio_client(params))
        self.session = await self.exit_stack.enter_async_context(
            ClientSession(stdio, write)
        )
        await self.session.initialize()

        # cache tool names
        self.tool_name_map.clear()
        resp = await self.session.list_tools()
        tool_names = []
        for t in resp.tools:
            tool_names.append(t.name)
            self.tool_name_map[_normalize(t.name)] = t.name

        print(f"✅ MCP ready. Tools: {tool_names}")

    async def list_tools(self) -> List[str]:
        if not self.session:
            return []
        resp = await self.session.list_tools()
        return [t.name for t in resp.tools]

    def _find_tool_name(self, api_name_or_path: str) -> Optional[str]:
        if not api_name_or_path:
            return None
        # Hard map
        if api_name_or_path in ACTION_TO_TOOL:
            return ACTION_TO_TOOL[api_name_or_path]
        raw = api_name_or_path.strip("/ ")
        if raw in ACTION_TO_TOOL:
            return ACTION_TO_TOOL[raw]
        # normalized
        norm = _normalize(raw)
        if norm in self.tool_name_map:
            return self.tool_name_map[norm]
        # partial fallback
        for n_norm, actual in self.tool_name_map.items():
            if n_norm in norm or norm in n_norm:
                return actual
        return None

    async def call_tool(
        self, tool_name: str, params: Dict[str, Any] | None = None
    ) -> str:
        if not self.session:
            raise RuntimeError("MCP session not initialized")
        result = await self.session.call_tool(tool_name, params or {})
        return _join(result.content) or "[no text content returned]"

    async def close(self):
        await self.exit_stack.aclose()
