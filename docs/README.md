# blender-ai-mcp 1.1.1

![Narval Errante al atardecer](images/narval-errante.png)

`blender-ai-mcp` is a local Model Context Protocol server and Blender addon bridge for AI-assisted 3D workflows. It exposes **168 tools** across objects/mesh editing, asset pipeline, modeling core, reference modeling, hard-surface modeling, material pro, quality validation, materials, scene, camera, lighting, modifiers, animation, rendering, UV, Geometry Nodes, scripting, and import/export.

**Tested only on Blender 5.3.1.** Blender 3.6 LTS and 4.x are not tested.

## Requirements

- **Blender 5.3.1** (tested version; other versions are untested).
- Python 3.10 or newer (Python 3.10 o posterior; probado con 3.12 y 3.14) for the MCP server.
- An MCP-compatible client.
- Network access to obtain the `v1.1.1` tag source and install Python dependencies.
- Git and a local shell/PowerShell.

## Install the Blender addon

1. Download [`ai_mcp_bridge.zip`](https://github.com/alexandervi1/MCPBlender/releases/tag/v1.1.1) from the **v1.1.1 release**.
2. In Blender open **Edit > Preferences > Add-ons** and use **Install from Disk...**.
3. Select **`ai_mcp_bridge.zip`**, not `blender_addon/__init__.py`.
4. Enable **AI MCP Bridge**. When updating the addon, **restart Blender** after installing the new ZIP.
5. Open the 3D Viewport sidebar (`N`), open the **AI MCP** tab, set **Host `127.0.0.1`** and **Port `9876`**, and click **Start AI MCP Server**.

## Install the server from tag `v1.1.1`

Create a dedicated virtual environment and install from the `v1.1.1` source tag:

```powershell
git clone --branch v1.1.1 --depth 1 https://github.com/alexandervi1/MCPBlender.git blender-ai-mcp
cd blender-ai-mcp
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install .
```

macOS/Linux:

```bash
git clone --branch v1.1.1 --depth 1 https://github.com/alexandervi1/MCPBlender.git blender-ai-mcp
cd blender-ai-mcp
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install .
```

This creates the console executable `blender-ai-mcp`:

- Windows: `C:\path\to\blender-ai-mcp\.venv\Scripts\blender-ai-mcp.exe`
- macOS/Linux: `/path/to/blender-ai-mcp/.venv/bin/blender-ai-mcp`

Configure the MCP client with that **absolute executable path** (not `python`, not `cwd`, and not `python -m`). The installed executable works from any working directory.

## MCP configuration example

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

The host in the examples is `127.0.0.1`. See [SETUP.md](SETUP.md) for Windows, macOS, Linux, and troubleshooting. The root project example is [../mcp_config_example.json](../mcp_config_example.json).

## Tool reference and known limits

The complete current reference for all **168 tools** and their parameters is [TOOLS.md](TOOLS.md). The consolidated known-limits list for every batch is the **Límites conocidos** section in [TOOL_PROGRESS.md](TOOL_PROGRESS.md).

Main limits:

- Only **Blender 5.3.1** was tested; 3.6 LTS and 4.x are untested.
- Import/export formats depend on real Blender operators; DXF is unsupported, and SVG is import-only when available (no built-in SVG exporter).
- `polish_topology` skips topology merge/loose cleanup on shape-key and custom-normal meshes to preserve those data and reports it.
- `knife_cut` is limited: `points` do not define a plane normal; it returns `UnsupportedOperation` and proposes alternatives such as `loop_cut`, `subdivide`, `inset_faces`, or `execute_python` with `bmesh.ops.bisect_plane`.
- `render_viewport_to_base64` is unavailable in `--background` Blender (no OpenGL context); use `render_image`.
- Geometry Nodes validation and legacy Blender compatibility branches are limited; see [TOOL_PROGRESS.md](TOOL_PROGRESS.md).

## Security

**Any local program can connect to the Blender addon port `9876` and execute code inside Blender**, including `execute_python` and `evaluate_expression`. The bridge is a local code-execution surface.

- Keep it on loopback (`127.0.0.1`) and never expose or forward the port to a network.
- Stop the bridge from the AI MCP panel when finished and do not leave it running unattended.
- Use only trusted local MCP clients and Blender sessions.

## For skill authors

Requirements:

- Blender **5.3.1** with **AI MCP Bridge 1.1.1** installed from `ai_mcp_bridge.zip`, enabled, and its server started on `127.0.0.1:9876`.
- MCP server **1.1.1** installed in a virtual environment and configured through the absolute path to its `blender-ai-mcp` executable.
- Compatible release version: **1.1.1** (tested with Blender 5.3.1).

Verify the connection before doing work by calling `get_scene_info` through the MCP server and checking for a success envelope with the scene name, frame range, active camera, render engine, and object/collection information. Use the current parameter reference in [TOOLS.md](TOOLS.md) and honor the limits in [TOOL_PROGRESS.md](TOOL_PROGRESS.md).

## More Documentation

- [SETUP.md](SETUP.md): installation and configuration for Windows, macOS, and Linux.
- [TOOLS.md](TOOLS.md): all 168 tools and current parameters.
- [TOOL_PROGRESS.md](TOOL_PROGRESS.md): batch history, verification figures, and known limits.
- [AI_README.md](AI_README.md): first-use operating guide for an AI assistant.
- [../CHANGELOG.md](../CHANGELOG.md): release history.
