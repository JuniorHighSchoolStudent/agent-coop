import inspect
import unittest
from unittest import mock

from agent_coop import (resource_policy, runner, runner_registered_exec,
                        work_dispatch)
from agent_coop.authority_guard import ConfigError


class _FakeStore:
    def __init__(self):
        self._state = {'revision': 1, 'steps': [], 'phase': 'idle'}

    def read(self):
        return self._state


def _registration_args(payload):
    parameters = list(inspect.signature(
        work_dispatch.apply_registration).parameters)
    named = {'request', 'registration', 'payload', 'document', 'value'}
    if not named.intersection(parameters):
        return (payload,) if len(parameters) <= 1 else (None, payload)
    return [payload if name in named else None for name in parameters]


class LegacyDispatchRunnerSplitTests(unittest.TestCase):
    def test_dispatch_gate_controller_binding(self):
        gate = work_dispatch.ProjectExecutionGate(
            {'path': 'a', 'sha256': '1' * 64},
            {'path': 'b', 'sha256': '2' * 64})
        binding = resource_policy.controller_binding(gate)
        self.assertTrue(binding['path'].replace('\\', '/').endswith(
            'agent_coop/work_dispatch.py'))

    def test_runner_controller_bindings(self):
        for controller in (runner.Runner._run_locked,
                           runner.ReviewControlHandler(lambda *a: None)):
            with self.subTest(controller=controller):
                binding = resource_policy.controller_binding(controller)
                self.assertTrue(binding['path'].replace('\\', '/').endswith(
                    'agent_coop/runner.py'))

    def test_dispatch_exports(self):
        names = (
            'ProjectExecutionGate', 'REQUEST_SCHEMA', 'SOURCE_USE_SCHEMA',
            '_effect_receipts', '_load_authority', '_load_grant',
            '_load_source_use', '_read_json', '_require_no_execution_effects',
            '_review_descendants', '_verify_proof', 'apply_registration',
            'read_registered_work')
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(hasattr(work_dispatch, name))

    def test_review_subclass_prepare_children_override(self):
        calls = []

        class Subclass(runner.ReviewControlHandler):
            def _prepare_children(self, store, state, registered, children):
                calls.append(list(children))
                return {}

            def _invoke_concurrent(self, plans):
                return {}

        handler = Subclass(lambda *args: None)
        store = _FakeStore()
        handler._store = store
        current = {'current_step': 'review'}
        registered = {
            'work_spec': {'execution_kind': 'review_control',
                          'review_children': []},
            'pipeline_policy_ref': {'path': 'policy.json', 'sha256': '0' * 64}}
        with mock.patch.object(runner, '_registered',
                               return_value=registered) as lookup, \
                mock.patch.object(runner, '_seat_kinds', return_value={}), \
                mock.patch.object(runner, '_accept_after_review') as accept, \
                mock.patch('agent_coop.project_execution_read.read_json_ref',
                           return_value={}), \
                mock.patch(
                    'agent_coop.pipeline_acceptance_contracts.validate_policy',
                    return_value={}):
            summary = handler(current)
        lookup.assert_called_once_with(store, current, 'review')
        self.assertEqual(calls, [[], []])
        accept.assert_called_once()
        self.assertEqual(
            summary['review_control_summary']['parent'], 'step:review')

    def test_registered_exec_invoke_uses_patched_execute(self):
        handler = runner.RegisteredExecutionHandler(lambda *args: None)
        handler._store = _FakeStore()
        spec = {'execution_kind': 'model', 'work_ref': 'step:build'}
        opened = {'permit': 'permit-digest'}
        handler._opened['build'] = (spec, opened)
        expected = {'kind': 'model', 'work_ref': 'step:build',
                    'decision': 'ok', 'execution_receipt_digest': 'digest',
                    'hold': None}
        with mock.patch.object(runner, '_execute',
                               return_value=expected) as execute:
            result = runner_registered_exec.invoke(
                handler, {'current_step': 'build'})
        execute.assert_called_once_with(handler._store, spec, opened)
        self.assertEqual(result, {'project_execution_summary': expected})

    def test_apply_registration_rejects_legacy_authority_scope(self):
        with self.assertRaises(ConfigError) as caught:
            work_dispatch.apply_registration(
                _FakeStore(), {'config': {'authority_scope': 'legacy'}},
                1, {}, lambda *a: None)
        self.assertEqual(caught.exception.code, 'missing_field')

        validated = {'work_ref': 'project:p:execution',
                     'observation': {'operation': 'register'}}
        with mock.patch(
                'agent_coop.project_execution_contracts.validate_registration_request',
                return_value=validated):
            with self.assertRaises(ConfigError) as caught:
                work_dispatch.apply_registration(
                    _FakeStore(), {'config': {'authority_scope': 'legacy'}},
                    1, {}, lambda *a: None)
        self.assertEqual(caught.exception.code,
                         'project_execution_root_unsupported')
        self.assertFalse(issubclass(ConfigError, NotImplementedError))


if __name__ == '__main__':
    unittest.main()
