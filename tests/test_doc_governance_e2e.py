"""End-to-end coverage for governed document bindings, catalog, and lifecycle."""

import hashlib
import os
import shutil
import tempfile
import unittest
from pathlib import Path

try:
    from agent_coop.arch_layer_catalog import (
        all_architecture_design_refs, audit_architecture_catalog_and_imports,
        classify_module_name,
    )
    from agent_coop.collaboration_doc_governance import DocGovernanceError
    from agent_coop.doc_truth_auditor import (
        audit_code_doc_bindings, compute_code_binding_digest,
    )
    CORE_ERROR = None
except Exception as exc:
    CORE_ERROR = exc

try:
    from agent_coop.fenced_workspace_commit import FencedEpochCoordinator
    from agent_coop.governed_doc_lifecycle import (
        apply_doc_amendment, propose_doc_amendment,
    )
    WAL_ERROR = None
except Exception as exc:
    WAL_ERROR = exc

DOC_V1 = ('# Design Doc\n\n## Overview\n\nInitial overview text.\n\n'
         '## API\n\nStable API description.\n')
REPLACEMENT_ONE = '## Overview\n\nRevised overview one.\n'
REPLACEMENT_TWO = '## Overview\n\nRevised overview two with detail.\n'
RUNTIME_V1 = 'def run(payload):\n    return payload\n'
RUNTIME_V2 = 'def run(payload):\n    return payload, len(payload)\n'
WAL_SKIP = 'requires an available Win32 NTFS fencing module'


