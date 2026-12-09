"""Roadmap 绑定收据：授权束逐值核对、闭集观察与受权写入。

范围：`roadmap-binding-request/1` 的 observation 闭集（roadmap_ref/owner/items）、
固定权威 `config.roadmap_authority_ref` 的 `roadmap-binding-authority/1` 原字节核验、
独立 controller 证明核对，以及读取/动作前的当前性判定。

边界：只建立 Roadmap 项与既有 work_ref 的对应关系，绝不写入「工作已接收」或
任何业务完成事实；不复用资源策略授权（不调用 authorize/policy/selected_policy），
只复用 read_ref 的文件原字节核验与 controller_binding 的代码/文件身份原语。

维护：绑定合同与权威核验的单一 owner；不承担投影推导（见 roadmap_view）。
状态：候选实现，等待独立审核与宿主定向测试。来源：A 合同。
"""
import json

from agent_coop import resource_policy
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute
from agent_coop.store import canonical_digest

AXIS = 'roadmap_binding'
REQUEST_SCHEMA = 'roadmap-binding-request/1'
AUTHORITY_SCHEMA = 'roadmap-binding-authority/1'
OBSERVATION_KEYS = frozenset({'roadmap_ref', 'owner', 'items'})
ITEM_KEYS = frozenset({
    'roadmap_item_id', 'work_ref', 'requirement', 'depends_on', 'coverage'})
COVERAGES = frozenset({'full_item', 'bounded_component'})
AUTHORITY_KEYS = frozenset({
    'schema', 'root', 'roadmap_ref', 'owner', 'author_id', 'receiver_id',
    'controller_id', 'controller_binding', 'item_bindings', 'approval_ref'})
MAX_ITEMS = 128
_HEX = frozenset('0123456789abcdef')


def _text(value):
    if (not isinstance(value, str) or not value or len(value) > 512
            or '\n' in value or '\r' in value):
        raise ConfigError('type_invalid')
    return value


def _digest(value):
    if (not isinstance(value, str) or len(value) != 64
            or any(char not in _HEX for char in value)):
        raise ConfigError('type_invalid')
    return value


def _file_ref(value):
    if not isinstance(value, dict) or set(value) != {'path', 'sha256'}:
        raise ConfigError('type_invalid')
    _text(value['path'])
    _digest(value['sha256'])
    return {'path': value['path'], 'sha256': value['sha256']}


def _items(value):
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise ConfigError('type_invalid')
    normalized = [_item(item) for item in value]
    ids = [item['roadmap_item_id'] for item in normalized]
    works = [item['work_ref'] for item in normalized]
    if len(set(ids)) != len(ids) or len(set(works)) != len(works):
        raise ConfigError('identity_conflict')
    known = set(ids)
    for item in normalized:
        if any(dep not in known for dep in item['depends_on']):
            raise ConfigError('type_invalid')
    _acyclic({item['roadmap_item_id']: item['depends_on'] for item in normalized})
    return normalized


def _item(value):
    if not isinstance(value, dict) or set(value) != ITEM_KEYS:
        raise ConfigError('type_invalid')
    roadmap_item_id = _text(value['roadmap_item_id'])
    work_ref = _text(value['work_ref'])
    requirement = value['requirement']
    if not isinstance(requirement, str) or len(requirement) > 512:
        raise ConfigError('type_invalid')
    depends = value['depends_on']
    if (not isinstance(depends, list) or len(depends) > MAX_ITEMS
            or any(not isinstance(dep, str) or not dep for dep in depends)
            or len(set(depends)) != len(depends)
            or roadmap_item_id in depends):
        raise ConfigError('type_invalid')
    coverage = value['coverage']
    if coverage not in COVERAGES:
        raise ConfigError('type_invalid')
    return {
        'roadmap_item_id': roadmap_item_id,
        'work_ref': work_ref,
        'requirement': requirement,
        'depends_on': list(depends),
        'coverage': coverage,
    }


