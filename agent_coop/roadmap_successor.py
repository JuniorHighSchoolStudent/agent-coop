"""Roadmap 权威后继：同一 Store 内沿旧受信控制器承接新权威的收据 owner。

范围：`roadmap-binding-successor-request/1` 的 observation 闭集
（previous_binding_digest/new_authority_ref/roadmap_ref/owner/items）、
旧权威与新权威的原字节复核、迁移闭集核对，以及旧 controller 的受权证明。

边界：只建立权威承接关系，不写「工作已接收」、不调用 apply_fact、不新增
collection/ledger/scheduler/state 文件；Gate 材料由外部 Root 审批，Core 只核
真实 approval_ref 文件字节，不自行造 grant 或解释 revision0-only 旧 Gate。

维护：后继轴校验与授权的单一 owner；信封/分类/CAS/发布仍归 store_lifecycle。
状态：候选实现，等待宿主定向回归；未获 SourceUse，未接触真实 Store。
"""
from agent_coop import resource_policy, roadmap_binding
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute
from agent_coop.store import canonical_digest

AXIS = 'roadmap_successor'
REQUEST_SCHEMA = 'roadmap-binding-successor-request/1'
OBSERVATION_KEYS = frozenset({
    'previous_binding_digest', 'new_authority_ref', 'roadmap_ref', 'owner',
    'items'})
_IDENTITY_KEYS = ('root', 'owner', 'receiver_id', 'controller_id',
                  'controller_binding')


def validate_observation(value):
    """校验并归一化 successor observation 闭集，items 沿用现 5 键。"""
    if not isinstance(value, dict) or set(value) != OBSERVATION_KEYS:
        raise ConfigError('type_invalid')
    return {
        'previous_binding_digest': roadmap_binding._digest(
            value['previous_binding_digest']),
        'new_authority_ref': roadmap_binding._file_ref(value['new_authority_ref']),
        'roadmap_ref': roadmap_binding._file_ref(value['roadmap_ref']),
        'owner': roadmap_binding._text(value['owner']),
        'items': roadmap_binding._items(value['items']),
    }


def current_authority_ref(state):
    """当前 authority 引用：最新 new_authority_ref，否则 init config 锚。"""
    return roadmap_binding.current_authority_ref(state)


def _same_old_item(old, new):
    """旧项只允许改 requirement；ID/work_ref/coverage/depends_on 逐值保留。"""
    return (old['roadmap_item_id'] == new['roadmap_item_id']
            and old['work_ref'] == new['work_ref']
            and old['coverage'] == new['coverage']
            and old['depends_on'] == new['depends_on'])


def _validate_migration(previous, items):
    """旧项 ID 顺序为前缀，新 ID 只能末尾追加；不删/替旧项、不改旧依赖。"""
    old_items = previous['observation']['items']
    if len(items) < len(old_items):
        raise ConfigError('roadmap_item_removed')
    kept = items[:len(old_items)]
    if any(not _same_old_item(old, new) for old, new in zip(old_items, kept)):
        raise ConfigError('roadmap_item_replaced')
    if [item['roadmap_item_id'] for item in kept] != [
            item['roadmap_item_id'] for item in old_items]:
        raise ConfigError('roadmap_item_reordered')


def _validate_identity(old, new, observation, root):
    """新权威沿旧控制器/root/owner/receiver 承接，不得换下一跳控制器。"""
    if canonical_absolute(old['root']) != root:
        raise ValueError('roadmap authority root mismatch')
    if old['author_id'] == old['receiver_id']:
        raise ValueError('roadmap authority not independent')
    if any(new[key] != old[key] for key in _IDENTITY_KEYS):
        raise ValueError('roadmap successor cannot rebind controller identity')
    if new['author_id'] == new['receiver_id']:
        raise ValueError('roadmap authority not independent')
    if new['roadmap_ref'] != observation['roadmap_ref']:
        raise ValueError('roadmap reference mismatch')
    if new['owner'] != observation['owner']:
        raise ValueError('roadmap owner mismatch')
    if not roadmap_binding._same_items(
            new['item_bindings'], observation['items']):
        raise ValueError('roadmap item bindings differ from approval')


def _subject(state, root, observation, request_digest):
    """九个闭集键；真实 new_authority_ref 与完整 request_digest 均保留。"""
    return {
        'axis': AXIS, 'root': root, 'config_digest': state['config_digest'],
        'request_digest': request_digest, 'revision': state['revision'],
        'owner': observation['owner'], 'roadmap_ref': observation['roadmap_ref'],
        'previous_binding_digest': observation['previous_binding_digest'],
        'new_authority_ref': observation['new_authority_ref'],
    }


def _proof(controller_check, subject, old):
    """旧 controller 的准确文件/代码身份与 actor=旧 receiver 的完整证明。"""
    if not callable(controller_check):
        raise ValueError('trusted roadmap controller required')
    if (resource_policy.controller_binding(controller_check)
            != old['controller_binding']):
        raise ValueError('roadmap controller code/file binding drift')
    proof = controller_check(AXIS, subject)
    if (not isinstance(proof, dict)
            or proof.get('subject_digest') != canonical_digest(subject)
            or proof.get('controller_id') != old['controller_id']
            or proof.get('actor_id') != old['receiver_id']
            or proof.get('scope_complete') is not True):
        raise ValueError('roadmap controller binding unproven')
    return proof


def authorize_receipt(state, document, request, controller_check, *, store):
    """旧权威原字节/approval/controller 与 config/root 全核后，由旧 controller 签准。"""
    observation = document['observation']
    previous = roadmap_binding.latest_binding_row(state)
    if previous is None:
        raise ConfigError('roadmap_binding_missing')
    if observation['previous_binding_digest'] != previous['record_digest']:
        raise ValueError('roadmap previous binding digest mismatch')
    config = state.get('config') or {}
    if canonical_digest(config) != state.get('config_digest'):
        raise ValueError('roadmap config digest drift')
    old_ref = roadmap_binding.current_authority_ref(state)
    if old_ref is None:
        raise ConfigError('roadmap_authority_unconfigured')
    # 仅此恢复分支豁免旧 Roadmap 源文件 SHA；approval/controller 仍全核。
    old = roadmap_binding._load_authority(old_ref, verify_roadmap=False)
    new = roadmap_binding._load_authority(observation['new_authority_ref'])
    root = canonical_absolute(store.root)
    _validate_identity(old, new, observation, root)
    _validate_migration(previous['document'], observation['items'])
    subject = _subject(state, root, observation, canonical_digest(request))
    proof = _proof(controller_check, subject, old)
    if proof.get('issuer_authority_ref') != old_ref:
        raise ValueError('roadmap issuer authority ref mismatch')
    return proof