@unittest.skipIf(CORE_ERROR is not None, f'core modules unavailable: {CORE_ERROR}')
class DocGovernanceE2ETest(unittest.TestCase):

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='doc-e2e-'))
        self.root = self.base / 'ws'
        (self.root / 'docs').mkdir(parents=True)
        (self.root / 'agent_coop').mkdir()
        self.journal = self.base / 'journal'
        self.journal.mkdir()
        self.doc = self.root / 'docs' / 'design.md'
        self.code = self.root / 'agent_coop' / 'runtime.py'
        self.doc.write_bytes(DOC_V1.encode('utf-8'))
        self.code.write_bytes(RUNTIME_V1.encode('utf-8'))

    def tearDown(self):
        shutil.rmtree(self.base, ignore_errors=True)

    def _sha(self, path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def _binding(self, doc_sha=None):
        return {'schema': 'governed-doc-code-bindings/1', 'documents': [{
            'doc_slot': 'design', 'path': 'docs/design.md',
            'owner_role': 'doc-owner',
            'doc_sha256': doc_sha or self._sha(self.doc),
            'required_headings': ['## Overview', '## API'],
            'bound_code_paths': ['agent_coop/runtime.py'],
            'bound_code_digest': compute_code_binding_digest(
                self.root, ['agent_coop/runtime.py']),
        }]}

    def _pin(self):
        return {'pin_owner_id': 'pin-owner-1', 'path': 'docs/design.md',
                'sha256': self._sha(self.doc),
                'exit_condition': 'release-approved'}

    def _proposal(self, active_pins=(), replacement=REPLACEMENT_ONE):
        return propose_doc_amendment(
            root=self.root, doc_slot='design', rel_path='docs/design.md',
            owner_role='doc-owner', author_family='family-a',
            rationale='tighten the overview section',
            section_heading='## Overview', section_replacement=replacement,
            bound_code_paths=['agent_coop/runtime.py'],
            required_headings=['## Overview', '## API'],
            active_pins=active_pins)

    def _receipts(self, digest):
        reviews = [{'proposal_digest': digest, 'verdict': 'PASS',
                    'origin_family': f'family-{name}', 'blocking_findings': (),
                    'capability_tier': 'tier_s1'}
                   for name in ('b', 'c', 'd')]
        supers = [{'proposal_digest': digest, 'decision': 'SUPPORT',
                   'origin_family': f'family-{name}', 'blocking_findings': (),
                   'capability_tier': 'tier_s1'}
                  for name in ('e', 'f')]
        return reviews, supers

    def _apply(self, proposal, pins=()):
        reviews, supers = self._receipts(proposal['proposal_digest'])
        return apply_doc_amendment(
            root=self.root, journal_dir=self.journal, proposal=proposal,
            review_receipts=reviews, supervision_receipts=supers,
            active_pins=pins)

    def test_binding_manifest_tracks_code_drift(self):
        manifest = self._binding()
        self.assertTrue(audit_code_doc_bindings(self.root, manifest)['aligned'])
        self.code.write_bytes(RUNTIME_V2.encode('utf-8'))
        drifted = audit_code_doc_bindings(self.root, manifest)
        self.assertFalse(drifted['aligned'])
        self.assertIn('stale_doc_for_code_change',
                      [item['code'] for item in drifted['violations']])
        refreshed = audit_code_doc_bindings(self.root, self._binding())
        self.assertTrue(refreshed['aligned'])

    @unittest.skipIf(WAL_ERROR is not None or os.name != 'nt', WAL_SKIP)
    def test_pinned_amendment_stages_successor_then_writes(self):
        self.code.write_bytes(RUNTIME_V2.encode('utf-8'))
        proposal = self._proposal(active_pins=[self._pin()])
        self.assertEqual(proposal['gate_decision'],
                         'in_place_blocked_stage_successor')
        with self.assertRaises(DocGovernanceError) as caught:
            self._apply(proposal, pins=[self._pin()])
        self.assertEqual(caught.exception.code, 'blocked_by_active_pin')
        applied = self._apply(proposal)
        self.assertEqual(applied['applied_sha256'], self._sha(self.doc))
        self.assertIn('Revised overview one.',
                      self.doc.read_text(encoding='utf-8'))
        audit = audit_code_doc_bindings(
            self.root, self._binding(applied['applied_sha256']))
        self.assertTrue(audit['aligned'])

    @unittest.skipIf(WAL_ERROR is not None or os.name != 'nt', WAL_SKIP)
    def test_two_amendments_reuse_same_wal_journal(self):
        first = self._apply(self._proposal())
        second = self._apply(self._proposal(replacement=REPLACEMENT_TWO))
        self.assertNotEqual(first['applied_sha256'], second['applied_sha256'])
        self.assertEqual(second['applied_sha256'], self._sha(self.doc))
        intents = {first['wal_intent_id'], second['wal_intent_id']}
        self.assertEqual(len(intents), 2)
        text = self.doc.read_text(encoding='utf-8')
        self.assertIn('Revised overview two with detail.', text)

    @unittest.skipIf(WAL_ERROR is not None or os.name != 'nt', WAL_SKIP)
    def test_wal_epochs_advance_across_sequential_writes(self):
        coord = FencedEpochCoordinator(journal_dir=self.journal)
        work_ref = 'doc-amend-design-shared'
        observed = []
        for marker in ('one', 'two'):
            claim = f'claim-{marker}'
            epoch = coord.reserve_next_inactive_epoch(work_ref, claim)
            body = f'# Design Doc\n\n## Overview\n\n{marker}\n'.encode('utf-8')
            result = coord.write_file(
                self.root, self.journal, work_ref=work_ref, claim_id=claim,
                epoch=epoch, rel_path='docs/design.md', content_bytes=body)
            coord.revoke_token(work_ref, qualified_stop_proven=True)
            observed.append((epoch, result['epoch']))
        self.assertEqual([item[0] for item in observed], [1, 2])
        self.assertEqual([item[1] for item in observed], [1, 2])
        self.assertEqual(self.doc.read_bytes(),
                         b'# Design Doc\n\n## Overview\n\ntwo\n')

    def test_architecture_catalog_maps_runtime_layer(self):
        self.assertEqual(classify_module_name('runtime'),
                         '1_runtime_discovery_and_adapters')
        self.assertEqual(classify_module_name('governed_doc_lifecycle'),
                         '6_doc_governance_and_interfaces')
        self.assertTrue(all_architecture_design_refs())
        report = audit_architecture_catalog_and_imports(self.root)
        self.assertEqual(report['total_modules'], 1)
        mapped = [layer['layer_id'] for layer in report['layers']
                  if layer['module_count']]
        self.assertEqual(mapped, ['1_runtime_discovery_and_adapters'])
        self.assertTrue(report['aligned'])
