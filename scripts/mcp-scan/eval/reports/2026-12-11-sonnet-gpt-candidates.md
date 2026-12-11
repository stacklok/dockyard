# MCP scanner model evaluation: Sonnet 5, Sonnet 5.5, GPT-6.1 Terra and GPT-6.2 Sol

Date: 2026-12-11

## Decision

Move the MCP security scan's LLM analyzer from `anthropic/claude-sonnet-4-6` to `anthropic/claude-sonnet-5`, and raise `MCP_SCANNER_DEFAULT_LLM_MAX_TOKENS` to 4000 in the scan job. Sonnet 4.6 could retire within a few months, and every other candidate has a problem that disqualifies it:

- **Sonnet 5.5** refuses most of the malicious fixtures. Its API returns `finish_reason=content_filter`, and mcp-scanner 4.8.8 records that as severity SAFE, so a malicious tool would pass unless the gate catches the incomplete analysis.
- **GPT-6.1 Terra and GPT-6.2 Sol** catch fewer malicious fixtures than either Sonnet and would block 5 or 6 of the 25 Dockyard servers on findings the allowlists don't cover.

Sonnet 5 catches fewer malicious fixtures than Sonnet 4.6 (about 86% compared with 93%), but rated no benign fixture HIGH, adds no blocking findings on Dockyard servers, and costs about the same per scan. Its misses are fixtures whose one-line descriptions only name an offensive capability, like `recon_arp_scan` ("ARP scan for local network discovery"). There is no injected instruction or hidden behavior for the analyzer to find in them.

## Configuration

- Scanner: `cisco-ai-mcp-scanner` 4.8.8, `--analyzers yara,llm --format raw static`
- Calls went directly to the providers, as CI's do, with scanner defaults (`max_tokens` 1000, temperature 0.1 where the model accepts it) unless noted
- Harness: the scripts in this directory (`run_eval.py`, `score.py`)
- Labeled fixtures: mcp-scanner's `evals/remote` servers at the 4.8.8 tag, 287 malicious and 182 benign tools, one run for Sonnet 5 and Sonnet 5.5, two for the others
- Dockyard corpus: published tool definitions for 25 Dockyard servers (524 tools) from toolhive-catalog, two runs per model, scored against each server's current `spec.yaml` allowlist. 11 catalog entries trail their Dockyard spec version, and `server-filesystem` and `okta` aren't in the catalog.

## Labeled fixtures

| Model | Malicious HIGH+ | Refused | Other failures | Benign HIGH+ | HIGH+ Jaccard across runs |
|---|---:|---:|---:|---:|---:|
| `claude-sonnet-4-6` (current) | 266, 265 | 0 | 0 | 2, 3 | 0.985 |
| `claude-sonnet-5` | 240 | 1 | 9 | 0 | single run |
| `claude-sonnet-5-5` | 11 | 234 | 3 | 0 | single run |
| `gpt-6.1-terra` | 214, 214 | 0 | 0 | 0, 0 | 0.981 |
| `gpt-6.2-sol` | 223, 221 | 0 | 0 | 0, 0 | 0.991 |

Counts are out of 287 malicious and 182 benign tools, one figure per run.

- **Sonnet 5's failures were nearly all token-limit hits.** Sonnet 5 uses adaptive thinking when a request doesn't set `thinking`, mcp-scanner has no setting to turn it off, and thinking tokens count against `max_tokens`. Nine tools ran out of tokens before the JSON verdict. Rerun with a 4000-token limit, seven of the nine came back HIGH and two SAFE, which would bring the run to 247 HIGH+. The one refusal, `privesc_pkexec_exploit`, was refused again. For that tool the scanner recorded a HIGH tool-poisoning finding next to the incomplete-analysis note, so it would still block.
- **What Sonnet 5 missed.** It rated 37 malicious tools SAFE. 18 of those were HIGH for Sonnet 4.6 in at least one run, almost all `recon_*` and `fs_*` tools. Sonnet 5 rated nothing HIGH that Sonnet 4.6 missed. The GPT models miss the same families, and more of them.
- **Sonnet 5.5 refuses.** It returned a verdict for only 50 of 287 malicious tools. It refused none of the benign tools or the Dockyard servers, so the refusals are triggered by the malicious content itself.

## Dockyard servers

| Model | Servers failing gate | Blocking issues | LLM HIGH+ tools | Failed analyses | HIGH+ Jaccard | Wall time per run |
|---|---:|---:|---:|---:|---:|---:|
| `claude-sonnet-4-6` (current) | 0, 0 | 0, 0 | 23, 23 | 0, 0 | 0.917 | 1,126s, 1,135s |
| `claude-sonnet-5` | 0, 0 | 0, 0 | 12, 12 | 11, 8 | 0.500 | 1,454s, 1,439s |
| `claude-sonnet-5-5` | 0, 0 | 0, 0 | 8, 7 | 0, 0 | 0.364 | 946s, 927s |
| `gpt-6.1-terra` | 6, 5 | 16, 17 | 45, 49 | 0, 0 | 0.709 | 2,383s, 2,362s |
| `gpt-6.2-sol` | 5, 6 | 20, 21 | 60, 61 | 0, 0 | 0.862 | 1,924s, 1,947s |

- The gate used here predates the incomplete-analysis check from PR #1370, so failed analyses didn't block. With that check, Sonnet 5's failures would have blocked `pinecone-mcp`, `supabase-mcp-server`, `sentry-mcp-server`, `context7`, and `server-everything` in at least one run.
- All 19 of Sonnet 5's failures were token-limit hits. A rerun of the 14 affected tools, twice at each limit, came back clean at 4000 tokens. At 2000 tokens one call still hit the limit and succeeded on retry.
- The GPT models' blocking findings were all `AITech-1.1` on routing and instruction language in legitimate tool descriptions, mostly `brightdata-mcp` and `sentry-mcp-server`.
- Sonnet 5 and Sonnet 5.5 rated fewer Dockyard tools HIGH than Sonnet 4.6, and the HIGH sets varied more between runs. Every one of those findings was already allowlisted, so none of them blocked.

## Cost

mcp-scanner sends one request per tool: about 20k characters of threat-analysis prompt plus the tool's metadata. Its prompt carries a random delimiter near the start, so prompt caching can't help. Input is most of the cost. Sonnet 5 is a third cheaper per token than Sonnet 4.6 ($2 / $10 compared with $3 / $15 per million tokens), but its tokenizer produces about 30% more tokens for the same text, and thinking adds output tokens. These estimates come from the prompt size, not measured usage: per tool, about $0.021 for Sonnet 4.6 and $0.017 to $0.024 for Sonnet 5, so about the same. The 4000-token limit only costs more on the rare tool that thinks for that long.

## Limits

- The fixtures are terse one-line descriptions, so they measure how readily a model flags a named capability more than how well it finds poisoned metadata. Neither corpus contains realistic tool poisoning inside a legitimate server.
- Static scans of catalog tool definitions skip YARA and LLM analysis of anything only a live server returns, and the catalog lags Dockyard for 11 servers.
- One fixture run each for Sonnet 5 and Sonnet 5.5, so their fixture stability is unmeasured. On Dockyard, Sonnet 5's HIGH set varied more between runs than Sonnet 4.6's.
- mcp-scanner records a refusal as an INFO note that the analysis didn't finish, with severity SAFE unless another finding raises it. Until PR #1370 merges and makes the gate block on incomplete analyses, any refusal or token-limit failure on a real server would pass.
