#!/usr/bin/env python3
r"""
NewsAPI MCP Server
File: C:\Users\RANJIT\Desktop\Github Projects\MCP\mcp_server.py
Run: DO NOT run this directly -- client.py starts it automatically
"""

import json
import asyncio
import os
import sys
import httpx
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv
from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import Tool, TextContent

load_dotenv()
API_KEY = os.environ.get("NEWSAPI_KEY")
if not API_KEY:
    sys.exit("Error: NEWSAPI_KEY environment variable is not set. Add it to your .env file.")

BASE_URL = "https://newsapi.org/v2"

app = Server("newsapi-mcp")

async def newsapi_get(endpoint: str, params: dict) -> dict:
    params["apiKey"] = API_KEY
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.get(f"{BASE_URL}/{endpoint}", params=params)
        r.raise_for_status()
        return r.json()

@app.list_tools()
async def list_tools() -> list[Tool]:
    return [
        Tool(
            name="search_news",
            description="Search across 150,000+ news sources. Use for any topic, keyword, or company name.",
            inputSchema={
                "type": "object",
                "properties": {
                    "query":     {"type": "string",  "description": "Search keywords. Supports AND / OR / NOT"},
                    "language":  {"type": "string",  "description": "2-letter code: en, de, nl, fr. Default: en"},
                    "sort_by":   {"type": "string",  "enum": ["publishedAt", "popularity", "relevancy"]},
                    "page_size": {"type": "integer", "description": "Results to return (1-20). Default: 10"},
                },
                "required": ["query"],
            },
        ),
        Tool(
            name="get_top_headlines",
            description="Get live breaking headlines filtered by country and category.",
            inputSchema={
                "type": "object",
                "properties": {
                    "country":   {"type": "string", "description": "2-letter code: us, gb, de, nl, in, sg"},
                    "category":  {"type": "string", "enum": ["business","technology","general","health","science","sports","entertainment"]},
                    "query":     {"type": "string", "description": "Optional keyword filter"},
                    "page_size": {"type": "integer","description": "Results (1-20). Default: 10"},
                },
            },
        ),
        Tool(
            name="get_sources",
            description="List available news publishers indexed by NewsAPI.",
            inputSchema={
                "type": "object",
                "properties": {
                    "category": {"type": "string", "enum": ["business","technology","general","health","science","sports","entertainment"]},
                    "language": {"type": "string", "description": "2-letter code: en, de, nl"},
                    "country":  {"type": "string", "description": "2-letter code: us, gb, de, nl"},
                },
            },
        ),
        Tool(
            name="get_tech_briefing",
            description="Curated enterprise/tech news briefing with preset topics.",
            inputSchema={
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "enum": ["servicenow","enterprise_architecture","itsm","ai_enterprise","heineken_beverage","cloud_azure"],
                        "description": "Topic preset to fetch news for",
                    },
                },
                "required": ["topic"],
            },
        ),
    ]

def _week_ago() -> str:
    return (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")

def _err(msg: str) -> list[TextContent]:
    return [TextContent(type="text", text=json.dumps({"error": msg}))]

@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[TextContent]:
    try:
        if name == "search_news":
            params = {
                "q":        arguments["query"],
                "from":     _week_ago(),
                "sortBy":   arguments.get("sort_by", "publishedAt"),
                "language": arguments.get("language", "en"),
                "pageSize": min(arguments.get("page_size", 10), 20),
            }
            data     = await newsapi_get("everything", params)
            articles = _fmt(data.get("articles", []))
            return [TextContent(type="text", text=json.dumps({
                "query": arguments["query"], "total": data.get("totalResults", 0),
                "articles": articles
            }, indent=2))]

        elif name == "get_top_headlines":
            params = {"pageSize": min(arguments.get("page_size", 10), 20)}
            if arguments.get("country"):  params["country"]  = arguments["country"]
            if arguments.get("category"): params["category"] = arguments["category"]
            if arguments.get("query"):    params["q"]        = arguments["query"]
            # NewsAPI requires at least country or q; category alone is not valid
            if not any(k in params for k in ("country", "q")): params["country"] = "us"
            data     = await newsapi_get("top-headlines", params)
            articles = _fmt(data.get("articles", []))
            return [TextContent(type="text", text=json.dumps({
                "country": arguments.get("country", "us"), "category": arguments.get("category", "general"),
                "total": data.get("totalResults", 0), "articles": articles
            }, indent=2))]

        elif name == "get_sources":
            params = {}
            if arguments.get("category"): params["category"] = arguments["category"]
            if arguments.get("language"): params["language"]  = arguments["language"]
            if arguments.get("country"):  params["country"]   = arguments["country"]
            data = await newsapi_get("top-headlines/sources", params)
            sources = [{"id": s["id"], "name": s["name"], "category": s["category"],
                        "language": s["language"], "country": s["country"], "url": s["url"]}
                       for s in data.get("sources", [])]
            return [TextContent(type="text", text=json.dumps({"total": len(sources), "sources": sources}, indent=2))]

        elif name == "get_tech_briefing":
            PRESETS = {
                "servicenow":             "ServiceNow OR \"service now\" ITSM",
                "enterprise_architecture": "enterprise architecture OR LeanIX OR TOGAF",
                "itsm":                   "ITSM OR \"IT service management\"",
                "ai_enterprise":          "enterprise AI OR generative AI OR LLM OR MCP",
                "heineken_beverage":      "Heineken OR \"beer market\" OR FMCG beverage",
                "cloud_azure":            "Microsoft Azure OR cloud infrastructure",
            }
            topic = arguments["topic"]
            q     = PRESETS[topic]
            data  = await newsapi_get("everything", {"q": q, "from": _week_ago(),
                                                     "sortBy": "popularity", "language": "en", "pageSize": 10})
            return [TextContent(type="text", text=json.dumps({
                "topic": topic, "query": q,
                "total": data.get("totalResults", 0), "articles": _fmt(data.get("articles", []))
            }, indent=2))]

        return [TextContent(type="text", text=f"Unknown tool: {name}")]

    except httpx.HTTPStatusError as e:
        return _err(f"NewsAPI request failed: {e.response.status_code} {e.response.text}")
    except httpx.TimeoutException:
        return _err("NewsAPI request timed out")
    except httpx.RequestError as e:
        return _err(f"Network error: {e}")

def _fmt(raw):
    return [{"title": a.get("title",""), "source": a.get("source",{}).get("name",""),
             "published_at": a.get("publishedAt",""), "description": a.get("description",""),
             "url": a.get("url","")} for a in raw]

async def main():
    async with stdio_server() as (r, w):
        await app.run(r, w, app.create_initialization_options())

if __name__ == "__main__":
    asyncio.run(main())
