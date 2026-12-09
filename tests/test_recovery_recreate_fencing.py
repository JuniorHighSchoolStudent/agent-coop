import ctypes
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agent_coop.fenced_workspace_commit as fencing
import agent_coop.recovery_recreate_fencing as rrf

_KILL_APPLY_CHILD = '''
import os, sys
import agent_coop.fenced_workspace_commit as fencing
wt_str, jdir_str = sys.argv[1:3]
fencing.reconcile_write_intents(wt_str, jdir_str, committed_epochs_by_claim={},
    _apply_fault_hook=lambda st, ix: os._exit(9) if (st, ix) == ('before_journal_save', 3) else None)
'''

_KILL_WAL_CHILD = '''
import os, sys
import agent_coop.fenced_workspace_commit as fencing
wt_str, jdir_str, stop_stage = sys.argv[1:4]
fencing.reconcile_write_intents(wt_str, jdir_str, committed_epochs_by_claim={},
    _wal_fault_hook=lambda st: os._exit(9) if st == stop_stage else None)
'''


def _kill_wal(wt, jdir, stage):
    return subprocess.run([sys.executable, '-c', _KILL_WAL_CHILD, str(wt), str(jdir), stage])


class RecoveryRecreateFencingTest(unittest.TestCase):
    def _setup_unlinked_delete_wal_state(self, delete_rel='d1.txt'):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        wt = Path(tmp.name) / 'wt'
        jdir = Path(tmp.name) / 'journal'
        wt.mkdir()
        jdir.mkdir()
        specs = (
            ('i-1-w0', 'w0.txt', 1, b'ORIG_ZERO_PAYLOAD_123456', b'PREP_ZERO_CONTENT_ABCDEF'),
            ('i-2-d1', delete_rel, 2, None, b'PREP_DEL_1'),
            ('i-3-w2', 'w2.txt', 3, b'ORIG_TWO_PAYLOAD_7890', b'PREP_TWO_CONTENT_WXYZ'),
        )
        intents = {}
        for iid, name, seq, orig, target in specs:
            backup = iid + '.backup'
            if orig is not None:
                (jdir / backup).write_bytes(orig)
            (wt / name).parent.mkdir(parents=True, exist_ok=True)
            (wt / name).write_bytes(target)
            intents[iid] = {
                'intent_id': iid, 'worktree_key': fencing._wt_key(wt),
                'work_ref': 'w', 'claim_id': 'c1', 'epoch': 1,
                'journal_seq': seq, 'rel_path': name,
                'pre_sha256': None if orig is None else hashlib.sha256(orig).hexdigest(),
                'target_sha256': hashlib.sha256(target).hexdigest(),
                'backup_file': backup, 'status': 'prepared',
            }
        (jdir / 'intents.json').write_text(json.dumps(intents, sort_keys=True), encoding='utf-8')
        proc = subprocess.run([sys.executable, '-c', _KILL_APPLY_CHILD, str(wt), str(jdir)])
        self.assertEqual(proc.returncode, 9)
        self.assertFalse((wt / delete_rel).exists())
        self.assertTrue((jdir / 'recovery_tx.json').exists())
        return wt, jdir, (jdir / 'intents.json').read_bytes()

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_subprocess_termination_after_recreate_rename_recovers_and_cleans_artifacts(self):
        wt, jdir, raw = self._setup_unlinked_delete_wal_state()
        proc = _kill_wal(wt, jdir, 'after_recreate_rename')
        self.assertEqual(proc.returncode, 9)
        self.assertTrue((wt / 'd1.txt').exists())
        self.assertEqual(list(wt.glob('.txrecreate-*')), [])
        self.assertEqual(os.stat(wt / 'd1.txt').st_nlink, 1)
        self.assertTrue((jdir / 'recovery_tx.json').exists())
        self.assertEqual((jdir / 'intents.json').read_bytes(), raw)
        actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual([a['action'] for a in actions], ['rolled_back_unconfirmed'] * 3)
        self.assertEqual((wt / 'w0.txt').read_bytes(), b'ORIG_ZERO_PAYLOAD_123456')
        self.assertFalse((wt / 'd1.txt').exists())
        self.assertEqual((wt / 'w2.txt').read_bytes(), b'ORIG_TWO_PAYLOAD_7890')
        self.assertEqual(list(wt.glob('.txrecreate-*')), [])
        self.assertFalse((jdir / 'recovery_tx.json').exists())
        self.assertEqual(list(jdir.glob('.txorig-*.bin')), [])

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_external_hardlink_and_dual_entry_after_recreate_crash_are_rejected(self):
        wt, jdir, raw = self._setup_unlinked_delete_wal_state()
        proc = _kill_wal(wt, jdir, 'after_recreate_rename')
        self.assertEqual(proc.returncode, 9)
        outside = wt.parent / 'outside'
        outside.mkdir()
        alias = outside / 'alias.txt'
        os.link(wt / 'd1.txt', alias)
        with self.assertRaises(fencing.FencingError) as caught:
            fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual(caught.exception.code, 'hardlink_detected')
        self.assertEqual(alias.read_bytes(), b'PREP_DEL_1')
        alias.unlink()
        victim = outside / 'victim.txt'
        victim.write_bytes(b'PREP_DEL_1')
        (wt / 'd1.txt').unlink()
        os.link(victim, wt / 'd1.txt')
        with self.assertRaises(fencing.FencingError) as caught:
            fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual(caught.exception.code, 'hardlink_detected')
        self.assertEqual(victim.read_bytes(), b'PREP_DEL_1')
        self.assertEqual((jdir / 'intents.json').read_bytes(), raw)

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_subprocess_termination_before_recreate_rename_recovers_and_rejects_tmp_hardlink(self):
        wt, jdir, raw = self._setup_unlinked_delete_wal_state()
        proc = _kill_wal(wt, jdir, 'before_recreate_rename')
        self.assertEqual(proc.returncode, 9)
        self.assertFalse((wt / 'd1.txt').exists())
        tmps = list(wt.glob('.txrecreate-*.tmp'))
        self.assertEqual(len(tmps), 1)
        self.assertEqual(os.stat(tmps[0]).st_nlink, 1)
        sneak = wt.parent / 'sneak.txt'
        os.link(tmps[0], sneak)
        with self.assertRaises(fencing.FencingError) as caught:
            fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual(caught.exception.code, 'hardlink_detected')
        self.assertEqual(sneak.read_bytes(), b'PREP_DEL_1')
        sneak.unlink()
        actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual([a['action'] for a in actions], ['rolled_back_unconfirmed'] * 3)
        self.assertFalse((wt / 'd1.txt').exists())
        self.assertEqual(list(wt.glob('.txrecreate-*')), [])
        self.assertFalse((jdir / 'recovery_tx.json').exists())

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_single_link_tmp_substitutions_and_preexisting_collision_preserve_files(self):
        wt, jdir, raw = self._setup_unlinked_delete_wal_state()
        wt_tag = hashlib.sha256(fencing._wt_key(wt).encode('utf-8')).hexdigest()[:16]
        det_tmp = wt / f'.txrecreate-{wt_tag}-i-2-d1.tmp'
        det_tmp.write_bytes(b'UNRELATED_PREEXISTING_FILE')
        with self.assertRaises(fencing.FencingError) as caught:
            fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual(caught.exception.code, 'reconcile_conflict_unknown_target_state')
        self.assertTrue(det_tmp.exists())
        self.assertEqual(det_tmp.read_bytes(), b'UNRELATED_PREEXISTING_FILE')
        det_tmp.unlink()
        proc = _kill_wal(wt, jdir, 'before_recreate_rename')
        self.assertEqual(proc.returncode, 9)
        other = wt / 'other_single.tmp'
        other.write_bytes(b'PREP_DEL_1')
        os.replace(other, det_tmp)
        with self.assertRaises(fencing.FencingError) as caught:
            fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual(caught.exception.code, 'reconcile_conflict_unknown_target_state')
        self.assertTrue(det_tmp.exists())
        self.assertEqual(det_tmp.read_bytes(), b'PREP_DEL_1')

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_concurrent_swap_and_target_unlink_probes_blocked_by_exclusive_handle(self):
        wt, jdir, raw = self._setup_unlinked_delete_wal_state()
        proc = _kill_wal(wt, jdir, 'before_recreate_rename')
        self.assertEqual(proc.returncode, 9)
        tmp_file = list(wt.glob('.txrecreate-*.tmp'))[0]
        unrelated = wt / 'unrelated_keep.txt'
        unrelated.write_bytes(b'DO_NOT_DELETE_ME')
        blocked = []

        def race_hook(stage):
            if stage == 'before_recreate_rename':
                try:
                    os.replace(unrelated, tmp_file)
                except OSError:
                    blocked.append('tmp_replace_blocked')
                try:
                    tmp_file.unlink()
                except OSError:
                    blocked.append('tmp_unlink_blocked')
            if stage == 'after_recreate_rename':
                try:
                    (wt / 'd1.txt').unlink()
                except OSError:
                    blocked.append('target_unlink_blocked')
                try:
                    os.replace(unrelated, wt / 'd1.txt')
                except OSError:
                    blocked.append('target_replace_blocked')
                raise RuntimeError('abort_after_probes')

        with self.assertRaises(RuntimeError):
            fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={}, _wal_fault_hook=race_hook)
        self.assertEqual(blocked, ['tmp_replace_blocked', 'tmp_unlink_blocked', 'target_unlink_blocked', 'target_replace_blocked'])
        self.assertEqual(unrelated.read_bytes(), b'DO_NOT_DELETE_ME')
        actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual([a['action'] for a in actions], ['rolled_back_unconfirmed'] * 3)
        self.assertEqual(unrelated.read_bytes(), b'DO_NOT_DELETE_ME')
        self.assertFalse((wt / 'd1.txt').exists())
        self.assertFalse((jdir / 'recovery_tx.json').exists())

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_stage_failure_before_wal_save_auto_disposes_owned_tmp_via_handle(self):
        wt, jdir, raw = self._setup_unlinked_delete_wal_state()
        proc = _kill_wal(wt, jdir, 'after_recreate_tmp_create')
        self.assertEqual(proc.returncode, 9)
        self.assertEqual(list(wt.glob('.txrecreate-*')), [])
        self.assertEqual((jdir / 'intents.json').read_bytes(), raw)
        for trig in ('before_recreate_inspect', 'before_recreate_wal_save', 'before_recreate_disarm'):
            def hook(stage, t=trig):
                if stage == t:
                    raise RuntimeError(t)
            with self.assertRaises(RuntimeError):
                fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={}, _wal_fault_hook=hook)
            self.assertEqual(list(wt.glob('.txrecreate-*')), [])
        actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual([a['action'] for a in actions], ['rolled_back_unconfirmed'] * 3)
        self.assertFalse((wt / 'd1.txt').exists())
        self.assertFalse((jdir / 'recovery_tx.json').exists())

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_partial_writefile_completions_write_full_contents_and_recover(self):
        wt, jdir, _raw = self._setup_unlinked_delete_wal_state()
        k32 = rrf._win_kernel32()
        k32.WriteFile.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        k32.WriteFile.restype = ctypes.c_int
        real_write = k32.WriteFile
        partial_calls = []

        def short_write(vp, buf_ptr, length, wrote_ptr, overlapped):
            capped = min(3, int(length))
            partial_calls.append(capped)
            return real_write(vp, buf_ptr, capped, wrote_ptr, overlapped)

        def zero_write(vp, buf_ptr, length, wrote_ptr, overlapped):
            wrote_ptr._obj.value = 0
            return 1

        with mock.patch.object(k32, 'WriteFile', side_effect=zero_write), mock.patch.object(rrf, '_win_kernel32', return_value=k32), self.assertRaises(fencing.FencingError) as caught:
            fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual(caught.exception.code, 'reconcile_conflict_unknown_target_state')
        self.assertEqual(list(wt.glob('.txrecreate-*')), [])

        def abort(stage):
            if stage == 'after_recreate_rename':
                raise RuntimeError('inspect_written')

        with mock.patch.object(k32, 'WriteFile', side_effect=short_write), mock.patch.object(rrf, '_win_kernel32', return_value=k32), self.assertRaises(RuntimeError):
            fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={}, _wal_fault_hook=abort)
        self.assertGreaterEqual(len(partial_calls), 4)
        self.assertEqual((wt / 'd1.txt').read_bytes(), b'PREP_DEL_1')
        actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual([a['action'] for a in actions], ['rolled_back_unconfirmed'] * 3)
        self.assertEqual((wt / 'w0.txt').read_bytes(), b'ORIG_ZERO_PAYLOAD_123456')
        self.assertFalse((wt / 'd1.txt').exists())
        self.assertEqual((wt / 'w2.txt').read_bytes(), b'ORIG_TWO_PAYLOAD_7890')

    @unittest.skipUnless(os.name == 'nt', 'NTFS fencing')
    def test_non_bmp_utf16_target_path_recovers_across_interruption_and_retry(self):
        sub = 'dir_' + chr(0x20000)
        leaf = 'del_' + chr(0x1F680) + '_' + chr(0x2000B) + '.txt'
        rel = sub + '/' + leaf
        self.assertGreater(len(rel.encode('utf-16-le')), len(rel) * 2)
        wt, jdir, raw = self._setup_unlinked_delete_wal_state(rel)
        proc1 = _kill_wal(wt, jdir, 'before_recreate_rename')
        self.assertEqual(proc1.returncode, 9)
        self.assertFalse((wt / rel).exists())
        self.assertEqual(len(list((wt / sub).glob('.txrecreate-*.tmp'))), 1)
        proc2 = _kill_wal(wt, jdir, 'after_recreate_rename')
        self.assertEqual(proc2.returncode, 9)
        self.assertTrue((wt / rel).exists())
        self.assertEqual((wt / rel).read_bytes(), b'PREP_DEL_1')
        self.assertEqual(list((wt / sub).glob('.txrecreate-*')), [])
        self.assertEqual((jdir / 'intents.json').read_bytes(), raw)
        actions = fencing.reconcile_write_intents(wt, jdir, committed_epochs_by_claim={})
        self.assertEqual([a['action'] for a in actions], ['rolled_back_unconfirmed'] * 3)
        self.assertFalse((wt / rel).exists())
        self.assertFalse((jdir / 'recovery_tx.json').exists())
