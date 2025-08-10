import os
import json
from fastapi import FastAPI, HTTPException, Header
from pydantic import BaseModel

from agent_bridge import BedrockAgentMCPBridge, ACTION_TO_TOOL  # noqa

app = FastAPI()
bridge: BedrockAgentMCPBridge | None = None

MCP_SHARED_SECRET = os.getenv("MCP_SHARED_SECRET", "secret")


class QueryIn(BaseModel):
    text: str


class ToolCall(BaseModel):
    tool: str
    params: dict | None = None
    secret: str | None = None


@app.on_event("startup")
async def startup():
    global bridge
    partition = os.getenv("AWS_DOCUMENTATION_PARTITION", "aws")
    mode = os.getenv("MCP_MODE", "direct")  # direct | docker | uvx
    bridge = BedrockAgentMCPBridge(partition=partition)
    await bridge.connect_mcp(mode=mode, partition=partition)


@app.on_event("shutdown")
async def shutdown():
    if bridge:
        await bridge.close()


@app.get("/healthz")
async def health():
    return {"ok": True}


# Keep /query only as a stub to remind callers to hit Lambda
@app.post("/query")
async def query(_: QueryIn):
    raise HTTPException(
        status_code=501,
        detail="Use the Lambda endpoint for /query (this EC2 service runs MCP tools only).",
    )


@app.get("/tools")
async def tools():
    assert bridge is not None, "bridge not initialized"
    if not bridge.session:
        return {"ok": False, "error": "MCP not connected"}
    names = await bridge.list_tools()
    return {
        "ok": True,
        "tools": names,
        "map": getattr(bridge, "tool_name_map", {}),
        "hard_map": list(ACTION_TO_TOOL.items()),
    }


# NEW: secure MCP execution endpoint Lambda will call
@app.post("/mcp/call")
async def mcp_call(p: ToolCall, x_mcp_secret: str | None = Header(None)):
    assert bridge is not None, "bridge not initialized"
    if not bridge.session:
        raise HTTPException(status_code=503, detail="MCP not connected")

    secret_ok = MCP_SHARED_SECRET and (
        (p.secret and p.secret == MCP_SHARED_SECRET)
        or (x_mcp_secret and x_mcp_secret == MCP_SHARED_SECRET)
    )
    if not secret_ok:
        raise HTTPException(status_code=401, detail="unauthorized")

    # validate tool name exists
    available = set(await bridge.list_tools())
    if p.tool not in available:
        raise HTTPException(status_code=400, detail=f"unknown tool: {p.tool}")

    text = await bridge.call_tool(p.tool, p.params or {})
    return {"text": text}
