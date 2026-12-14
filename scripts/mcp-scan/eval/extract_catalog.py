#!/usr/bin/env python3
"""Build per-server MCP tools/list JSON for Dockyard servers from toolhive-catalog.

Each toolhive-catalog entry whose package is a Dockyard image carries the
server's published `tool_definitions` (names, descriptions, input schemas).
Scanning those in mcp-scanner's static mode exercises the same LLM and YARA
analysis as CI without installing or running any server.

Usage:
  python3 extract_catalog.py <toolhive-catalog checkout> <corpus dir>

Writes <corpus dir>/dockyard/<protocol>__<name>.json plus index.json, which
maps each file to its Dockyard spec.yaml so scores use the real allowlists.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
IMAGE = re.compile(r"ghcr\.io/stacklok/dockyard/(npx|uvx|go)/([^:]+):(.+)$")


def tool_definitions(entry):
    meta = (entry.get("_meta") or {}).get(
        "io.modelcontextprotocol.registry/publisher-provided", {})
    for publisher in meta.values():
        for ext in (publisher or {}).values():
            if isinstance(ext, dict) and ext.get("tool_definitions"):
                return ext["tool_definitions"]
    return []


def spec_version(spec):
    proc = subprocess.run(["yq", ".spec.version", str(spec)], capture_output=True, text=True)
    return proc.stdout.strip() if proc.returncode == 0 else None


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    catalog = Path(sys.argv[1])
    out = Path(sys.argv[2]) / "dockyard"
    out.mkdir(parents=True, exist_ok=True)
    index = []
    for server in sorted((catalog / "registries/toolhive/servers").glob("*/server.json")):
        entry = json.loads(server.read_text())
        for pkg in entry.get("packages") or []:
            match = IMAGE.match(pkg.get("identifier", ""))
            if not match:
                continue
            proto, name, version = match.groups()
            spec = REPO_ROOT / proto / name / "spec.yaml"
            tools = tool_definitions(entry)
            if not tools or not spec.is_file():
                print(f"skip {proto}/{name}: {len(tools)} tools, spec present: {spec.is_file()}",
                      file=sys.stderr)
                continue
            key = f"{proto}__{name}"
            (out / f"{key}.json").write_text(json.dumps({"tools": tools}, indent=1))
            index.append({
                "key": key,
                "spec": str(spec.relative_to(REPO_ROOT)),
                "catalog_version": version,
                "spec_version": spec_version(spec),
                "tools": len(tools),
            })
    (out / "index.json").write_text(json.dumps(index, indent=1))
    stale = sum(1 for i in index if i["spec_version"] and
                i["spec_version"].lstrip("v") != i["catalog_version"].lstrip("v"))
    print(f"{len(index)} servers, {sum(i['tools'] for i in index)} tools "
          f"({stale} catalog entries trail their spec version)")


if __name__ == "__main__":
    main()
