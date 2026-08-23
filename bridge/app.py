"""HTTP bridge that exposes the local ETABS MCP server to the browser UI.

Spawns server.py over stdio (same as Claude Desktop does), keeps one
persistent MCP session so the ETABS COM connection survives between
prompts, and serves the WebLLM chat page plus two JSON endpoints:

    GET  /tools  -> list of MCP tools (name, description, input_schema)
    POST /call   -> {"name": str, "arguments": dict} -> {"ok": bool, "result": str}

Run with the project venv:
    D:\MCP_etabs\mcp_etabs\Scripts\python.exe bridge\app.py
Then open http://localhost:8000
"""

from __future__ import annotations

import asyncio
import os
import sys
import webbrowser
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

import anthropic
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

BRIDGE_DIR = Path(__file__).resolve().parent
SERVER_DIR = BRIDGE_DIR.parent
STATIC_DIR = BRIDGE_DIR / "static"
REPORT_DIR = SERVER_DIR / "latex"

# app.py lives in bridge/, so the sibling tools/ package needs to be importable
# for the window-capture helpers.
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

DEFAULT_ETABS_DIR = r"C:\Program Files\Computers and Structures\ETABS 23"


class McpBridge:
    """Owns the stdio subprocess and the single shared MCP session."""

    def __init__(self) -> None:
        self._stack = AsyncExitStack()
        self._lock = asyncio.Lock()  # ETABS COM is single-threaded; serialize calls
        self.session: ClientSession | None = None
        self.tools: list[dict] = []

    async def start(self) -> None:
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(SERVER_DIR / "server.py")],
            cwd=str(SERVER_DIR),
            env={
                **os.environ,
                "ETABS_INSTALL_DIR": os.environ.get("ETABS_INSTALL_DIR", DEFAULT_ETABS_DIR),
            },
        )
        read, write = await self._stack.enter_async_context(stdio_client(params))
        self.session = await self._stack.enter_async_context(ClientSession(read, write))
        await self.session.initialize()
        listing = await self.session.list_tools()
        self.tools = [
            {
                "name": t.name,
                "description": t.description or "",
                "input_schema": t.inputSchema or {},
            }
            for t in listing.tools
        ]

    async def call(self, name: str, arguments: dict) -> tuple[bool, str]:
        assert self.session is not None
        async with self._lock:
            result = await self.session.call_tool(name, arguments)
        parts = [c.text for c in result.content if getattr(c, "text", None)]
        text = "\n".join(parts) if parts else "(tool returned no text)"
        return (not result.isError, text)

    async def stop(self) -> None:
        await self._stack.aclose()


bridge = McpBridge()


@asynccontextmanager
async def lifespan(app: Starlette):
    await bridge.start()
    print(f"[bridge] MCP session ready with {len(bridge.tools)} tools")
    if os.environ.get("ETABS_BRIDGE_NO_BROWSER") != "1":
        webbrowser.open("http://localhost:8000")
    try:
        yield
    finally:
        await bridge.stop()


async def index(request: Request) -> FileResponse:
    # never cache the UI — stale JS/prompt versions cause confusing model behavior
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


async def list_tools(request: Request) -> JSONResponse:
    return JSONResponse(bridge.tools)


async def call_tool(request: Request) -> JSONResponse:
    try:
        body = await request.json()
        name = body["name"]
        arguments = body.get("arguments") or {}
    except Exception:
        return JSONResponse({"ok": False, "result": "Bad request body"}, status_code=400)

    if not any(t["name"] == name for t in bridge.tools):
        return JSONResponse({"ok": False, "result": f"Unknown tool: {name}"}, status_code=404)

    try:
        ok, text = await bridge.call(name, arguments)
        return JSONResponse({"ok": ok, "result": text})
    except Exception as exc:  # surface tool crashes to the UI instead of a 500 page
        return JSONResponse({"ok": False, "result": f"Bridge error: {exc!r}"})


