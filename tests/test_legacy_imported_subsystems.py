import unittest

from agent_coop import current_view, global_config, goal_scope, history_view
from agent_coop import monitor, onboarding_binding, profile_launch, work_item
from agent_coop.authority_guard import ConfigError
from tests.profile_launch_bundle_fixtures import global_config_document


class LegacyImportedSubsystemTests(unittest.TestCase):
    def test_global_config_validation_and_interpreter_rejection(self):
        document = global_config_document()
        global_config.validate_document(document)
        with self.assertRaises(ConfigError):
            global_config.validate_document({})
        result = global_config.match_interpreter(document, {})
        self.assertEqual(result['decision'], 'reject')
        self.assertEqual(result['code'], 'interpreter_launcher_forbidden')
        self.assertNotIn('argv', result)

    def test_profile_launch_rejects_malformed_bundle(self):
        result = profile_launch.validate_admitted_bundle(None)
        self.assertEqual(result['decision'], 'reject')
        self.assertTrue(isinstance(result.get('code'), str) and bool(result['code']))

    def test_onboarding_binding_rejects_invalid_digest_and_reference(self):
        digest = 'a' * 64
        self.assertEqual(onboarding_binding.require_digest(digest), digest)
        for value in ('A' * 64, 'a' * 63, None):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    onboarding_binding.require_digest(value)
        with self.assertRaises(ConfigError):
            onboarding_binding.require_file_ref({'path': 'relative', 'sha256': digest})

    def test_goal_scope_actions_are_closed_and_unique(self):
        self.assertEqual(goal_scope._actions(['claim', 'dispatch']),
                         ['claim', 'dispatch'])
        for actions in (['claim', 'claim'], ['unknown'], None):
            with self.subTest(actions=actions):
                with self.assertRaises(ConfigError):
                    goal_scope._actions(actions)

    def test_monitor_requires_identity_for_known_process(self):
        monitor._validate_process({'status': 'unknown', 'identity_ref': None})
        with self.assertRaises(ValueError):
            monitor._validate_process({'status': 'alive', 'identity_ref': None})
        with self.assertRaises(ValueError):
            monitor._validate_process({'status': 'unknown', 'identity_ref': None,
                                       'extra': True})

    def test_work_item_rejects_incomplete_observations(self):
        for value in ({}, None, {'owner': 'alice'}):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    work_item.validate_observation(value)
        self.assertEqual(work_item._resources(['resource-1']), ['resource-1'])
        with self.assertRaises(ValueError):
            work_item._resources(['resource-1', 'resource-1'])

    def test_history_pagination_and_stale_cursor(self):
        state = {'revision': 3, 'config': {}}
        history = {'items': [{'work_ref': 'one'}, {'work_ref': 'two'}]}
        first = history_view.paginate_history(state, history, page_size=1)
        self.assertEqual(first['items'], [{'work_ref': 'one'}])
        self.assertEqual(first['total_count'], 2)
        second = history_view.paginate_history(
            state, history, cursor=first['next_cursor'], page_size=1)
        self.assertEqual(second['items'], [{'work_ref': 'two'}])
        self.assertIsNone(second['next_cursor'])
        with self.assertRaises(ValueError):
            history_view.paginate_history(
                state, history, cursor={'revision': 2, 'offset': 1})
        with self.assertRaises(ValueError):
            history_view.paginate_history(state, history, page_size=0)

    def test_current_prompt_filters_ticket_and_finding_state(self):
        state = {'revision': 4, 'config_digest': 'd' * 64,
                 'config': {'project_id': 'project'}}
        items = [
            {'work_ref': 'w1', 'finding_id': 'f1', 'closed': False,
             'ticket_id': 't1', 'ticket_status': 'valid', 'freshness': 'current'},
            {'work_ref': 'w1', 'finding_id': 'f2', 'closed': True,
             'ticket_id': 't2', 'ticket_status': 'valid', 'freshness': 'stale'},
        ]
        prompt = current_view.successor_prompt(state, items, 2, 1, 0)
        self.assertEqual(prompt['revision'], 4)
        self.assertEqual(prompt['work_refs'], ['w1'])
        self.assertEqual(prompt['open_finding_ids'], ['f1'])
        self.assertEqual(prompt['valid_ticket_ids'], ['t1'])
        self.assertEqual(prompt['history_count'], 2)


if __name__ == '__main__':
    unittest.main()
