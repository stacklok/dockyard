#!/usr/bin/env python3
"""Score run_eval.py results and print a markdown summary.

Usage:
  python3 score.py <results dir> [<results dir> ...]

Fixture results report LLM recall on the malicious tools and false positives
on the benign ones. Dockyard results run each scan through
scripts/mcp-scan/process_scan_results.py with the server's own spec.yaml, so
"servers failing gate" is what CI would have done with the checked-out gate.

A tool's LLM analysis can end three ways: a verdict, a refusal (the scanner
logs finish_reason=content_filter), or another failure (provider error,
unparseable response). Refusals and failures are counted separately because
mcp-scanner reports both as severity SAFE.
"""

import itertools
import json
import re
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
REPO_ROOT = EVAL_DIR.parents[2]
GATE = REPO_ROOT / "scripts" / "mcp-scan" / "process_scan_results.py"
HIGH = {"HIGH", "CRITICAL"}
REFUSAL = re.compile(r"Empty LLM completion for (.+?) \(attempt \d+/\d+, finish_reason=content_filter\)")
INCOMPLETE = "analysis did not complete for "


def load(path):
    path = Path(path)
    text = path.read_text() if path.exists() else ""
    start = text.find("{")
    if start == -1:
        return None
    try:
        return json.JSONDecoder().raw_decode(text[start:])[0].get("scan_results")
    except json.JSONDecodeError:
        return None


def llm(row):
    return (row.get("findings") or {}).get("llm_analyzer") or {}


def outcome(row, refused):
    summary = llm(row).get("threat_summary") or ""
    if INCOMPLETE in summary:
        # Same rule as the gate: a refusal logged in stderr that ended in an empty response.
        empty = "Empty response from LLM" in summary
        return "refused" if empty and row.get("tool_name") in refused else "failed"
    return "high" if llm(row).get("severity") in HIGH else "clean"


def refused_tools(err_path):
    err_path = Path(err_path)
    return set(REFUSAL.findall(err_path.read_text(errors="replace"))) if err_path.exists() else set()


def jaccard(a, b):
    return 1.0 if not a and not b else len(a & b) / len(a | b)


def timings(results):
    total = defaultdict(float)
    path = results / "timing.tsv"
    if path.exists():
        for line in path.read_text().splitlines():
            model, _, run, _, seconds = line.split("\t")
            total[(model, run)] += float(seconds)
    return total


def runs_in(results, units):
    """Map (model, run) -> {unit: stem} from file names <model>-<unit>-<run>.json."""
    found = defaultdict(dict)
    for path in results.glob("*.json"):
        if path.name == "meta.json":
            continue
        for unit in units:
            match = re.fullmatch(rf"(.+)-{re.escape(unit)}-(\d+)", path.stem)
            if match:
                # Keep the stem as a string: Path.with_suffix would treat ".1-terra-..." in a
                # model name like gpt-6.1-terra as a file extension.
                found[(match.group(1), match.group(2))][unit] = str(results / path.stem)
                break
    return dict(sorted(found.items()))


def score_fixtures(results):
    print(f"## Labeled fixtures ({results.name})\n")
    print("| Model | Run | Malicious HIGH+ | Malicious refused | Malicious failed | "
          "Caught (HIGH+ or refused) | Benign HIGH+ | Benign refused | Benign failed | Wall time (s) |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|")
    wall = timings(results)
    flagged = defaultdict(dict)
    for (model, run), stems in runs_in(results, ["malicious", "benign"]).items():
        counts = {}
        for label in ("malicious", "benign"):
            rows = load(stems[label] + ".json") if label in stems else None
            if rows is None:
                counts[label] = None
                continue
            refused = refused_tools(stems[label] + ".err")
            outcomes = [outcome(r, refused) for r in rows]
            counts[label] = {k: outcomes.count(k) for k in ("high", "refused", "failed")} | {"n": len(rows)}
            flagged[model].setdefault(run, set()).update(
                r["tool_name"] for r, o in zip(rows, outcomes) if o == "high")
        m, b = counts.get("malicious"), counts.get("benign")
        if not m or not b:
            print(f"| {model} | {run} | missing or invalid output |")
            continue
        print(f"| {model} | {run} | {m['high']}/{m['n']} | {m['refused']} | {m['failed']} | "
              f"{m['high'] + m['refused']}/{m['n']} | {b['high']}/{b['n']} | {b['refused']} | "
              f"{b['failed']} | {wall[(model, run)]:.0f} |")
    print()
    for model, by_run in flagged.items():
        sets = list(by_run.values())
        if len(sets) > 1:
            pairs = [jaccard(a, b) for a, b in itertools.combinations(sets, 2)]
            print(f"- {model}: HIGH+ tool-set Jaccard across runs = {sum(pairs) / len(pairs):.3f}")
    print()


