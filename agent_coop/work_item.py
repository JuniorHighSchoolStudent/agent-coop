"""work-item 收据：受权输入校验、事实派生与投影退出谓词（A2）。

范围：仅 `work-item-receipt/1` observation 闭集、受信 controller 绑定、同 Store
事实派生，以及投影阶段「四终态 + 完整已接受资源 scope + 无 CHANGES/hold/unknown」
退出谓词；不新建集合/台账，不执行物理回收，不直接维护投影表。
维护：本模块是 work-item 输入/谓词的单一 owner；Store 仍只经既有
`append_lifecycle_receipt` 同信封/事务入口调用。
状态：候选实现；显式 [] 与非空资源接受判定都只走 B 唯一共享
`work_resource_status`（资源 ID closure 精确相等且全收），B helper 缺失或错形时
fail-closed（保持 current），本模块不写第二套计算、不硬编码空集。退出另核最新
适用收据、descriptor.depends_on 真关闭（缺失/未结/循环不退出）。
来源：43f97 SPEC-A2-DESCRIPTOR-CURRENT、Root 实施准入、真实 RED `a2-work-item-first-red`、
Root 反馈 `root-feedback-transport`（A3 四处一次修）。
"""
from .store import canonical_digest
from .work_fact import EXIT_DISPOSITIONS, _descriptor

AXIS = 'work_item'
REQUEST_SCHEMA = 'work-item-receipt/1'
SEMANTIC_KEY = 'work-item'
OBSERVATION_KEYS = frozenset(('descriptor', 'owner', 'policy_digest', 'work_resources'))
TERMINAL_DISPOSITIONS = frozenset(('completed', 'superseded', 'withdrawn', 'cancelled'))
_HEX = frozenset('0123456789abcdef')


def _text(value, field):
    if (not isinstance(value, str) or not value or len(value) > 512
            or '\n' in value or '\r' in value):
        raise ValueError(f'work item {field} invalid')


def _digest(value):
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in _HEX for char in value)):
        raise ValueError('work item policy_digest invalid')


def _resources(value):
    if not isinstance(value, list) or len(value) > 512:
        raise ValueError('work item work_resources must be an explicit list')
    if any(not isinstance(item, str) or not item or len(item) > 128 for item in value):
        raise ValueError('work item work_resources item invalid')
    if len(set(value)) != len(value):
        raise ValueError('work item work_resources duplicate')
    return list(value)


def validate_observation(value):
    """校验并归一化 work-item observation 闭集（含精确资源清单）。"""
    if not isinstance(value, dict) or set(value) != OBSERVATION_KEYS:
        raise ValueError('work item observation must be a closed object')
    _text(value['owner'], 'owner')
    _digest(value['policy_digest'])
    return {
        'descriptor': _descriptor(value['descriptor']),
        'owner': value['owner'],
        'policy_digest': value['policy_digest'],
        'work_resources': _resources(value['work_resources']),
    }


def authorize_receipt(state, document, request, controller_check):
    """校验 accepted policy scope 与受信 controller proof 逐值一致。"""
    from .resource_policy import authorize, selected_policy
    observation = document['observation']
    work, owner = document['work_ref'], observation['owner']
    pin, resources = observation['policy_digest'], observation['work_resources']
    value = (state.get('data') or {}).get('resource_reclaims') or {}
    if value.get('active_policy_digest') != pin:
        raise ValueError('work item requires the active accepted policy')
    selected = selected_policy(state, pin)
    managed = (selected.get('managed_exit') or {}).get('work_refs') or {}
    if managed.get(work) != owner:
        raise ValueError('work item owner outside approved managed exit scope')
    scope = (selected.get('work_resources') or {}).get(work)
    if not isinstance(scope, list) or list(scope) != resources:
        raise ValueError('work item resource scope differs from accepted policy')
    subject = {
        'work_ref': work, 'owner': owner, 'policy_digest': pin,
        'input_digest': canonical_digest(request), 'work_resources': resources,
        'descriptor': observation['descriptor'], 'revision': state['revision'],
    }
    proof = authorize(state, controller_check, AXIS, subject, selected=selected)
    if (proof.get('work_ref') != work or proof.get('owner') != owner
            or proof.get('policy_digest') != pin
            or proof.get('input_digest') != subject['input_digest']
            or list(proof.get('work_resources') or []) != resources
            or proof.get('scope_complete') is not True):
        raise ValueError('work item controller proof mismatch')
    return proof


