# Installation Guide

Get ReaperMCP running in 3 steps: **install ReaperMCP → load the Lua script in REAPER → connect your AI client**.

The Python server itself is published on PyPI as `xdarkzx-reaper-mcp` (the
`reaper-mcp` console command name is unaffected), so `pip install
xdarkzx-reaper-mcp` alone works for that half. But
`reaper_scripts/reaper_mcp_server.lua` — the file REAPER actually runs —
isn't bundled into the PyPI package or published as a standalone download;
it only exists inside the repo. So you still need a **cloned copy of this
repo** (or the repo ZIP) for that one file no matter which install option
below you pick, which is why cloning first remains the simplest path.

---

## Step 1: Install ReaperMCP

### Option A: One-click installer (easiest)

- **Windows:** Double-click `install.bat` in the repo folder
- **macOS / Linux:** Open terminal in the repo folder and run `bash install.sh`

The installer handles Steps 1 and 3 for you — skip to [Load the Lua Script](#step-2-load-the-lua-script-in-reaper).

### Option B: pip install from source

```bash
cd Reaper-MCP
pip install -e .
```

This gives you the `reaper-mcp` command.

### Option C: pip install from PyPI

```bash
pip install xdarkzx-reaper-mcp
```

Also gives you the `reaper-mcp` command, without needing to install from a
local checkout — but you still need `reaper_scripts/reaper_mcp_server.lua`
from the repo (clone it, or just download that one file) for Step 2 below.

### Option D: Run directly (no install)

```bash
cd Reaper-MCP
python -m reaper_mcp.main
```

When running directly, use `python -m reaper_mcp.main` anywhere this guide says `reaper-mcp`.

### Option E: uvx (zero install)

If you have [uv](https://docs.astral.sh/uv/) installed, there's nothing to
install at all — `uvx` fetches the package and runs it on demand:

```bash
uvx xdarkzx-reaper-mcp
```

You still need `reaper_scripts/reaper_mcp_server.lua` from the repo for
Step 2 below, same as Option C.

---

## Step 2: Load the Lua Script in REAPER

ReaperMCP talks to REAPER through a Lua script that runs inside REAPER and polls for commands via file-based IPC.

**If you used the one-click installer** (`install.sh` / `install.bat`), this is already done — it drops a `__startup.lua` file into REAPER's `Scripts` resource folder, which REAPER auto-runs on every launch (this is a native REAPER feature — no plugin, no Action-list registration, just the exact filename). Open or restart REAPER and the MCP server is already running. Skip to [Step 3](#step-3-connect-your-ai-client).

**Manual setup** (if you skipped the installer, or it couldn't find REAPER's resource folder because REAPER had never been run yet):

1. Open **REAPER**
2. Go to **Actions → Show action list**
3. Click **Load ReaScript...**
4. Navigate to `reaper_scripts/reaper_mcp_server.lua` and select it
5. Click **Run**

> This only loads it for the current REAPER session — if REAPER restarts, you'll need to re-run it from Actions each time. Re-run `install.sh`/`install.bat` once REAPER has been opened at least once to get the automatic version instead.

> **Keep REAPER open** — the connection only works while REAPER is running with the Lua script active.

## Step 3: Connect Your AI Client

Pick your client below. Each section shows the **complete config** — copy it and you're done.

### Claude Desktop

**Option A: Installed with pip** (simplest config)

If you installed via `pip install -e .`, `pip install xdarkzx-reaper-mcp`, or the one-click installer, your config is just:

```json
{
  "mcpServers": {
    "reaper": {
      "command": "reaper-mcp"
    }
  }
}
```

**Option B: uvx** (zero install — nothing to `pip install` at all)

```json
{
  "mcpServers": {
    "reaper": {
      "command": "uvx",
      "args": ["xdarkzx-reaper-mcp"]
    }
  }
}
```

**Option C: Running from source** (no pip install)

If you skipped `pip install` and want to run directly from the cloned repo:

Windows:
```json
{
  "mcpServers": {
    "reaper": {
      "command": "C:\\Users\\YourName\\AppData\\Local\\Programs\\Python\\Python311\\python.exe",
      "args": ["-m", "reaper_mcp.main"],
      "cwd": "C:\\Users\\YourName\\Projects\\Reaper-MCP"
    }
  }
}
```

macOS / Linux:
```json
{
  "mcpServers": {
    "reaper": {
      "command": "/usr/bin/python3",
      "args": ["-m", "reaper_mcp.main"],
      "cwd": "/Users/yourname/Projects/Reaper-MCP"
    }
  }
}
```

> **How to find your Python path:** Run `where python` (Windows) or `which python3` (macOS/Linux).
> On Apple Silicon with Homebrew, the path is usually `/opt/homebrew/bin/python3`.

**Already have other stuff in your config?** Just add the `"reaper"` key inside the existing `mcpServers`:

```json
{
  "mcpServers": {
    "reaper": {
      "command": "reaper-mcp"
    },
    "some-other-server": {
      "command": "some-other-command"
    }
  }
}
```

<details>
<summary>Config file locations</summary>

- **Windows:** `%APPDATA%\Claude\claude_desktop_config.json`
- **macOS:** `~/Library/Application Support/Claude/claude_desktop_config.json`
- **Linux:** `~/.config/Claude/claude_desktop_config.json` (or `$XDG_CONFIG_HOME/Claude/` if set)

</details>

Save the config and **restart Claude Desktop**.

### Claude Code (CLI)

```bash
claude --mcp-server reaper=reaper-mcp
```

Or add to your project's `.mcp.json` for persistent config:

```json
{
  "mcpServers": {
    "reaper": {
      "command": "reaper-mcp",
      "type": "stdio"
    }
  }
}
```

### Cursor

1. Open **Settings** → **Tools & MCP** → **New MCP Server**
2. Set type to `command`, enter `reaper-mcp`
3. Done

Or create `.cursor/mcp.json` in your project root (or `~/.cursor/mcp.json` for global):

```json
{
  "mcpServers": {
    "reaper": {
      "command": "reaper-mcp"
    }
  }
}
```

### LM Studio

**If you used the one-click installer**, this is already done — skip to [Verify It Works](#verify-it-works).

**Manual setup:**

1. Open LM Studio → **Program** tab in the right sidebar → **Install** → **Edit mcp.json**
2. Add the `reaper` entry inside `mcpServers`:

```json
{
  "mcpServers": {
    "reaper": {
      "command": "reaper-mcp"
    }
  }
}
```

3. Save — LM Studio loads MCP servers defined in `mcp.json` automatically.

<details>
<summary>Config file location</summary>

- **Windows:** `%USERPROFILE%\.lmstudio\mcp.json`
- **macOS / Linux:** `~/.lmstudio/mcp.json`

</details>

### Other MCP Clients

ReaperMCP uses **stdio transport**. Point any MCP-compatible client at the
`reaper-mcp` command, or at `uvx xdarkzx-reaper-mcp` if you'd rather not
install anything first.

### Reducing the tool surface for smaller models

ReaperMCP exposes 181 tools by default. Smaller or cheaper LLMs (Groq Llama 3 caps at 128, Claude Haiku and some local models lower still) will silently truncate. Set `REAPER_MCP_PROFILE` in your client's `env` block to register only a workflow-specific subset:

| Profile | Tools | For |
|---------|------:|-----|
| `full` *(default)* | ~180 | Claude, GPT-4, Gemini-class models |
| `composition` | ~130 | Writing / editing music (incl. full chop pipeline, batch item/marker edits, ReaScript) |
| `mixing` | ~71 | Mixing, mastering, bus pipelines |
| `analysis` | ~53 | Inspect + measure only |
| `minimal` | ~43 | Smoke test / basic control |

```json
{
  "mcpServers": {
    "reaper": {
      "command": "reaper-mcp",
      "env": { "REAPER_MCP_PROFILE": "mixing" }
    }
  }
}
```

---

## Verify It Works

1. **Open REAPER** (with the Lua script running)
2. Open your AI client
3. Ask it:

```
"Get info about the current REAPER project"
```

If you see project info come back, you're all set.

---

## Next Step: Set Up Your Project

ReaperMCP needs VST instruments loaded on tracks before the AI can compose. See the **[Project Setup Guide](PROJECT_SETUP.md)** for recommended templates:

- **Orchestral / Film / TV** — strings, brass, woodwinds, percussion, choir
- **Pop / Rock** — drums, bass, guitars, keys, vocals
- **EDM / Electronic** — kick, snare, hi-hats, bass, synths, pads

---

## Troubleshooting

| Problem | Cause | Fix |
|---------|-------|-----|
| "No response from REAPER" | Lua script not running | Actions → Show action list → find `reaper_mcp_server.lua` → Run |
| Script not in Actions list | Never loaded | Click **Load ReaScript...** first to register it |
| "Connection timeout" | REAPER busy or script crashed | Wait or re-run the Lua script |
| "command not found: reaper-mcp" | Not installed | Run `pip install -e .` from repo folder, or `pip install xdarkzx-reaper-mcp` |
| Config not working | Wrong path or JSON syntax | Copy the complete example above, validate JSON at jsonlint.com |
| Claude Desktop doesn't see ReaperMCP | Config not loaded | Restart Claude Desktop after editing config |
| Works on Windows but not macOS: every call says "REAPER MCP server not running" although REAPER's script is running | The server and REAPER's script are using different temp folders. REAPER's script uses `$TMPDIR/reaper_mcp` (e.g. `/var/folders/.../T/reaper_mcp`); a server started by your AI client may not have inherited `TMPDIR` | Update to a version with the issue #57 fix: on macOS the server then falls back to the same per-user folder. The error also names the folder where REAPER's `server.lock` was found and the `TMPDIR` value to set. To find it yourself, run `getconf DARWIN_USER_TEMP_DIR` in Terminal and look for `reaper_mcp/server.lock` inside it. If you set `TMPDIR` in your client's `env` block, set it to that folder, not to `/tmp`: your client's config can't move the folder REAPER's script uses. |
| Works on Windows but not Linux | IPC path issue | Check `/tmp/reaper_mcp` exists and is writable. |
| Everything looks running but every call times out on WSL | Python running inside WSL, REAPER running native Windows | **Don't run the Python `reaper-mcp` server from inside a WSL shell.** REAPER itself always runs as a native Windows app; WSL's `/tmp` is a separate filesystem from Windows' `%TEMP%` that REAPER's Lua side writes to — the two sides can never see each other's IPC files this way, no matter how correctly everything else is set up. Point your MCP client at native Windows Python (`python.exe`, not a WSL one) instead. The server itself now detects this and raises a specific error explaining it, instead of a generic timeout. |
| "externally-managed-environment" error during install.sh | Modern Python + PEP 668 | Re-run `install.sh` — it auto-retries with `--user`. Or use `pipx install -e .`. |
| Installer said auto-start was skipped | REAPER had never been run yet when you installed (no `Scripts` resource folder existed) | Open REAPER once, then re-run `install.sh`/`install.bat` — it'll detect the folder and set up `__startup.lua` this time. |
| Auto-start configured but script still isn't running | Another script already occupies `__startup.lua` and something in it errors before reaching ReaperMCP's appended line | Check REAPER's script console for errors, or open `__startup.lua` in your REAPER `Scripts` folder and confirm the `dofile(...)` line pointing at `reaper_mcp_server.lua` is intact. |
| `bash: ./install.sh: /bin/bash^M: bad interpreter` | Git on Windows converted line endings to CRLF | Run `bash install.sh` (don't execute directly), or `sed -i 's/\r$//' install.sh`. Pulling the latest repo with the new `.gitattributes` fixes this. |