def _acyclic(graph):
    visiting, done = set(), set()

    def visit(node):
        if node in visiting:
            raise ConfigError('type_invalid')
        if node in done:
            return
        visiting.add(node)
        for dep in graph[node]:
            visit(dep)
        visiting.discard(node)
        done.add(node)

    for node in graph:
        visit(node)


def validate_observation(value):
    """校验并归一化 roadmap binding observation 闭集。"""
    if not isinstance(value, dict) or set(value) != OBSERVATION_KEYS:
        raise ConfigError('type_invalid')
    return {
        'roadmap_ref': _file_ref(value['roadmap_ref']),
        'owner': _text(value['owner']),
        'items': _items(value['items']),
    }


def _load_authority(ref, *, verify_roadmap=True):
    """只经 read_ref 读取权威原字节并核 SHA；结构再做闭集校验。

    verify_roadmap=False 仅供 successor 恢复分支豁免旧 Roadmap 源字节；
    普通 read/begin 与 initial binding 保持全核，不放宽 read_ref。
    """
    document = json.loads(resource_policy.read_ref(_file_ref(ref)))
    if not isinstance(document, dict) or set(document) != AUTHORITY_KEYS:
        raise ConfigError('type_invalid')
    if document['schema'] != AUTHORITY_SCHEMA:
        raise ConfigError('schema_unknown')
    root = _text(document['root'])
    roadmap_ref = _file_ref(document['roadmap_ref'])
    approval_ref = _file_ref(document['approval_ref'])
    for name in ('owner', 'author_id', 'receiver_id', 'controller_id'):
        _text(document[name])
    controller_binding = _controller_binding(document['controller_binding'])
    item_bindings = _items(document['item_bindings'])
    if verify_roadmap:
        _verify_file(roadmap_ref)
    _verify_file(approval_ref)
    _verify_file({key: controller_binding[key] for key in ('path', 'sha256')})
    return {
        'root': root, 'roadmap_ref': roadmap_ref, 'owner': document['owner'],
        'author_id': document['author_id'], 'receiver_id': document['receiver_id'],
        'controller_id': document['controller_id'],
        'controller_binding': controller_binding,
        'item_bindings': item_bindings, 'approval_ref': approval_ref,
    }


def _controller_binding(value):
    if not isinstance(value, dict) or set(value) != {'path', 'sha256', 'code_sha256'}:
        raise ConfigError('type_invalid')
    _text(value['path'])
    _digest(value['sha256'])
    _digest(value['code_sha256'])
    return {'path': value['path'], 'sha256': value['sha256'],
            'code_sha256': value['code_sha256']}


def _verify_file(ref):
    resource_policy.read_ref(ref)


def _same_items(authority_items, request_items):
    approved = {item['roadmap_item_id']: item for item in authority_items}
    if set(approved) != {item['roadmap_item_id'] for item in request_items}:
        return False
    return all(approved[item['roadmap_item_id']] == item for item in request_items)


def _subject(state, root, observation, request_digest):
    return {
        'axis': AXIS, 'root': root, 'config_digest': state['config_digest'],
        'request_digest': request_digest, 'revision': state['revision'],
        'owner': observation['owner'], 'roadmap_ref': observation['roadmap_ref'],
    }


def _proof(controller_check, subject, authority):
    if not callable(controller_check):
        raise ValueError('trusted roadmap controller required')
    if (resource_policy.controller_binding(controller_check)
            != authority['controller_binding']):
        raise ValueError('roadmap controller code/file binding drift')
    proof = controller_check(AXIS, subject)
    if (not isinstance(proof, dict)
            or proof.get('subject_digest') != canonical_digest(subject)
            or proof.get('controller_id') != authority['controller_id']
            or proof.get('actor_id') != authority['receiver_id']
            or proof.get('scope_complete') is not True):
        raise ValueError('roadmap controller binding unproven')
    return proof


