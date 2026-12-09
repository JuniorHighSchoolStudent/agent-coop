"""Regression tests for the legacy execution contract import surface."""
import copy
import unittest
from unittest import mock
from agent_coop import project_execution_contracts as contracts
from agent_coop import project_pin
from agent_coop.authority_guard import ConfigError
from agent_coop.resource_policy import controller_binding


class LegacyExecutionSplitContractsTests(unittest.TestCase):
    def assert_invalid(self, function, value, code='type_invalid'):
        with self.assertRaises(ConfigError) as caught:
            function(value)
        self.assertIn(code, str(caught.exception))

    def test_text(self):
        self.assertEqual(contracts._text('hello'), 'hello')
        self.assertEqual(contracts._text('ab', 2), 'ab')
        for value in ('', 'a\nb', 'a\rb', '\ud800', None, 1, 'x' * 513):
            with self.subTest(value=repr(value)):
                self.assert_invalid(contracts._text, value)

    def test_digest(self):
        digest = 'a' * 64
        self.assertEqual(contracts._digest(digest), digest)
        for value in ('0' * 64, 'A' * 64, 'g' * 64, 'a' * 63, None, 1):
            with self.subTest(value=value):
                self.assert_invalid(contracts._digest, value)

    def test_revision(self):
        for value in (0, 1, 10 ** 30):
            self.assertEqual(contracts._revision(value), value)
        for value in (True, False, -1, 1.0, '1', None):
            with self.subTest(value=value):
                self.assert_invalid(contracts._revision, value)

    def test_mapping(self):
        value = {'a': 1}
        keys = frozenset({'a'})
        self.assertIs(contracts._mapping(value, keys), value)
        cases = [({}, 'missing_field'), ({'a': 1, 'b': 2}, 'unknown_field'),
                 ({'b': 2}, 'missing_field'), ([], 'type_invalid')]
        for value, code in cases:
            with self.subTest(value=value):
                self.assert_invalid(lambda item: contracts._mapping(item, keys), value, code)

    def manifest(self, kind='model'):
        ref = {'path': 'artifact', 'sha256': 'a' * 64}
        names = contracts.VERIFICATION_ARTIFACTS if kind == 'verification_command' else contracts.MODEL_ARTIFACTS
        return {'schema': contracts.LAUNCH_MANIFEST_SCHEMA, 'execution_kind': kind,
                'resolved_work_spec_ref': dict(ref), 'session_id': 'session',
                'prompt_ref': dict(ref), 'input_bundle_ref': dict(ref),
                'argv': ['python', 'line1\r\nline2', '\u4e2d' * 5000],
                'environment_spec_ref': dict(ref), 'environment_digest': 'b' * 64,
                'cwd': '.', 'log_dir': 'logs',
                'resolved_profile_digest': None if kind == 'verification_command' else 'c' * 64,
                'artifact_refs': {name: dict(ref) for name in names},
                'host_interpreter_ref': dict(ref),
                'pre_head_identity': {'commit': 'd' * 40, 'tree': 'e' * 64},
                'verification_check_id': 'check' if kind == 'verification_command' else None}

    def test_manifest_preserves_argv_and_copies(self):
        for kind in ('model', 'review_control', 'verification_command'):
            with self.subTest(kind=kind):
                value = self.manifest(kind)
                before = copy.deepcopy(value)
                result = contracts.validate_launch_manifest(value)
                self.assertEqual(result, before)
                self.assertEqual(value, before)
                result['argv'].append('extra')
                result['artifact_refs']['executable']['path'] = 'changed'
                self.assertEqual(value, before)

    def test_manifest_rejects_bad_values(self):
        cases = [('schema', 'unknown'), ('argv', []), ('argv', ['']),
                 ('argv', ['bad\x00arg']), ('argv', ['\ud800']),
                 ('argv', [1]), ('artifact_refs', {}),
                 ('resolved_profile_digest', None), ('verification_check_id', 'check')]
        for key, replacement in cases:
            with self.subTest(key=key, replacement=repr(replacement)):
                value = self.manifest()
                value[key] = replacement
                with self.assertRaises(ConfigError):
                    contracts.validate_launch_manifest(value)
        value = self.manifest()
        del value['cwd']
        self.assert_invalid(contracts.validate_launch_manifest, value, 'missing_field')
        value = self.manifest()
        value['extra'] = None
        self.assert_invalid(contracts.validate_launch_manifest, value, 'unknown_field')
        value = self.manifest('verification_command')
        value['resolved_profile_digest'] = 'a' * 64
        self.assert_invalid(contracts.validate_launch_manifest, value)

    def test_helpers_resolve_legacy_owner_dynamically(self):
        value = self.manifest()
        with mock.patch.object(contracts, '_argv_text', wraps=contracts._argv_text) as patched:
            contracts.validate_launch_manifest(value)
        self.assertEqual(patched.call_count, len(value['argv']))
        ref = {'path': 'file', 'sha256': 'a' * 64}
        with mock.patch.object(contracts, '_text', return_value='patched'):
            self.assertEqual(contracts._ref(ref)['path'], 'patched')

    def test_project_pin_controller_binding(self):
        binding = controller_binding(project_pin.record_original_probe)
        self.assertTrue(binding['path'].replace('\\', '/').endswith('agent_coop/project_pin.py'))


if __name__ == '__main__':
    unittest.main()
