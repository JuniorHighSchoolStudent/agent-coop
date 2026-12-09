import copy
import os
import tempfile
import types
import unittest
from contextlib import ExitStack
from unittest.mock import patch

from agent_coop import review_prepared_cold_resume as cold
from agent_coop import review_prepared_recovery as owner
from agent_coop import goal_authorization, project_execution, project_execution_read
from agent_coop import project_prestart_evidence, resource_policy, runner, work_dispatch
from agent_coop.authority_guard import ConfigError
from agent_coop.store import canonical_digest


class ColdRecoverySingleCallReuseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.ref = {'path': os.path.join(self.root, 'source.json'), 'sha256': 'a'}
        self.authority_ref = {'path': os.path.join(self.root, 'authority.json'), 'sha256': 'b'}
        self.binding = {'path': os.path.join(self.root, 'code.py'),
                        'sha256': 'c', 'code_sha256': 'd'}
        self.store = types.SimpleNamespace(root=self.root)
        self.state = {'revision': 3, 'config_digest': 'cfg', 'config': {},
                      'steps': [{'name': 'review', 'status': 'running'}],
                      'current_step': 'review'}

    def test_memo_deduplicates_and_returns_defensive_copies(self):
        memo = cold._SingleCallVerificationMemo()
        value = {'nested': [1]}
        with ExitStack() as stack:
            read = stack.enter_context(patch.object(work_dispatch, '_read_json', return_value=value))
            auth = stack.enter_context(patch.object(work_dispatch, '_load_authority', return_value=value))
            source = stack.enter_context(patch.object(work_dispatch, '_load_source_use', return_value=value))
            comp = stack.enter_context(patch.object(project_prestart_evidence, 'validate_composition', return_value=value))
            stack.enter_context(patch.object(resource_policy, 'controller_binding', return_value=self.binding))
            lookups = [lambda: memo.read_json(self.ref),
                       lambda: memo.load_authority(self.authority_ref),
                       lambda: memo.load_source_use(self.ref, self.authority_ref, {}, 'recover_prestart'),
                       lambda: memo.validate_composition(self.store, self.state, self.ref, lambda: None)]
            for lookup in lookups:
                for _ in range(5):
                    result = lookup()
                    self.assertEqual(result, {'nested': [1]})
                    result['nested'].append(2)
            for mock in (read, auth, source, comp):
                self.assertEqual(mock.call_count, 1)
        self.assertEqual(value, {'nested': [1]})

    def _fixture(self, stack):
        predecessor = types.ModuleType('predecessor')
        predecessor._override_binding = lambda: self.binding
        predecessor._begin_binding = lambda: self.binding
        common = {'authority_ref': self.authority_ref, 'source_use_ref': self.ref,
                  'recovery_kind': owner.KIND, 'operation': 'recover_prestart',
                  'previous_recovery_digest': 'auth', 'goal_context': {},
                  'evidence_ref': self.ref}
        auth_ref = {'path': os.path.join(self.root, 'grant-auth.json'), 'sha256': 'g1'}
        consume_ref = {'path': os.path.join(self.root, 'grant-consume.json'), 'sha256': 'g2'}
        first_obs = dict(common, action='authorize', grant_ref=auth_ref)
        second_obs = dict(common, action='consume', grant_ref=consume_ref)
        first = {'work_ref': 'step:review', 'idempotency_key': 'authorize', 'observation': first_obs}
        second = {'work_ref': 'step:review', 'idempotency_key': owner.CONSUME_KEY + 'auth',
                  'observation': second_obs}
        auth_row = {'record_digest': 'auth', 'store_revision': 1, 'request_digest': canonical_digest(first)}
        row = {'record_digest': 'consume', 'store_revision': 2, 'request_digest': canonical_digest(second)}
        self.store._prepared_recovery_binding = owner._Binding(
            self.store, self.root, 'step:review', 'consume', {}, object(), {}, {}, {}, self.ref, predecessor)
        self._patch_fixture(stack, auth_row, row, first, second)
        return row

    def _patch_fixture(self, stack, auth_row, row, first, second):
        def use(target, name, **kwargs):
            return stack.enter_context(patch.object(target, name, **kwargs))
        use(owner, '_request', side_effect=lambda item: first if item is auth_row else second)
        use(owner, '_current_consume', return_value=row)
        use(owner, '_adapter', return_value=None)
        use(owner, '_override_binding', return_value=self.binding)
        use(owner, '_begin_binding', return_value=self.binding)
        use(owner, '_member', return_value=None)
        use(owner, '_recovery', return_value=types.SimpleNamespace(_check_frame=lambda *args: None))
        use(project_execution_read, 'by_digest', return_value=auth_row)
        use(project_execution_read, 'signed_envelope', side_effect=lambda value: value)
        use(resource_policy, 'controller_binding', return_value=self.binding)
        use(runner, 'registered_runtime', return_value=runner)
        use(project_prestart_evidence, 'validate_code_reception', return_value=None)
        use(project_execution, 'require_current_mode', return_value=None)
        use(goal_authorization, 'ever_enforced', return_value=False)
        use(owner.evidence, 'read', return_value={})
        use(owner.evidence, 'entries', return_value={})
        use(work_dispatch, 'read_registered_work', return_value={'pipeline_policy_ref': self.ref})
        use(work_dispatch, '_read_json', return_value={'code_reception_ref': self.ref, 'source_head': 'head'})
        use(work_dispatch, '_load_authority', return_value={'root': self.root, 'receiver_id': 'r'})
        use(work_dispatch, '_load_source_use', return_value={'source_refs': [self.binding]})
        use(project_prestart_evidence, 'validate_composition', return_value=None)

        def grant(ref, authority_ref, source_ref, authority):
            if ref == first['observation']['grant_ref']:
                original, revision = first, 0
            elif ref == second['observation']['grant_ref']:
                original, revision = second, 1
            else:
                raise ConfigError('unexpected_grant')
            preimage = copy.deepcopy(original)
            preimage['observation'].pop('grant_ref')
            return {'expected_config_digest': self.state['config_digest'],
                    'request_preimage': preimage, 'expected_revision': revision}

        use(work_dispatch, '_load_grant', side_effect=grant)

    def test_resume_context_reuses_verification_within_call(self):
        with ExitStack() as stack:
            self._fixture(stack)
            result = owner.resume_context(self.store, self.state, 'step:review',
                                          runner_callable=runner.Runner._run_locked)
            self.assertEqual(result['consume']['record_digest'], 'consume')
            self.assertEqual(work_dispatch._load_authority.call_count, 1)
            self.assertEqual(work_dispatch._load_source_use.call_count, 1)
            self.assertEqual(project_prestart_evidence.validate_composition.call_count, 1)

    def test_resume_context_revalidates_on_next_call(self):
        with ExitStack() as stack:
            self._fixture(stack)
            owner.resume_context(self.store, self.state, 'step:review',
                                 runner_callable=runner.Runner._run_locked)
            work_dispatch._load_authority.side_effect = ConfigError('tampered')
            with self.assertRaisesRegex(ConfigError, 'tampered'):
                owner.resume_context(self.store, self.state, 'step:review',
                                     runner_callable=runner.Runner._run_locked)
            self.assertEqual(work_dispatch._load_authority.call_count, 2)

    def test_controller_binding_stays_in_original_module(self):
        binding = resource_policy.controller_binding(
            owner.PreparedReviewContinuationHandler._prepare_children)
        self.assertTrue(binding['path'].replace('\\', '/').endswith(
            'agent_coop/review_prepared_recovery.py'))


if __name__ == '__main__':
    unittest.main()