# ---------------------------------------------------------------- report pane

# Only these are servable, by fixed name: the pane must never become a way to
# read arbitrary files off the machine via a crafted path.
REPORT_FILES = {
    "pdf": ("e030_report.pdf", "application/pdf"),
    "tex": ("e030_report.tex", "text/plain; charset=utf-8"),
    "spectrum": ("E030_SPECTRUM.png", "image/png"),
    "csv": ("E030_SPECTRUM.csv", "text/plain; charset=utf-8"),
}


def _report_path(kind: str) -> Path | None:
    entry = REPORT_FILES.get(kind)
    if not entry:
        return None
    path = REPORT_DIR / entry[0]
    return path if path.is_file() else None


async def report_status(request: Request) -> JSONResponse:
    """What the report pane can currently show, and how fresh it is."""
    out = {}
    for kind, (name, _) in REPORT_FILES.items():
        path = REPORT_DIR / name
        out[kind] = ({"available": True, "modified": path.stat().st_mtime,
                      "bytes": path.stat().st_size}
                     if path.is_file() else {"available": False})
    return JSONResponse(out)


async def report_file(request: Request) -> Response:
    kind = request.path_params["kind"]
    path = _report_path(kind)
    if path is None:
        return PlainTextResponse(f"No {kind} report yet.", status_code=404)
    return FileResponse(
        path,
        media_type=REPORT_FILES[kind][1],
        headers={"Cache-Control": "no-store", "Content-Disposition": "inline"},
    )


# ---------------------------------------------------------------- window view


async def window_list(request: Request) -> JSONResponse:
    """Candidate windows to mirror, so the user can pick a different one."""
    try:
        from tools.window_capture import list_windows, DEFAULT_PROCESS
        windows = await run_in_threadpool(list_windows)
    except Exception as exc:
        return JSONResponse({"error": f"{type(exc).__name__}: {exc}", "windows": []})
    return JSONResponse({"default_process": DEFAULT_PROCESS, "windows": windows})


async def window_shot(request: Request) -> Response:
    """One JPEG frame of the ETABS window (or of `hwnd`, when given)."""
    try:
        from tools.window_capture import capture_window, find_window
    except Exception as exc:
        return PlainTextResponse(f"Window capture unavailable: {exc}", status_code=501)

    raw_hwnd = request.query_params.get("hwnd")
    try:
        if raw_hwnd:
            hwnd = int(raw_hwnd)
        else:
            target = await run_in_threadpool(find_window)
            if target is None:
                return PlainTextResponse("ETABS window not found - is ETABS open?",
                                         status_code=404)
            hwnd = target["hwnd"]
        frame = await run_in_threadpool(capture_window, hwnd)
    except Exception as exc:
        return PlainTextResponse(str(exc), status_code=409)

    return Response(frame, media_type="image/jpeg",
                    headers={"Cache-Control": "no-store"})


CLAUDE_MODEL = "claude-opus-5"
CLAUDE_SYSTEM = (
    "You verify CSI ETABS models against the Peruvian seismic norm NTE E.030 (2026) "
    "through the provided tools. Normal order: connect_etabs, check_model_units, "
    "create_e030_spectrum, create_e030_spectrum_cases, create_e030_drift_cases, "
    "run_analysis, then the check_* tools, then generate_e030_latex_report.\n\n"
    "NEVER invent seismic parameters. Z, U, S, R0, Ia, Ip, Tp, TL and whether the "
    "structure is regular must come from the user - if any is missing, ask for it "
    "instead of calling the tool with a guess. Report tool errors honestly rather "
    "than retrying blindly."
)

# server-side conversation state for the Claude provider (single local user)
claude_history: list = []


