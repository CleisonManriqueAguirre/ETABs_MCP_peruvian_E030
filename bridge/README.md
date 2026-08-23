# ETABS Browser Bridge + In-Browser Qwen

Chat with your ETABS MCP server from the browser. Two providers, switchable
from the dropdown in the header:

- **Local Qwen** — a small model running **entirely in your browser** via
  WebLLM/WebGPU (no API key, no cost).
- **Claude API** — Claude Opus (`claude-opus-5`) with native tool use; the
  agent loop runs inside the bridge (`POST /claude`). Paste your Anthropic
  API key in the header field (stored in your browser's localStorage and
  sent only to the local bridge), or set `ANTHROPIC_API_KEY` before starting
  the bridge. Conversation history is kept in the bridge; `POST /claude/reset`
  clears it.

## Architecture

```
Browser (index.html)                      Local bridge (app.py)
┌─────────────────────────┐    HTTP      ┌──────────────────────┐   stdio    ┌───────────┐
│ Qwen 2.5 via WebLLM     │ ───────────► │ Starlette on :8000   │ ─────────► │ server.py │──► ETABS (COM)
│ decides which tool to   │  POST /call  │ persistent MCP       │    MCP     │ (FastMCP) │
│ call, summarizes result │  GET /tools  │ ClientSession        │            └───────────┘
└─────────────────────────┘              └──────────────────────┘
```

The MCP session is persistent, so the ETABS connection made by one prompt
is still alive for the next one.

## Run

1. Start ETABS and open (or create) a model.
2. Start the bridge:
   ```
   D:\MCP_etabs\mcp_etabs\Scripts\python.exe D:\MCP_etabs\etabs_no_git_folder\bridge\app.py
   ```
3. Open **http://localhost:8000** in Chrome or Edge (WebGPU required).
4. Pick a model (Qwen2.5 **1.5B** is the default; ~950 MB downloaded once,
   then cached by the browser) and click **Load model**.
5. Type: `please connect to etabs` → Qwen calls the `connect_etabs` tool and
   reports the success message.

## Debug mode (no model needed)

Prefix a message with `/call` to hit a tool directly, bypassing Qwen:

```
/call ping
/call connect_etabs
/call get_etabs_table {"table_description": "frame forces"}
```

## Notes

- Tool calling with 0.5B is flaky; 1.5B is decent for simple commands;
  3B is noticeably better if your GPU has ~4 GB+ of memory.
- The model files come from Hugging Face the first time you load them and
  are cached in the browser (IndexedDB/Cache API).
- The bridge only listens on 127.0.0.1 — nothing is exposed to the network.