def authorize_receipt(state, document, request, controller_check, *, store):
    """校验配置固定权威、请求逐值等批准束，并由独立 controller 证明。

    已有 binding/successor 行后，新的 initial key 必须先走 successor，不能绕开；
    同 key/identity 的回放与冲突在原分类阶段已先行返回，不进入本授权。
    """
    if latest_binding_row(state) is not None:
        raise ConfigError('roadmap_successor_required')
    config = state.get('config') or {}
    ref = config.get('roadmap_authority_ref')
    if ref is None:
        raise ConfigError('roadmap_authority_unconfigured')
    if canonical_digest(config) != state.get('config_digest'):
        raise ValueError('roadmap config digest drift')
    authority = _load_authority(ref)
    root = canonical_absolute(store.root)
    if canonical_absolute(authority['root']) != root:
        raise ValueError('roadmap authority root mismatch')
    if authority['author_id'] == authority['receiver_id']:
        raise ValueError('roadmap authority not independent')
    observation = document['observation']
    if authority['roadmap_ref'] != observation['roadmap_ref']:
        raise ValueError('roadmap reference mismatch')
    if authority['owner'] != observation['owner']:
        raise ValueError('roadmap owner mismatch')
    if not _same_items(authority['item_bindings'], observation['items']):
        raise ValueError('roadmap item bindings differ from approval')
    subject = _subject(state, root, observation, canonical_digest(request))
    return _proof(controller_check, subject, authority)


def latest_binding_row(state):
    """最新 roadmap_binding/roadmap_successor 整信封行；行经既有信封规则复算。"""
    from agent_coop import roadmap_successor, store_lifecycle
    _data, rows, _by_key, _by_id = store_lifecycle._load_rows(state)
    best = None
    for row in rows:
        if row['document']['axis'] not in (AXIS, roadmap_successor.AXIS):
            continue
        if best is None or row['store_revision'] > best['store_revision']:
            best = row
    return best


def _authority_ref(state, row):
    """后继行生效后用其 new_authority_ref，否则保留 init config 锚。"""
    from agent_coop import roadmap_successor
    if row is not None and row['document']['axis'] == roadmap_successor.AXIS:
        return row['document']['observation']['new_authority_ref']
    return (state.get('config') or {}).get('roadmap_authority_ref')


def current_authority_ref(state):
    """当前 authority 引用：最新 successor.new_authority_ref，否则 init 锚。"""
    return _authority_ref(state, latest_binding_row(state))


def latest_binding(state):
    """最新绑定（含 successor）收据的 document；无则 None，保留原消费者。"""
    from agent_coop import roadmap_successor
    best = None
    for row in (state.get('data') or {}).get('lifecycle_receipts') or []:
        document = row.get('document') or {}
        if document.get('axis') not in (AXIS, roadmap_successor.AXIS):
            continue
        if best is None or row.get('store_revision', -1) > best[0]:
            best = (row.get('store_revision', -1), document)
    return None if best is None else best[1]


def currentness(state, root):
    """读取/动作前的当前性：unconfigured/unbound/ok/stale/unknown，不做写。"""
    config = state.get('config') or {}
    try:
        row = latest_binding_row(state)
    except (ValueError, ConfigError, TypeError):
        return 'stale'
    ref = _authority_ref(state, row)
    if ref is None:
        return 'unconfigured'
    try:
        authority = _load_authority(ref)
    except OSError:
        return 'unknown'
    except (ValueError, ConfigError, json.JSONDecodeError, TypeError):
        return 'stale'
    if canonical_digest(config) != state.get('config_digest'):
        return 'stale'
    if authority['author_id'] == authority['receiver_id']:
        return 'stale'
    if canonical_absolute(authority['root']) != canonical_absolute(root):
        return 'stale'
    if row is None:
        return 'unbound'
    observation = row['document']['observation']
    if (observation['roadmap_ref'] != authority['roadmap_ref']
            or observation['owner'] != authority['owner']
            or not _same_items(authority['item_bindings'], observation['items'])):
        return 'stale'
    return 'ok'


def require_current(store, state):
    """Store.begin 动作门：已配置 Roadmap 的根在未绑定/漂移/未知时零写拒绝。"""
    status = currentness(state, store.root)
    if status in ('stale', 'unknown', 'unbound'):
        raise ValueError(f'roadmap_source_{status}; begin withheld')