async def claude_chat(request: Request) -> JSONResponse:
    """Run one user turn through the Claude API with native tool use.

    The full agent loop happens here: Claude picks tools, the bridge executes
    them against ETABS, and the loop continues until Claude answers. Returns
    the turn as an ordered list of events for the UI to render.
    """
    try:
        body = await request.json()
        text = body["text"]
        api_key = (body.get("api_key") or "").strip() or None
    except Exception:
        return JSONResponse({"ok": False, "events": [], "error": "Bad request body"}, status_code=400)

    try:
        client = anthropic.AsyncAnthropic(api_key=api_key) if api_key else anthropic.AsyncAnthropic()
    except Exception:
        return JSONResponse({
            "ok": False, "events": [],
            "error": "No Anthropic API key. Paste one in the key field, or set ANTHROPIC_API_KEY before starting the bridge.",
        })

    tools = [
        {"name": t["name"], "description": t["description"], "input_schema": t["input_schema"]}
        for t in bridge.tools
    ]
    # work on a copy; commit to claude_history only if the turn completes,
    # so a failed request can't leave a dangling tool_use without its result
    messages = claude_history + [{"role": "user", "content": text}]
    events: list[dict] = []

    try:
        for _ in range(10):
            response = await client.messages.create(
                model=CLAUDE_MODEL,
                max_tokens=16000,
                system=CLAUDE_SYSTEM,
                tools=tools,
                messages=messages,
            )
            messages.append({"role": "assistant", "content": response.content})
            for block in response.content:
                if block.type == "text" and block.text:
                    events.append({"type": "text", "text": block.text})
                elif block.type == "tool_use":
                    events.append({"type": "tool_call", "name": block.name, "args": block.input})

            if response.stop_reason == "tool_use":
                results = []
                for block in response.content:
                    if block.type != "tool_use":
                        continue
                    try:
                        ok, result_text = await bridge.call(block.name, dict(block.input or {}))
                    except Exception as exc:
                        ok, result_text = False, f"Bridge error: {exc!r}"
                    events.append({"type": "tool_result", "text": result_text})
                    results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": result_text,
                        "is_error": not ok,
                    })
                messages.append({"role": "user", "content": results})
                continue

            if response.stop_reason == "refusal":
                events.append({"type": "error", "text": "Claude declined this request."})
            break
        else:
            events.append({"type": "error", "text": "Stopped after 10 tool rounds without a final answer."})

        claude_history[:] = messages
        return JSONResponse({"ok": True, "events": events})
    except TypeError:
        # the SDK raises TypeError at request time when no credentials resolve
        return JSONResponse({
            "ok": False, "events": events,
            "error": "No Anthropic API key. Paste one in the key field, or set ANTHROPIC_API_KEY before starting the bridge.",
        })
    except anthropic.AuthenticationError:
        return JSONResponse({"ok": False, "events": events, "error": "Invalid Anthropic API key."})
    except anthropic.RateLimitError:
        return JSONResponse({"ok": False, "events": events, "error": "Rate limited by the Claude API — wait a moment and retry."})
    except anthropic.APIStatusError as exc:
        return JSONResponse({"ok": False, "events": events, "error": f"Claude API error {exc.status_code}: {exc.message}"})
    except anthropic.APIConnectionError:
        return JSONResponse({"ok": False, "events": events, "error": "Cannot reach the Claude API — check your internet connection."})


async def claude_reset(request: Request) -> JSONResponse:
    claude_history.clear()
    return JSONResponse({"ok": True})


app = Starlette(
    routes=[
        Route("/", index),
        Route("/tools", list_tools),
        Route("/call", call_tool, methods=["POST"]),
        Route("/claude", claude_chat, methods=["POST"]),
        Route("/claude/reset", claude_reset, methods=["POST"]),
        Route("/report/status", report_status),
        Route("/report/{kind}", report_file),
        Route("/window/list", window_list),
        Route("/window/shot", window_shot),
    ],
    lifespan=lifespan,
)


def main() -> None:
    if sys.platform == "win32":
        # stdio subprocess transport needs the proactor loop
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    uvicorn.run(app, host="127.0.0.1", port=8000, loop="asyncio")


if __name__ == "__main__":
    main()