def derive_fact(document):
    """非 EXIT 工作义务事实；描述子只在该轴维护。"""
    observation = document['observation']
    return {
        'work_ref': document['work_ref'],
        'semantic_key': SEMANTIC_KEY,
        'disposition': 'active',
        'owner': observation['owner'],
        'evidence_refs': [],
        'freshness': 'recorded',
        'descriptor': observation['descriptor'],
    }


def _receipt(state, work):
    """最新适用 work-item 收据：按 store_revision 取最新，pin 与当前授权精确一致。"""
    value = ((state.get('data') or {}).get('resource_reclaims') or {})
    active = value.get('active_policy_digest')
    best = None
    for row in (state.get('data') or {}).get('lifecycle_receipts') or []:
        document = row.get('document') or {}
        if document.get('axis') != AXIS or document.get('work_ref') != work:
            continue
        pin = (document.get('observation') or {}).get('policy_digest')
        if active is not None and pin != active:
            continue
        if best is None or row.get('store_revision', -1) > best.get('store_revision', -1):
            best = row
    return None if best is None else best.get('document')


def _work_resource_status(state, document):
    from . import resource_exit
    lookup = getattr(resource_exit, 'work_resource_status', None)
    if lookup is None:
        return None
    observation = document['observation']
    return lookup(state, document['work_ref'], observation['owner'],
                  observation['policy_digest'])


def _resources_accepted(state, document):
    """单一 B Scope 谓词：显式 [] 也重核，scope 精确且每个实际资源已接受。"""
    status = _work_resource_status(state, document)
    if not isinstance(status, dict):
        return False
    actual = status.get('resource_ids')
    if not isinstance(actual, list) or any(
            not isinstance(item, str) for item in actual):
        return False
    declared = document['observation']['work_resources']
    if set(actual) != set(declared):
        return False
    return status.get('scope_complete') is True and status.get('all_accepted') is True


def _closed(state, work):
    for item in state.get('history_index') or []:
        if item.get('work_ref') == work and item.get('disposition') in EXIT_DISPOSITIONS:
            return True
    return False


def _dependencies_closed(state, work, descriptor):
    """descriptor.depends_on 全部真实关闭；缺失/未结/循环一律不退出。"""
    for dep in descriptor.get('depends_on') or []:
        if not _closed(state, dep):
            return False
    visiting, checked = set(), set()

    def acyclic(node):
        if node in visiting:
            return False
        if node in checked:
            return True
        visiting.add(node)
        document = _receipt(state, node)
        depends = ([] if document is None
                   else document['observation']['descriptor'].get('depends_on') or [])
        for dep in depends:
            if not acyclic(dep):
                visiting.discard(node)
                return False
        visiting.discard(node)
        checked.add(node)
        return True

    return acyclic(work)


def _blocked(state, work):
    for item in state.get('work_facts') or []:
        if item.get('work_ref') != work:
            continue
        if item.get('semantic_key') in (SEMANTIC_KEY, 'resource-binding'):
            continue
        if (item.get('disposition') == 'retained_constraint'
                and item.get('constraint_applicable') is not False):
            return True
        if (item.get('finding_id') and item.get('closed') is not True
                and item.get('disposition') == 'open_obligation'):
            return True
    return False


def exit_ready(state, fact, terminal):
    """四终态 + 完整已接受资源 scope + 依赖真关闭 + 无 CHANGES/hold/unknown。"""
    if terminal is None or terminal.get('disposition') not in TERMINAL_DISPOSITIONS:
        return False
    document = _receipt(state, fact['work_ref'])
    if document is None or not _resources_accepted(state, document):
        return False
    descriptor = document['observation']['descriptor']
    if not _dependencies_closed(state, fact['work_ref'], descriptor):
        return False
    return not _blocked(state, fact['work_ref'])
