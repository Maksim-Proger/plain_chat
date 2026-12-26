"""Минимальный MCP-клиент: stdio и Streamable HTTP, tools/list и tools/call."""

from __future__ import annotations

import json
import queue
import re
import shlex
import ssl
import subprocess
import threading
import uuid
from typing import Any

import httpx
import truststore

from .net_security import validate_endpoint_url

PROTOCOL_VERSION = "2024-11-05"
REQUEST_TIMEOUT = 30.0


class McpError(Exception):
    pass


def _safe_name(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", value)[:40] or "server"


class _StdioTransport:
    def __init__(self, config: dict[str, Any]) -> None:
        self.config = config
        self.process: subprocess.Popen[bytes] | None = None
        self.lines: queue.Queue[bytes] = queue.Queue()

    def __enter__(self) -> "_StdioTransport":
        command = self.config.get("command")
        if not isinstance(command, str) or not command.strip():
            raise McpError("У stdio-сервера не задан command.")
        args = self.config.get("args") or []
        if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
            raise McpError("args должен быть списком строк.")
        try:
            argv = [*shlex.split(command, posix=False), *args]
            self.process = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as err:
            raise McpError(f"Не удалось запустить MCP-сервер: {err}") from err
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()
        return self

    def _read_stdout(self) -> None:
        assert self.process and self.process.stdout
        for line in self.process.stdout:
            self.lines.put(line)

    def _read_stderr(self) -> None:
        if self.process and self.process.stderr:
            for _line in self.process.stderr:
                pass

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not self.process or not self.process.stdin:
            raise McpError("MCP-процесс не запущен.")
        try:
            self.process.stdin.write(json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n")
            self.process.stdin.flush()
        except OSError as err:
            raise McpError(f"MCP-процесс не принимает команды: {err}") from err
        expected = payload.get("id")
        while True:
            try:
                line = self.lines.get(timeout=REQUEST_TIMEOUT)
            except queue.Empty as err:
                raise McpError("MCP-сервер не ответил вовремя.") from err
            try:
                response = json.loads(line)
            except ValueError:
                continue
            if response.get("id") == expected:
                return response

    def notify(self, payload: dict[str, Any]) -> None:
        if self.process and self.process.stdin:
            self.process.stdin.write(json.dumps(payload).encode("utf-8") + b"\n")
            self.process.stdin.flush()

    def __exit__(self, *_args: Any) -> None:
        if self.process:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()


class _HttpTransport:
    def __init__(self, config: dict[str, Any]) -> None:
        self.url = config.get("url")
        if not isinstance(self.url, str):
            raise McpError("У HTTP-сервера не задан корректный url.")
        try:
            validate_endpoint_url(
                self.url,
                allow_insecure_http=bool(config.get("allowInsecureHttp")),
            )
        except ValueError as error:
            raise McpError(str(error)) from error
        headers = config.get("headers") or {}
        if not isinstance(headers, dict):
            raise McpError("headers должен быть объектом.")
        self.headers = {str(key): str(value) for key, value in headers.items()}
        self.client = httpx.Client(
            verify=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT),
            timeout=REQUEST_TIMEOUT,
            follow_redirects=False,
        )
        self.session_id = ""

    def __enter__(self) -> "_HttpTransport":
        return self

    def _post(self, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {
            **self.headers,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        try:
            response = self.client.post(self.url, json=payload, headers=headers)
        except httpx.HTTPError as err:
            raise McpError(f"MCP HTTP-сервер недоступен: {err}") from err
        if response.status_code >= 400:
            raise McpError(f"MCP HTTP-сервер вернул {response.status_code}.")
        self.session_id = response.headers.get("Mcp-Session-Id", self.session_id)
        if not response.content:
            return {}
        content_type = response.headers.get("Content-Type", "")
        if "text/event-stream" in content_type:
            for line in response.text.splitlines():
                if line.startswith("data:"):
                    return json.loads(line[5:].strip())
            return {}
        try:
            return response.json()
        except ValueError as err:
            raise McpError("MCP HTTP-сервер вернул не JSON.") from err

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post(payload)

    def notify(self, payload: dict[str, Any]) -> None:
        self._post(payload)

    def __exit__(self, *_args: Any) -> None:
        self.client.close()


class _Session:
    def __init__(self, config: dict[str, Any]) -> None:
        transport = config.get("transport", "stdio")
        if transport == "stdio":
            self.transport = _StdioTransport(config)
        elif transport in ("http", "streamable-http", "streamable_http"):
            self.transport = _HttpTransport(config)
        else:
            raise McpError(f"Неизвестный MCP transport: {transport}")

    def __enter__(self) -> "_Session":
        self.transport.__enter__()
        try:
            result = self.request("initialize", {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "PlainChat", "version": "2.1.0"},
            })
            if "result" not in result:
                raise McpError("MCP initialize не вернул result.")
            self.transport.notify({"jsonrpc": "2.0", "method": "notifications/initialized"})
            return self
        except Exception:
            self.transport.__exit__(None, None, None)
            raise

    def __exit__(self, *args: Any) -> None:
        self.transport.__exit__(*args)

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        response = self.transport.request({
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params or {},
        })
        if "error" in response:
            raise McpError(str(response["error"]))
        return response.get("result") or {}


def _definition(server: str, tool: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    name = tool.get("name")
    if not isinstance(name, str) or not name:
        return None
    schema = tool.get("inputSchema") or {"type": "object", "properties": {}}
    if not isinstance(schema, dict):
        schema = {"type": "object", "properties": {}}
    full_name = f"mcp__{_safe_name(server)}__{_safe_name(name)}"[:64]
    annotations = tool.get("annotations") or {}
    definition = {
        "type": "function",
        "function": {
            "name": full_name,
            "description": str(tool.get("description") or f"MCP {server}/{name}")[:1000],
            "parameters": schema,
        },
    }
    return definition, {"server": server, "tool": name, "readOnly": bool(annotations.get("readOnlyHint"))}


class McpManager:
    def __init__(self, configs: Any) -> None:
        self.configs = [item for item in configs if isinstance(item, dict) and item.get("enabled", True)] if isinstance(configs, list) else []
        self.meta: dict[str, dict[str, Any]] = {}
        self.errors: list[str] = []

    def discover(self) -> list[dict[str, Any]]:
        definitions = []
        for config in self.configs:
            server = str(config.get("name") or "server")
            try:
                with _Session(config) as session:
                    result = session.request("tools/list")
                for tool in result.get("tools") or []:
                    if not isinstance(tool, dict):
                        continue
                    converted = _definition(server, tool)
                    if converted:
                        definition, meta = converted
                        definitions.append(definition)
                        self.meta[definition["function"]["name"]] = {**meta, "config": config}
            except (McpError, OSError, ValueError) as err:
                self.errors.append(f"{server}: {err}")
        return definitions

    def is_trusted_read_only(self, name: str) -> bool:
        meta = self.meta.get(name) or {}
        return bool(meta.get("readOnly") and (meta.get("config") or {}).get("trustedReadOnly") is True)

    def requires_approval(self, name: str, settings: dict[str, Any]) -> bool:
        if self.is_trusted_read_only(name):
            return False
        return settings.get("agentMode") != "never"

    def call(self, name: str, arguments: Any) -> tuple[bool, str]:
        meta = self.meta.get(name)
        if not meta:
            return False, "MCP-инструмент не найден."
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments or "{}")
            except ValueError:
                return False, "Аргументы MCP-инструмента не являются корректным JSON."
        if not isinstance(arguments, dict):
            return False, "Аргументы MCP-инструмента должны быть объектом."
        try:
            with _Session(meta["config"]) as session:
                result = session.request("tools/call", {"name": meta["tool"], "arguments": arguments})
        except (McpError, OSError, ValueError) as err:
            return False, str(err)
        parts = []
        for item in result.get("content") or []:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        if not parts and "structuredContent" in result:
            parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
        text = "\n".join(parts)[:20_000] or "MCP-инструмент завершён без текстового результата."
        return not bool(result.get("isError")), text


def protect_mcp_servers(servers: Any, vault: Any) -> tuple[list[Any], bool]:
    protected = []
    changed = False
    for item in servers if isinstance(servers, list) else []:
        if not isinstance(item, dict):
            protected.append(item)
            continue
        server = dict(item)
        headers = server.get("headers")
        if isinstance(headers, dict):
            secret_ref = server.get("secretRef")
            if headers:
                if not isinstance(secret_ref, str) or not re.fullmatch(r"mcp-[0-9a-f]{32}", secret_ref):
                    secret_ref = f"mcp-{uuid.uuid4().hex}"
                    server["secretRef"] = secret_ref
                vault.write(json.dumps(headers, ensure_ascii=False), secret_ref)
            else:
                if isinstance(secret_ref, str):
                    vault.clear(secret_ref)
                server.pop("secretRef", None)
            server.pop("headers")
            changed = True
        protected.append(server)
    return protected, changed


def runtime_mcp_servers(servers: Any, vault: Any) -> list[Any]:
    runtime = []
    for item in servers if isinstance(servers, list) else []:
        if not isinstance(item, dict):
            runtime.append(item)
            continue
        server = dict(item)
        secret_ref = server.pop("secretRef", None)
        if isinstance(secret_ref, str):
            try:
                headers = json.loads(vault.read(secret_ref) or "{}")
            except ValueError:
                headers = {}
            server["headers"] = headers if isinstance(headers, dict) else {}
        runtime.append(server)
    return runtime
