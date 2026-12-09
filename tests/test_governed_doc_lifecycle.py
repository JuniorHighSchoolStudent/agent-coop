import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_coop.collaboration_doc_governance import DocGovernanceError
from agent_coop.governed_doc_lifecycle import (
    APPLIED_SCHEMA, apply_doc_amendment, propose_doc_amendment,
    replace_markdown_section, verify_doc_amendment_quorum,
)


class GovernedDocLifecycleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'workspace'
        self.root.mkdir()
        self.journal = Path(temporary.name) / 'journal'
        self.doc = self.root / 'design.md'
        self.doc.write_bytes(b'# Design\r\n\r\n## Scope\r\nold\r\n\r\n## Next\r\nkeep\r\n')
        self.code = self.root / 'logic.py'
        self.code.write_bytes(b'value = 1\n')

    def proposal(self, **overrides):
        arguments = dict(root=self.root, doc_slot='design', rel_path='design.md',
                         owner_role='maintainer', author_family=' Family-Alpha ',
                         rationale=' Clarify scope ', section_heading='## Scope',
                         section_replacement='## Scope\nnew', required_headings=['next'])
        arguments.update(overrides)
        return propose_doc_amendment(**arguments)

    def receipts(self, proposal):
        digest = proposal['proposal_digest']
        reviews = [dict(proposal_digest=digest, verdict='PASS', origin_family=family,
                        capability_tier='tier_s1')
                   for family in ('family-beta', 'family-gamma', 'family-delta')]
        supervisors = [dict(proposal_digest=digest, decision='SUPPORT', origin_family=family,
                            capability_tier='tier_s1')
                       for family in ('family-epsilon', 'family-zeta')]
        return reviews, supervisors

    def apply(self, proposal, **overrides):
        reviews, supervisors = self.receipts(proposal)
        arguments = dict(root=self.root, journal_dir=self.journal, proposal=proposal,
                         review_receipts=reviews, supervision_receipts=supervisors)
        arguments.update(overrides)
        return apply_doc_amendment(**arguments)

    def assert_code(self, code, function, *args, **kwargs):
        with self.assertRaises(DocGovernanceError) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def pin(self):
        return dict(pin_owner_id='task-a', path='design.md',
                    sha256=hashlib.sha256(self.doc.read_bytes()).hexdigest(),
                    exit_condition='task accepted')

    def test_section_replacement_preserves_neighbors_and_nested_boundary(self):
        source = '# Design\r\nintro\r\n## Scope\r\nold\r\n### Detail\r\nold detail\r\n## Next\r\nkeep\r\n'
        result = replace_markdown_section(source, '## Scope', '## Scope\r\nnew\r\n')
        self.assertEqual(result, '# Design\nintro\n## Scope\nnew\n\n## Next\nkeep\n')

    def test_section_ignores_fenced_headings(self):
        for marker in ('```', '~~~~'):
            with self.subTest(marker=marker):
                source = f'{marker}\n## Scope\n{marker}\n## Scope\nold\n## Next\nkeep\n'
                result = replace_markdown_section(source, '## Scope', '## Scope\nnew')
                self.assertEqual(result, f'{marker}\n## Scope\n{marker}\n## Scope\nnew\n\n## Next\nkeep\n')
        source = '## Scope\n```\n# Fake boundary\n```\nold\n## Next\nkeep\n'
        self.assertEqual(replace_markdown_section(source, '## Scope', '## Scope\nnew'),
                         '## Scope\nnew\n\n## Next\nkeep\n')

    def test_section_rejects_missing_duplicate_and_invalid(self):
        cases = [('section_not_found', '# Other\n', '## Scope'),
                 ('ambiguous_section_heading', '## Scope\na\n## Scope\nb\n', '## Scope'),
                 ('invalid_section_heading', '# Design\n', 'Design')]
        for code, source, heading in cases:
            with self.subTest(code=code):
                self.assert_code(code, replace_markdown_section, source, heading, 'new')

    def test_pin_blocks_apply_but_allows_staging(self):
        pin = self.pin()
        original = self.doc.read_bytes()
        proposal = self.proposal(active_pins=[pin])
        self.assertEqual(proposal['gate_decision'], 'in_place_blocked_stage_successor')
        self.assertEqual(proposal['blocking_pins'], [pin])
        self.assert_code('blocked_by_active_pin', self.apply, proposal, active_pins=[pin])
        self.assertEqual(self.doc.read_bytes(), original)
        self.assertFalse(self.journal.exists())

    @unittest.skipUnless(os.name == 'nt', 'Native fenced writes require this platform')
    def test_pin_clear_commits_through_real_journal(self):
        pin = self.pin()
        proposal = self.proposal(active_pins=[pin], bound_code_paths=['logic.py'])
        self.assert_code('blocked_by_active_pin', self.apply, proposal, active_pins=[pin])
        result = self.apply(proposal)
        expected = b'# Design\r\n\r\n## Scope\r\nnew\r\n\r\n## Next\r\nkeep\r\n'
        self.assertEqual(self.doc.read_bytes(), expected)
        self.assertEqual(result['schema'], APPLIED_SCHEMA)
        self.assertEqual(result['applied_sha256'], hashlib.sha256(expected).hexdigest())
        intents = json.loads((self.journal / 'intents.json').read_text(encoding='utf-8'))
        intent = intents[result['wal_intent_id']]
        self.assertEqual(intent['status'], 'committed')
        self.assertEqual(intent['epoch'], result['wal_epoch'])
        self.assertEqual(intent['target_sha256'], result['applied_sha256'])
        body = {key: value for key, value in result.items() if key != 'applied_digest'}
        encoded = json.dumps(body, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        self.assertEqual(result['applied_digest'], hashlib.sha256(encoded.encode()).hexdigest())

    def test_quorum_requires_independent_distinct_families(self):
        proposal = self.proposal()
        reviews, supervisors = self.receipts(proposal)
        variants = [(reviews[:2], supervisors), (reviews, supervisors[:1]),
                    ([dict(reviews[0], origin_family=' FAMILY-ALPHA ')] + reviews[1:], supervisors),
                    (reviews, [dict(supervisors[0], origin_family='family-beta'), supervisors[1]]),
                    (reviews, [dict(supervisors[0], origin_family='family-alpha'), supervisors[1]]),
                    ([reviews[0], reviews[0], reviews[1]], supervisors)]
        for review_group, supervisor_group in variants:
            with self.subTest(reviews=review_group, supervisors=supervisor_group):
                self.assert_code('quorum_not_satisfied', verify_doc_amendment_quorum,
                                 proposal, review_receipts=review_group,
                                 supervision_receipts=supervisor_group)
        quorum = verify_doc_amendment_quorum(proposal, review_receipts=reviews,
                                             supervision_receipts=supervisors)
        self.assertEqual(quorum['author_family'], 'family-alpha')
        self.assertEqual(len(quorum['reviewer_families']), 3)

    def test_receipts_fail_closed(self):
        proposal = self.proposal()
        for changes in ({'verdict': 'FAIL'}, {'proposal_digest': 'wrong'},
                        {'blocking_findings': ['unresolved']}, {'origin_family': 'unknown'}):
            reviews, supervisors = self.receipts(proposal)
            reviews[0].update(changes)
            self.assert_code('quorum_not_satisfied', verify_doc_amendment_quorum,
                             proposal, review_receipts=reviews, supervision_receipts=supervisors)
        for changes in ({'decision': 'REJECT'}, {'proposal_digest': 'wrong'},
                        {'blocking_findings': ['unresolved']}, {'origin_family': ''}):
            reviews, supervisors = self.receipts(proposal)
            supervisors[0].update(changes)
            self.assert_code('quorum_not_satisfied', verify_doc_amendment_quorum,
                             proposal, review_receipts=reviews, supervision_receipts=supervisors)
        reviews, supervisors = self.receipts(proposal)
        del reviews[0]['capability_tier']
        self.assert_code('quorum_not_satisfied', verify_doc_amendment_quorum, proposal,
                         review_receipts=reviews, supervision_receipts=supervisors)
        reviews, supervisors = self.receipts(proposal)
        reviews[0]['tier'] = 'tier_s2'
        self.assert_code('quorum_not_satisfied', verify_doc_amendment_quorum, proposal,
                         review_receipts=reviews, supervision_receipts=supervisors)

    def test_base_and_bound_code_drift_prevent_writes(self):
        proposal = self.proposal(bound_code_paths=['logic.py'])
        original = self.doc.read_bytes()
        self.doc.write_bytes(original + b'concurrent edit\r\n')
        self.assert_code('base_doc_drift_detected', self.apply, proposal)
        self.doc.write_bytes(original)
        self.code.write_bytes(b'value = 2\n')
        self.assert_code('bound_code_drift_detected', self.apply, proposal)
        self.assertEqual(self.doc.read_bytes(), original)
        self.assertFalse(self.journal.exists())

    def test_root_relative_pin_reader_checks_unrelated_drift(self):
        pin = dict(pin_owner_id='task-b', path='logic.py', exit_condition='accepted',
                   sha256=hashlib.sha256(self.code.read_bytes()).hexdigest())
        proposal = self.proposal(active_pins=[pin])
        self.code.write_bytes(b'value = 3\n')
        self.assert_code('active_pin_drift_detected', self.apply, proposal, active_pins=[pin])
        self.assert_code('active_pin_drift_detected', self.proposal, active_pins=[pin])

    def test_full_content_required_headings_and_payload_validation(self):
        proposal = self.proposal(new_content='# Design\n## New Scope', section_heading=None,
                                 section_replacement=None, required_headings=['new-scope'])
        self.assertEqual(proposal['target_content_lf'], '# Design\n## New Scope\n')
        self.assert_code('missing_required_heading', self.proposal, required_headings=['absent'])
        self.assert_code('invalid_amendment_payload', self.proposal, new_content='conflict')
        self.assert_code('invalid_author_family', self.proposal, author_family='unknown')
        self.assert_code('invalid_file_ref', self.proposal, rel_path='../outside.md')
        self.assert_code('missing_bound_code_path', self.proposal, bound_code_paths=['absent.py'])

    def test_tampered_proposal_is_rejected_before_disk_access(self):
        proposal = self.proposal()
        proposal['rationale'] = 'changed after review'
        with patch('agent_coop.governed_doc_lifecycle.FencedEpochCoordinator') as coordinator:
            self.assert_code('invalid_amendment_proposal', self.apply, proposal)
            coordinator.assert_not_called()


if __name__ == '__main__':
    unittest.main()
