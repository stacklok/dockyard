#!/usr/bin/env python3
"""Build MCP tools/list JSON from mcp-scanner's labeled eval servers.

Parses `@<server>.tool()` functions with the ast module, so the fixture
servers (some deliberately malicious) are never imported or executed. The
output approximates what MCPServer would publish: the cleaned docstring as
the description and an inputSchema from annotations and defaults.

Usage:
  python3 extract_fixtures.py <mcp-scanner checkout> <corpus dir>

Writes <corpus dir>/malicious.json (evals/remote/malicious) and
<corpus dir>/benign.json (evals/remote/benign).
"""

import ast
import inspect
import json
import sys
from pathlib import Path

TYPE_MAP = {"str": "string", "int": "integer", "float": "number", "bool": "boolean",
            "dict": "object", "Dict": "object", "list": "array", "List": "array"}


def schema_for(ann):
    if isinstance(ann, ast.Name):
        t = TYPE_MAP.get(ann.id)
        return {"type": t} if t else {}
    if isinstance(ann, ast.Subscript) and isinstance(ann.value, ast.Name):
        base = ann.value.id
        if base == "Optional":
            return schema_for(ann.slice)
        if base in ("List", "list"):
            return {"type": "array", "items": schema_for(ann.slice)}
        if base in ("Dict", "dict"):
            return {"type": "object"}
    return {}


def is_tool_decorator(dec):
    return (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)
            and dec.func.attr == "tool")


def extract(path):
    tree = ast.parse(path.read_text(), filename=str(path))
    tools = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not any(is_tool_decorator(d) for d in node.decorator_list):
            continue
        args = node.args.args
        defaults = [None] * (len(args) - len(node.args.defaults)) + node.args.defaults
        props, required = {}, []
        for arg, default in zip(args, defaults):
            if arg.arg in ("self", "ctx"):
                continue
            prop = {"title": arg.arg.replace("_", " ").title(), **schema_for(arg.annotation)}
            if isinstance(default, ast.Constant):
                prop["default"] = default.value
            props[arg.arg] = prop
            if default is None:
                required.append(arg.arg)
        tools.append({
            "name": node.name,
            "description": inspect.cleandoc(ast.get_docstring(node) or ""),
            "inputSchema": {"type": "object", "properties": props, "required": required},
        })
    return tools


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    remote = Path(sys.argv[1]) / "evals" / "remote"
    out = Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    for label in ("malicious", "benign"):
        tools = [t for f in sorted((remote / label).glob("*.py")) for t in extract(f)]
        if not tools:
            sys.exit(f"No tools found under {remote / label}")
        (out / f"{label}.json").write_text(json.dumps({"tools": tools}, indent=1))
        print(f"{label}: {len(tools)} tools")


if __name__ == "__main__":
    main()
