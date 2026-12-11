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


if __name__ == '__main__':
    unittest.main()
