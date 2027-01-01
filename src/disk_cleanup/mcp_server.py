"""Finite MCP 2025-06-18 stdio adapter, Python standard library only."""
import argparse
import json
import sys
from .agent_service import AgentService

PROTOCOL = "2025-06-18"
MAX_MESSAGE = 1024**2


def tool(name, description, properties, required=(), writes=False):
    return {"name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties, "required": list(required),
                            "additionalProperties": False},
            "annotations": {"readOnlyHint": not writes, "destructiveHint": False,
                            "idempotentHint": not writes, "openWorldHint": False}}


TOOLS = [
    tool("get_capabilities", "Discover configured scopes and limits without scanning.", {}),
    tool("scan_scope", "Read one configured scope. Supply a fresh client-generated 32-hex operation_id before calling; reuse only reads prior state, never replays. Writes reports in state directory; never cleans.",
         {"scope_id": {"type": "string"}, "operation_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
          "seconds": {"type": "integer", "minimum": 1, "maximum": 30},
          "file_limit": {"type": "integer", "minimum": 1, "maximum": 500}}, ["scope_id", "operation_id"], writes=True),
    tool("read_report", "Read a prior operation by ID without re-scanning or replaying.",
         {"operation_id": {"type": "string", "pattern": "^[0-9a-f]{32}$"}}, ["operation_id"]),
]


class RpcError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message


class Server:
    def __init__(self, service):
        self.service = service
        self.initialized = False
        self.ready = False

    def handle(self, request):
        request_id = request.get("id") if isinstance(request, dict) else None
        try:
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
                raise RpcError(-32600, "Invalid request")
            if "id" in request and (type(request_id) not in (int, str)):
                request_id = None
                raise RpcError(-32600, "Invalid request ID")
            method = request["method"]
            params = request.get("params", {})
            if not isinstance(params, dict):
                raise RpcError(-32602, "params must be an object")
            if "id" not in request:
                if method == "notifications/initialized" and self.initialized:
                    self.ready = True
                return None
            if method == "ping":
                result = {}
            elif method == "initialize":
                client = params.get("clientInfo", {})
                if (self.initialized or not isinstance(params.get("protocolVersion"), str)
                    or not isinstance(params.get("capabilities"), dict) or not isinstance(client, dict)
                    or not isinstance(client.get("name"), str) or not isinstance(client.get("version"), str)):
                    raise RpcError(-32602, "Invalid initialization")
                self.initialized = True
                result = {"protocolVersion": PROTOCOL, "capabilities": {"tools": {"listChanged": False}},
                          "serverInfo": {"name": "disk-cleanup", "version": "0.1.0"},
                          "instructions": "Configured-scope metadata only. No deletion or migration execution."}
            else:
                if not self.ready:
                    raise RpcError(-32000, "Initialize and send notifications/initialized first")
                if method == "tools/list":
                    if params.get("cursor") is not None:
                        raise RpcError(-32602, "No pagination cursor is supported")
                    result = {"tools": TOOLS}
                elif method == "tools/call":
                    result = self.call(params)
                else:
                    raise RpcError(-32601, "Method not found")
            return {"jsonrpc": "2.0", "id": request_id, "result": result}
        except RpcError as error:
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": error.code, "message": error.message}}

    def call(self, params):
        name, arguments = params.get("name"), params.get("arguments", {})
        definition = next((t for t in TOOLS if t["name"] == name), None)
        if definition is None:
            raise RpcError(-32602, "Unknown tool")
        schema = definition["inputSchema"]
        if not isinstance(arguments, dict) or set(arguments) - set(schema["properties"]) or set(schema["required"]) - set(arguments):
            raise RpcError(-32602, "Invalid tool arguments")
        for key, value in arguments.items():
            kind = schema["properties"][key]["type"]
            if (kind == "integer" and type(value) is not int) or (kind == "string" and not isinstance(value, str)):
                raise RpcError(-32602, "Invalid argument type")
        try:
            function = {"get_capabilities": self.service.capabilities,
                        "scan_scope": self.service.scan_scope, "read_report": self.service.read_report}[name]
            data = function(**arguments)
            error = data.get("operation", data).get("status") in {"failed", "unknown"}
        except (OSError, ValueError) as failure:
            data, error = {"status": "rejected", "message": str(failure), "execution_supported": False}, True
        except Exception as failure:
            print("disk-cleanup adapter error: " + type(failure).__name__, file=sys.stderr)
            data, error = {"status": "unknown", "operation_id": arguments.get("operation_id"),
                           "message": "Read durable state; do not replay automatically.", "execution_supported": False}, True
        return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=True)}],
                "structuredContent": data, "isError": error}


def serve(service, source, sink):
    server = Server(service)
    while True:
        line = source.readline(MAX_MESSAGE + 1)
        if not line:
            return
        if len(line) > MAX_MESSAGE:
            sink.write(b'{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"Message too large"}}\n')
            sink.flush()
            return
        try:
            request = json.loads(line.decode("utf-8"))
            response = server.handle(request)
        except (UnicodeError, json.JSONDecodeError):
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        if response is not None:
            sink.write((json.dumps(response, ensure_ascii=True, separators=(",", ":")) + "\n").encode("utf-8"))
            sink.flush()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Disk Cleanup scoped MCP stdio server")
    parser.add_argument("--state-dir", required=True, help="Existing absolute report directory outside all scopes")
    parser.add_argument("--scope", action="append", default=[], metavar="ID=ABSOLUTE_DIRECTORY")
    args = parser.parse_args(argv)
    scopes = {}
    for item in args.scope:
        name, separator, path = item.partition("=")
        if not separator or name in scopes:
            parser.error("--scope requires unique ID=ABSOLUTE_DIRECTORY")
        scopes[name] = path
    try:
        service = AgentService(args.state_dir, scopes)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    serve(service, sys.stdin.buffer, sys.stdout.buffer)


if __name__ == "__main__":
    main()
