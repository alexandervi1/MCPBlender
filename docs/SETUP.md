# Setup Guide

This guide installs the **blender-ai-mcp 1.1.1** local MCP server and Blender addon. It is tested only on **Blender 5.3.1**; Blender 3.6 LTS and 4.x are not tested.

## Requirements

- **Blender 5.3.1** (only tested version; other versions are untested).
- Python 3.10 or newer (Python 3.10 o posterior; probado con 3.12 y 3.14) for the MCP server.
- Git and a local shell or PowerShell.
- Network access to check out tag `v1.1.1` and install Python packages.
- An MCP-compatible client such as Claude Desktop.

The addon and MCP server must use the same loopback host and port. The examples use **`127.0.0.1:9876`**.

## 1. Download and install the Blender addon

1. Download [`ai_mcp_bridge.zip`](https://github.com/alexandervi1/MCPBlender/releases/tag/v1.1.1) from the **v1.1.1 release**.
2. Open Blender and go to **Edit > Preferences > Add-ons**.
3. Use the addon install menu and choose **Install from Disk...**.
4. Select **`ai_mcp_bridge.zip`**. Do **not** select `blender_addon/__init__.py`.
5. Enable **AI MCP Bridge**.
6. If you are updating an existing addon, **restart Blender** after installing the new ZIP.

Do not install the zip by picking a Python file from the repository; the release ZIP is the supported addon package.

## 2. Install the MCP server from tag `v1.1.1`

Use a dedicated virtual environment created from the source of tag `v1.1.1`. The MCP configuration must invoke the environment's **absolute `blender-ai-mcp` executable**, which makes the server work from any working directory.

### Windows (PowerShell)

```powershell
git clone --branch v1.1.1 --depth 1 https://github.com/alexandervi1/MCPBlender.git blender-ai-mcp
cd blender-ai-mcp
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install .
```

Installed executable:

```text
C:\path\to\blender-ai-mcp\.venv\Scripts\blender-ai-mcp.exe
```

### macOS

```bash
git clone --branch v1.1.1 --depth 1 https://github.com/alexandervi1/MCPBlender.git blender-ai-mcp
cd blender-ai-mcp
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install .
```

Installed executable:

```text
/path/to/blender-ai-mcp/.venv/bin/blender-ai-mcp
```

### Linux

```bash
git clone --branch v1.1.1 --depth 1 https://github.com/alexandervi1/MCPBlender.git blender-ai-mcp
cd blender-ai-mcp
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install .
```

Installed executable:

```text
/path/to/blender-ai-mcp/.venv/bin/blender-ai-mcp
```

`pip install .` installs the MCP server package and its console script into the environment. Do not depend on the repository folder being the current directory when the MCP client starts the server.

## 3. Start the Blender bridge

1. Open the 3D Viewport in Blender and press `N` to open the sidebar.
2. Open the **AI MCP** tab.
3. Set **Host** to `127.0.0.1` and **Port** to `9876`.
4. Click **Start AI MCP Server**.
5. Click **Stop AI MCP Server** when you finish working.

## 4. Configure the MCP client

The configuration must use the absolute path to the virtual environment's `blender-ai-mcp` executable. Do not use a bare `python`, `python -m ...`, or a `cwd` setting.

Example on Windows (`%APPDATA%\Claude\claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "blender": {
      "command": "C:\\path\\to\\blender-ai-mcp\\.venv\\Scripts\\blender-ai-mcp.exe",
      "args": [],
      "env": {
        "BLENDER_MCP_HOST": "127.0.0.1",
        "BLENDER_MCP_PORT": "9876"
      }
    }
  }
}
```

Example on macOS (`~/Library/Application Support/Claude/claude_desktop_config.json`) or Linux (`~/.config/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "blender": {
      "command": "/path/to/blender-ai-mcp/.venv/bin/blender-ai-mcp",
      "args": [],
      "env": {
        "BLENDER_MCP_HOST": "127.0.0.1",
        "BLENDER_MCP_PORT": "9876"
      }
    }
  }
}
```

The same example is in the repository root as [../mcp_config_example.json](../mcp_config_example.json). Restart the MCP client after changing the configuration.

## 5. Verify the connection

With Blender open and the addon bridge started, ask the MCP client to call **`get_scene_info`**. A working connection returns a success envelope containing scene information such as the scene name, frame range, active camera, render engine, and object/collection data. Then call `list_objects` if you need to inspect the scene before editing.

Expected behavior:

- The MCP server starts over stdio and publishes all **168 tools**.
- The addon panel shows the local server running on `127.0.0.1:9876`.
- `get_scene_info` returns scene data rather than a connection error.
- Logs are written under `~/.blender-ai-mcp/logs/`.

## Tool reference and limits

- All **168 tools**, parameters, and descriptions: [TOOLS.md](TOOLS.md).
- Batch history and the consolidated **Límites conocidos** section: [TOOL_PROGRESS.md](TOOL_PROGRESS.md).

Key limits:

- Only Blender **5.3.1** is tested; 3.6 LTS and 4.x are untested.
- Import/export formats depend on installed Blender operators; DXF is unsupported, and SVG has no built-in exporter (import only when `import_curve.svg` exists).
- `polish_topology` skips destructive topology cleanup on meshes with shape keys or custom normals to preserve them, and reports this in its response.
- `knife_cut` is limited: `points` do not define a plane normal; it returns `UnsupportedOperation` and proposes alternatives such as `loop_cut`, `subdivide`, `inset_faces`, or `execute_python` with `bmesh.ops.bisect_plane`.
- `render_viewport_to_base64` cannot run in `--background` Blender without an OpenGL context; use `render_image`.
- See [TOOL_PROGRESS.md](TOOL_PROGRESS.md) for all limits.

## For skill authors

A compatible skill requires:

- Blender **5.3.1** with **AI MCP Bridge 1.1.1** enabled and started on `127.0.0.1:9876`.
- MCP server **1.1.1** configured with the absolute path to the environment's `blender-ai-mcp` executable.
- Compatible release version: **1.1.1**.

Start by calling `get_scene_info` and confirming a success envelope. Use [TOOLS.md](TOOLS.md) for the current 168-tool parameter reference and [TOOL_PROGRESS.md](TOOL_PROGRESS.md) for known limits.

## Security

Any local program can connect to port **9876** and execute code in Blender through this bridge, including Python execution tools. Treat the bridge as trusted-local code execution:

- Bind and connect only to `127.0.0.1`; never expose or forward port `9876` to a network.
- Stop the bridge when finished and do not leave it running unattended.
- Use only trusted local MCP clients and Blender sessions.

## Troubleshooting

### The MCP client cannot start the server

- Confirm `command` is the absolute path to `.venv\Scripts\blender-ai-mcp.exe` (Windows) or `.venv/bin/blender-ai-mcp` (macOS/Linux).
- Confirm `pip install .` completed in that virtual environment.
- Try running the executable directly from an unrelated folder to verify it does not depend on the repository working directory.

### The server starts but cannot connect to Blender

- Confirm Blender 5.3.1 is open.
- Confirm **AI MCP Bridge** is enabled and **Start AI MCP Server** was clicked.
- Confirm both sides use host `127.0.0.1` and port `9876`.
- Check that another local process is not already using port `9876`.

### Commands time out

- Long renders, imports, and exports can take time inside Blender.
- Check the addon panel's last result and `~/.blender-ai-mcp/logs/` for server errors.

### Python version issues

Use Python 3.10 or newer (Python 3.10 o posterior; probado con 3.12 y 3.14) for the MCP server. Blender's embedded Python is used only inside Blender by the addon.

## Running Tests

The pytest suite mocks the Blender socket bridge, so Blender is not required for the Python test suite:

```bash
pytest tests
```

The real integration smoke suite runs with Blender in background mode from `tests/blender_smoke.py`. The project's CI/local verification requires Blender 5.3.1.
