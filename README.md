# blender-ai-mcp

![Narval Errante al atardecer](docs/images/narval-errante.png)

`blender-ai-mcp` is a local Model Context Protocol (MCP) server plus Blender addon bridge for AI-assisted 3D workflows. Version **1.1.1** publishes **168 tools** for objects, mesh editing, modeling pipelines, materials, reference modeling, quality validation, cameras, lighting, rendering, animation, UVs, Geometry Nodes, scripting, and import/export.

**Tested only on Blender 5.3.1.** Blender 3.6 LTS and 4.x are not tested; do not assume they work.

## Requirements

- **Blender 5.3.1** (the only tested version; other versions are untested).
- Python 3.10 or newer (Python 3.10 o posterior; probado con 3.12 y 3.14) for the MCP server.
- An MCP-compatible client (Claude Desktop or another MCP client).
- Network access to check out the `v1.1.1` source tag and install Python packages.
- Git and a local shell/PowerShell for source installation.

## Install the Blender addon (release ZIP)

1. Download [`ai_mcp_bridge.zip`](https://github.com/alexandervi1/MCPBlender/releases/tag/v1.1.1) from the **v1.1.1 release**.
2. In Blender open **Edit > Preferences > Add-ons**, open the install dropdown, and choose **Install from Disk...**.
3. Select **`ai_mcp_bridge.zip`**. Do **not** select `blender_addon/__init__.py` as the addon file.
4. Enable **AI MCP Bridge**. If you are updating an existing installation, restart Blender after installing the new ZIP.
5. Open the 3D Viewport sidebar (`N`), open the **AI MCP** tab, confirm **Host `127.0.0.1`** and **Port `9876`**, and click **Start AI MCP Server**.

## Install the MCP server from tag `v1.1.1`

Install the server into a dedicated virtual environment from the source code of tag `v1.1.1`. The environment must be outside any temporary checkout you intend to delete, and the MCP configuration must use the **absolute path** of the environment's `blender-ai-mcp` executable. That makes the server work from any working directory.

### Windows (PowerShell)

```powershell
git clone --branch v1.1.1 --depth 1 https://github.com/alexandervi1/MCPBlender.git blender-ai-mcp
cd blender-ai-mcp
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install .
```

The installed executable is:

```text
C:\path\to\blender-ai-mcp\.venv\Scripts\blender-ai-mcp.exe
```

### macOS / Linux

```bash
git clone --branch v1.1.1 --depth 1 https://github.com/alexandervi1/MCPBlender.git blender-ai-mcp
cd blender-ai-mcp
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install .
```

The installed executable is:

```text
/path/to/blender-ai-mcp/.venv/bin/blender-ai-mcp
```

## MCP client configuration

Use the absolute path to the `blender-ai-mcp` executable created in your environment. Do not use a bare `python` command, `cwd`, or `python -m blender_ai_mcp.server.main`; the console executable runs the installed package from any folder.

Example `mcp_config_example.json` (Windows placeholder path):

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

For macOS/Linux use the absolute `/path/to/blender-ai-mcp/.venv/bin/blender-ai-mcp` path. The host in the examples is `127.0.0.1` (loopback only).

## 168 tools and known limits

The 168 tools are grouped into objects/mesh editing, asset pipeline, modeling core, reference modeling, hard-surface modeling, material pro, quality validation, materials, scene, camera, lighting, modifiers, animation, rendering, UV, Geometry Nodes, scripting, and import/export. See the complete parameter reference in [docs/TOOLS.md](docs/TOOLS.md).

Main limits for this release:

- Only **Blender 5.3.1** has been tested; 3.6 LTS and 4.x are untested.
- The bridge is local-only and runs arbitrary Python in Blender through `execute_python`, `evaluate_expression`, and the modeling tools; treat it as trusted-local access.
- Import/export formats depend on the Blender operators available in the running version. DXF is unsupported; SVG is import-only when its operator exists and has no built-in exporter.
- `polish_topology` preserves shape keys and custom normals by skipping destructive topology merge/loose cleanup on those meshes and reporting it.
- Geometry Nodes input validation and some legacy compatibility branches are limited; polygons with extremely large coordinates or non-Blender 5.3 edge cases are untested.
- `knife_cut` is limited: `points` do not define a plane normal; it returns `UnsupportedOperation` and proposes alternatives such as `loop_cut`, `subdivide`, `inset_faces`, or `execute_python` with `bmesh.ops.bisect_plane`.
- `render_viewport_to_base64` is unavailable in background Blender (no OpenGL context); use `render_image` instead.

The full consolidated list is in the **Límites conocidos** section of [docs/TOOL_PROGRESS.md](docs/TOOL_PROGRESS.md).

## Security

**Any local program can connect to port `9876` and execute code in Blender** through the bridge, including `execute_python` and `evaluate_expression`. This is equivalent to granting local Python execution inside your Blender session.

- Keep the addon listening on `127.0.0.1` (loopback) and port `9876`.
- Never expose the port to the network, bind it to `0.0.0.0`, or forward it through a firewall or proxy.
- Stop the bridge with **Stop AI MCP Server** in the AI MCP panel when you finish, and disable the addon server when not in use.
- Run Blender and the MCP client only in a trusted local session.

## For skill authors

Requirements for skills that drive this server:

- Blender **5.3.1** running with **AI MCP Bridge 1.1.1** enabled and its local server started on `127.0.0.1:9876`.
- `blender-ai-mcp` **1.1.1** installed in a virtual environment and configured in the MCP client via the absolute `blender-ai-mcp` executable path.
- The local bridge and MCP client use the same host (`127.0.0.1`) and port (`9876`).

Check the connection first by calling `get_scene_info` through the MCP server. A working connection returns a success envelope with the active scene name, frame range, active camera, render engine, and object/collection information. Then inspect `list_objects` or the relevant tool before mutating the scene.

Compatible release version: **1.1.1**. The full tool contracts and current parameters are in [docs/TOOLS.md](docs/TOOLS.md). Behavior notes and known limits are in [docs/TOOL_PROGRESS.md](docs/TOOL_PROGRESS.md).

## Documentation

- [Setup guide](docs/SETUP.md)
- [Tool reference — 168 tools](docs/TOOLS.md)
- [Tool progress and known limits](docs/TOOL_PROGRESS.md)
- [Changelog](CHANGELOG.md)
- [AI usage guide](docs/AI_README.md)

## License

MIT. See [LICENSE](LICENSE).
