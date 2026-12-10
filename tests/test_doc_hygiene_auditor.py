"""Self-hosting tests for doc hygiene/freshness auditing and auto-discovery."""
import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from agent_coop import cli
from agent_coop.cli_docs_commands import KNOWN_CLI_SUBCOMMANDS
from agent_coop.collaboration_doc_governance import DocGovernanceError
from agent_coop.doc_hygiene_auditor import (
    audit_doc_hygiene_and_freshness,
    validate_doc_governance_policy,
)
from agent_coop.doc_truth_auditor import compute_code_binding_digest
from agent_coop.verification import doc_governance_checks


class DocHygieneAuditorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def write_json(self, rel, value):
        return self.write(rel, json.dumps(value, ensure_ascii=False))

    def base_policy(self):
        return {'schema': 'doc-governance-policy/1', 'package_dir': 'agent_coop'}

    def audit_rc(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return cli.main(['docs', 'audit', '--root', str(self.root)])

    def write_roadmap(self):
        self.write('docs/roadmap.md',
                   '| roadmap_item_id | work_ref | coverage | depends_on | requirement |\n'
                   '| --- | --- | --- | --- | --- |\n'
                   '| item-a | work-cap-a | bounded_component | | Example |\n')

    def baseline_repo(self):
        self.write('agent_coop/__init__.py', '')
        self.write('AGENTS.md', '# 单一事实来源SSOT\n')
        self.write('README.md', ' '.join(f'`{name}`' for name in KNOWN_CLI_SUBCOMMANDS))
        self.write('docs/design.md', '\n'.join('# ' + title for title in (
            '41 角色完全可配置', '53 内核架构六层模块边界', '73 资源与预算',
            '85 工作流推荐协同设计与多方评审', '71 一个项目一个触发权威',
            '78 暂停继续与断续开发', '74 评审和接收', '77 角色握手与交接',
            '72 进程会话和证据分开', '76 状态监控',
            '761 关键受治文档全生命周期管理合同')) + '\n')
        self.write('docs/runtime-adapters.md', '# 根据配置清单与能力推荐\n')
        self.write('docs/diagrams/01.svg', '<svg xmlns="http://www.w3.org/2000/svg"/>')
        self.write('docs/diagrams/06.svg', '<svg xmlns="http://www.w3.org/2000/svg"/>')
        self.write_roadmap()

    def governance_policy(self):
        return {
            'schema': 'doc-governance-policy/1',
            'package_dir': 'agent_coop',
            'bindings_path': 'coordination/code-bindings.json',
            'forbidden_terms_by_path': {'README.md': ['unrelated-external-system']},
            'stale_phrases_by_path': {'docs/diagrams/06.svg': ['merged_to_main: false']},
        }

    def write_bindings(self):
        doc_sha = hashlib.sha256(
            (self.root / 'docs/design.md').read_bytes()).hexdigest()
        manifest = {
            'schema': 'governed-doc-code-bindings/1',
            'documents': [{
                'doc_slot': 'design',
                'path': 'docs/design.md',
                'owner_role': 'owner',
                'doc_sha256': doc_sha,
                'required_headings': [],
                'bound_code_paths': ['agent_coop/__init__.py'],
                'bound_code_digest': compute_code_binding_digest(
                    self.root, ['agent_coop/__init__.py']),
            }],
        }
        self.write_json('coordination/code-bindings.json', manifest)

    def test_detects_unrelated_scope_terms_stale_claims_missing_tokens_and_frontmatter_drift(self):
        self.write('README.md', '# Readme\nunrelated-external-system sync\n')
        self.write('docs/diagrams/06.svg', '<svg/>\nmerged_to_main: false\n')
        self.write('docs/diagrams/01.svg', '<svg/>\n')
        self.write('docs/design.md', '---\nstatus: draft\n---\n# Design\n')
        policy = self.base_policy()
        policy['forbidden_terms_by_path'] = {'README.md': ['unrelated-external-system']}
        policy['stale_phrases_by_path'] = {'docs/diagrams/06.svg': ['merged_to_main: false']}
        policy['required_tokens_by_path'] = {'docs/diagrams/01.svg': ['pool-gate']}
        policy['frontmatter_requirements'] = {'docs/design.md': {'status': 'active'}}
        result = audit_doc_hygiene_and_freshness(self.root, policy)
        self.assertFalse(result['ok'])
        codes = {item['code'] for item in result['violations']}
        self.assertEqual(codes, {
            'unrelated_scope_term_detected', 'stale_status_claim_detected',
            'missing_required_doc_token', 'frontmatter_drift_detected',
        })
        forbidden = next(v for v in result['violations']
                         if v['code'] == 'unrelated_scope_term_detected')
        self.assertEqual(forbidden['path'], 'README.md')
        drift = next(v for v in result['violations']
                     if v['code'] == 'frontmatter_drift_detected')
        self.assertEqual((drift['key'], drift['expected'], drift['actual']),
                         ('status', 'active', 'draft'))
        self.write('README.md', '# Readme\n')
        self.write('docs/diagrams/06.svg', '<svg/>\n')
        self.write('docs/diagrams/01.svg', '<svg/>\npool-gate\n')
        self.write('docs/design.md', '---\nstatus: active\n---\n# Design\n')
        result = audit_doc_hygiene_and_freshness(self.root, policy)
        self.assertTrue(result['ok'], result['violations'])

    def test_detects_live_module_and_cli_count_drift_when_codebase_grows(self):
        self.write('agent_coop/mod_a.py', '')
        self.write('agent_coop/mod_b.py', '')
        self.write('docs/design.md', '# Design\n2 modules\n')
        self.write('docs/diagrams/06.svg', '<svg/>\n14 CLI commands\n')
        policy = self.base_policy()
        policy['live_metric_assertions'] = [
            {'metric': 'python_module_count', 'paths': ['docs/design.md'],
             'pattern': r'(\d+) modules'},
            {'metric': 'cli_subcommand_count', 'paths': ['docs/diagrams/06.svg'],
             'pattern': r'(\d+) CLI commands'},
        ]
        cli_names = [f'cmd-{index}' for index in range(14)]
        result = audit_doc_hygiene_and_freshness(
            self.root, policy, known_cli_subcommands=cli_names)
        self.assertTrue(result['ok'], result['violations'])
        self.write('agent_coop/new_feature.py', '')
        result = audit_doc_hygiene_and_freshness(
            self.root, policy, known_cli_subcommands=cli_names)
        self.assertFalse(result['ok'])
        drifts = [v for v in result['violations']
                  if v['code'] == 'live_metric_drift_detected']
        self.assertEqual(len(drifts), 1)
        self.assertEqual((drifts[0]['metric'], drifts[0]['claimed'],
                          drifts[0]['actual']), ('python_module_count', 2, 3))

    def test_missing_live_metric_claim_and_missing_governed_doc(self):
        self.write('docs/design.md', '# Design\nModule count: 2\n')
        policy = self.base_policy()
        policy['live_metric_assertions'] = [
            {'metric': 'python_module_count', 'paths': ['docs/design.md'],
             'pattern': r'(\d+) modules', 'require_match': True},
        ]
        result = audit_doc_hygiene_and_freshness(self.root, policy)
        self.assertIs(result['ok'], False)
        self.assertIn(
            {'code': 'missing_live_metric_claim', 'path': 'docs/design.md',
             'metric': 'python_module_count'}, result['violations'])

        policy['live_metric_assertions'][0]['paths'] = ['docs/missing.md']
        result = audit_doc_hygiene_and_freshness(self.root, policy)
        self.assertIs(result['ok'], False)
        self.assertIn(
            {'code': 'missing_governed_doc', 'path': 'docs/missing.md'},
            result['violations'])

    def test_verify_and_docs_audit_auto_discover_repo_policy_and_bindings(self):
        self.baseline_repo()
        self.write_json('coordination/doc-governance-policy.json',
                        self.governance_policy())
        self.write_bindings()
        self.assertEqual(self.audit_rc(), 0)
        self.assertEqual(doc_governance_checks(self.root), [])
        self.write('agent_coop/__init__.py', '# changed\n')
        self.assertEqual(self.audit_rc(), 1)
        failures = doc_governance_checks(self.root)
        self.assertTrue(any('stale_doc_for_code_change' in item
                            for item in failures), failures)
        self.write_bindings()
        self.write('README.md', ' '.join(f'`{name}`' for name in KNOWN_CLI_SUBCOMMANDS)
                   + '\nunrelated-external-system\n')
        self.assertEqual(self.audit_rc(), 1)
        failures = doc_governance_checks(self.root)
        self.assertTrue(any('unrelated_scope_term_detected' in item
                            for item in failures), failures)
        self.write('README.md', ' '.join(f'`{name}`' for name in KNOWN_CLI_SUBCOMMANDS))
        self.write_bindings()
        self.assertEqual(self.audit_rc(), 0)
        self.assertEqual(doc_governance_checks(self.root), [])

    def test_rejects_invalid_policy_schema_and_path_traversal(self):
        invalid = [
            {'schema': 'other/1', 'package_dir': 'agent_coop'},
            {'schema': 'doc-governance-policy/1', 'package_dir': 'agent_coop',
             'unknown_key': True},
            {'schema': 'doc-governance-policy/1',
             'forbidden_terms_by_path': {'../outside.md': ['term']}},
            {'schema': 'doc-governance-policy/1', 'package_dir': '../escape'},
            {'schema': 'doc-governance-policy/1',
             'live_metric_assertions': [
                 {'metric': 'python_module_count', 'paths': ['docs/design.md'],
                  'pattern': r'(\d+)(\d+)'}]},
            {'schema': 'doc-governance-policy/1',
             'live_metric_assertions': [
                 {'metric': 'unknown_metric', 'paths': ['docs/design.md'],
                  'pattern': r'(\d+)'}]},
        ]
        for policy in invalid:
            with self.assertRaises(DocGovernanceError):
                validate_doc_governance_policy(policy)


if __name__ == '__main__':
    unittest.main()
