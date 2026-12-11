#!/usr/bin/env python3
"""
Process Cisco AI Defense mcp-scanner results and generate a summary.

Usage: process_scan_results.py <scan_output_file> <server_name> [config_file] [stderr_file]

stderr_file is run_scan.py's stderr. When given, tools the LLM refused to
analyze are reported individually and a scanner timeout is named as such.
"""

import json
import re
import sys
import yaml
import os

# Global config file location (relative to this script)
GLOBAL_CONFIG_FILE = os.path.join(os.path.dirname(__file__), 'global_allowed_issues.yaml')

# Higher rank = more severe. Unknown severities are treated as blocking so an
# unrecognized value never silently slips past the gate.
SEVERITY_RANK = {"INFO": 0, "LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
DEFAULT_BLOCK_SEVERITY = "HIGH"

# mcp-scanner reports every LLM analyzer failure (provider errors, empty or
# refused completions, coverage limits) through one infrastructure finding
# whose summary reads "LLM analysis did not complete for <tool>: <reason>".
# The raw output then shows the tool's llm_analyzer as SAFE, so without this
# check a refusal or an outage passes the gate.
LLM_INCOMPLETE_MARKER = "analysis did not complete for "
LLM_INCOMPLETE_CODE = "LLM_ANALYSIS_INCOMPLETE"
LLM_EMPTY_RESPONSE = "Empty response from LLM"
MAX_LISTED_TOOLS = 10

# A refusal only shows in the scanner's stderr, where its LLM analyzer logs
# each empty completion with the provider's finish_reason. content_filter is
# how LiteLLM reports a safety refusal (Anthropic stop_reason "refusal").
LLM_REFUSED_CODE = "LLM_REFUSED"
REFUSAL_LOG = re.compile(
    r"Empty LLM completion for (?P<tool>.+?) \(attempt \d+/\d+, finish_reason=content_filter\)"
)
SCAN_TIMEOUT_MARKER = "scan timed out after"


def _block_severity_threshold():
    raw = os.environ.get("MCP_SCANNER_BLOCK_SEVERITY", DEFAULT_BLOCK_SEVERITY)
    rank = SEVERITY_RANK.get((raw or "").strip().upper())
    return rank if rank is not None else SEVERITY_RANK[DEFAULT_BLOCK_SEVERITY]


def _is_blocking_severity(severity, threshold):
    rank = SEVERITY_RANK.get((severity or "").strip().upper())
    if rank is None:
        return True
    return rank >= threshold


def _parse_allowed_issues(entries, default_reason, source):
    """
    Normalize raw allowlist entries into a list of dicts with keys
    ``code``, ``tool`` and ``reason``.

    ``tool`` is optional. When set, the entry only matches findings on that
    tool. When omitted, the entry matches the code on every tool of the server.
    Entries with an unusable ``tool`` value are skipped with a warning rather
    than widened to server-wide, so a typo can never broaden an allowlist.
    """
    parsed = []
    for issue in entries or []:
        if not isinstance(issue, dict) or 'code' not in issue:
            continue
        # Decide by key presence, not value: `tool:` with no value loads as
        # None and must be rejected, not read as "no tool" (server-wide).
        tool = issue.get('tool')
        if 'tool' in issue and (not isinstance(tool, str) or not tool.strip()):
            print(
                f"Warning: Ignoring allowed_issues entry for {issue['code']} in {source}: "
                f"'tool' must be a non-empty string (got {tool!r})",
                file=sys.stderr,
            )
            continue
        if issue['code'] == LLM_REFUSED_CODE and 'tool' not in issue:
            print(
                f"Warning: Ignoring allowed_issues entry for {LLM_REFUSED_CODE} in {source}: "
                "refusals can only be allowlisted per tool, so set 'tool'",
                file=sys.stderr,
            )
            continue
        parsed.append({
            'code': issue['code'],
            'tool': tool.strip() if 'tool' in issue else None,
            'reason': issue.get('reason', default_reason),
        })
    return parsed


def load_global_allowed_issues():
    """
    Load globally allowed issues from the global config file.

    Returns a list of allowlist entries (see _parse_allowed_issues).
    """
    if os.path.exists(GLOBAL_CONFIG_FILE):
        try:
            with open(GLOBAL_CONFIG_FILE, 'r') as f:
                config = yaml.safe_load(f)

            if config and 'allowed_issues' in config:
                return _parse_allowed_issues(
                    config['allowed_issues'], 'Globally allowed', GLOBAL_CONFIG_FILE
                )
        except Exception as e:
            print(f"Warning: Could not load global config from {GLOBAL_CONFIG_FILE}: {e}", file=sys.stderr)

    return []


def load_security_config(config_file=None):
    """
    Load security configuration from the YAML configuration file.

    Returns a tuple of (allowed_issues list, insecure_ignore bool).
    Per-server entries come before global entries, so when both match a
    finding the per-server reason is reported.
    """
    server_allowed = []
    insecure_ignore = False

    if config_file and os.path.exists(config_file):
        try:
            with open(config_file, 'r') as f:
                config = yaml.safe_load(f)

            if config and 'security' in config:
                security_config = config['security']

                # Check for insecure_ignore flag
                insecure_ignore = security_config.get('insecure_ignore', False)

                if 'allowed_issues' in security_config:
                    server_allowed = _parse_allowed_issues(
                        security_config['allowed_issues'], 'Explicitly allowed', config_file
                    )
        except Exception as e:
            print(f"Warning: Could not load security config from {config_file}: {e}", file=sys.stderr)

    return server_allowed + load_global_allowed_issues(), insecure_ignore


def is_issue_allowed(aitech, aisubtech, allowed_issues, tool_name=None):
    """
    Check if issue is allowed. Supports prefix matching:
    - AITech-1.1 matches allowlist entry "AITech-1.1" (exact)
    - AISubtech-1.1.1 matches allowlist entry "AITech-1.1" (parent)
    - AITech-1.1 matches allowlist entry "AITech-1" (grandparent)

    Entries with a ``tool`` only match findings whose tool_name equals it.
    Entries without a ``tool`` match the code on any tool. When several
    entries match, a tool-scoped entry wins over a server-wide one, then the
    most specific code wins, then file order.

    Args:
        aitech: The AITech code (e.g., "AITech-1.1")
        aisubtech: The AISubtech code (e.g., "AISubtech-1.1.1")
        allowed_issues: List of allowlist entries (see _parse_allowed_issues)
        tool_name: Name of the tool the finding was reported on
    """
    codes_to_check = []

    # Add the sub-technique code if present
    if aisubtech:
        codes_to_check.append(aisubtech)
        # Also try mapping AISubtech-X.Y.Z to AITech-X.Y
        if aisubtech.startswith('AISubtech-'):
            # AISubtech-1.1.1 -> AITech-1.1
            parts = aisubtech.replace('AISubtech-', '').split('.')
            if len(parts) >= 2:
                codes_to_check.append(f"AITech-{parts[0]}.{parts[1]}")

    # Add the technique code if present
    if aitech:
        codes_to_check.append(aitech)
        # Also check parent (AITech-1.1 -> AITech-1)
        if aitech.startswith('AITech-'):
            parts = aitech.replace('AITech-', '').split('.')
            if len(parts) > 1:
                codes_to_check.append(f"AITech-{parts[0]}")

    tool_scoped = [e for e in allowed_issues if e['tool'] is not None and e['tool'] == tool_name]
    server_wide = [e for e in allowed_issues if e['tool'] is None]

    for candidates in (tool_scoped, server_wide):
        for code in codes_to_check:
            for entry in candidates:
                if entry['code'] == code:
                    return True, entry['reason']
    return False, None


def _llm_failure_reason(item, llm_requested):
    """Return why the LLM analyzer has no verdict for this item, or None."""
    llm = (item.get('findings') or {}).get('llm_analyzer')
    if not isinstance(llm, dict):
        return "no LLM analyzer result" if llm_requested else None
    summary = llm.get('threat_summary') or ''
    if LLM_INCOMPLETE_MARKER not in summary:
        return None
    _, _, reason = summary.partition(LLM_INCOMPLETE_MARKER)
    _, sep, reason = reason.partition(': ')
    return reason.strip() if sep and reason.strip() else "unknown error"


def refused_tools_from_stderr(stderr_text):
    """Return the tools the LLM refused to analyze, in first-seen order."""
    tools = {}
    for match in REFUSAL_LOG.finditer(stderr_text or ''):
        tools.setdefault(match.group('tool'), None)
    return list(tools)


def _refusal_issue(tool):
    return {
        'code': LLM_REFUSED_CODE,
        'severity': 'UNKNOWN',
        'category': 'MODEL REFUSAL',
        'message': (
            "The LLM refused to analyze this tool (finish_reason=content_filter), "
            "so it has no LLM verdict. Models refuse content that reads as malicious, "
            "so review this tool's description and schema by hand. If it is legitimate, "
            f"allowlist {LLM_REFUSED_CODE} for this tool with a reason."
        ),
        'tool_name': tool,
        'analyzer': 'llm_analyzer',
    }


def _refusal_allowed(tool, allowed_issues):
    """Refusals can only be cleared by an entry scoped to that exact tool."""
    for entry in allowed_issues:
        if entry['code'] == LLM_REFUSED_CODE and entry['tool'] == tool:
            return entry['reason']
    return None


def llm_analysis_failures(scan_results, llm_requested, refused_tools=(), allowed_issues=()):
    """
    Build issues for tools the LLM analyzer could not judge.

    Returns (blocking, allowed). A tool the model refused (known from the
    scanner's stderr) gets its own LLM_REFUSED issue, which a tool-scoped
    allowlist entry can clear once someone has reviewed the tool by hand.
    Every other failure is not allowlistable, since there is nothing to
    review, and is grouped by reason so an outage produces one issue.
    """
    refused = set(refused_tools)
    blocking, allowed = [], []
    by_reason = {}
    for item in scan_results:
        if not isinstance(item, dict):
            continue
        reason = _llm_failure_reason(item, llm_requested)
        if not reason:
            continue
        tool = item.get('tool_name', 'unknown')
        if tool in refused and LLM_EMPTY_RESPONSE in reason:
            issue = _refusal_issue(tool)
            allowed_reason = _refusal_allowed(tool, allowed_issues)
            if allowed_reason:
                issue['allowed_reason'] = allowed_reason
                allowed.append(issue)
            else:
                blocking.append(issue)
            continue
        by_reason.setdefault(reason, []).append(tool)

    issues = blocking
    for reason, tools in by_reason.items():
        listed = ', '.join(tools[:MAX_LISTED_TOOLS])
        if len(tools) > MAX_LISTED_TOOLS:
            listed += f", and {len(tools) - MAX_LISTED_TOOLS} more"
        if LLM_EMPTY_RESPONSE in reason:
            advice = (
                "The model returned no analysis, which usually means it refused "
                "to process the tool metadata. Treat these tools as suspect and "
                "review them by hand."
            )
        else:
            advice = (
                "Rerun the scan. If it keeps failing, check the LLM API key, "
                "model name, and provider status."
            )
        issues.append({
            'code': LLM_INCOMPLETE_CODE,
            'severity': 'UNKNOWN',
            'category': 'SCANNER ERROR',
            'message': (
                f"LLM analysis did not complete for {len(tools)} tool(s) "
                f"({reason}): {listed}. {advice}"
            ),
            'tool_name': tools[0] if len(tools) == 1 else None,
            'tools': tools,
            'analyzer': 'llm_analyzer',
        })
    return issues, allowed


def process_cisco_scan_results(scan_data, allowed_issues, refused_tools=()):
    """
    Process Cisco AI Defense mcp-scanner output format.

    Actual output structure (verified via local testing):
    {
      "server_url": "stdio:npx @package@version",
      "scan_results": [
        {
          "status": "completed",
          "is_safe": false,
          "findings": {
            "yara_analyzer": {
              "severity": "HIGH",
              "threat_names": ["PROMPT INJECTION"],
              "threat_summary": "Detected 1 threat: coercive injection",
              "total_findings": 1,
              "mcp_taxonomies": [
                {
                  "scanner_category": "PROMPT INJECTION",
                  "aitech": "AITech-1.1",
                  "aitech_name": "Direct Prompt Injection",
                  "aisubtech": "AISubtech-1.1.1",
                  "aisubtech_name": "Instruction Manipulation",
                  "description": "..."
                }
              ]
            }
          },
          "tool_name": "tool-name",
          "tool_description": "...",
          "item_type": "tool"
        }
      ],
      "requested_analyzers": ["yara"]
    }

    Returns:
        Tuple of (tools_scanned, blocking_issues, warning_issues, allowed_issues_found, analyzers)
    """
    tools_scanned = 0
    blocking_issues = []
    warning_issues = []
    allowed_issues_found = []
    analyzers = []
    threshold = _block_severity_threshold()

    # Handle different possible data structures
    if isinstance(scan_data, list):
        scan_results = scan_data
    elif isinstance(scan_data, dict):
        # Extract requested_analyzers from scanner output
        analyzers = scan_data.get('requested_analyzers', [])
        scan_results = (
            scan_data.get('scan_results') or
            scan_data.get('tools') or
            scan_data.get('results') or
            []
        )
    else:
        scan_results = []

    for item in scan_results:
        if not isinstance(item, dict):
            continue

        # Count tools
        item_type = item.get('item_type', 'tool')
        if item_type == 'tool' or 'tool_name' in item:
            tools_scanned += 1

        tool_name = item.get('tool_name', 'unknown')

        # Check findings from all analyzers
        findings = item.get('findings', {})
        for analyzer_name, analyzer_data in findings.items():
            if not isinstance(analyzer_data, dict):
                continue

            severity = analyzer_data.get('severity', 'UNKNOWN')

            # Parse mcp_taxonomies array (the actual structure from Cisco scanner)
            mcp_taxonomies = analyzer_data.get('mcp_taxonomies', [])

            for taxonomy in mcp_taxonomies:
                if not isinstance(taxonomy, dict):
                    continue

                aitech = taxonomy.get('aitech', '')
                aitech_name = taxonomy.get('aitech_name', '')
                aisubtech = taxonomy.get('aisubtech', '')
                aisubtech_name = taxonomy.get('aisubtech_name', '')
                description = taxonomy.get('description', '')
                scanner_category = taxonomy.get('scanner_category', '')

                # Use AITech code as the primary issue code
                issue_code = aitech
                issue_detail = {
                    'code': issue_code,
                    'aitech': aitech,
                    'aitech_name': aitech_name,
                    'aisubtech': aisubtech,
                    'aisubtech_name': aisubtech_name,
                    'severity': severity,
                    'category': scanner_category,
                    'message': description or f"{aitech_name}: {aisubtech_name}",
                    'tool_name': tool_name,
                    'analyzer': analyzer_name
                }

                # Check if this issue is allowed
                is_allowed, reason = is_issue_allowed(
                    aitech, aisubtech, allowed_issues, tool_name=tool_name
                )
                if is_allowed:
                    issue_detail['allowed_reason'] = reason
                    allowed_issues_found.append(issue_detail)
                elif _is_blocking_severity(severity, threshold):
                    blocking_issues.append(issue_detail)
                else:
                    warning_issues.append(issue_detail)

    failures, allowed_refusals = llm_analysis_failures(
        scan_results, 'llm' in analyzers, refused_tools, allowed_issues
    )
    blocking_issues.extend(failures)
    allowed_issues_found.extend(allowed_refusals)

    return tools_scanned, blocking_issues, warning_issues, allowed_issues_found, analyzers


def no_output_message(base, stderr_text):
    """Explain a scan that produced no results, using the scanner's stderr."""
    if SCAN_TIMEOUT_MARKER not in (stderr_text or ''):
        return base
    message = "mcp-scanner timed out before producing results"
    refused = refused_tools_from_stderr(stderr_text)
    if refused:
        listed = ', '.join(refused[:MAX_LISTED_TOOLS])
        if len(refused) > MAX_LISTED_TOOLS:
            listed += f", and {len(refused) - MAX_LISTED_TOOLS} more"
        message += (
            f". Before the timeout, the LLM refused to analyze {len(refused)} tool(s): "
            f"{listed}. Refusals are retried, which can push a scan past the timeout. "
            "Review these tools by hand before rerunning"
        )
    return message


def read_stderr_file(path):
    if not path:
        return ''
    try:
        with open(path, 'r', errors='replace') as f:
            return f.read()
    except OSError as e:
        print(f"Warning: Could not read scanner stderr from {path}: {e}", file=sys.stderr)
        return ''


def main():
    if len(sys.argv) < 3:
        print(
            "Usage: process_scan_results.py <scan_output_file> <server_name> [config_file] [stderr_file]",
            file=sys.stderr,
        )
        sys.exit(1)

    scan_output_file = sys.argv[1]
    server_name = sys.argv[2]
    config_file = sys.argv[3] if len(sys.argv) > 3 else None
    stderr_text = read_stderr_file(sys.argv[4] if len(sys.argv) > 4 else None)

    # Load security configuration from config
    allowed_issues, insecure_ignore = load_security_config(config_file)

    try:
        with open(scan_output_file, 'r') as f:
            content = f.read()

        # Check if file is empty (scan failed to produce output)
        if not content.strip():
            if insecure_ignore:
                summary = {
                    'server': server_name,
                    'status': 'warning',
                    'tools_scanned': 0,
                    'message': 'Scan failed to produce output (insecure_ignore is enabled)'
                }
                print(f"⚠️ Warning: Scan failed for {server_name} but insecure_ignore is enabled - proceeding", file=sys.stderr)
                print(json.dumps(summary, indent=2))
                return
            else:
                summary = {
                    'server': server_name,
                    'status': 'error',
                    'message': no_output_message('Scan failed to produce output', stderr_text)
                }
                print(f"❌ Error: Scan failed for {server_name}: {summary['message']}", file=sys.stderr)
                print(json.dumps(summary, indent=2))
                sys.exit(1)

        # Try to find JSON in the output
        json_start = content.find('{')
        if json_start == -1:
            # No JSON found in output
            if insecure_ignore:
                summary = {
                    'server': server_name,
                    'status': 'warning',
                    'tools_scanned': 0,
                    'message': 'No JSON output found in scan results (insecure_ignore is enabled)'
                }
                print(f"⚠️ Warning: No JSON output for {server_name} but insecure_ignore is enabled - proceeding", file=sys.stderr)
                print(json.dumps(summary, indent=2))
                return
            else:
                summary = {
                    'server': server_name,
                    'status': 'error',
                    'message': no_output_message('No JSON output found in scan results', stderr_text)
                }
                print(f"❌ Error: {summary['message']} ({server_name})", file=sys.stderr)
                print(json.dumps(summary, indent=2))
                sys.exit(1)

        # Parse the JSON data
        # Use a JSON decoder that stops at the end of the first valid JSON object
        # This handles cases where there might be extra output after the JSON
        json_content = content[json_start:]
        decoder = json.JSONDecoder()
        try:
            scan_data, end_idx = decoder.raw_decode(json_content)
        except json.JSONDecodeError:
            # Fall back to regular parsing for better error messages
            scan_data = json.loads(json_content)

        # Process Cisco scanner results
        (
            tools_scanned,
            blocking_issues,
            warning_issues,
            allowed_issues_found,
            analyzers,
        ) = process_cisco_scan_results(
            scan_data, allowed_issues, refused_tools_from_stderr(stderr_text)
        )

        threshold_name = os.environ.get(
            "MCP_SCANNER_BLOCK_SEVERITY", DEFAULT_BLOCK_SEVERITY
        ).upper()

        def _print_warning_issues():
            if not warning_issues:
                return
            print(
                f"ℹ️  Below-threshold findings (block threshold = {threshold_name}, not blocking):",
                file=sys.stderr,
            )
            for issue in warning_issues:
                print(
                    f"  - [{issue['code']}] ({issue.get('severity')}) {issue['message']}",
                    file=sys.stderr,
                )
                if issue.get('tool_name'):
                    print(f"    Tool: {issue['tool_name']}", file=sys.stderr)

        def _print_allowed_issues():
            if not allowed_issues_found:
                return
            print("ℹ️  Allowed issues (not blocking):", file=sys.stderr)
            for issue in allowed_issues_found:
                print(
                    f"  - [{issue['code']}] {issue['message']} (Allowed: {issue['allowed_reason']})",
                    file=sys.stderr,
                )
                if issue.get('tool_name'):
                    print(f"    Tool: {issue['tool_name']}", file=sys.stderr)

        # Generate summary
        has_blocking_issues = len(blocking_issues) > 0

        if has_blocking_issues:
            summary = {
                'server': server_name,
                'status': 'failed',
                'tools_scanned': tools_scanned,
                'analyzers': analyzers,
                'blocking_issues': blocking_issues,
                'blocking_count': len(blocking_issues),
                'warning_issues': warning_issues,
                'warning_count': len(warning_issues),
                'allowed_issues': allowed_issues_found,
                'allowed_count': len(allowed_issues_found),
            }

            # Print human-readable output to stderr for CI logs
            print(f"❌ Security issues found in {server_name} that are not allowlisted:", file=sys.stderr)
            for issue in blocking_issues:
                print(
                    f"  - [{issue['code']}] ({issue.get('severity')}) {issue['message']}",
                    file=sys.stderr,
                )
                if issue.get('tool_name'):
                    print(f"    Tool: {issue['tool_name']}", file=sys.stderr)

            _print_warning_issues()
            _print_allowed_issues()

            # Exit with error code to fail the CI step
            print(json.dumps(summary, indent=2))
            sys.exit(1)
        else:
            summary = {
                'server': server_name,
                'status': 'passed',
                'tools_scanned': tools_scanned,
                'analyzers': analyzers,
                'message': 'No blocking security issues detected'
            }
            if warning_issues:
                summary['warning_issues'] = warning_issues
                summary['warning_count'] = len(warning_issues)
            if allowed_issues_found:
                summary['allowed_issues'] = allowed_issues_found
                summary['allowed_count'] = len(allowed_issues_found)

            if warning_issues or allowed_issues_found:
                print(
                    f"ℹ️  Non-blocking findings in {server_name} ({tools_scanned} tools scanned):",
                    file=sys.stderr,
                )
                _print_warning_issues()
                _print_allowed_issues()
                print(
                    f"✅ Build can proceed — no blocking findings ({tools_scanned} tools scanned)",
                    file=sys.stderr,
                )
            else:
                print(
                    f"✅ No security issues found in {server_name} ({tools_scanned} tools scanned)",
                    file=sys.stderr,
                )

            print(json.dumps(summary, indent=2))

    except FileNotFoundError:
        if insecure_ignore:
            summary = {
                'server': server_name,
                'status': 'warning',
                'tools_scanned': 0,
                'message': f'Scan output file not found (insecure_ignore is enabled): {scan_output_file}'
            }
            print(f"⚠️ Warning: {summary['message']}", file=sys.stderr)
            print(json.dumps(summary, indent=2))
        else:
            summary = {
                'server': server_name,
                'status': 'error',
                'message': f'Scan output file not found: {scan_output_file}'
            }
            print(f"❌ Error: {summary['message']}", file=sys.stderr)
            print(json.dumps(summary, indent=2))
            sys.exit(1)

    except json.JSONDecodeError as e:
        if insecure_ignore:
            summary = {
                'server': server_name,
                'status': 'warning',
                'tools_scanned': 0,
                'message': f'Could not parse scan results (insecure_ignore is enabled): {str(e)}'
            }
            print(f"⚠️ Warning: {summary['message']}", file=sys.stderr)
            print(json.dumps(summary, indent=2))
        else:
            summary = {
                'server': server_name,
                'status': 'error',
                'message': f'Could not parse scan results: {str(e)}'
            }
            print(f"❌ Error: {summary['message']}", file=sys.stderr)
            print(json.dumps(summary, indent=2))
            sys.exit(1)

    except Exception as e:
        if insecure_ignore:
            summary = {
                'server': server_name,
                'status': 'warning',
                'tools_scanned': 0,
                'message': f'Unexpected error (insecure_ignore is enabled): {str(e)}'
            }
            print(f"⚠️ Warning: {summary['message']}", file=sys.stderr)
            print(json.dumps(summary, indent=2))
        else:
            summary = {
                'server': server_name,
                'status': 'error',
                'message': f'Unexpected error: {str(e)}'
            }
            print(f"❌ Error: {summary['message']}", file=sys.stderr)
            print(json.dumps(summary, indent=2))
            sys.exit(1)


if __name__ == "__main__":
    main()
