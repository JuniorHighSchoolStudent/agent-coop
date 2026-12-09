"""Exercise product command parsing and execution."""

import argparse
import contextlib
import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_coop.cli_commands import (
    execute_product_subcommand,
    register_product_subcommands,
)


class ProductCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        parser = argparse.ArgumentParser()
        register_product_subcommands(parser.add_subparsers(dest='command', required=True))
        self.parser = parser

    def write_json(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding='utf-8')
        return str(path)

    def run_command(self, *argv):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = execute_product_subcommand(self.parser.parse_args(argv))
        return code, output.getvalue()

    def candidate(self, index, audit=False):
        families = ('family-a', 'family-b', 'family-c', 'family-d')
        pools = ('alpha-pool', 'beta-pool', 'gamma-pool', 'delta-pool')
        return {
            'profile_id': f'profile-{index}', 'runtime_id': f'run-{index}',
            'model_id': f'model-{index}', 'origin_family': families[index],
            'backend_pool_id': pools[index], 'available': True,
            'quota_exhausted': False, 'handshake_passed': True,
            'expires_at': 2000, 'credit_multiplier': 0.5,
            'tier': 'tier_s' if audit else 'tier_e1',
            'permission_set_id': ('readonly_zero_shell_zero_write' if audit
                                  else 'verified_isolated_worktree_write'),
            'evidence_tier': ('verified_readonly_invocation' if audit
                              else 'verified_isolated_write'),
        }

    def test_allocate_success_and_hold(self):
        candidates = [self.candidate(0)] + [self.candidate(i, True) for i in range(1, 4)]
        path = self.write_json('candidates.json', {'candidates': candidates})
        code, text = self.run_command('allocate', '--candidates', path, '--exec-roles', 'EXEC-E1',
                                      '--now-ts', '1000')
        self.assertEqual(code, 0)
        result = json.loads(text)
        self.assertEqual(result['status'], 'allocated')
        self.assertEqual(result['allocation']['distinct_family_count'], 4)
        code, text = self.run_command('allocate', '--candidates', path, '--now-ts', '1000')
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(text)['status'], 'hold')

    def test_allocate_wall_clock_default_expires_stale_candidates(self):
        candidates = [self.candidate(0)] + [self.candidate(i, True) for i in range(1, 4)]
        path = self.write_json('candidates.json', {'candidates': candidates})
        code, text = self.run_command('allocate', '--candidates', path, '--exec-roles', 'EXEC-E1')
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(text)['status'], 'hold')

    def test_discover_quarantine_and_output(self):
        spec = {'adapter_specs': [{'adapter_id': 'a', 'runtime_id': 'run-a',
                                   'explicit_path': str(self.root / 'missing')}],
                'lineage_policy': {}, 'tier_policy': {}, 'probe_outcomes': {}}
        path = self.write_json('spec.json', spec)
        output = self.root / 'discovery.json'
        code, text = self.run_command('discover', '--spec', path, '--now-ts', '1000',
                                      '--output', str(output))
        self.assertEqual(code, 1)
        self.assertEqual(text, '')
        result = json.loads(output.read_text(encoding='utf-8'))
        self.assertFalse(result['readiness']['ready'])
        self.assertEqual(result['snapshot']['recorded_at'], 1000)
        self.assertEqual(result['snapshot']['quarantined_profiles'][0]['exclusion_code'],
                         'runtime_not_installed')

    def test_discover_lookup_probe(self):
        spec = {'adapter_specs': [{'adapter_id': 'a', 'runtime_id': 'run-a',
                                   'explicit_path': sys.executable}],
                'lineage_policy': {}, 'tier_policy': {},
                'probe_outcomes': {'a': {'auth_ok': False, 'executable_sha256': 'a' * 64}}}
        path = self.write_json('spec.json', spec)
        code, text = self.run_command('discover', '--spec', path, '--now-ts', '1000')
        self.assertEqual(code, 1)
        snapshot = json.loads(text)['snapshot']
        self.assertEqual(snapshot['discovered_executables']['run-a'], 'a' * 64)
        self.assertEqual(snapshot['quarantined_profiles'][0]['exclusion_code'], 'unauthenticated')

    def test_discover_missing_ready_fails_closed(self):
        spec = {'adapter_specs': [], 'lineage_policy': {}, 'tier_policy': {},
                'probe_outcomes': {}}
        path = self.write_json('spec.json', spec)
        with patch('agent_coop.cli_commands.inspect_environment_readiness',
                   return_value={'can_proceed': True}):
            code, text = self.run_command('discover', '--spec', path, '--now-ts', '1000')
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(text)['readiness'], {'can_proceed': True})

    def test_discover_selection_keeps_facts_separate(self):
        profiles = [dict(self.candidate(0), model_source='official'),
                    dict(self.candidate(1, True), model_source='custom')]
        snapshot = {'dispatchable_profiles': profiles, 'quarantined_profiles': []}
        spec = {'adapter_specs': [], 'lineage_policy': {}, 'tier_policy': {},
                'probe_outcomes': {}}
        path = self.write_json('spec.json', spec)
        for sources in (['official'], ['official', 'custom']):
            with self.subTest(sources=sources):
                policy = self.write_json('policy.json', {'allowed_model_sources': sources})
                with patch('agent_coop.cli_commands.discover_user_environment',
                           return_value=snapshot), patch(
                               'agent_coop.cli_commands.inspect_environment_readiness',
                               return_value={'ready': True}) as inspect:
                    code, text = self.run_command('discover', '--spec', path, '--now-ts', '1000',
                                                  '--selection-policy', policy)
                result = json.loads(text)
                self.assertEqual(code, 0)
                self.assertEqual(result['snapshot']['dispatchable_profiles'], profiles)
                selected = result['selection']['selected_profiles']
                self.assertEqual([p['model_source'] for p in selected], sources)
                deselected = result['selection']['deselected_profiles']
                self.assertEqual([p['model_source'] for p in deselected],
                                 [] if 'custom' in sources else ['custom'])
                self.assertEqual(inspect.call_args.args[0]['dispatchable_profiles'], selected)

    def test_allocate_selection_enforces_audit_floor(self):
        candidates = [self.candidate(0)] + [self.candidate(i, True) for i in range(1, 4)]
        path = self.write_json('candidates.json', candidates)
        policy = self.write_json('policy.json', {'audit_role_min_tiers': {'SUP': 'tier_s1'}})
        argv = ('allocate', '--candidates', path, '--exec-roles', 'EXEC-E1',
                '--now-ts', '1000', '--selection-policy', policy)
        code, text = self.run_command(*argv)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(text)['status'], 'hold')
        for candidate in candidates[1:]:
            candidate['tier'] = 'tier_s1'
        self.write_json('candidates.json', candidates)
        code, text = self.run_command(*argv)
        result = json.loads(text)
        self.assertEqual(code, 0)
        self.assertEqual(result['status'], 'allocated')
        self.assertEqual(result['deselected_profiles'], [])
        self.assertEqual(len(result['selection_policy_digest']), 64)
        self.write_json('policy.json', {'audit_role_min_tiers': {'SUP': 'tier_s2'}})
        code, text = self.run_command(*argv)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(text)['status'], 'invalid_selection_policy')
        self.assertEqual(json.loads(text)['code'], 'auditor_capability_floor_violation')

    def test_allocate_weighted_prior_usage(self):
        first = self.candidate(0)
        second = dict(first, profile_id='profile-4', runtime_id='run-4',
                      model_id='model-4', origin_family='family-e',
                      backend_pool_id='epsilon-pool')
        candidates = self.write_json('candidates.json', [first, second])
        weights = self.write_json('weights.json', {'alpha-pool': 3.0, 'epsilon-pool': 1.0})
        for count, expected in ((2, 'alpha-pool'), (3, 'epsilon-pool')):
            with self.subTest(count=count):
                prior = self.write_json('prior.json', {'alpha-pool': count})
                code, text = self.run_command(
                    'allocate', '--candidates', candidates, '--exec-roles', 'EXEC-E1',
                    '--audit-roles', '', '--now-ts', '1000', '--pool-weights', weights,
                    '--prior-pool-usage', prior)
                self.assertEqual(code, 0)
                assignment = json.loads(text)['allocation']['exec_assignments']['EXEC-E1']
                self.assertEqual(assignment['backend_pool_id'], expected)

    def test_invalid_pool_weight(self):
        candidates = self.write_json('candidates.json', [self.candidate(0)])
        weights = self.write_json('weights.json', {'alpha-pool': -1})
        code, text = self.run_command('allocate', '--candidates', candidates,
                                      '--pool-weights', weights, '--now-ts', '1000')
        self.assertEqual(code, 1)
        result = json.loads(text)
        self.assertEqual(result['status'], 'invalid_selection_policy')
        self.assertEqual(result['code'], 'pool_usage_weights_invalid')

    def test_project_status_formats_and_files(self):
        payload = {'project_id': 'sample', 'recorded_at': '2026-01-01',
                   'capabilities': [], 'roadmap_items': [], 'doc_refs': {}}
        path = self.write_json('input.json', payload)
        projection = {'schema': 'example', 'project_id': 'sample'}
        markdown = '# sample\n\n```mermaid\nflowchart LR\n```\n'
        output_json = self.root / 'status.json'
        output_md = self.root / 'status.md'
        with patch('agent_coop.cli_commands.project_collaboration_and_roadmap_status',
                   return_value=projection) as project:
            with patch('agent_coop.cli_commands.render_markdown_status_projection',
                       return_value=markdown) as render:
                code, text = self.run_command('project-status', '--input', path,
                                              '--format', 'both', '--output-json', str(output_json),
                                              '--output-md', str(output_md))
        self.assertEqual(code, 0)
        self.assertIn('```mermaid', text)
        self.assertEqual(json.loads(output_json.read_text(encoding='utf-8')), projection)
        self.assertEqual(output_md.read_text(encoding='utf-8'), markdown)
        project.assert_called_once_with(**payload)
        render.assert_called_once_with(projection)
        with patch('agent_coop.cli_commands.project_collaboration_and_roadmap_status',
                   return_value=projection):
            with patch('agent_coop.cli_commands.render_markdown_status_projection',
                       return_value=markdown):
                _, text = self.run_command('project-status', '--input', path, '--format', 'json')
        self.assertEqual(json.loads(text), projection)

    def test_watched_success(self):
        snippet = "import sys; sys.stdout.buffer.write(b'42\\n')"
        code, text = self.run_command('watched-exec', '--', sys.executable, '-c', snippet)
        result = json.loads(text)
        self.assertEqual(code, 0)
        self.assertEqual(result['stdout'], '42\n')
        self.assertEqual(result['stdout_sha256'], hashlib.sha256(b'42\n').hexdigest())

    def test_watched_idle_timeout(self):
        code, text = self.run_command('watched-exec', '--idle-timeout', '0.2',
                                      '--wall-timeout', '5', '--', sys.executable,
                                      '-c', 'import time; time.sleep(10)')
        result = json.loads(text)
        self.assertEqual(code, 1)
        self.assertEqual(result['status'], 'idle_stalled')
        self.assertTrue(result['killed_tree'])

    def test_watched_explicit_cwd(self):
        code, text = self.run_command('watched-exec', '--cwd', str(self.root), '--',
                                      sys.executable, '-c', 'import os; print(os.getcwd())')
        self.assertEqual(code, 0)
        self.assertEqual(Path(json.loads(text)['stdout'].strip()).resolve(), self.root.resolve())

    def test_watched_requires_command(self):
        with self.assertRaisesRegex(ValueError, 'watched-exec requires a command'):
            self.run_command('watched-exec', '--')


if __name__ == '__main__':
    unittest.main()
