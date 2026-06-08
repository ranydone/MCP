#!/usr/bin/env python3
r"""
NewsAPI MCP - Client Bridge with Gemini Intelligence
=====================================================
File: C:\Users\RANJIT\Desktop\Github Projects\MCP\client.py

HOW IT WORKS:
  frontend.html
    -> POST /chat  (natural language question)
    -> client.py   (this file)
    -> Gemini 2.5 Flash decides which MCP tool to call
    -> spawns mcp_server.py via stdio, runs the tool
    -> Gemini reads the result, writes a smart answer
    -> returns answer + sources to frontend

  frontend.html
    -> POST /tool  (direct tool call, no AI)
    -> client.py
    -> spawns mcp_server.py, runs tool
    -> returns raw JSON

RUN:
  python client.py

GET FREE GEMINI KEY:
  https://aistudio.google.com/apikey
"""

import sys
import json
import asyncio
from pathlib import Path
from datetime import datetime

import httpx
import uvicorn
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from google import genai
from google.genai import types

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# ── CONFIG ────────────────────────────────────────────────────────────────────
GEMINI_API_KEY = "AIzaSyC3tx6w9RV6Bvo5S0VWbf8UOp25Gae5K9w"   # <- paste key from aistudio.google.com
GEMINI_MODEL   = "gemini-2.5-flash"
MCP_SERVER     = str(Path(__file__).parent / "mcp_server.py")

# ── FastAPI ───────────────────────────────────────────────────────────────────
app = FastAPI(title="NewsAPI MCP + Gemini Bridge")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Request models ────────────────────────────────────────────────────────────
class ChatRequest(BaseModel):
    message: str                # natural language from user
    history: list = []          # previous messages for multi-turn chat

class ToolRequest(BaseModel):
    tool: str
    args: dict = {}

# ── MCP helper: call a specific tool ─────────────────────────────────────────
async def call_mcp_tool(tool_name: str, tool_args: dict) -> dict:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[MCP_SERVER],
    )
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.call_tool(tool_name, tool_args)
            text   = result.content[0].text if result.content else "{}"
            return json.loads(text)

# ── MCP helper: list all tools ────────────────────────────────────────────────
async def get_mcp_tools() -> list:
    server_params = StdioServerParameters(
        command=sys.executable,
        args=[MCP_SERVER],
    )
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            return tools.tools

# ── Gemini function declarations built from MCP tool definitions ──────────────
def mcp_tools_to_gemini(mcp_tools: list) -> list[types.Tool]:
    """Convert MCP tool schema -> Gemini FunctionDeclaration list."""
    declarations = []
    for t in mcp_tools:
        schema = t.inputSchema or {}
        props  = schema.get("properties", {})
        required = schema.get("required", [])

        # Build Gemini-compatible parameter schema
        gemini_props = {}
        for pname, pdef in props.items():
            p = {"type": pdef.get("type", "string").upper()}
            if "description" in pdef:
                p["description"] = pdef["description"]
            if "enum" in pdef:
                p["enum"] = pdef["enum"]
            gemini_props[pname] = p

        declarations.append(
            types.FunctionDeclaration(
                name=t.name,
                description=t.description or "",
                parameters=types.Schema(
                    type="OBJECT",
                    properties={k: types.Schema(**v) for k, v in gemini_props.items()},
                    required=required,
                ),
            )
        )
    return [types.Tool(function_declarations=declarations)]

