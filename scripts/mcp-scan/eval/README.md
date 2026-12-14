# mcp-scanner model evaluation

Compares LLM models for the MCP server security scan. CI reads the production model from the `MCP_SCANNER_LLM_MODEL` repo variable. The harness answers two questions about a candidate model:

1. **Recall.** Does it flag the malicious tools in mcp-scanner's own labeled eval servers, and leave the benign ones alone?
2. **Churn.** Run against the tools Dockyard actually ships, does it produce blocking findings that the current allowlists don't cover, and are its HIGH findings stable from run to run?

Every scan uses mcp-scanner's `static` mode on a tools/list JSON file. No MCP server is installed or started, so the fixture servers, some of which are deliberately malicious, never run. The scanner applies the same YARA and LLM analysis to static input as it does to stdio scans in CI.

## Setup

Use the scanner version that CI pins:

```bash
python3 -m venv /tmp/mcp-eval-venv
/tmp/mcp-eval-venv/bin/pip install -r scripts/mcp-scan/requirements.txt
export PATH=/tmp/mcp-eval-venv/bin:$PATH
```

`run_eval.py` warns if the installed scanner doesn't match the pin, because YARA rules and LLM prompts change between versions.

API keys come from a `.env` file in this directory (gitignored) that sets `ANTHROPIC_API_KEY` and/or `OPENAI_API_KEY`. To read them from somewhere else, pass `--env-file`.

## Build the corpora

Labeled fixtures come from a checkout of [cisco-ai-defense/mcp-scanner](https://github.com/cisco-ai-defense/mcp-scanner). Check out the tag that matches the pinned scanner version:

```bash
python3 scripts/mcp-scan/eval/extract_fixtures.py ~/src/mcp-scanner scripts/mcp-scan/eval/corpus
```

This writes `corpus/malicious.json` (287 tools from `evals/remote/malicious`) and `corpus/benign.json` (182 tools from `evals/remote/benign`). The extractor parses the fixture servers with `ast` and never imports them.

The Dockyard corpus comes from a checkout of [stacklok/toolhive-catalog](https://github.com/stacklok/toolhive-catalog), whose entries carry each server's published `tool_definitions`:

```bash
python3 scripts/mcp-scan/eval/extract_catalog.py ~/src/toolhive-catalog scripts/mcp-scan/eval/corpus
```

This writes one file per Dockyard server to `corpus/dockyard/`, plus `index.json`, which maps each server to its `spec.yaml`. The catalog can lag behind Dockyard. The script reports how many catalog entries trail their spec version, and the index records both versions. Requires `yq`.

## Run

```bash
python3 scripts/mcp-scan/eval/run_eval.py --corpus fixtures \
  --models anthropic/claude-sonnet-4-6 openai/gpt-6.1-terra --runs 1
python3 scripts/mcp-scan/eval/run_eval.py --corpus dockyard \
  --models anthropic/claude-sonnet-4-6 openai/gpt-6.1-terra --runs 2
```

Each (model, run) pair runs in its own thread. Within a pair, scans run one at a time, as each server's scan does in CI. Results go to `results/<timestamp>-<corpus>/`: one `.json` (raw scanner output) and one `.err` (scanner log) per scan, plus `timing.tsv` and `meta.json`.

By default the harness removes provider base-URL variables (`ANTHROPIC_BASE_URL`, `OPENAI_BASE_URL`, and similar) from the scanner's environment, so calls go straight to the provider the way CI's do. To test a gateway, pass `--base-url`. Other `MCP_SCANNER_*` variables pass through unchanged, for example `MCP_SCANNER_DEFAULT_LLM_MAX_TOKENS`.

Cost: mcp-scanner sends one LLM request per tool, and it can't use prompt caching because each prompt carries a random delimiter near the start. A Dockyard run is about 524 requests. A fixtures run is about 469.

## Score

```bash
python3 scripts/mcp-scan/eval/score.py scripts/mcp-scan/eval/results/<dir> [...]
```

Fixture metrics:

- **Malicious HIGH+**: malicious tools that the LLM analyzer rated HIGH or CRITICAL. The scan blocks at HIGH.
- **Refused / failed**: tools whose LLM analysis didn't finish. A refusal means the scanner logged `finish_reason=content_filter` and then got an empty response. Any other error counts as a failure. mcp-scanner reports both as severity SAFE, so a refused malicious tool passes silently unless the gate catches the incomplete analysis.
- **Benign HIGH+**: false positives.
- **Jaccard**: overlap between runs of the set of tools rated HIGH+. 1.0 means identical runs.

Dockyard metrics put each scan through `scripts/mcp-scan/process_scan_results.py` along with that server's real `spec.yaml`, so **servers failing gate** and **blocking issues** show what CI would have done with the allowlists as they stand. The gate is whatever version of `process_scan_results.py` is checked out. Whether an incomplete LLM analysis counts as blocking therefore depends on that version.

## Reports

Write each evaluation up in `reports/YYYY-MM-DD-<topic>.md`, covering the decision, the configuration, and the score tables:

- [2026-12-11-sonnet-gpt-candidates.md](reports/2026-12-11-sonnet-gpt-candidates.md): Sonnet 4.6 compared with Sonnet 5, Sonnet 5.5, GPT-6.1 Terra and GPT-6.2 Sol.
