"""resource-reclaim-policy/4 可选 branch_exit 的严格合同校验。

branch_exit 是 schema4 的可选退出能力扩展；旧无 opt-in 配置完全不受影响。
本模块只做结构/类型/引用校验，不执行任何退出动作，也不按 agent 品牌或 model 选择行为。
"""
from .resource_policy import read_ref

BRANCH_EXIT_SCHEMA = 'resource-branch-exit/1'
POLICY_SCHEMA = 'resource-reclaim-policy/4'
_BRANCH_EXIT_KEYS = frozenset(('schema authority_ref work_refs cold_actors max_actions').split())
_MAX_ACTIONS = 64


def _authority(ref):
    """authority_ref 必须是真实可读且非空的原件。"""
    try:
        data = read_ref(ref)
    except OSError:
        raise ValueError('resource branch exit authority unreadable')
    if not data:
        raise ValueError('resource branch exit authority empty')


def _work_refs(work_refs, max_actions):
    if (not isinstance(work_refs, dict) or not work_refs
            or len(work_refs) > max_actions):
        raise ValueError('resource branch exit work refs invalid')
    for ref, owner in work_refs.items():
        if (not isinstance(ref, str) or not ref
                or not isinstance(owner, str) or not owner):
            raise ValueError('resource branch exit work refs invalid')


def _cold_actors(policy, cold_actors):
    roles = policy.get('review_roles', {}).get('post')
    if (not isinstance(cold_actors, dict) or not isinstance(roles, list)
            or set(cold_actors) != set(roles)):
        raise ValueError('resource branch exit cold actors invalid')
    seen = []
    for role in roles:
        actor = cold_actors[role]
        if (not isinstance(actor, str) or not actor
                or actor == policy.get('author_id') or actor in seen):
            raise ValueError('resource branch exit cold actors invalid')
        seen.append(actor)


def validate_branch_exit(policy):
    """校验 schema4 policy 的可选 branch_exit；合法返回 None，非法抛 ValueError。"""
    if not isinstance(policy, dict):
        raise ValueError('resource branch exit policy invalid')
    if 'branch_exit' not in policy:
        return None
    branch = policy['branch_exit']
    if branch is None:
        raise ValueError('resource branch exit policy invalid')
    if policy.get('schema') != POLICY_SCHEMA:
        raise ValueError('resource branch exit requires complete content identity')
    if not isinstance(branch, dict) or set(branch) != _BRANCH_EXIT_KEYS:
        raise ValueError('resource branch exit fields invalid')
    if branch['schema'] != BRANCH_EXIT_SCHEMA:
        raise ValueError('resource branch exit schema invalid')
    _authority(branch['authority_ref'])
    max_actions = branch['max_actions']
    if type(max_actions) is not int or max_actions < 1 or max_actions > _MAX_ACTIONS:
        raise ValueError('resource branch exit max actions invalid')
    _work_refs(branch['work_refs'], max_actions)
    _cold_actors(policy, branch['cold_actors'])
    return None
