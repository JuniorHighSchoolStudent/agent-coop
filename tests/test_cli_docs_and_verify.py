"""Exercise documentation commands using a self-contained repository."""
import argparse
import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from agent_coop import cli
from agent_coop.cli_docs_commands import KNOWN_CLI_SUBCOMMANDS
from agent_coop.collaboration_status_projector import render_markdown_status_projection


class DocsCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / 'agent_coop').mkdir()
        (self.root / 'docs' / 'diagrams').mkdir(parents=True)
        self.write('agent_coop/__init__.py', '')
        self.write('AGENTS.md', '# 单一事实来源SSOT\n')
        self.write('docs/design.md', '\n'.join('# ' + title for title in (
            '41 角色完全可配置', '53 内核架构六层模块边界', '73 资源与预算',
            '85 工作流推荐协同设计与多方评审', '71 一个项目一个触发权威',
            '78 暂停继续与断续开发', '74 评审和接收', '77 角色握手与交接',
            '72 进程会话和证据分开', '76 状态监控',
            '761 关键受治文档全生命周期管理合同',
        )) + '\n')
        self.write('docs/runtime-adapters.md', '# 根据配置清单与能力推荐\n')
        self.write('docs/diagrams/01.svg', '<svg xmlns="http://www.w3.org/2000/svg"/>')
        self.write('README.md', ' '.join(f'`{name}`' for name in KNOWN_CLI_SUBCOMMANDS))
        self.write_roadmap()

    def write(self, rel, text):
        path = self.root / rel
        path.write_text(text, encoding='utf-8')
        return path

    def write_json(self, rel, value):
        return self.write(rel, json.dumps(value, ensure_ascii=False))

    def invoke(self, *args):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            result = cli.main(['docs', *map(str, args)])
        return result, output.getvalue()

    def write_roadmap(self):
        self.write('docs/roadmap.md',
                   '| roadmap_item_id | work_ref | coverage | depends_on | requirement |\n'
                   '| --- | --- | --- | --- | --- |\n'
                   '| item-a | work-cap-a | bounded_component | | Example |\n')

    def _apply_args(self, proposal, reviews, supervision):
        return ('apply', '--root', self.root, '--journal-dir', self.root / 'journal',
                '--proposal', proposal, '--reviews', reviews,
                '--supervisions', supervision)

    def test_known_cli_subcommands_matches_live_parser_choices(self):
        root = cli.parser()
        actions = [action for action in root._actions
                   if isinstance(action, argparse._SubParsersAction)]
        self.assertEqual(len(actions), 1)
        live_commands = set(actions[0].choices)
        self.assertTrue(live_commands)
        self.assertEqual(set(KNOWN_CLI_SUBCOMMANDS), live_commands)

    def test_audit_checks_coverage_and_table(self):
        self.write('README.md', ' '.join(f'`{name}`' for name in KNOWN_CLI_SUBCOMMANDS[:-1]))
        result, _ = self.invoke('audit', '--root', self.root)
        self.assertEqual(result, 1)
        self.write('README.md', ' '.join(f'`{name}`' for name in KNOWN_CLI_SUBCOMMANDS))
        self.write('docs/roadmap.md', '# Roadmap\n')
        result, _ = self.invoke('audit', '--root', self.root)
        self.assertEqual(result, 1)
        self.write_roadmap()
        result, _ = self.invoke('audit', '--root', self.root)
        self.assertEqual(result, 0)

    def _propose_cli_doc(self):
        self.write('docs/managed.md', '# Managed\nOld\n')
        spec = {'doc_slot': 'design', 'rel_path': 'docs/managed.md',
                'owner_role': 'owner', 'author_family': 'family-alpha',
                'rationale': 'Update content', 'new_content': '# Managed\nNew\n'}
        spec_path = self.write_json('spec.json', spec)
        proposal_path = self.root / 'proposal.json'
        result, output = self.invoke('propose', '--root', self.root, '--spec', spec_path,
                                     '--output', proposal_path)
        self.assertEqual(result, 0, output)
        return proposal_path, json.loads(proposal_path.read_text(encoding='utf-8'))['proposal_digest']

    def _receipt_files(self, digest, supervision_tier='tier_s1', omit_tier=False):
        reviews = [{'proposal_digest': digest, 'origin_family': family, 'verdict': 'PASS',
                    'capability_tier': 'tier_s1'}
                   for family in ('family-beta', 'family-gamma', 'family-delta')]
        supervision = [{'proposal_digest': digest, 'origin_family': family,
                        'decision': 'SUPPORT', 'capability_tier': supervision_tier}
                       for family in ('family-epsilon', 'family-zeta')]
        if omit_tier:
            for receipt in reviews + supervision:
                receipt.pop('capability_tier')
        return self.write_json('reviews.json', reviews), self.write_json('supervision.json', supervision)

    def test_propose_and_apply(self):
        proposal_path, digest = self._propose_cli_doc()
        reviews_path, supervision_path = self._receipt_files(digest)
        result, output = self.invoke(*self._apply_args(proposal_path, reviews_path, supervision_path))
        self.assertEqual(result, 0, output)
        self.assertIn('wal_intent_id', json.loads(output))
        self.assertEqual((self.root / 'docs/managed.md').read_text(encoding='utf-8'),
                         '# Managed\nNew\n')

    def test_apply_rejects_active_pin(self):
        proposal_path, digest = self._propose_cli_doc()
        target = self.root / 'docs/managed.md'
        reviews_path, supervision_path = self._receipt_files(digest)
        pins_path = self.write_json('pins.json', [{'pin_owner_id': 'pin-1', 'path': 'docs/managed.md',
            'sha256': hashlib.sha256(target.read_bytes()).hexdigest(), 'exit_condition': 'release pin-1'}])
        result, output = self.invoke(*self._apply_args(proposal_path, reviews_path, supervision_path),
                                     '--active-pins', pins_path)
        self.assertEqual(result, 1, output)
        self.assertEqual(json.loads(output)['code'], 'blocked_by_active_pin')
        self.assertEqual(target.read_text(encoding='utf-8'), '# Managed\nOld\n')

    def test_apply_rejects_untiered_receipt_and_enforces_rank_flags(self):
        proposal_path, digest = self._propose_cli_doc()
        reviews_path, supervision_path = self._receipt_files(digest, omit_tier=True)
        result, output = self.invoke(*self._apply_args(proposal_path, reviews_path, supervision_path))
        self.assertEqual(result, 1, output)
        self.assertEqual(json.loads(output)['code'], 'quorum_not_satisfied')
        reviews_path, supervision_path = self._receipt_files(digest, supervision_tier='tier_s')
        args = self._apply_args(proposal_path, reviews_path, supervision_path)
        result, output = self.invoke(*args, '--min-supervision-tier-rank', '3')
        self.assertEqual(result, 1, output)
        self.assertEqual(json.loads(output)['code'], 'quorum_not_satisfied')
        reviews_path, supervision_path = self._receipt_files(digest, supervision_tier='tier_s1')
        result, output = self.invoke(*self._apply_args(proposal_path, reviews_path, supervision_path),
                                     '--min-supervision-tier-rank', '3')
        self.assertEqual(result, 0, output)

    def test_sync_uses_roadmap_and_writes_projection(self):
        capability = {'roadmap_item_id': 'item-a', 'capability_id': 'cap-a',
                      'arch_layer': '1. Layer', 'work_ref': 'work-cap-a',
                      'component_modules': ['agent_coop/cli.py'],
                      'design_refs': ['docs/design.md#overview'],
                      'coverage': 'bounded_component', 'maturity_stage': 'dogfood_verified',
                      'merged_to_main': False, 'released': False,
                      'collaboration_proof': {'author_families': ['family-a'],
                          'reviewer_families': ['family-b', 'family-c', 'family-d'],
                          'supervisor_families': ['family-e', 'family-f'],
                          'backend_pools': ['pool-a', 'pool-b'],
                          'coordinator_code_bytes': 0, 'coordinator_votes': 0}}
        template = {'project_id': 'project-a', 'capabilities': [capability],
                    'doc_slots': {'design': {'path': 'docs/design.md', 'owner_role': 'owner'}}}
        template_path = self.write_json('template.json', template)
        json_path, md_path = self.root / 'status.json', self.root / 'status.md'
        result, output = self.invoke('sync-status', '--root', self.root, '--template', template_path,
                                     '--output-json', json_path, '--output-md', md_path)
        self.assertEqual(result, 0, output)
        projection = json.loads(json_path.read_text(encoding='utf-8'))
        self.assertEqual(md_path.read_text(encoding='utf-8'),
                         render_markdown_status_projection(projection))


if __name__ == '__main__':
    unittest.main()
