"""Legacy exports and owner-module patch contracts for the runtime split."""
import importlib
import unittest
from unittest.mock import Mock, patch

from agent_coop import pipeline_runtime as pipeline_runtime


class LegacyPipelineSplitContracts(unittest.TestCase):
    def test_modules_import_and_share_owner(self):
        helper = importlib.import_module('agent_coop.pipeline_runtime_custody')
        self.assertIs(importlib.import_module('agent_coop.pipeline_runtime'), pipeline_runtime)
        self.assertIs(helper.owner_module, pipeline_runtime)
        self.assertIs(pipeline_runtime.ProductionCustody, helper.ProductionCustody)
        self.assertIs(pipeline_runtime._Custody, helper._Custody)

    def test_all_original_exports_remain(self):
        names = (
            'copy hashlib importlib json Path adapters runtime provenance '
            'validate_policy canonical_digest MODEL VERIFICATION_COMMAND PERMIT_KEYS '
            '_reader _state _document _permit _permit_observation _goal_gate '
            '_file_bytes _strict_json _verification_budget _prompt_bytes _row_digest '
            '_author_terminal _write_exclusive _stop_evidence _review_origin '
            '_build_seal _append_typed _Custody ProductionCustody run_model '
            'run_verification _verify_result read_verification_evidence resume_terminal '
            '_categories_proven _formal_stop'
        ).split()
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(hasattr(pipeline_runtime, name), name)

    def test_owner_run_entry_points_are_patchable(self):
        helper = importlib.import_module('agent_coop.pipeline_runtime_custody')
        store = object()
        for name in ('run_model', 'run_verification'):
            original = getattr(pipeline_runtime, name)
            with self.subTest(name=name):
                with patch.object(pipeline_runtime, name, return_value={'patched': name}) as call:
                    result = getattr(helper.owner_module, name)(
                        store, 'permit', expected_revision=7)
                    self.assertEqual(result, {'patched': name})
                    call.assert_called_once_with(store, 'permit', expected_revision=7)
                self.assertIs(getattr(pipeline_runtime, name), original)

    def test_model_uses_owner_categories(self):
        store = Mock()
        manifest = {'host_interpreter_ref': 'host'}
        with patch.object(pipeline_runtime, '_state', return_value={}), \
                patch.object(pipeline_runtime, '_permit', return_value=(
                    {}, manifest, {'execution_kind': 'model'})), \
                patch.object(pipeline_runtime, '_goal_gate'), \
                patch.object(pipeline_runtime.provenance, 'require_host_runtime'), \
                patch.object(pipeline_runtime, '_categories_proven',
                             side_effect=ValueError('patched_categories')) as call:
            with self.assertRaisesRegex(ValueError, '^patched_categories$'):
                pipeline_runtime.run_model(store, 'permit', expected_revision=7)
            call.assert_called_once_with({'execution_kind': 'model'})

    def test_custody_publish_uses_owner_formal_stop(self):
        custody = pipeline_runtime.ProductionCustody(
            object(), 'permit', manifest={}, work_spec={}, profile={})
        with patch.object(pipeline_runtime, '_formal_stop',
                          side_effect=ValueError('patched_stop')) as call:
            with self.assertRaisesRegex(ValueError, '^patched_stop$'):
                custody._publish('receipt')
            call.assert_called_once_with(custody._store, 'receipt')

    def test_verification_uses_owner_author_terminal(self):
        store = Mock()
        policy = {'verification_checks': [{'check_id': 'check'}]}
        work = {'execution_kind': 'verification_command',
                'verification_check_id': 'check'}
        with patch.object(pipeline_runtime, '_state', return_value={'revision': 7}), \
                patch.object(pipeline_runtime, '_permit', return_value=(
                    {}, {'host_interpreter_ref': 'host'}, work)), \
                patch.object(pipeline_runtime, '_goal_gate'), \
                patch.object(pipeline_runtime.provenance, 'require_host_runtime'), \
                patch.object(pipeline_runtime, '_reader', return_value=Mock(return_value=policy)), \
                patch.object(pipeline_runtime, 'validate_policy', return_value=policy), \
                patch.object(pipeline_runtime, '_author_terminal',
                             side_effect=ValueError('patched_author')) as call:
            with self.assertRaisesRegex(ValueError, '^patched_author$'):
                pipeline_runtime.run_verification(store, 'permit', expected_revision=7)
            call.assert_called_once_with({'revision': 7}, policy)

    def test_evidence_uses_owner_author_terminal(self):
        store = Mock()
        store.read.return_value = {'revision': 7}
        policy = {'verification_checks': []}
        with patch.object(pipeline_runtime, 'validate_policy', return_value=policy), \
                patch.object(pipeline_runtime, '_author_terminal',
                             side_effect=ValueError('patched_author')) as call:
            with self.assertRaisesRegex(ValueError, '^patched_author$'):
                pipeline_runtime.read_verification_evidence(store, [], policy, {})
            call.assert_called_once_with({'revision': 7}, policy)


if __name__ == '__main__':
    unittest.main()
