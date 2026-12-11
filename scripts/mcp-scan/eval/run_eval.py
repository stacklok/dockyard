#!/usr/bin/env python3
"""Run mcp-scanner's yara+llm analysis over an eval corpus with one or more models.

Scans use mcp-scanner's `static` mode on the tools/list JSON that
extract_fixtures.py and extract_catalog.py produce, so no MCP server is
started. Each (model, run) pair runs in its own thread; within a pair, scans
run one at a time, as they do per server in CI.

Usage:
  python3 run_eval.py --corpus fixtures --models anthropic/claude-sonnet-4-6 --runs 2
  python3 run_eval.py --corpus dockyard --models anthropic/claude-sonnet-5 openai/gpt-6.1-terra

API keys come from ANTHROPIC_API_KEY / OPENAI_API_KEY in --env-file (default:
.env in this directory). Provider base-URL variables are removed from the
scanner's environment so calls go direct to the provider, as CI does, unless
--base-url is given.
"""

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
REQUIREMENTS = EVAL_DIR.parent / "requirements.txt"
BASE_URL_VARS = ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_BASE", "OPENAI_BASE_URL",
                 "OPENAI_API_BASE", "MCP_SCANNER_LLM_BASE_URL")
KEY_VARS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}


def load_env_file(path):
    values = {}
    if path.is_file():
        for line in path.read_text().splitlines():
            line = line.strip().removeprefix("export ").strip()
            if line and not line.startswith("#") and "=" in line:
                name, _, value = line.partition("=")
                values[name.strip()] = value.strip().strip("'\"")
    return values


def check_scanner_version():
    pinned = next((line.split("==", 1)[1].strip() for line in REQUIREMENTS.read_text().splitlines()
                   if line.startswith("cisco-ai-mcp-scanner==")), None)
    scanner = shutil.which("mcp-scanner")
    if not scanner:
        sys.exit("mcp-scanner is not on PATH; install scripts/mcp-scan/requirements.txt into a venv")
    # The CLI has no --version, so ask the interpreter its entry point runs under.
    interpreter = Path(scanner).read_text(errors="replace").splitlines()[0].removeprefix("#!").strip()
    proc = subprocess.run([interpreter, "-c", "import importlib.metadata as m; "
                           "print(m.version('cisco-ai-mcp-scanner'))"], capture_output=True, text=True)
    installed = proc.stdout.strip() or None
    if installed != pinned:
        print(f"Warning: mcp-scanner {installed} is installed but {REQUIREMENTS.name} pins "
              f"{pinned}; YARA rules and LLM prompts differ between versions.", file=sys.stderr)


def scan_units(corpus_dir, corpus):
    if corpus == "fixtures":
        return [(label, corpus_dir / f"{label}.json") for label in ("malicious", "benign")]
    index = json.loads((corpus_dir / "dockyard" / "index.json").read_text())
    return [(entry["key"], corpus_dir / "dockyard" / f"{entry['key']}.json") for entry in index]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--corpus", choices=["fixtures", "dockyard"], required=True)
    parser.add_argument("--models", nargs="+", required=True,
                        help="LiteLLM model strings with provider prefix, e.g. anthropic/claude-sonnet-4-6")
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument("--corpus-dir", type=Path, default=EVAL_DIR / "corpus")
    parser.add_argument("--out", type=Path, default=None,
                        help="Results directory (default: results/<timestamp>-<corpus>)")
    parser.add_argument("--env-file", type=Path, default=EVAL_DIR / ".env")
    parser.add_argument("--base-url", default=None,
                        help="Send scanner traffic through this MCP_SCANNER_LLM_BASE_URL instead of direct")
    args = parser.parse_args()

    check_scanner_version()
    keys = load_env_file(args.env_file)
    units = scan_units(args.corpus_dir, args.corpus)
    out = args.out or EVAL_DIR / "results" / (
        datetime.datetime.now().strftime("%Y%m%d-%H%M%S") + f"-{args.corpus}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "meta.json").write_text(json.dumps({
        "corpus": args.corpus, "corpus_dir": str(args.corpus_dir.resolve()),
        "models": args.models, "runs": args.runs,
        "base_url": args.base_url, "started": datetime.datetime.now().isoformat(),
    }, indent=1))

    base_env = {k: v for k, v in os.environ.items() if k not in BASE_URL_VARS}
    if args.base_url:
        base_env["MCP_SCANNER_LLM_BASE_URL"] = args.base_url
    timing_lock = threading.Lock()

    def run_pair(model, run):
        provider = model.split("/", 1)[0]
        key = keys.get(KEY_VARS.get(provider, "")) or os.environ.get(KEY_VARS.get(provider, ""), "")
        if not key:
            print(f"No API key for {model}; set {KEY_VARS.get(provider, '<provider>_API_KEY')}", file=sys.stderr)
            return
        env = {**base_env, "MCP_SCANNER_LLM_API_KEY": key, "MCP_SCANNER_LLM_MODEL": model}
        name = model.split("/", 1)[-1]
        for unit, tools_file in units:
            stem = out / f"{name}-{unit}-{run}"
            start = time.monotonic()
            with open(f"{stem}.json", "w") as stdout, open(f"{stem}.err", "w") as stderr:
                rc = subprocess.run(
                    ["mcp-scanner", "--analyzers", "yara,llm", "--format", "raw",
                     "static", "--tools", str(tools_file)],
                    env=env, stdout=stdout, stderr=stderr).returncode
            with timing_lock, open(out / "timing.tsv", "a") as timing:
                timing.write(f"{name}\t{unit}\t{run}\t{rc}\t{time.monotonic() - start:.1f}\n")
            print(f"{name} run {run}: {unit} rc={rc}", flush=True)

    threads = [threading.Thread(target=run_pair, args=(m, r))
               for m in args.models for r in range(1, args.runs + 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print(f"Results in {out}")


if __name__ == "__main__":
    main()
