import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import agent_coop.fenced_workspace_commit as fencing
from agent_coop.fenced_workspace_commit import FencedEpochCoordinator
from agent_coop.recovery_wal_journal import is_interrupted_tx_overlay


def _boom(stage, idx=0):
    raise RuntimeError('boom')


def _absent_intent(wt, intent_id, journal_seq, rel_path, backup_file):
    return {
        'intent_id': intent_id,
        'worktree_key': fencing._wt_key(wt),
        'work_ref': 'w',
        'claim_id': 'c1',
        'epoch': 1,
        'journal_seq': journal_seq,
        'rel_path': rel_path,
        'pre_sha256': None,
        'target_sha256': hashlib.sha256(b'never').hexdigest(),
        'backup_file': backup_file,
        'status': 'prepared',
    }


_KILL_CHILD_CODE = '''
import os, sys
import agent_coop.fenced_workspace_commit as fencing
wt_str, jdir_str, stop_stage, stop_idx_str = sys.argv[1:5]
fencing.reconcile_write_intents(wt_str, jdir_str, committed_epochs_by_claim={},
    _apply_fault_hook=lambda st, ix: os._exit(9) if (st, ix) == (stop_stage, int(stop_idx_str)) else None)
'''


class FencedTargetTransactionTest(unittest.TestCase):
    def _sandbox(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        wt = Path(tmp.name) / 'wt'
        jdir = Path(tmp.name) / 'journal'
        wt.mkdir()
        jdir.mkdir()
        return wt, jdir

    def _append_intents(self, jdir, *extra):
        path = jdir / 'intents.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        for item in extra:
            data[item['intent_id']] = item
        path.write_text(json.dumps(data, sort_keys=True), encoding='utf-8')
        return path.read_bytes()

    def _make_mid_check_hook(self, wt, blocked):
        def hook(stage, idx):
            if (stage, idx) != ('after_target_step', 0):
                return
            probes = (
                ('earlier_locked', lambda: (wt / 'first.txt').write_bytes(b'clobber')),
                ('absent_reserved', lambda: (wt / 'absent.txt').write_bytes(b'create')),
                ('ancestor_reserved', lambda: (wt / 'missing_dir').mkdir()),
            )
            for label, probe in probes:
                try:
                    probe()
                except OSError:
                    blocked.append(label)
        return hook

    def _setup_three_unconfirmed_intents(self):
        wt, jdir = self._sandbox()
        specs = (
            ('i-1-w0', 'w0.txt', 1, b'ORIG_ZERO_PAYLOAD_123456', b'PREP_ZERO_CONTENT_ABCDEF'),
            ('i-2-d1', 'd1.txt', 2, None, b'PREP_DEL_1'),
            ('i-3-w2', 'w2.txt', 3, b'ORIG_TWO_PAYLOAD_7890', b'PREP_TWO_CONTENT_WXYZ'),
        )
        intents = {}
        for iid, name, seq, orig, target in specs:
            backup = iid + '.backup'
            if orig is not None:
                (jdir / backup).write_bytes(orig)
            (wt / name).write_bytes(target)
            intents[iid] = {
                'intent_id': iid, 'worktree_key': fencing._wt_key(wt), 'work_ref': 'w',
                'claim_id': 'c1', 'epoch': 1, 'journal_seq': seq, 'rel_path': name,
                'pre_sha256': None if orig is None else hashlib.sha256(orig).hexdigest(),
                'target_sha256': hashlib.sha256(target).hexdigest(),
                'backup_file': backup, 'status': 'prepared',
            }
        path = jdir / 'intents.json'
        path.write_text(json.dumps(intents, sort_keys=True), encoding='utf-8')
        return wt, jdir, path.read_bytes()

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_absent_targets_reserved_and_earlier_handles_retained_across_apply(self):
        wt, jdir = self._sandbox()
        (wt / 'first.txt').write_bytes(b'orig-1')
        c = FencedEpochCoordinator(journal_dir=jdir)
        c.set_initial_token('w', 'c1', 1)
        with self.assertRaises(RuntimeError):
            c.write_file(wt, jdir, intent_id='i-1', work_ref='w', claim_id='c1',
                         epoch=1, rel_path='first.txt', content_bytes=b'new-1',
                         fault_hook=_boom)
        raw = self._append_intents(
            jdir,
            _absent_intent(wt, 'i-abs', 2, 'absent.txt', 'i-abs.backup'),
            _absent_intent(wt, 'i-mabs', 3, 'missing_dir/nested.txt', 'i-mabs.backup'))
        with self.assertRaises(fencing.FencingError) as ctx:
            fencing.reconcile_write_intents(
                wt, jdir, committed_epochs_by_claim={},
                _before_apply_hook=lambda: (wt / 'absent.txt').write_bytes(b'ext-sneak'))
        self.assertEqual(ctx.exception.code, 'reconcile_conflict_unknown_target_state')
        for name, want in (('first.txt', b'new-1'), ('absent.txt', b'ext-sneak')):
            self.assertEqual((wt / name).read_bytes(), want)
        self.assertEqual((jdir / 'intents.json').read_bytes(), raw)
        (wt / 'absent.txt').unlink()
        blocked = []
        actions = fencing.reconcile_write_intents(
            wt, jdir, committed_epochs_by_claim={},
            _apply_fault_hook=self._make_mid_check_hook(wt, blocked))
        self.assertEqual(blocked, ['earlier_locked', 'absent_reserved', 'ancestor_reserved'])
        self.assertEqual([a['action'] for a in actions], ['rolled_back_unconfirmed', 'not_replaced_aborted', 'not_replaced_aborted'])
        for name in ('absent.txt', 'missing_dir'):
            self.assertFalse((wt / name).exists())
        self.assertEqual((wt / 'first.txt').read_bytes(), b'orig-1')
        (wt / 'absent.txt').write_bytes(b'probe')
        (wt / 'absent.txt').unlink()
        (wt / 'first.txt').rename(wt / 'first_renamed.txt')

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_injected_failures_at_each_apply_and_save_boundary_roll_back_all_mutations(self):
        wt, jdir = self._sandbox()
        (wt / 'w0.txt').write_bytes(b'orig-0')
        (wt / 'w2.txt').write_bytes(b'orig-2')
        c = FencedEpochCoordinator(journal_dir=jdir)
        c.set_initial_token('w', 'c1', 1)
        for intent_id, name, payload in (
                ('i-1-w0', 'w0.txt', b'prep-0'),
                ('i-2-d1', 'd1.txt', b'prep-d1'),
                ('i-3-w2', 'w2.txt', b'prep-2')):
            with self.assertRaises(RuntimeError):
                c.write_file(wt, jdir, intent_id=intent_id, work_ref='w',
                             claim_id='c1', epoch=1, rel_path=name,
                             content_bytes=payload, fault_hook=_boom)
        raw = (jdir / 'intents.json').read_bytes()
        triggers = (('before_delete', 1), ('before_write', 2),
                    ('before_fsync', 2), ('before_journal_save', 3))
        for stage, idx in triggers:
            def fail(s, i, stage=stage, idx=idx):
                if (s, i) == (stage, idx):
                    raise RuntimeError('apply_fault')
            with self.assertRaises(RuntimeError):
                fencing.reconcile_write_intents(
                    wt, jdir, committed_epochs_by_claim={}, _apply_fault_hook=fail)
            for name, want in (('w0.txt', b'prep-0'), ('d1.txt', b'prep-d1'),
                               ('w2.txt', b'prep-2')):
                self.assertEqual((wt / name).read_bytes(), want)
            self.assertEqual((jdir / 'intents.json').read_bytes(), raw)
        actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual([a['action'] for a in actions], ['rolled_back_unconfirmed'] * 3)
        self.assertEqual((wt / 'w0.txt').read_bytes(), b'orig-0')
        self.assertFalse((wt / 'd1.txt').exists())
        self.assertEqual((wt / 'w2.txt').read_bytes(), b'orig-2')

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_subprocess_termination_mid_overwrite_recovers_and_rejects_arbitrary_tamper(self):
        wt, jdir, raw = self._setup_three_unconfirmed_intents()
        proc = subprocess.run([sys.executable, '-c', _KILL_CHILD_CODE, str(wt), str(jdir),
                               'mid_write_after_prefix', '0'])
        self.assertEqual(proc.returncode, 9)
        torn = (wt / 'w0.txt').read_bytes()
        self.assertEqual(torn, b'ORIG_ZERO_PA' + b'NTENT_ABCDEF')
        self.assertTrue((jdir / 'recovery_tx.json').exists())
        self.assertEqual((jdir / 'intents.json').read_bytes(), raw)
        (wt / 'w0.txt').write_bytes(b'ARBITRARY_EXTERNAL_BYTES')
        with self.assertRaises(fencing.FencingError) as ctx:
            fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual(ctx.exception.code, 'reconcile_conflict_unknown_target_state')
        self.assertEqual((wt / 'w0.txt').read_bytes(), b'ARBITRARY_EXTERNAL_BYTES')
        (wt / 'w0.txt').write_bytes(torn)
        actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual([a['action'] for a in actions], ['rolled_back_unconfirmed'] * 3)
        self.assertEqual((wt / 'w0.txt').read_bytes(), b'ORIG_ZERO_PAYLOAD_123456')
        self.assertFalse((wt / 'd1.txt').exists())
        self.assertEqual((wt / 'w2.txt').read_bytes(), b'ORIG_TWO_PAYLOAD_7890')
        self.assertFalse((jdir / 'recovery_tx.json').exists())

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_subprocess_termination_at_journal_save_boundary_recovers_all_targets(self):
        wt, jdir, raw = self._setup_three_unconfirmed_intents()
        proc = subprocess.run([sys.executable, '-c', _KILL_CHILD_CODE, str(wt), str(jdir),
                               'before_journal_save', '3'])
        self.assertEqual(proc.returncode, 9)
        self.assertFalse((wt / 'd1.txt').exists())
        self.assertTrue((jdir / 'recovery_tx.json').exists())
        self.assertEqual((jdir / 'intents.json').read_bytes(), raw)
        actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual([a['action'] for a in actions], ['rolled_back_unconfirmed'] * 3)
        self.assertEqual((wt / 'w0.txt').read_bytes(), b'ORIG_ZERO_PAYLOAD_123456')
        self.assertFalse((wt / 'd1.txt').exists())
        self.assertEqual((wt / 'w2.txt').read_bytes(), b'ORIG_TWO_PAYLOAD_7890')
        self.assertFalse((jdir / 'recovery_tx.json').exists())

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_injected_rollback_io_failure_retains_wal_and_recovers_on_retry(self):
        wt, jdir, raw = self._setup_three_unconfirmed_intents()
        def primary(stage, idx):
            if (stage, idx) == ('before_journal_save', 3):
                raise RuntimeError('primary')
        def rollback(stage, idx):
            if (stage, idx) == ('mid_write_after_prefix', 0):
                raise OSError('rollback_io_fail')
        with self.assertRaises(OSError):
            fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={},
                                            _apply_fault_hook=primary, _rollback_fault_hook=rollback)
        torn = (wt / 'w2.txt').read_bytes()
        self.assertNotEqual(torn, b'ORIG_TWO_PAYLOAD_7890')
        self.assertNotEqual(torn, b'PREP_TWO_CONTENT_WXYZ')
        self.assertTrue((jdir / 'recovery_tx.json').exists())
        self.assertEqual((jdir / 'intents.json').read_bytes(), raw)
        actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual([a['action'] for a in actions], ['rolled_back_unconfirmed'] * 3)
        self.assertEqual((wt / 'w0.txt').read_bytes(), b'ORIG_ZERO_PAYLOAD_123456')
        self.assertFalse((wt / 'd1.txt').exists())
        self.assertEqual((wt / 'w2.txt').read_bytes(), b'ORIG_TWO_PAYLOAD_7890')
        self.assertFalse((jdir / 'recovery_tx.json').exists())

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_postsave_cleanup_failures_preserve_settled_targets_and_retry_cleanly(self):
        for hook_stage, expect_wal in (('before_wal_remove', True), ('before_snapshot_unlink', False)):
            wt, jdir, _raw = self._setup_three_unconfirmed_intents()
            def hook(stage, hs=hook_stage):
                if stage == hs:
                    raise PermissionError('cleanup_io_fail')
            with self.assertRaises(PermissionError):
                fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={},
                                                _cleanup_fault_hook=hook)
            self.assertEqual((wt / 'w0.txt').read_bytes(), b'ORIG_ZERO_PAYLOAD_123456')
            self.assertFalse((wt / 'd1.txt').exists())
            self.assertEqual((wt / 'w2.txt').read_bytes(), b'ORIG_TWO_PAYLOAD_7890')
            persisted = json.loads((jdir / 'intents.json').read_text(encoding='utf-8'))
            self.assertEqual({v['status'] for v in persisted.values()}, {'aborted'})
            self.assertEqual((jdir / 'recovery_tx.json').exists(), expect_wal)
            self.assertEqual(len(list(jdir.glob('.txorig-*.bin'))), 3)
            actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
            self.assertEqual(actions, [])
            self.assertEqual((wt / 'w0.txt').read_bytes(), b'ORIG_ZERO_PAYLOAD_123456')
            self.assertFalse((wt / 'd1.txt').exists())
            self.assertEqual((wt / 'w2.txt').read_bytes(), b'ORIG_TWO_PAYLOAD_7890')
            self.assertEqual({v['status'] for v in json.loads((jdir / 'intents.json').read_text(encoding='utf-8')).values()}, {'aborted'})
            self.assertFalse((jdir / 'recovery_tx.json').exists())
            self.assertEqual(list(jdir.glob('.txorig-*.bin')), [])

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_substituted_hardlink_rejected_without_modifying_outside_file(self):
        wt, jdir, raw = self._setup_three_unconfirmed_intents()
        outside = wt.parent / 'outside'
        outside.mkdir()
        victim = outside / 'victim.txt'
        victim.write_bytes(b'PREP_TWO_CONTENT_WXYZ')
        (wt / 'w2.txt').unlink()
        os.link(victim, wt / 'w2.txt')
        with self.assertRaises(fencing.FencingError) as ctx:
            fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual(ctx.exception.code, 'hardlink_detected')
        self.assertEqual(victim.read_bytes(), b'PREP_TWO_CONTENT_WXYZ')
        self.assertEqual((wt / 'w0.txt').read_bytes(), b'PREP_ZERO_CONTENT_ABCDEF')
        self.assertEqual((wt / 'd1.txt').read_bytes(), b'PREP_DEL_1')
        self.assertEqual((jdir / 'intents.json').read_bytes(), raw)
        self.assertFalse((jdir / 'recovery_tx.json').exists())

    def test_interrupted_rollback_overlay_across_equal_longer_and_shorter_payloads(self):
        self.assertTrue(is_interrupted_tx_overlay(b'ABBB', b'AAAA', b'BBBB'))
        for orig, post in ((b'AAAA', b'BBBB'), (b'AAAA', b'BBBBBB'), (b'AAAAAA', b'BBBB')):
            for k in range(1, len(orig) + 1):
                rb = orig[:k] + post[k:]
                self.assertTrue(is_interrupted_tx_overlay(rb, orig, post))
            self.assertFalse(is_interrupted_tx_overlay(b'ZZZZ', orig, post))


if __name__ == '__main__':
    unittest.main()