# ── Core: Gemini + MCP agentic loop ──────────────────────────────────────────
async def gemini_mcp_chat(user_message: str, history: list) -> dict:
    """
    1. Fetch MCP tool definitions
    2. Send user message to Gemini with tools available
    3. If Gemini calls a tool -> execute on mcp_server.py -> feed result back
    4. Repeat until Gemini gives a final text answer
    """
    # Step 1: get tools from mcp_server
    mcp_tools  = await get_mcp_tools()
    gemini_tools = mcp_tools_to_gemini(mcp_tools)

    # Step 2: build Gemini client
    client = genai.Client(api_key=GEMINI_API_KEY)

    # Build conversation history for Gemini
    contents = []
    for h in history:
        contents.append(types.Content(
            role=h["role"],
            parts=[types.Part(text=h["content"])]
        ))
    contents.append(types.Content(
        role="user",
        parts=[types.Part(text=user_message)]
    ))

    system_prompt = (
        "You are a smart news intelligence assistant powered by NewsAPI. "
        "You have access to tools to search news, get headlines, list sources, and fetch topic briefings. "
        "When the user asks about news, always use the appropriate tool to fetch live data. "
        "After getting results, give a clear, concise summary with the most important articles highlighted. "
        f"Today's date is {datetime.utcnow().strftime('%B %d, %Y')}."
    )

    tools_called = []
    raw_results  = []

    # Step 3: agentic loop
    while True:
        response = client.models.generate_content(
            model=GEMINI_MODEL,
            contents=contents,
            config=types.GenerateContentConfig(
                tools=gemini_tools,
                system_instruction=system_prompt,
                temperature=0.3,
            ),
        )

        candidate = response.candidates[0]
        parts      = candidate.content.parts

        # Check if Gemini wants to call a function
        fn_calls = [p for p in parts if p.function_call is not None]

        if not fn_calls:
            # Final answer — extract text
            answer = " ".join(p.text for p in parts if p.text)
            return {
                "answer":       answer,
                "tools_called": tools_called,
                "raw_results":  raw_results,
            }

        # Execute each function call
        fn_responses = []
        for part in fn_calls:
            fc        = part.function_call
            tool_name = fc.name
            tool_args = dict(fc.args)

            tools_called.append({"tool": tool_name, "args": tool_args})

            # Call the tool on mcp_server.py
            result = await call_mcp_tool(tool_name, tool_args)
            raw_results.append({"tool": tool_name, "result": result})

            fn_responses.append(
                types.Part(
                    function_response=types.FunctionResponse(
                        name=tool_name,
                        response={"result": json.dumps(result)},
                    )
                )
            )

        # Append model turn + tool results to conversation
        contents.append(types.Content(role="model", parts=parts))
        contents.append(types.Content(role="user",  parts=fn_responses))

# ── API Endpoints ─────────────────────────────────────────────────────────────
@app.get("/")
async def root():
    has_key = "YOUR_GEMINI" not in GEMINI_API_KEY
    return {
        "status":    "running",
        "gemini":    "connected" if has_key else "NO KEY SET",
        "model":     GEMINI_MODEL,
        "mcp_server": MCP_SERVER,
    }

@app.get("/tools")
async def list_tools():
    tools = await get_mcp_tools()
    return {"tools": [{"name": t.name, "description": t.description} for t in tools]}

@app.post("/chat")
async def chat(req: ChatRequest):
    """Natural language chat — Gemini picks the right tool automatically."""
    if "YOUR_GEMINI" in GEMINI_API_KEY:
        return JSONResponse(status_code=400, content={
            "error": "Gemini API key not set. Edit client.py line 35 and add your key from aistudio.google.com/apikey"
        })
    try:
        result = await gemini_mcp_chat(req.message, req.history)
        return {"status": "ok", **result}
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})

@app.post("/tool")
async def direct_tool(req: ToolRequest):
    """Direct tool call — bypasses Gemini, returns raw NewsAPI data."""
    try:
        data = await call_mcp_tool(req.tool, req.args)
        return {"status": "ok", "tool": req.tool, "data": data}
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})

# ── Entry point ───────────────────────────────────────────────────────────────
if __name__ == "__main__":
    has_key = "YOUR_GEMINI" not in GEMINI_API_KEY
    print()
    print("=" * 56)
    print("  NewsAPI MCP + Gemini Intelligence Bridge")
    print("  URL     : http://localhost:8000")
    print("  Docs    : http://localhost:8000/docs")
    print(f"  Gemini  : {'READY' if has_key else 'KEY NOT SET -- edit line 35'}")
    print("=" * 56)
    if not has_key:
        print()
        print("  GET FREE KEY -> https://aistudio.google.com/apikey")
        print("  Then paste it in client.py line 35")
    print()
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="info")
