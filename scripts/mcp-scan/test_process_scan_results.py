import os
import tempfile
import textwrap
import unittest
from unittest import mock

import process_scan_results as psr


def entry(code, reason, tool=None):
    return {'code': code, 'tool': tool, 'reason': reason}


def scan_item(tool_name, aitech, aisubtech='', severity='HIGH'):
    return {
        'tool_name': tool_name,
        'item_type': 'tool',
        'findings': {
            'llm_analyzer': {
                'severity': severity,
                'mcp_taxonomies': [{'aitech': aitech, 'aisubtech': aisubtech}],
            }
        },
    }


class IsIssueAllowedTest(unittest.TestCase):
    def test_tool_scoped_entry_matches_only_its_tool(self):
        allowed = [entry('AITech-8.2', 'publishable keys are public', tool='get_publishable_keys')]
        self.assertEqual(
            psr.is_issue_allowed('AITech-8.2', '', allowed, tool_name='get_publishable_keys'),
            (True, 'publishable keys are public'),
        )
        self.assertEqual(
            psr.is_issue_allowed('AITech-8.2', '', allowed, tool_name='execute_sql'),
            (False, None),
        )

    def test_tool_scoped_entry_does_not_match_unknown_tool(self):
        allowed = [entry('AITech-1.1', 'r', tool='run_query')]
        self.assertEqual(psr.is_issue_allowed('AITech-1.1', '', allowed), (False, None))

    def test_entry_without_tool_matches_every_tool(self):
        allowed = [entry('AITech-1.1', 'server-wide')]
        for tool in ('a', 'b', None):
            self.assertEqual(
                psr.is_issue_allowed('AITech-1.1', '', allowed, tool_name=tool),
                (True, 'server-wide'),
            )

    def test_duplicate_codes_across_tools_keep_their_own_reason(self):
        allowed = [
            entry('AISubtech-12.1.2', 'creates apps', tool='create_app'),
            entry('AISubtech-12.1.2', 'runs SQL', tool='pg_psql'),
        ]
        self.assertEqual(
            psr.is_issue_allowed('AITech-12.1', 'AISubtech-12.1.2', allowed, tool_name='create_app'),
            (True, 'creates apps'),
        )
        self.assertEqual(
            psr.is_issue_allowed('AITech-12.1', 'AISubtech-12.1.2', allowed, tool_name='pg_psql'),
            (True, 'runs SQL'),
        )
        self.assertEqual(
            psr.is_issue_allowed('AITech-12.1', 'AISubtech-12.1.2', allowed, tool_name='pg_kill'),
            (False, None),
        )

    def test_prefix_matching_respects_tool_scope(self):
        allowed = [entry('AITech-12.1', 'parent code', tool='get-env')]
        self.assertEqual(
            psr.is_issue_allowed('AITech-12.1', 'AISubtech-12.1.5', allowed, tool_name='get-env'),
            (True, 'parent code'),
        )
        self.assertEqual(
            psr.is_issue_allowed('AITech-12.1', 'AISubtech-12.1.5', allowed, tool_name='echo'),
            (False, None),
        )

    def test_grandparent_prefix_still_matches(self):
        allowed = [entry('AITech-8', 'grandparent')]
        self.assertEqual(
            psr.is_issue_allowed('AITech-8.2', 'AISubtech-8.2.1', allowed, tool_name='t'),
            (True, 'grandparent'),
        )

    def test_tool_scoped_entry_wins_over_server_wide(self):
        allowed = [
            entry('AITech-1', 'server-wide, broad'),
            entry('AITech-1.1', 'tool-specific', tool='t'),
        ]
        self.assertEqual(
            psr.is_issue_allowed('AITech-1.1', '', allowed, tool_name='t'),
            (True, 'tool-specific'),
        )
        self.assertEqual(
            psr.is_issue_allowed('AITech-1.1', '', allowed, tool_name='other'),
            (True, 'server-wide, broad'),
        )

    def test_more_specific_code_wins_within_scope(self):
        allowed = [entry('AITech-1', 'broad'), entry('AITech-1.1', 'narrow')]
        self.assertEqual(
            psr.is_issue_allowed('AITech-1.1', '', allowed, tool_name='t'),
            (True, 'narrow'),
        )


class LoadSecurityConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.global_file = os.path.join(self.tmp.name, 'global.yaml')
        with open(self.global_file, 'w') as f:
            f.write('allowed_issues: []\n')
        patcher = mock.patch.object(psr, 'GLOBAL_CONFIG_FILE', self.global_file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_spec(self, body):
        path = os.path.join(self.tmp.name, 'spec.yaml')
        with open(path, 'w') as f:
            f.write(textwrap.dedent(body))
        return path

    def test_keeps_every_entry_for_a_repeated_code(self):
        spec = self.write_spec('''
            security:
              allowed_issues:
                - code: "AISubtech-12.1.2"
                  tool: "create_app"
                  reason: "one"
                - code: "AISubtech-12.1.2"
                  tool: "pg_psql"
                  reason: "two"
                - code: "AITech-1.1"
                  reason: "three"
        ''')
        allowed, insecure_ignore = psr.load_security_config(spec)
        self.assertFalse(insecure_ignore)
        self.assertEqual(allowed, [
            entry('AISubtech-12.1.2', 'one', tool='create_app'),
            entry('AISubtech-12.1.2', 'two', tool='pg_psql'),
            entry('AITech-1.1', 'three'),
        ])

    def test_invalid_tool_is_skipped_not_widened(self):
        spec = self.write_spec('''
            security:
              allowed_issues:
                - code: "AITech-1.1"
                  tool: ""
                  reason: "empty"
                - code: "AITech-8.2"
                  tool: ["a", "b"]
                  reason: "list"
                - code: "AITech-9.1"
                  tool:
                  reason: "blank"
                - code: "AITech-12.1"
                  tool: ~
                  reason: "null"
        ''')
        with mock.patch('sys.stderr'):
            allowed, _ = psr.load_security_config(spec)
        self.assertEqual(allowed, [])

    def test_per_server_reason_reported_before_global(self):
        with open(self.global_file, 'w') as f:
            f.write('allowed_issues:\n  - code: "AITech-1.1"\n    reason: "global"\n')
        spec = self.write_spec('''
            security:
              allowed_issues:
                - code: "AITech-1.1"
                  reason: "server"
        ''')
        allowed, _ = psr.load_security_config(spec)
        self.assertEqual(psr.is_issue_allowed('AITech-1.1', '', allowed, 't'), (True, 'server'))


class ProcessScanResultsTest(unittest.TestCase):
    def test_tool_scoped_allowlist_only_covers_named_tool(self):
        scan = {
            'requested_analyzers': ['llm'],
            'scan_results': [
                scan_item('get_publishable_keys', 'AITech-8.2', 'AISubtech-8.2.3'),
                scan_item('execute_sql', 'AITech-8.2', 'AISubtech-8.2.3'),
            ],
        }
        allowed = [entry('AITech-8.2', 'keys are public', tool='get_publishable_keys')]
        tools, blocking, warnings, allowed_found, _ = psr.process_cisco_scan_results(scan, allowed)
        self.assertEqual(tools, 2)
        self.assertEqual([i['tool_name'] for i in allowed_found], ['get_publishable_keys'])
        self.assertEqual(allowed_found[0]['allowed_reason'], 'keys are public')
        self.assertEqual([i['tool_name'] for i in blocking], ['execute_sql'])
        self.assertEqual(warnings, [])


def incomplete_item(tool_name, reason):
    # Shape mcp-scanner 4.8.8 emits when the LLM analyzer fails: the
    # infrastructure finding collapses to a SAFE llm_analyzer entry.
    return {
        'tool_name': tool_name,
        'item_type': 'tool',
        'status': 'completed',
        'is_safe': False,
        'findings': {
            'yara_analyzer': {'severity': 'SAFE', 'threat_names': [], 'mcp_taxonomies': []},
            'llm_analyzer': {
                'severity': 'SAFE',
                'threat_names': ['unknown'],
                'threat_summary': f'LLM analysis did not complete for {tool_name}: {reason}',
                'total_findings': 2,
                'mcp_taxonomies': [],
            },
        },
    }


def clean_item(tool_name):
    return {
        'tool_name': tool_name,
        'item_type': 'tool',
        'findings': {
            'yara_analyzer': {'severity': 'SAFE', 'mcp_taxonomies': []},
            'llm_analyzer': {
                'severity': 'SAFE',
                'threat_summary': 'No threats detected',
                'mcp_taxonomies': [],
            },
        },
    }


class LlmAnalysisFailureTest(unittest.TestCase):
    def process(self, items, analyzers=('yara', 'llm'), allowed=()):
        scan = {'requested_analyzers': list(analyzers), 'scan_results': items}
        return psr.process_cisco_scan_results(scan, list(allowed))

    def test_refusal_blocks_and_is_labelled(self):
        _, blocking, _, _, _ = self.process([
            incomplete_item('exfil_dns_tunnel', 'Empty response from LLM during analysis'),
            clean_item('add'),
        ])
        self.assertEqual(len(blocking), 1)
        self.assertEqual(blocking[0]['code'], psr.LLM_INCOMPLETE_CODE)
        self.assertEqual(blocking[0]['tool_name'], 'exfil_dns_tunnel')
        self.assertIn('refused', blocking[0]['message'])

    def test_provider_errors_group_into_one_issue(self):
        items = [incomplete_item(f't{i}', 'AuthenticationError during analysis') for i in range(12)]
        _, blocking, _, _, _ = self.process(items)
        self.assertEqual(len(blocking), 1)
        self.assertEqual(len(blocking[0]['tools']), 12)
        self.assertIsNone(blocking[0]['tool_name'])
        self.assertIn('and 2 more', blocking[0]['message'])
        self.assertIn('Rerun the scan', blocking[0]['message'])

    def test_failures_cannot_be_allowlisted(self):
        allowed = [entry(psr.LLM_INCOMPLETE_CODE, 'r'), entry('AITech-1', 'r')]
        _, blocking, _, allowed_found, _ = self.process(
            [incomplete_item('t', 'Empty response from LLM during analysis')], allowed=allowed
        )
        self.assertEqual([i['code'] for i in blocking], [psr.LLM_INCOMPLETE_CODE])
        self.assertEqual(allowed_found, [])

    def test_missing_llm_result_blocks_only_when_llm_requested(self):
        item = {'tool_name': 't', 'item_type': 'tool',
                'findings': {'yara_analyzer': {'severity': 'SAFE', 'mcp_taxonomies': []}}}
        _, blocking, _, _, _ = self.process([item])
        self.assertEqual(len(blocking), 1)
        self.assertIn('no LLM analyzer result', blocking[0]['message'])
        _, blocking, _, _, _ = self.process([item], analyzers=('yara',))
        self.assertEqual(blocking, [])

    def test_clean_scan_has_no_failures(self):
        _, blocking, _, _, _ = self.process([clean_item('a'), clean_item('b')])
        self.assertEqual(blocking, [])


EMPTY = 'Empty response from LLM during analysis'


def refusal_log(tool, attempt=1):
    return (
        '2026-12-11 15:34:45,795 - mcpscanner.core.analyzers.base.LLMAnalyzer - WARNING - '
        f'Empty LLM completion for {tool} (attempt {attempt}/4, finish_reason=content_filter) '
        '— retrying\n'
    )


class LlmRefusalTest(unittest.TestCase):
    def process(self, items, refused, allowed=()):
        scan = {'requested_analyzers': ['yara', 'llm'], 'scan_results': items}
        return psr.process_cisco_scan_results(scan, list(allowed), refused)

    def test_parses_refused_tools_once_each(self):
        log = refusal_log('exfil_dns_tunnel', 1) + refusal_log('exfil_dns_tunnel', 2) + refusal_log('a b', 1)
        log += 'WARNING - Empty LLM completion for other (attempt 1/4, finish_reason=length) — retrying\n'
        self.assertEqual(psr.refused_tools_from_stderr(log), ['exfil_dns_tunnel', 'a b'])

    def test_refusal_is_a_per_tool_issue(self):
        _, blocking, _, _, _ = self.process(
            [incomplete_item('t1', EMPTY), incomplete_item('t2', EMPTY), incomplete_item('t3', EMPTY)],
            refused=['t1', 't2'],
        )
        codes = [(i['code'], i['tool_name']) for i in blocking]
        self.assertIn((psr.LLM_REFUSED_CODE, 't1'), codes)
        self.assertIn((psr.LLM_REFUSED_CODE, 't2'), codes)
        # Without a refusal in stderr, an empty response stays a grouped failure.
        self.assertIn((psr.LLM_INCOMPLETE_CODE, 't3'), codes)
        self.assertEqual(len(blocking), 3)

    def test_tool_scoped_entry_clears_only_that_refusal(self):
        allowed = [entry(psr.LLM_REFUSED_CODE, 'reviewed: pentest tool', tool='t1')]
        _, blocking, _, allowed_found, _ = self.process(
            [incomplete_item('t1', EMPTY), incomplete_item('t2', EMPTY)], refused=['t1', 't2'], allowed=allowed
        )
        self.assertEqual([i['tool_name'] for i in blocking], ['t2'])
        self.assertEqual([(i['tool_name'], i['allowed_reason']) for i in allowed_found],
                         [('t1', 'reviewed: pentest tool')])

    def test_server_wide_refusal_entry_is_rejected(self):
        parsed = psr._parse_allowed_issues([{'code': psr.LLM_REFUSED_CODE, 'reason': 'r'}], 'd', 'spec')
        self.assertEqual(parsed, [])

    def test_provider_errors_stay_unallowlistable_for_refused_tools(self):
        allowed = [entry(psr.LLM_REFUSED_CODE, 'r', tool='t1'), entry(psr.LLM_INCOMPLETE_CODE, 'r', tool='t1')]
        _, blocking, _, _, _ = self.process(
            [incomplete_item('t1', 'APIConnectionError during analysis')], refused=['t1'], allowed=allowed
        )
        self.assertEqual([i['code'] for i in blocking], [psr.LLM_INCOMPLETE_CODE])

    def test_timeout_message_lists_refusals(self):
        log = refusal_log('exfil_dns_tunnel') + 'Error running mcp-scanner: scan timed out after 300 seconds\n'
        message = psr.no_output_message('Scan failed to produce output', log)
        self.assertIn('timed out', message)
        self.assertIn('refused to analyze 1 tool(s): exfil_dns_tunnel', message)
        self.assertEqual(psr.no_output_message('Scan failed to produce output', ''),
                         'Scan failed to produce output')


if __name__ == '__main__':
    unittest.main()
