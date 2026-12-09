"""Legacy store split contracts：导入、导出与 patch 目标保持在原模块。"""
import importlib
import unittest
from unittest import mock

MODULES = (
    'agent_coop.store_opinion', 'agent_coop.store_probe',
    'agent_coop.store_terminal', 'agent_coop.store_documents',
    'agent_coop.store_lifecycle',
)
SPLIT_MODULES = (
    'agent_coop.store_opinion_v2', 'agent_coop.store_probe_validation',
    'agent_coop.store_terminal_v2',
)
EXPORTS = {
    'agent_coop.store_opinion': (
        'REQUEST_SCHEMA', 'REQUEST_SCHEMA_V2', '_fields',
        'bind_opinion_from_stored_terminal', 'mutate_managed_transaction'),
    'agent_coop.store_probe': (
        '_load_carriers', '_validate_probe_request', 'read_capability_evidence'),
    'agent_coop.store_terminal': (
        'COLLECTION', 'REQUEST_SCHEMA_V2', '_v2_launch',
        'append_typed_terminal_transaction'),
}
PATCH_TARGETS = {
    'agent_coop.store_opinion': (
        '_bind_inputs', '_bind_seat', '_policy_v2',
        'mutate_managed_transaction'),
    'agent_coop.store_probe': ('_load_carriers',),
    'agent_coop.store_terminal': ('_prepare_v2', '_v2_launch'),
}


class _Store:
    def read(self):
        return {'revision': 1, 'data': {}, 'config': {}}


def _module(name):
    return importlib.import_module(name)


class SplitImportTests(unittest.TestCase):
    def test_modules_import_cleanly(self):
        for name in MODULES + SPLIT_MODULES:
            with self.subTest(module=name):
                self.assertTrue(_module(name))

    def test_exports_present(self):
        for name, symbols in EXPORTS.items():
            module = _module(name)
            for symbol in symbols:
                with self.subTest(module=name, symbol=symbol):
                    self.assertTrue(hasattr(module, symbol))

    def test_patch_targets_present(self):
        for name, targets in PATCH_TARGETS.items():
            module = _module(name)
            for target in targets:
                with self.subTest(module=name, target=target):
                    with mock.patch.object(module, target) as patched:
                        self.assertIs(getattr(module, target), patched)

    def test_helpers_stay_bound(self):
        opinion = _module('agent_coop.store_opinion')
        self.assertTrue(callable(opinion._fields))
        self.assertTrue(callable(opinion._policy_v2))
        probe = _module('agent_coop.store_probe')
        self.assertTrue(callable(probe._load_carriers))
        terminal = _module('agent_coop.store_terminal')
        self.assertTrue(callable(terminal._v2_launch))


class DynamicDispatchTests(unittest.TestCase):
    def test_opinion_bind_uses_patched_inputs(self):
        module = _module('agent_coop.store_opinion')
        with mock.patch.object(module, '_bind_inputs',
                               return_value=(None, 'blocked')):
            result = module.bind_opinion_from_stored_terminal(
                _Store(), {'schema': 'typed-opinion-request/1'},
                expected_revision=1)
        self.assertEqual(result['code'], 'blocked')
        self.assertEqual(result['decision'], 'rejected')

    def test_opinion_bind_uses_patched_seat(self):
        module = _module('agent_coop.store_opinion')
        inputs = {'seal': {}, 'document': {}, 'parsed': {}}
        with mock.patch.object(module, '_bind_inputs',
                               return_value=(inputs, None)):
            with mock.patch.object(module, '_bind_seat',
                                   return_value=(None, 'seat_blocked')):
                result = module.bind_opinion_from_stored_terminal(
                    _Store(), {'schema': 'typed-opinion-request/1'},
                    expected_revision=1)
        self.assertEqual(result['code'], 'seat_blocked')

    def test_terminal_append_uses_patched_prepare(self):
        module = _module('agent_coop.store_terminal')
        with mock.patch.object(module, '_prepare',
                               return_value=(None, 'blocked')):
            result = module.append_typed_terminal_transaction(
                _Store(), {'schema': 'typed-terminal-request/1'},
                expected_revision=1)
        self.assertEqual(result['code'], 'blocked')

    def test_probe_read_uses_patched_loader(self):
        module = _module('agent_coop.store_probe')
        with mock.patch.object(module, '_load_carriers',
                               return_value=([{'row': 1}], [])):
            rows = module.read_capability_evidence({'data': {}})
        self.assertEqual(rows, [{'row': 1}])
