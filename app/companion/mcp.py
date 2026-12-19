"""Private, in-process MCP session scoped to one decision."""
from __future__ import annotations

import json

VERSION = "2025-11-25"


class Session:
    def __init__(self, catalog, execute):
        self.catalog = dict(catalog)
        self.execute = execute
        self.initialized = False
        self.next_id = 0

    async def exchange(self, request):
        method = request["method"]
        params = request.get("params", {})
        reply = {"jsonrpc": "2.0", "id": request.get("id")}
        if method == "initialize":
            result = {"protocolVersion": VERSION, "capabilities": {"tools": {}},
                      "serverInfo": {"name": "mutsumi-companion", "version": "1"}}
        elif method == "notifications/initialized":
            self.initialized = True
            return None
        elif not self.initialized:
            return {**reply, "error": {"code": -32002, "message": "Session not initialized"}}
        elif method == "tools/list":
            result = {"tools": [
                {"name": cap.name, "description": cap.description,
                 "inputSchema": cap.definition["function"]["parameters"]}
                for cap in self.catalog.values()
            ]}
        elif method == "tools/call":
            name = params.get("name")
            args = params.get("arguments", {})
            if name not in self.catalog or not isinstance(args, dict):
                return {**reply, "error": {"code": -32602, "message": "Tool or arguments unavailable"}}
            value = await self.execute(name, args)
            result = {"content": [{"type": "text", "text": json.dumps(value, ensure_ascii=False, default=str)}],
                      "isError": False}
        else:
            return {**reply, "error": {"code": -32601, "message": "Method not found"}}
        return {**reply, "result": result}

    async def request(self, method, params=None):
        self.next_id += 1
        response = await self.exchange({"jsonrpc": "2.0", "id": self.next_id, "method": method,
                                        "params": params or {}})
        if "error" in response:
            raise ValueError(response["error"]["message"])
        return response["result"]

    async def discover(self):
        result = await self.request("initialize", {"protocolVersion": VERSION, "capabilities": {},
                                                   "clientInfo": {"name": "mutsumi-host", "version": "1"}})
        if result["protocolVersion"] != VERSION:
            raise ValueError("MCP protocol version unavailable")
        await self.exchange({"jsonrpc": "2.0", "method": "notifications/initialized"})
        catalog = await self.request("tools/list")
        return [{"type": "function", "function": {"name": tool["name"], "description": tool["description"],
                 "parameters": tool["inputSchema"]}} for tool in catalog["tools"]]

    async def call(self, name, args):
        result = await self.request("tools/call", {"name": name, "arguments": args})
        return json.loads(result["content"][0]["text"])
