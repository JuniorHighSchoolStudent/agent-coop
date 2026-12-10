"""M 纯值 evaluate_flow 合同测试。

覆盖合同 §7 的 M 项与两票补充条件：严格 schema/键/类型/Ref、全部
跨字段 ValueError、确定性与无入参修改、阈值等号及前后边界、long
tool/auth/blocked、有流无进展、unknown/stale 不误闭合、跨 epoch 先
校验后保留旧标期、重复开闭再开、退出不可复活、blocker 消失未闭合、
排序与建议精确结构、双 policy 不同诊断、budget 独立保留，以及
MPLAN-G1 的 unknown kind 负例。返修补齐：auth 四组合独立于 alive 守卫、
previous 全结构先于摘要、三处 stale fixture 合法化、blockers null 拒绝、
跨 epoch 坏 key 正 policy、恰等阈值边界。测试数字只验证数学边界，不作为
真实运行默认或完成时间预测。
"""

import copy
import unittest

from agent_coop.monitor import evaluate_flow
from agent_coop.store import canonical_digest

WORK = 'work-1'
ATTEMPT = 'attempt-1'
DIGEST = '1' * 64


def _ref(artifact_id, hexchar):
    return {'artifact_id': artifact_id, 'sha256': hexchar * 64}


def _obs(**overrides):
    base = {
        'schema': 'flow-observation/1',
        'observation_id': 'obs-1',
        'work_ref': WORK,
        'attempt_id': ATTEMPT,
        'clock_epoch': 'epoch-1',
        'subject_digest': DIGEST,
        'now_ms': 1000,
        'sampled_ms': 1000,
        'source_refs': [_ref('src', 'a')],
        'process': {'status': 'alive', 'identity_ref': _ref('proc', 'b')},
        'runtime': {'status': 'running', 'started_ms': 0,
                    'last_event_ms': 950, 'activity_deadline_ms': None},
        'progress': {'last_progress_ms': 950,
                     'artifact_refs': [_ref('art', 'c')]},
        'evidence': {'status': 'current', 'checked_ms': 950},
        'blockers': [],
        'resources': {'status': 'available', 'reason': None},
    }
    base.update(overrides)
    return base


def _stale_obs(**overrides):
    # 合法 stale 采样：sampled_ms=100，全部嵌套时间 <= 100。
    base = _obs(sampled_ms=100,
                runtime={'status': 'running', 'started_ms': 0,
                         'last_event_ms': 50, 'activity_deadline_ms': None},
                progress={'last_progress_ms': 50,
                          'artifact_refs': [_ref('art', 'c')]},
                evidence={'status': 'current', 'checked_ms': 50})
    base.update(overrides)
    return base


def _pol(**overrides):
    base = {
        'schema': 'flow-monitor-policy/1',
        'policy_ref': _ref('pol', 'd'),
        'runtime_idle_ms': 100,
        'progress_idle_ms': 100,
        'evidence_max_age_ms': 100,
        'observation_max_age_ms': 100,
    }
    base.update(overrides)
    return base


def _prev(active_reasons=None, clock_epoch='epoch-1', sampled_ms=900,
          policy_ref=None):
    return {
        'clock_epoch': clock_epoch,
        'sampled_ms': sampled_ms,
        'policy_ref': policy_ref or _ref('pol', 'd'),
        'active_reasons': active_reasons or [],
    }


def _reason(kind='runtime_stalled', subject_id=ATTEMPT, work=WORK,
            attempt=ATTEMPT, digest=DIGEST):
    return {
        'key': canonical_digest([work, attempt, digest, kind, subject_id]),
        'kind': kind,
        'subject_id': subject_id,
        'source_refs': [_ref('prev-src', 'e')],
    }


def _kinds(report):
    return [reason['kind'] for reason in report['active_reasons']]