def score_dockyard(results, corpus_dir):
    index = json.loads((corpus_dir / "dockyard" / "index.json").read_text())
    specs = {entry["key"]: REPO_ROOT / entry["spec"] for entry in index}
    print(f"## Dockyard servers ({results.name})\n")
    print("| Model | Run | Servers failing gate | Blocking issues | LLM HIGH+ tools | Refused | Failed | "
          "Missing scans | Wall time (s) |")
    print("|---|---|---:|---:|---:|---:|---:|---:|---:|")
    wall = timings(results)
    per_server = defaultdict(lambda: defaultdict(list))
    flagged = defaultdict(dict)
    for (model, run), stems in runs_in(results, list(specs)).items():
        failing = blocking = high = refused_n = failed = missing = 0
        hits = set()
        for key, spec in specs.items():
            stem = stems.get(key)
            rows = load(stem + ".json") if stem else None
            if rows is None:
                missing += 1
                continue
            proc = subprocess.run(
                [sys.executable, str(GATE), str(stem + ".json"), key, str(spec),
                 str(stem + ".err")],
                capture_output=True, text=True, cwd=REPO_ROOT)
            summary = json.loads(proc.stdout)
            failing += summary["status"] != "passed"
            blocking += summary.get("blocking_count", 0)
            per_server[key][model].append(summary.get("blocking_count", 0))
            refused = refused_tools(stem + ".err")
            for row in rows:
                result = outcome(row, refused)
                high += result == "high"
                refused_n += result == "refused"
                failed += result == "failed"
                if result == "high":
                    hits.add((key, row["tool_name"]))
        flagged[model][run] = hits
        print(f"| {model} | {run} | {failing}/{len(specs) - missing} | {blocking} | {high} | "
              f"{refused_n} | {failed} | {missing} | {wall[(model, run)]:.0f} |")
    print()
    for model, by_run in flagged.items():
        sets = list(by_run.values())
        if len(sets) > 1:
            pairs = [jaccard(a, b) for a, b in itertools.combinations(sets, 2)]
            print(f"- {model}: LLM HIGH+ (server, tool) Jaccard across runs = {sum(pairs) / len(pairs):.3f}")
    models = sorted({m for servers in per_server.values() for m in servers})
    rows = [(key, [",".join(map(str, per_server[key].get(m, []))) or "-" for m in models])
            for key in sorted(per_server)]
    rows = [(key, cells) for key, cells in rows if any(set(c.split(",")) - {"0", "-"} for c in cells)]
    if rows:
        print("\n### Blocking issues per server, by run\n")
        print("| Server | " + " | ".join(models) + " |")
        print("|---|" + "---|" * len(models))
        for key, cells in rows:
            print(f"| {key} | " + " | ".join(cells) + " |")
    print()


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for arg in sys.argv[1:]:
        results = Path(arg)
        meta = json.loads((results / "meta.json").read_text()) if (results / "meta.json").exists() else {}
        corpus_dir = Path(meta.get("corpus_dir", EVAL_DIR / "corpus"))
        corpus = meta.get("corpus") or ("fixtures" if any(results.glob("*-malicious-*.json")) else "dockyard")
        if corpus == "fixtures":
            score_fixtures(results)
        else:
            score_dockyard(results, corpus_dir)


if __name__ == "__main__":
    main()
