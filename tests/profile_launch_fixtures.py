"""PCP-1 T3A admitted bundle 夹具的单一导入入口。"""
from tests.profile_launch_bundle_fixtures import (
    acceptance_evidence,
    admitted_bundle,
    assignment_document,
    candidate_identity,
    canonical_digest,
    execution_root_ref,
    global_config_document,
    refresh_bundle_digests,
    role_spec_document,
)
from tests.profile_launch_observation_fixtures import (
    attempt_binding,
    subject,
    trusted_observation_set,
    trusted_observation_set_digest,
    trusted_observation_set_projection,
)

__all__ = [
    "acceptance_evidence",
    "admitted_bundle",
    "assignment_document",
    "attempt_binding",
    "candidate_identity",
    "canonical_digest",
    "execution_root_ref",
    "global_config_document",
    "launch_triplet",
    "refresh_bundle_digests",
    "resealed_bundle_root",
    "role_spec_document",
    "subject",
    "trusted_observation_set",
    "trusted_observation_set_digest",
    "trusted_observation_set_projection",
]


def resealed_bundle_root(mutator=None):
    """创建 bundle、应用 mutator 并重封。只返回 bundle 与执行根，绝不创建 pin。"""
    bundle = admitted_bundle()
    if mutator is not None:
        mutator(bundle)
    refresh_bundle_digests(bundle)
    return bundle, execution_root_ref(bundle)


def launch_triplet(mutator=None):
    """只服务重封后仍会真实得到 candidate_selected 的合法变体。

    前置条件：mutator 缺省或应用后，公开 evaluate_selection_snapshot
    的 decision_code 必须为 candidate_selected。本函数随后才派生 pin。
    失格 bundle 改用 resealed_bundle_root，这里不会为它们造 pin。
    """
    bundle, root = resealed_bundle_root(mutator)
    return bundle, attempt_binding(bundle), root
