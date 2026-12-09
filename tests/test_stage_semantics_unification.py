"""统一 stage 语义：Hold-blocked writer 判定、closing 阻断与 all_terminal。"""
import unittest

from agent_coop import dispatch_block, stage_state, store_begin
from agent_coop.store import canonical_digest

SHA = 'a' * 64


def run_state(phase, steps, claims=None, revision=5, current_step=None):
    return {
        'revision': revision,
        'phase': phase,
        'current_step': current_step,
        'steps': list(steps),
        'data': {'claims': list(claims or [])},
    }


def held_claim(work_ref='step:review', revision=2):
    claim = {
        'schema': 'claim/1',
        'claim_id': 'claim-review',
        'idempotency_key': 'claim:review',
        'request_digest': SHA,
        'work_ref': work_ref,
        'epoch': 1,
        'start_intent': 'not_started',
        'occupancy': 'held',
        'store_revision': revision,
    }
    claim['record_digest'] = canonical_digest(claim)
    return claim


def _identity(state):
    return state


class _PhaseStore:
    """最小 store 替身：read()/_mutate 暴露可过 preflight 的既有 phase。"""

    def __init__(self, phase):
        self._state = {
            'schema': 'store/1',
            'revision': 9,
            'config_digest': canonical_digest({}),
            'config': {},
            'phase': phase,
            'paused': False,
            'current_step': None,
            'steps': [{'name': 's1', 'status': 'pending'}],
            'data': {},
            'work_facts': [],
            'history_index': [],
            'lifecycle_receipts': [],
        }

    def read(self):
        return dict(self._state)

    def _mutate(self, fn):
        return fn(self.read())

    def apply(self, mutate):
        return self._mutate(mutate)

    def reclaim_begin(self, *args, **kwargs):
        return self._mutate(_identity)


class StageSemanticsUnificationTests(unittest.TestCase):
    def test_hold_blocked_empty_claims_is_unbound(self):
        state = run_state(
            'blocked', [{'status': 'done'}, {'status': 'running'}])
        self.assertEqual(dispatch_block.writer_verdict(state), 'unbound')
        self.assertEqual(dispatch_block.dispatch_blocks(state), ['blocked'])

    def test_hold_blocked_held_claim_fails_closed(self):
        state = run_state(
            'blocked', [{'status': 'running'}], claims=[held_claim()])
        self.assertEqual(dispatch_block.writer_verdict(state), 'unknown')
        self.assertIn('unknown_writer', dispatch_block.dispatch_blocks(state))

    def test_running_phase_empty_claims_is_unknown(self):
        state = run_state('running', [{'status': 'running'}])
        self.assertEqual(dispatch_block.writer_verdict(state), 'unknown')

    def test_closing_block_and_all_terminal(self):
        state = run_state('closing', [{'status': 'done'}])
        self.assertIn('closing', dispatch_block.dispatch_blocks(state))
        self.assertGreaterEqual(
            dispatch_block.blocker_count([], ['closing']), 1)
        self.assertTrue(stage_state.all_terminal(
            [{'status': 'done'}, {'status': 'superseded'},
             {'status': 'withdrawn'}]))
        self.assertFalse(stage_state.all_terminal(
            [{'status': 'done'}, {'status': 'pending'}]))
        self.assertFalse(stage_state.all_terminal(
            [{'status': 'done'}, {'status': 'failed'}]))

    def test_invalid_state_and_store_begin_closing_rejected(self):
        self.assertEqual(
            dispatch_block.dispatch_blocks(None),
            ['unknown_writer', 'reconciliation_required'])
        self.assertIn(
            'reconciliation_required',
            dispatch_block.dispatch_blocks({'steps': [], 'phase': None}))
        with self.assertRaises(ValueError) as caught:
            store_begin.begin(_PhaseStore('closing'), 'step:review')
        self.assertEqual(
            str(caught.exception), 'cannot begin from phase closing')
        with self.assertRaises(ValueError):
            store_begin.begin(_PhaseStore('blocked'), 'step:review')


if __name__ == '__main__':
    unittest.main()
