"""Minimal JSON-RPC client for Codex app-server over WebSocket."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from shutil import which
from typing import Any, Self

from aiohttp import ClientSession, ClientTimeout, ClientWebSocketResponse, WSMsgType

from ductor_bot.infra.platform import process_creation_flags
from ductor_bot.infra.process_tree import force_kill_process_tree, terminate_process_tree

_LISTEN_RE = re.compile(r"listening on:\s*(ws://\S+)", re.IGNORECASE)
logger = logging.getLogger(__name__)


@dataclass(slots=True)
class CodexAppServerProcess:
    process: asyncio.subprocess.Process | None
    ws_url: str
    external: bool = False
    drain_task: asyncio.Task[None] | None = None


@dataclass(slots=True)
class CodexAppServerConfig:
    cwd: str
    model: str | None = None
    approval_policy: str = "never"
    sandbox: str | None = "danger-full-access"
    provider: str = "codex"


class CodexAppServerManager:
    def __init__(self) -> None:
        self._server: CodexAppServerProcess | None = None
        self._lock = asyncio.Lock()

    async def current(self) -> CodexAppServerProcess | None:
        async with self._lock:
            server = self._server
            if server is not None and await _server_available(server):
                return server
            return None

    async def ensure(self) -> CodexAppServerProcess:
        async with self._lock:
            server = self._server
            if server is not None and await _server_available(server):
                return server

            codex = which("codex") or "codex"
            process = await asyncio.create_subprocess_exec(
                codex,
                "app-server",
                "--enable",
                "multi_agent",
                "--listen",
                "ws://127.0.0.1:0",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                creationflags=process_creation_flags(),
            )
            if process.stdout is None:
                raise RuntimeError("Codex app-server started without stdout")

            try:
                ws_url = await asyncio.wait_for(_read_listen_url(process.stdout), timeout=15)
            except Exception:
                await _stop_owned_server(CodexAppServerProcess(process=process, ws_url=""))
                raise
            drain_task = asyncio.create_task(_drain_output(process.stdout))
            self._server = CodexAppServerProcess(
                process=process,
                ws_url=ws_url,
                drain_task=drain_task,
            )
            logger.info("Codex app-server started ws_url=%s pid=%s", ws_url, process.pid)
            return self._server

    async def adopt_external(self, ws_url: str) -> None:
        """Use an already-running app-server owned by a visible terminal."""
        if not ws_url:
            return
        old_owned: CodexAppServerProcess | None = None
        async with self._lock:
            server = self._server
            if server is not None and await _server_available(server) and server.ws_url == ws_url:
                return
            if server is not None and not server.external:
                old_owned = server
            self._server = CodexAppServerProcess(process=None, ws_url=ws_url, external=True)
            logger.info("Codex app-server adopted external ws_url=%s", ws_url)

        if old_owned is not None:
            await _stop_owned_server(old_owned)

    async def stop(self) -> None:
        async with self._lock:
            server = self._server
            self._server = None

        await _stop_owned_server(server)


async def _server_available(server: CodexAppServerProcess | None) -> bool:
    if server is None:
        return False
    if server.external:
        return await _probe_ws_url(server.ws_url)
    return server.process is not None and server.process.returncode is None


async def _stop_owned_server(server: CodexAppServerProcess | None) -> None:
    if server is None or server.external or server.process is None or server.process.returncode is not None:
        return
    if server.drain_task is not None:
        server.drain_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await server.drain_task

    terminate_process_tree(server.process.pid)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(server.process.wait(), timeout=5)
        return

    force_kill_process_tree(server.process.pid)
    with contextlib.suppress(ProcessLookupError, RuntimeError):
        await server.process.wait()


_SHARED_MANAGER = CodexAppServerManager()
_SCOPED_MANAGERS: dict[str, CodexAppServerManager] = {}


def get_shared_codex_app_server_manager() -> CodexAppServerManager:
    return _SHARED_MANAGER


def get_scoped_codex_app_server_manager(scope_id: str) -> CodexAppServerManager:
    """Return the Codex app-server manager for a stable process scope."""
    if not scope_id:
        return _SHARED_MANAGER
    manager = _SCOPED_MANAGERS.get(scope_id)
    if manager is None:
        manager = CodexAppServerManager()
        _SCOPED_MANAGERS[scope_id] = manager
    return manager


async def stop_all_codex_app_server_managers() -> None:
    """Stop the shared manager and every scoped app-server manager."""
    managers = [_SHARED_MANAGER, *_SCOPED_MANAGERS.values()]
    _SCOPED_MANAGERS.clear()
    await asyncio.gather(*(manager.stop() for manager in managers), return_exceptions=True)


class CodexAppServerClient:
    def __init__(self, ws_url: str) -> None:
        self._ws_url = ws_url
        self._session: ClientSession | None = None
        self._ws: ClientWebSocketResponse | None = None
        self._next_id = 1
        self._notifications: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self._reader_task: asyncio.Task[None] | None = None
        self._closed_exc: Exception | None = None

    async def __aenter__(self) -> Self:
        self._session = ClientSession()
        self._ws = await self._session.ws_connect(self._ws_url)
        return self

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._reader_task is not None:
            self._reader_task.cancel()
            with contextlib.suppress(BaseException):
                await self._reader_task
            self._reader_task = None
        if self._ws is not None:
            await self._ws.close()
            self._ws = None
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def initialize(self) -> dict[str, Any]:
        return await self.request(
            "initialize",
            {
                "clientInfo": {"name": "ductor", "version": "0.1"},
                "capabilities": {"experimentalApi": True},
            },
        )

    async def thread_start(self, config: CodexAppServerConfig) -> dict[str, Any]:
        params: dict[str, Any] = {
            "cwd": config.cwd,
            "approvalPolicy": config.approval_policy,
            "sessionStartSource": "startup",
        }
        if config.model:
            params["model"] = config.model
        if config.sandbox is not None:
            params["sandbox"] = config.sandbox
        return await self.request("thread/start", params)

    async def thread_resume(self, thread_id: str, config: CodexAppServerConfig) -> dict[str, Any]:
        params: dict[str, Any] = {
            "threadId": thread_id,
            "cwd": config.cwd,
            "approvalPolicy": config.approval_policy,
        }
        if config.model:
            params["model"] = config.model
        if config.sandbox is not None:
            params["sandbox"] = config.sandbox
        return await self.request("thread/resume", params)

    async def thread_list(self, *, cwd: str | None = None, limit: int = 20) -> dict[str, Any]:
        params: dict[str, Any] = {"limit": limit}
        if cwd is not None:
            params["cwd"] = cwd
        return await self.request("thread/list", params)

    async def turn_start(  # noqa: PLR0913
        self,
        *,
        thread_id: str,
        user_message: str,
        cwd: str | None = None,
        model: str | None = None,
        approval_policy: str | None = None,
        effort: str | None = None,
        collaboration_mode: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "threadId": thread_id,
            "input": [{"type": "text", "text": user_message}],
        }
        if cwd is not None:
            params["cwd"] = cwd
        if model:
            params["model"] = model
        if approval_policy is not None:
            params["approvalPolicy"] = approval_policy
        if effort is not None and effort != "default":
            params["effort"] = effort
        if collaboration_mode is not None:
            params["collaborationMode"] = {
                "mode": collaboration_mode,
                "settings": {
                    "model": model or "",
                    "reasoning_effort": None if effort in {None, "default"} else effort,
                    "developer_instructions": None,
                },
            }
        return await self.request("turn/start", params)

    async def turn_interrupt(self, *, thread_id: str, turn_id: str) -> dict[str, Any]:
        return await self.request("turn/interrupt", {"threadId": thread_id, "turnId": turn_id})

    async def respond(self, request_id: int | str, result: dict[str, Any]) -> None:
        if self._ws is None:
            raise RuntimeError("Codex app-server client is not connected")
        await self._ws.send_json({"jsonrpc": "2.0", "id": request_id, "result": result})

    async def request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        request_timeout: float | None = None,
    ) -> dict[str, Any]:
        if self._ws is None:
            raise RuntimeError("Codex app-server client is not connected")

        request_id = self._next_id
        self._next_id += 1
        if self._reader_task is None or self._reader_task.done():
            await self._ws.send_json({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            return await self._request_direct(request_id, request_timeout=request_timeout)

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[request_id] = fut
        await self._ws.send_json({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        try:
            return await asyncio.wait_for(fut, timeout=request_timeout)
        finally:
            self._pending.pop(request_id, None)

    async def _request_direct(
        self,
        request_id: int,
        *,
        request_timeout: float | None,
    ) -> dict[str, Any]:
        async def _wait_response() -> dict[str, Any]:
            while True:
                if self._ws is None:
                    raise RuntimeError("Codex app-server client is not connected")
                message = await self._ws.receive()
                if message.type != WSMsgType.TEXT:
                    raise RuntimeError(f"Unexpected websocket message type: {message.type}")
                payload = json.loads(message.data)
                if "method" in payload:
                    await self._notifications.put(payload)
                    continue
                if "id" in payload and payload.get("id") == request_id:
                    if "error" in payload:
                        raise RuntimeError(json.dumps(payload["error"]))
                    result = payload.get("result", {})
                    return result if isinstance(result, dict) else {"result": result}

        return await asyncio.wait_for(_wait_response(), timeout=request_timeout)

    async def next_notification(self, *, notification_timeout: float | None = None) -> dict[str, Any]:
        if self._closed_exc is not None and self._notifications.empty():
            raise self._closed_exc
        self._ensure_reader()
        return await asyncio.wait_for(self._notifications.get(), timeout=notification_timeout)

    async def iter_notifications(self) -> AsyncIterator[dict[str, Any]]:
        while True:
            yield await self.next_notification()

    def start_reader(self) -> None:
        """Start the background reader so requests and notifications can race safely."""
        self._ensure_reader()

    def _ensure_reader(self) -> None:
        if self._reader_task is None or self._reader_task.done():
            self._reader_task = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:  # noqa: C901
        failure: Exception | None = None
        try:
            while True:
                if self._ws is None:
                    failure = RuntimeError("Codex app-server client is not connected")
                    break
                message = await self._ws.receive()
                if message.type == WSMsgType.TEXT:
                    await self._handle_payload(json.loads(message.data))
                    continue
                if message.type in {WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.CLOSING}:
                    failure = RuntimeError("Codex app-server websocket closed")
                    break
                if message.type == WSMsgType.ERROR:
                    err = self._ws.exception() if self._ws is not None else None
                    failure = RuntimeError(f"Codex app-server websocket error: {err}")
                    break
                failure = RuntimeError(f"Unexpected websocket message type: {message.type}")
                break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failure = exc if isinstance(exc, Exception) else RuntimeError(str(exc))

        if failure is not None:
            self._closed_exc = failure
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(self._closed_exc)

    async def _handle_payload(self, payload: dict[str, Any]) -> None:
        if "method" in payload:
            await self._notifications.put(payload)
            return
        if "id" in payload:
            request_id = payload.get("id")
            if not isinstance(request_id, int):
                return
            fut = self._pending.get(request_id)
            if fut is None or fut.done():
                return
            if "error" in payload:
                fut.set_exception(RuntimeError(json.dumps(payload["error"])))
                return
            result = payload.get("result", {})
            fut.set_result(result if isinstance(result, dict) else {"result": result})
            return
        if "method" in payload:
            await self._notifications.put(payload)


async def _read_listen_url(stdout: asyncio.StreamReader) -> str:
    while True:
        line = await stdout.readline()
        if not line:
            raise RuntimeError("Codex app-server exited before reporting a websocket URL")
        text = line.decode(errors="replace").strip()
        match = _LISTEN_RE.search(text)
        if match:
            return match.group(1)


async def _drain_output(stdout: asyncio.StreamReader) -> None:
    try:
        while await stdout.readline():
            pass
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("Codex app-server stdout drain failed", exc_info=True)


async def _probe_ws_url(ws_url: str) -> bool:
    if not ws_url:
        return False
    try:
        async with ClientSession(timeout=ClientTimeout(total=2)) as session:
            ws = await session.ws_connect(ws_url)
            await ws.close()
            return True
    except Exception:
        return False
