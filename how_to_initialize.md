# ETABS MCP — How to Run

## One command

```
D:\MCP_etabs\etabs_no_git_folder\run.bat
```

That's it. It starts the MCP server + web UI and opens **http://localhost:8000** in your browser automatically.

(Tip: start ETABS with your model open first — attaching to a running ETABS is more reliable than auto-starting it.)

In the browser, pick a provider in the top-left dropdown:
- **Local Qwen (free)** — runs in your browser, no API key. Load the model, then chat: `please connect to etabs`
- **Claude API** — much smarter; paste your Anthropic API key (from https://console.anthropic.com) in the key field and just chat. No model loading needed. Costs per use.
- Either way, you can call tools directly without a model: `/call ping`, `/call connect_etabs`

## Using with Claude Desktop instead

Copy this into `C:\Users\cleis\AppData\Roaming\Claude-3p\claude_desktop_config.json` (or whichever config your Claude Desktop reads), then fully restart the app:

```json
{
  "mcpServers": {
    "etabs": {
      "command": "D:\\MCP_etabs\\mcp_etabs\\Scripts\\python.exe",
      "args": ["D:\\MCP_etabs\\etabs_no_git_folder\\server.py"],
      "env": {
        "ETABS_INSTALL_DIR": "C:\\Program Files\\Computers and Structures\\ETABS 23"
      }
    }
  }
}
```

## The spectrum: computed in Python, read by ETABS

ETABS has no API for defining a response-spectrum function, so the spectrum is
built here instead and handed over as a file — which is the interchange ETABS
provides for it. `create_e030_spectrum` needs no ETABS connection at all: it
computes Sa/g per Tabla 6, writes `E030_SPECTRUM.csv` (two columns,
`period,Sa/g`, no header) and `E030_SPECTRUM.png` for the report.

Import the CSV once:

**ETABS > Define > Functions > Response Spectrum > Function Type "From File" >
Add New Function** → name it `E030_SPECTRUM`, browse to the CSV, *Header Lines
to Skip = 0*, values are *Period vs Value*, damping 0.05, OK.

From there the load cases reference it by name and the rest of the workflow is
pure API. A spectrum already defined in the model can be used instead by
passing its name to `create_e030_spectrum_cases` and `create_e030_drift_cases`.

## If something breaks

| Problem | Fix |
|---|---|
| Port 8000 busy | A previous bridge is still running — close its window, or `Get-NetTCPConnection -LocalPort 8000` then `Stop-Process -Id <pid> -Force` |
| `connected: false` | Open ETABS manually, then try again |
| pywin32 errors | `D:\MCP_etabs\mcp_etabs\Scripts\python.exe -m pip install -r requirements.txt` then run `Scripts\pywin32_postinstall.exe -install` |

More detail on the browser UI: [bridge/README.md](bridge/README.md)
