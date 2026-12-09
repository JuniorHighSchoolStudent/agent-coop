"""Tests for disjoint write-set claims."""

import os
import shutil
import tempfile
import unittest

from agent_coop.disjoint_writeset_claims import (ClaimConflictError, DisjointWriteSetClaimManager, canonical_worktree_root,
                                                 normalize_writeset, resolve_worktree_root, roots_overlap, writesets_overlap)


def _code(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except ClaimConflictError as exc:
        return exc.code
    return "ok"


def _worktree_root_asserts(testcase, root):
    mixed = os.path.join(root, "MixedCaseWT")
    os.makedirs(mixed, exist_ok=True)
    testcase.assertIn("MixedCaseWT", resolve_worktree_root(mixed))
    if os.name != "nt":
        return
    drv = os.path.splitdrive(root)[0] + "/"
    testcase.assertTrue(resolve_worktree_root(drv).endswith(("\\", "/")))
    testcase.assertTrue(canonical_worktree_root(drv).endswith(":/"))
    testcase.assertTrue(roots_overlap(canonical_worktree_root(drv), canonical_worktree_root(root)))
    testcase.assertFalse(roots_overlap("c:/", "z:/other"))


def _write_claim_args(root, work_ref, path, worktree, pool, profile):
    return {"work_ref": work_ref, "write_set": [path], "worktree_id": worktree, "worktree_root": os.path.join(root, worktree),
            "backend_pool_id": pool, "profile_id": profile}


def _manager_codes(manager, root):
    args = _write_claim_args
    codes = {"same_work_ref": _code(manager.acquire_write_claim, **args(root, "work-a", "src/app.py", "wt-c", "pool_x", "prof-c")),
             "worktree_conflict": _code(manager.acquire_write_claim, **args(root, "work-c", "src/app.py", "wt-a", "pool_x", "prof-c")),
             "writeset_conflict": _code(manager.acquire_write_claim, **args(root, "work-c", "src/core.py", "wt-c", "pool_x", "prof-c")),
             "profile_busy": _code(manager.acquire_write_claim, **args(root, "work-c", "src/app.py", "wt-c", "pool_x", "prof-b")),
             "pool_limit": _code(manager.acquire_write_claim, **args(root, "work-d", "src/app.py", "wt-d", "pool_multi", "prof-d"), pool_limits={"pool_multi": 2})}
    small = DisjointWriteSetClaimManager(global_max_parallel=1)
    small.acquire_write_claim(**args(root, "g-1", "pkg/one.py", "wt-g1", "pool_g", "prof-g1"))
    codes["global_limit"] = _code(small.acquire_write_claim, **args(root, "g-2", "pkg/two.py", "wt-g2", "pool_g", "prof-g2"))
    return codes


def _audit_codes(manager):
    return tuple(_code(manager.acquire_readonly_audit_claim, ref, review_parent_ref="work-a", seat=seat, backend_pool_id="pool_multi", profile_id=profile)
                 for ref, seat, profile in (("audit-b", "REVIEW-SPEC", "prof-aud2"), ("audit-c", "REVIEW-QUALITY", "prof-aud")))


def _shared_worktree_code(manager, root):
    shared = os.path.join(root, "shared_wt")
    nested = os.path.join(shared, "nested")
    manager.acquire_write_claim(work_ref="wt-work-a", write_set=["a.py"], worktree_id="wt-id-1", worktree_root=shared, backend_pool_id="pool_wt", profile_id="prof-wt1")
    return _code(manager.acquire_write_claim, work_ref="wt-work-b", write_set=["b.py"], worktree_id="wt-id-2", worktree_root=nested,
                 backend_pool_id="pool_wt", profile_id="prof-wt2")


class DisjointWriteSetClaimsTest(unittest.TestCase):
    def setUp(self):
        self._root = tempfile.mkdtemp(prefix="coop-dag-")

    def tearDown(self):
        shutil.rmtree(self._root, ignore_errors=True)

    def test_disjoint_writeset_parallel_claims_and_conflicts(self):
        self.assertTrue(writesets_overlap(["src/core.py"], ["src"]))
        self.assertFalse(writesets_overlap(["src/core.py"], ["src/util.py"]))
        self.assertTrue(writesets_overlap(["src/Foo.py"], ["src/foo.py"]))
        self.assertEqual(normalize_writeset(["src", "src/core.py"]), ("src",))
        self.assertEqual(normalize_writeset(["SRC", "src/core.py"]), ("SRC",))
        for bad in ("src./a.py", "src /a.py", "PROGRA~1/a.py"):
            self.assertEqual(_code(normalize_writeset, [bad]), "invalid_writeset_path")
        self.assertEqual(_code(writesets_overlap, ["../escape.py"], ["src"]), "invalid_writeset_path")
        _worktree_root_asserts(self, self._root)
        manager = DisjointWriteSetClaimManager(global_max_parallel=4)
        first = manager.acquire_write_claim(**_write_claim_args(self._root, "work-a", "src/core.py", "wt-a", "pool_multi", "prof-a"))
        second = manager.acquire_write_claim(**_write_claim_args(self._root, "work-b", "src/util.py", "wt-b", "pool_multi", "prof-b"))
        self.assertEqual((first["mode"], first["epoch"]), ("write", 1))
        self.assertEqual(manager.active_pool_counts(), {"pool_multi": 2})
        self.assertEqual(_manager_codes(manager, self._root), {
            "same_work_ref": "work_ref_already_held", "worktree_conflict": "worktree_conflict", "writeset_conflict": "writeset_conflict",
            "profile_busy": "profile_busy", "pool_limit": "pool_concurrency_exceeded", "global_limit": "global_parallel_exceeded"})
        self.assertEqual(_code(manager.release_claim, first["claim_id"], qualified_stop_proven=False), "stop_unproven")
        self.assertEqual(manager.release_claim(first["claim_id"], qualified_stop_proven=True)["occupancy"], "released")
        self.assertEqual(_code(manager.release_claim, first["claim_id"], qualified_stop_proven=True), "unknown_or_released_claim")
        audit = manager.acquire_readonly_audit_claim("audit-a", review_parent_ref="work-a", seat="REVIEW-SPEC", backend_pool_id="pool_multi", profile_id="prof-aud")
        self.assertEqual((audit["mode"], audit["seat"]), ("readonly_audit", "REVIEW-SPEC"))
        self.assertEqual(_audit_codes(manager), ("seat_already_held", "profile_busy"))
        manager.release_claim(audit["claim_id"], qualified_stop_proven=True)
        self.assertEqual([c["claim_id"] for c in manager.active_claims()], [second["claim_id"]])
        self.assertEqual(manager.can_claim_write("work-a", write_set=["src/core.py"], worktree_id="wt-a", worktree_root=os.path.join(self._root, "wt-a"),
                                                 backend_pool_id="pool_multi", profile_id="prof-a"), (True, "ok"))
        self.assertEqual(manager.can_claim_write("work-nr", write_set=["src/nr.py"], worktree_id="wt-nr", backend_pool_id="pool_multi", profile_id="prof-nr"), (False, "invalid_worktree_root"))
        self.assertEqual(_code(manager.acquire_write_claim, "work-nr", write_set=["src/nr.py"], worktree_id="wt-nr", backend_pool_id="pool_multi", profile_id="prof-nr"), "invalid_worktree_root")
        self.assertEqual(_shared_worktree_code(manager, self._root), "worktree_conflict")
