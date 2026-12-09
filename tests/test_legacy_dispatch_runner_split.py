import unittest

from agent_coop import resource_policy, runner, work_dispatch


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


if __name__ == '__main__':
    unittest.main()