class MonitorTests(unittest.TestCase):

    def test_healthy_no_previous_yields_empty_report(self):
        report = evaluate_flow(_obs(), _pol(), None)
        self.assertEqual(report['schema'], 'flow-monitor-report/1')
        self.assertEqual(report['active_reasons'], [])
        self.assertEqual(report['events'], [])
        self.assertEqual(report['recommendations'], [])
        self.assertEqual(report['unknowns'], [])

    def test_healthy_with_empty_previous_active_reasons(self):
        report = evaluate_flow(_obs(), _pol(), _prev(active_reasons=[]))
        self.assertEqual(report['active_reasons'], [])
        self.assertEqual(report['unknowns'], [])

    def test_deterministic_and_does_not_mutate_inputs(self):
        obs, pol, prev = _obs(), _pol(), _prev()
        before = (copy.deepcopy(obs), copy.deepcopy(pol), copy.deepcopy(prev))
        first = evaluate_flow(obs, pol, prev)
        second = evaluate_flow(copy.deepcopy(obs), copy.deepcopy(pol),
                               copy.deepcopy(prev))
        self.assertEqual(first, second)
        self.assertEqual((obs, pol, prev), before)

    def test_policy_ref_mismatch_raises(self):
        prev = _prev(policy_ref=_ref('other', 'd'))
        with self.assertRaises(ValueError):
            evaluate_flow(_obs(), _pol(), prev)

    def test_same_epoch_sampled_ms_regression_raises(self):
        prev = _prev(sampled_ms=1001)
        with self.assertRaises(ValueError):
            evaluate_flow(_obs(sampled_ms=1000), _pol(), prev)

    def test_previous_old_key_mismatch_raises(self):
        reason = _reason()
        reason['key'] = '0' * 64
        with self.assertRaises(ValueError):
            evaluate_flow(_obs(), _pol(), _prev([reason]))

    def test_previous_ordinary_subject_id_mismatch_raises(self):
        with self.assertRaises(ValueError):
            evaluate_flow(_obs(), _pol(), _prev([_reason(subject_id='other')]))

    def test_bogus_kind_with_self_consistent_key_raises(self):
        # MPLAN-G1：kind 超出枚举且 key 按该 kind 自洽重算仍须 ValueError。
        reason = _reason(kind='bogus_kind', subject_id=ATTEMPT)
        self.assertEqual(
            reason['key'],
            canonical_digest([WORK, ATTEMPT, DIGEST, 'bogus_kind', ATTEMPT]))
        with self.assertRaises(ValueError):
            evaluate_flow(_obs(), _pol(), _prev([reason]))

    def test_cross_epoch_keeps_old_reasons_and_clock(self):
        prev = _prev([_reason('runtime_stalled')], clock_epoch='epoch-0',
                     sampled_ms=500)
        report = evaluate_flow(_obs(), _pol(), prev)
        self.assertEqual(report['clock_epoch'], 'epoch-0')
        self.assertEqual(report['sampled_ms'], 500)
        self.assertEqual(_kinds(report), ['runtime_stalled'])
        self.assertEqual(report['events'], [])
        self.assertEqual(report['recommendations'], [])
        self.assertEqual(report['unknowns'], ['clock_changed'])

    def test_cross_epoch_still_checks_policy_and_key(self):
        bad = _prev([_reason()], clock_epoch='epoch-0',
                    policy_ref=_ref('other', 'd'))
        with self.assertRaises(ValueError):
            evaluate_flow(_obs(), _pol(), bad)

    def test_cross_epoch_bad_key_with_valid_policy_raises(self):
        # 跨 epoch 且 policy 合法但旧 key 重算不一致的独立负例。
        bad = _prev([_reason()], clock_epoch='epoch-0', sampled_ms=500)
        bad['active_reasons'][0]['key'] = '0' * 64
        with self.assertRaises(ValueError):
            evaluate_flow(_obs(), _pol(), bad)

    def test_previous_full_validation_precedes_any_digest(self):
        # M-REPAIR-VALIDATE：首元素合法而后续元素非法，或任何非摘要跨字段
        # 约束失败时，不得发生一次摘要调用。
        import agent_coop.monitor as monitor_mod
        calls = []
        original = monitor_mod.canonical_digest

        def spy(value):
            calls.append(value)
            return original(value)

        monitor_mod.canonical_digest = spy
        try:
            good = _reason('runtime_stalled')
            bad = _reason('runtime_stalled')
            bad['subject_id'] = 3.5
            invalid_previous = (
                _prev([good, bad]),
                _prev([_reason(subject_id='other')]),
                _prev([_reason()], policy_ref=_ref('other', 'd')),
                _prev([_reason()], sampled_ms=1001),
            )
            for prev in invalid_previous:
                with self.assertRaises(ValueError):
                    evaluate_flow(_obs(), _pol(), prev)
            self.assertEqual(calls, [])
        finally:
            monitor_mod.canonical_digest = original

    def test_observation_stale_short_circuits(self):
        obs = _stale_obs(process={'status': 'exited',
                                  'identity_ref': _ref('p', 'b')})
        report = evaluate_flow(obs, _pol(), None)
        self.assertEqual(_kinds(report), ['observation_stale'])
        self.assertEqual(report['unknowns'], ['observation'])
        self.assertEqual(report['events'][0]['transition'], 'opened')

    def test_stale_retains_previous_unresolved(self):
        prev = _prev([_reason('runtime_stalled')], sampled_ms=50)
        report = evaluate_flow(_stale_obs(), _pol(), prev)
        self.assertEqual(set(_kinds(report)),
                         {'observation_stale', 'runtime_stalled'})
        self.assertNotIn('resolved', [e['transition'] for e in report['events']])

    def test_process_exited_produces_reason(self):
        obs = _obs(process={'status': 'exited',
                            'identity_ref': _ref('p', 'b')})
        report = evaluate_flow(obs, _pol(), None)
        self.assertEqual(_kinds(report), ['process_exited'])

    def test_process_exited_latches_against_alive_conflict(self):
        prev = _prev([_reason('process_exited')])
        report = evaluate_flow(_obs(process={'status': 'alive',
                                             'identity_ref': _ref('p', 'b')}),
                               _pol(), prev)
        self.assertIn('process_exited', _kinds(report))
        self.assertIn('process', report['unknowns'])
        self.assertNotIn('runtime_stalled', _kinds(report))

    def test_runtime_stalled_boundary_and_resolution(self):
        obs = _obs(runtime={'status': 'running', 'started_ms': 0,
                            'last_event_ms': 900, 'activity_deadline_ms': None})
        report = evaluate_flow(obs, _pol(), None)
        self.assertIn('runtime_stalled', _kinds(report))
        prev = _prev([_reason('runtime_stalled')], sampled_ms=1000)
        report = evaluate_flow(_obs(), _pol(), prev)
        self.assertNotIn('runtime_stalled', _kinds(report))
        self.assertEqual(report['events'][0]['transition'], 'resolved')

    def test_tool_running_without_deadline_is_unknown(self):
        obs = _obs(runtime={'status': 'tool_running', 'started_ms': 0,
                            'last_event_ms': 900,
                            'activity_deadline_ms': None})
        report = evaluate_flow(obs, _pol(), None)
        self.assertNotIn('runtime_stalled', _kinds(report))
        self.assertIn('runtime', report['unknowns'])

    def test_tool_running_deadline_reached(self):
        obs = _obs(runtime={'status': 'tool_running', 'started_ms': 0,
                            'last_event_ms': 900,
                            'activity_deadline_ms': 1000})
        report = evaluate_flow(obs, _pol(), None)
        self.assertIn('runtime_stalled', _kinds(report))

    def test_auth_required_not_stalled(self):
        obs = _obs(runtime={'status': 'auth_required', 'started_ms': 0,
                            'last_event_ms': 900,
                            'activity_deadline_ms': None})
        report = evaluate_flow(obs, _pol(), None)
        self.assertEqual(_kinds(report), ['auth_required'])

    def test_auth_required_with_unknown_process(self):
        obs = _obs(process={'status': 'unknown', 'identity_ref': None},
                   runtime={'status': 'auth_required', 'started_ms': 0,
                            'last_event_ms': 900,
                            'activity_deadline_ms': None})
        report = evaluate_flow(obs, _pol(), None)
        self.assertEqual(_kinds(report), ['auth_required'])
        self.assertIn('process', report['unknowns'])
        self.assertNotIn('runtime_stalled', _kinds(report))

    def test_auth_required_with_exited_process(self):
        obs = _obs(process={'status': 'exited', 'identity_ref': _ref('p', 'b')},
                   runtime={'status': 'auth_required', 'started_ms': 0,
                            'last_event_ms': 900,
                            'activity_deadline_ms': None})
        report = evaluate_flow(obs, _pol(), None)
        self.assertEqual(set(_kinds(report)), {'process_exited', 'auth_required'})
        self.assertEqual(report['unknowns'], [])
        self.assertNotIn('runtime_stalled', _kinds(report))

    def test_auth_required_after_exit_latch_conflict_alive(self):
        prev = _prev([_reason('process_exited')])
        obs = _obs(process={'status': 'alive', 'identity_ref': _ref('p', 'b')},
                   runtime={'status': 'auth_required', 'started_ms': 0,
                            'last_event_ms': 900,
                            'activity_deadline_ms': None})
        report = evaluate_flow(obs, _pol(), prev)
        self.assertIn('process_exited', _kinds(report))
        self.assertIn('auth_required', _kinds(report))
        self.assertIn('process', report['unknowns'])
        self.assertNotIn('runtime_stalled', _kinds(report))

    def test_progress_stalled_and_unknown_start(self):
        obs = _obs(progress={'last_progress_ms': 900,
                             'artifact_refs': [_ref('art', 'c')]})
        report = evaluate_flow(obs, _pol(), None)
        self.assertIn('progress_stalled', _kinds(report))
        obs = _obs(progress={'last_progress_ms': None, 'artifact_refs': []})
        report = evaluate_flow(obs, _pol(), None)
        self.assertIn('progress', report['unknowns'])

    def test_evidence_stale_and_unknown(self):
        obs = _obs(evidence={'status': 'stale', 'checked_ms': 900})
        self.assertIn('evidence_stale', _kinds(evaluate_flow(obs, _pol(), None)))
        obs = _obs(evidence={'status': 'current', 'checked_ms': 800})
        self.assertIn('evidence_stale', _kinds(evaluate_flow(obs, _pol(), None)))
        obs = _obs(evidence={'status': 'unknown', 'checked_ms': None})
        report = evaluate_flow(obs, _pol(), None)
        self.assertNotIn('evidence_stale', _kinds(report))
        self.assertIn('evidence', report['unknowns'])

    def test_observation_age_exactly_threshold_is_not_stale(self):
        # MR-K4：now_ms - sampled_ms 恰等 observation_max_age_ms 不产生 stale。
        obs = _obs(sampled_ms=900,
                   runtime={'status': 'running', 'started_ms': 0,
                            'last_event_ms': 850, 'activity_deadline_ms': None},
                   progress={'last_progress_ms': 850,
                             'artifact_refs': [_ref('art', 'c')]},
                   evidence={'status': 'current', 'checked_ms': 850})
        report = evaluate_flow(obs, _pol(), None)
        self.assertNotIn('observation_stale', _kinds(report))

    def test_evidence_age_exactly_threshold_is_not_stale(self):
        # MR-K4：now_ms - checked_ms 恰等 evidence_max_age_ms 不产生 stale。
        obs = _obs(evidence={'status': 'current', 'checked_ms': 900})
        report = evaluate_flow(obs, _pol(), None)
        self.assertNotIn('evidence_stale', _kinds(report))

    def test_unknown_dimension_does_not_resolve_previous(self):
        prev = _prev([_reason('evidence_stale')])
        obs = _obs(evidence={'status': 'unknown', 'checked_ms': None})
        report = evaluate_flow(obs, _pol(), prev)
        self.assertIn('evidence_stale', _kinds(report))
        self.assertIn('evidence', report['unknowns'])

    def test_blocked_overdue_and_resolution(self):
        blocker = {'blocker_id': 'blk-1', 'owner_role': 'review_a',
                   'status': 'open', 'due_ms': 900}
        report = evaluate_flow(_obs(blockers=[blocker]), _pol(), None)
        self.assertIn('blocked_overdue', _kinds(report))
        closed = {'blocker_id': 'blk-1', 'owner_role': 'review_a',
                  'status': 'closed', 'due_ms': 900}
        prev = _prev([_reason('blocked_overdue', subject_id='blk-1')])
        report = evaluate_flow(_obs(blockers=[closed]), _pol(), prev)
        self.assertNotIn('blocked_overdue', _kinds(report))

    def test_blocker_disappearance_is_not_closure(self):
        prev = _prev([_reason('blocked_overdue', subject_id='blk-1')])
        report = evaluate_flow(_obs(blockers=[]), _pol(), prev)
        self.assertIn('blocked_overdue', _kinds(report))
        self.assertNotIn('resolved', [e['transition'] for e in report['events']])

    def test_blockers_null_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_flow(_obs(blockers=None), _pol(), None)

    def test_blockers_non_list_rejected(self):
        with self.assertRaises(ValueError):
            evaluate_flow(_obs(blockers='x'), _pol(), None)

    def test_budget_and_capacity_and_unknown(self):
        obs = _obs(resources={'status': 'blocked', 'reason': 'budget'})
        self.assertIn('budget_reached', _kinds(evaluate_flow(obs, _pol(), None)))
        obs = _obs(resources={'status': 'blocked', 'reason': 'capacity'})
        self.assertIn('capacity_wait', _kinds(evaluate_flow(obs, _pol(), None)))
        obs = _obs(resources={'status': 'unknown', 'reason': None})
        report = evaluate_flow(obs, _pol(), None)
        self.assertIn('resources', report['unknowns'])

    def test_budget_independent_of_runtime_stall(self):
        obs = _obs(runtime={'status': 'running', 'started_ms': 0,
                            'last_event_ms': 800, 'activity_deadline_ms': None},
                   resources={'status': 'blocked', 'reason': 'budget'})
        report = evaluate_flow(obs, _pol(), None)
        self.assertIn('runtime_stalled', _kinds(report))
        self.assertIn('budget_reached', _kinds(report))

    def test_two_policies_give_different_diagnosis(self):
        obs = _obs()
        self.assertNotIn('runtime_stalled',
                         _kinds(evaluate_flow(obs, _pol(runtime_idle_ms=100), None)))
        self.assertIn('runtime_stalled',
                      _kinds(evaluate_flow(obs, _pol(runtime_idle_ms=10), None)))

    def test_recommendation_exact_structure_and_no_dispatch(self):
        obs = _obs(runtime={'status': 'running', 'started_ms': 0,
                            'last_event_ms': 800, 'activity_deadline_ms': None})
        report = evaluate_flow(obs, _pol(), None)
        key = canonical_digest([WORK, ATTEMPT, DIGEST, 'runtime_stalled',
                                ATTEMPT])
        self.assertEqual(report['recommendations'], [{
            'action': 'request_proposal',
            'cause_keys': [key],
            'affected_work_refs': [WORK],
        }])

    def test_sorted_outputs(self):
        obs = _obs(runtime={'status': 'running', 'started_ms': 0,
                            'last_event_ms': 800, 'activity_deadline_ms': None},
                   resources={'status': 'blocked', 'reason': 'budget'},
                   process={'status': 'unknown', 'identity_ref': None})
        report = evaluate_flow(obs, _pol(), None)
        keys = [r['key'] for r in report['active_reasons']]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(report['unknowns'], sorted(report['unknowns']))

    def test_repeat_observation_does_not_reopen(self):
        first = evaluate_flow(_stale_obs(), _pol(), None)
        prev = {'clock_epoch': 'epoch-1', 'sampled_ms': first['sampled_ms'],
                'policy_ref': _ref('pol', 'd'),
                'active_reasons': first['active_reasons']}
        report = evaluate_flow(_stale_obs(), _pol(), prev)
        self.assertEqual(report['events'], [])

    def test_open_close_reopen(self):
        stalled = _obs(runtime={'status': 'running', 'started_ms': 0,
                                'last_event_ms': 800,
                                'activity_deadline_ms': None})
        first = evaluate_flow(stalled, _pol(), None)
        self.assertIn('runtime_stalled', _kinds(first))
        prev = {'clock_epoch': 'epoch-1', 'sampled_ms': first['sampled_ms'],
                'policy_ref': _ref('pol', 'd'),
                'active_reasons': first['active_reasons']}
        second = evaluate_flow(_obs(), _pol(), prev)
        self.assertNotIn('runtime_stalled', _kinds(second))
        prev = {'clock_epoch': 'epoch-1', 'sampled_ms': second['sampled_ms'],
                'policy_ref': _ref('pol', 'd'),
                'active_reasons': second['active_reasons']}
        third = evaluate_flow(stalled, _pol(), prev)
        self.assertIn('runtime_stalled', _kinds(third))

    def test_strict_int_rejects_bool_and_float(self):
        for value in (True, False, 1.5, '1000'):
            with self.assertRaises(ValueError):
                evaluate_flow(_obs(now_ms=value), _pol(), None)

    def test_nested_timestamp_exceeding_sampled_raises(self):
        # 非法时间负例：默认嵌套时间 950 > sampled_ms 100 必须 ValueError。
        with self.assertRaises(ValueError):
            evaluate_flow(_obs(sampled_ms=100), _pol(), None)

    def test_unknown_key_rejected(self):
        obs = _obs()
        obs['extra'] = 'x'
        with self.assertRaises(ValueError):
            evaluate_flow(obs, _pol(), None)

    def test_bad_ref_rejected(self):
        obs = _obs()
        obs['source_refs'] = [_ref('src', 'a')]
        obs['source_refs'][0]['sha256'] = 'zz' * 32
        with self.assertRaises(ValueError):
            evaluate_flow(obs, _pol(), None)

    def test_missing_or_bad_policy_rejected(self):
        bad = _pol()
        del bad['runtime_idle_ms']
        with self.assertRaises(ValueError):
            evaluate_flow(_obs(), bad, None)
        with self.assertRaises(ValueError):
            evaluate_flow(_obs(), _pol(runtime_idle_ms=0), None)
        with self.assertRaises(ValueError):
            evaluate_flow(_obs(), _pol(schema='wrong'), None)


if __name__ == '__main__':
    unittest.main()
