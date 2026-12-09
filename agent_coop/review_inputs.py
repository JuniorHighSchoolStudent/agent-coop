"""Review input 合同、可执行 required-read plan 与新 prompt 绑定 owner。

只在 WorkSpec.input_refs 的 category=input_bundle 显式 JSON FileRef 承接
``review-input-contract/1``；无合法合同即旧 v1 raw delivery。计划在真实派生 WorkSpec
冻结后、reserve/pin/permit 前按真实源字节行段生成（首段 offset=1；末 LF 不造假行；
一行不可消费即 HOLD）。清单/prompt 由新 prompt 先生成并交给显式 manifest_factory
在旧 Runner pin 后惰性物化，绝不先跑旧 upstream 再改 argv。消费者只从受信
prompt/WorkSpec 重算同 plan，不以本地读取当模型 Read 证明，也不扩大 Read roots/tools。
"""
import copy
import hashlib
import json
import os
from collections.abc import Mapping
from pathlib import Path

from agent_coop import resource_policy
from agent_coop import terminal_provenance as prov
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute, write_json
from agent_coop.store import canonical_digest

CONTRACT_SCHEMA = 'review-input-contract/1'
CONTRACT_KEYS = frozenset({
    'schema', 'delivery_mode', 'prompt_template_ref', 'max_lines', 'max_bytes'})
DELIVERY_MODE = 'validated-final'
PLAN_SCHEMA = 'required-read-plan/1'
PLAN_MARKER = '#!agent-coop/required-read-plan/1'
PLAN_KEYS = frozenset({
    'schema', 'work_spec_ref', 'contract_ref', 'required_reads', 'requests'})
REQUEST_KEYS = frozenset({'tool', 'owner_path', 'sha256', 'offset', 'limit'})
_HEX = frozenset('0123456789abcdef')
_CONTRACT_FAMILY = 'review-input-contract'


def _file_ref(value):
    if not isinstance(value, dict) or set(value) != {'path', 'sha256'}:
        raise ConfigError('review_input_ref_invalid')
    path, sha = value['path'], value['sha256']
    if not isinstance(path, str) or not path or not Path(path).is_absolute():
        raise ConfigError('review_input_ref_invalid')
    if (not isinstance(sha, str) or len(sha) != 64
            or sha == '0' * 64 or any(char not in _HEX for char in sha)):
        raise ConfigError('review_input_ref_invalid')
    return {'path': path, 'sha256': sha}


def _same_ref(left, right):
    left, right = _file_ref(left), _file_ref(right)
    return left['path'] == right['path'] and left['sha256'] == right['sha256']


def _decode(data):
    from agent_coop.output_schema import strict_json
    try:
        return strict_json(data)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ConfigError('review_input_json_invalid') from exc


def _declares_contract(data):
    """只辨认对象顶层 schema 家族；这不是解析/修复或授信正文。"""
    text = data.decode('utf-8', errors='replace').lstrip('\ufeff \t\r\n')
    if not text.startswith('{'):
        return False
    decoder, depth, index = json.JSONDecoder(), 0, 0
    while index < len(text):
        char = text[index]
        if char == '"':
            try:
                token, end = decoder.raw_decode(text, index)
            except ValueError:
                return False
            tail = text[end:].lstrip()
            if depth == 1 and token == 'schema' and tail.startswith(':'):
                value = tail[1:].lstrip()
                if value.startswith('"' + _CONTRACT_FAMILY):
                    return True
                try:
                    value, _end = decoder.raw_decode(value)
                except ValueError:
                    value = None
                if isinstance(value, str) and value.startswith(_CONTRACT_FAMILY):
                    return True
            index = end
            continue
        if char in '{[':
            depth += 1
        elif char in '}]':
            depth -= 1
        index += 1
    return False


def _validate_contract(body):
    if not isinstance(body, dict) or set(body) != CONTRACT_KEYS:
        raise ConfigError('review_input_contract_shape')
    if body['schema'] != CONTRACT_SCHEMA:
        raise ConfigError('review_input_contract_version_unsupported')
    if body['delivery_mode'] != DELIVERY_MODE:
        raise ConfigError('review_input_mode_unsupported')
    _file_ref(body['prompt_template_ref'])
    for key in ('max_lines', 'max_bytes'):
        value = body[key]
        if isinstance(value, bool) or type(value) is not int or value < 1:
            raise ConfigError('review_input_limit_invalid')
    return copy.deepcopy(body)


def read_contract(ref):
    """按显式 FileRef 严格读回唯一合同；未知版本显式 unsupported，不静默降级。"""
    value = _file_ref(ref)
    try:
        data = resource_policy.read_ref(value)
    except (OSError, ValueError, TypeError) as exc:
        raise ConfigError('review_input_contract_unavailable') from exc
    return _validate_contract(_decode(data))


def _candidates(work_spec):
    """仅显式顶层 schema 声明触发 strictdecode；普通旧输入保持原样。"""
    if not isinstance(work_spec, dict):
        raise ConfigError('review_input_work_spec')
    inputs = work_spec.get('input_refs')
    if not isinstance(inputs, list):
        raise ConfigError('review_input_work_spec')
    found = []
    for item in inputs:
        if not isinstance(item, dict) or item.get('category') != 'input_bundle':
            continue
        ref = _file_ref(item.get('ref'))
        try:
            data = resource_policy.read_ref(ref)
        except (OSError, ValueError, TypeError) as exc:
            raise ConfigError('review_input_unavailable') from exc
        if not _declares_contract(data):
            continue
        body = _decode(data)
        found.append((ref, _validate_contract(body)))
    if len(found) > 1:
        raise ConfigError('review_input_contract_ambiguous')
    return found[0] if found else None


def load_contract(work_spec):
    """返回唯一显式合同正文；无合同返回 None（旧 v1 保持 raw delivery）。"""
    found = _candidates(work_spec)
    return None if found is None else found[1]


def load_contract_ref(work_spec):
    """返回 (contract FileRef, 正文) 或 None；重复/未知版本/malformed 均拒。"""
    return _candidates(work_spec)


def _spec_of(ref):
    value = _file_ref(ref)
    try:
        from agent_coop import project_execution_contracts as contracts
        return contracts.validate_work_spec(_decode(resource_policy.read_ref(value)))
    except ConfigError:
        raise
    except (OSError, ValueError, TypeError) as exc:
        raise ConfigError('review_plan_work_spec') from exc


def _line_sizes(data):
    """真实源行字节（含 CRLF/LF 终止符）；末 LF 不产生额外空行。"""
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ConfigError('review_input_encoding') from exc
    if '\r' in text.replace('\r\n', ''):
        raise ConfigError('review_input_encoding')
    parts = text.split('\n')
    has_lf = text.endswith('\n')
    if len(parts) > 1 and parts[-1] == '' and has_lf:
        parts = parts[:-1]
    sizes = []
    for index, part in enumerate(parts):
        crlf = part.endswith('\r')
        content = part[:-1] if crlf else part
        terminated = index < len(parts) - 1 or has_lf
        terminator = (2 if crlf else 1) if terminated else 0
        sizes.append(len(content.encode('utf-8')) + terminator)
    return sizes


def _segments(sizes, max_lines, max_bytes):
    for value in (max_lines, max_bytes):
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ConfigError('review_input_limit_invalid')
    result, start, total = [], 0, len(sizes)
    while start < total:
        end, size = start, 0
        while end < total and (end - start) < max_lines:
            addition = sizes[end]
            if size + addition > max_bytes:
                if end == start:
                    raise ConfigError('review_input_line_unconsumable')
                break
            size += addition
            end += 1
        result.append((start + 1, end - start))
        start = end
    return result


def _requests(required, max_lines, max_bytes):
    requests, seen = [], set()
    for item in required:
        if not isinstance(item, dict) or item.get('tool') != 'Read':
            raise ConfigError('review_input_tool')
        owner_path, sha = item.get('owner_path'), item.get('sha256')
        if (owner_path, sha) in seen:
            continue
        seen.add((owner_path, sha))
        try:
            data = resource_policy.read_ref({'path': owner_path, 'sha256': sha})
        except (OSError, ValueError, TypeError) as exc:
            raise ConfigError('review_input_read_unavailable') from exc
        for offset, limit in _segments(_line_sizes(data), max_lines, max_bytes):
            requests.append({'tool': 'Read', 'owner_path': owner_path,
                             'sha256': sha, 'offset': offset, 'limit': limit})
    return requests


def build_read_plan(work_spec, contract_ref, *, resolved_work_spec_ref):
    """在真实冻结 WorkSpec 上生成恰闭合、全覆盖、无重叠的可执行读计划。"""
    found = load_contract_ref(work_spec)
    if found is None:
        raise ConfigError('review_input_contract_missing')
    contract_ref_value, contract = found
    if not _same_ref(contract_ref, contract_ref_value):
        raise ConfigError('review_input_contract_ref')
    work_spec_ref = _file_ref(resolved_work_spec_ref)
    if canonical_digest(_spec_of(work_spec_ref)) != canonical_digest(work_spec):
        raise ConfigError('review_input_work_spec')
    try:
        categories, stage = prov.required_categories(work_spec)
    except ValueError as exc:
        raise ConfigError('review_input_stage') from exc
    if stage != 'review':
        raise ConfigError('review_input_stage')
    required = prov.build_required_reads(work_spec, categories)
    requests = _requests(required, contract['max_lines'], contract['max_bytes'])
    return {'schema': PLAN_SCHEMA, 'work_spec_ref': work_spec_ref,
            'contract_ref': contract_ref_value, 'required_reads': required,
            'requests': requests}


def _validate_request(request):
    if not isinstance(request, dict) or set(request) != REQUEST_KEYS:
        raise ConfigError('review_plan_request_shape')
    if request['tool'] != 'Read':
        raise ConfigError('review_plan_tool')
    path, sha = request['owner_path'], request['sha256']
    if (not isinstance(path, str) or not path or not Path(path).is_absolute()
            or not isinstance(sha, str) or len(sha) != 64
            or any(char not in _HEX for char in sha)):
        raise ConfigError('review_plan_request_shape')
    for key in ('offset', 'limit'):
        value = request[key]
        if isinstance(value, bool) or type(value) is not int or value < 1:
            raise ConfigError('review_plan_request_shape')


def _validate_plan(plan):
    if not isinstance(plan, dict) or set(plan) != PLAN_KEYS:
        raise ConfigError('review_plan_shape')
    if plan.get('schema') != PLAN_SCHEMA:
        raise ConfigError('review_plan_shape')
    _file_ref(plan['work_spec_ref'])
    _file_ref(plan['contract_ref'])
    for key in ('required_reads', 'requests'):
        if not isinstance(plan[key], list) or not plan[key]:
            raise ConfigError('review_plan_shape')
    for request in plan['requests']:
        _validate_request(request)


def require_prompt_plan(work_spec, prompt, *, resolved_work_spec_ref=None):
    """只从受信 prompt/WorkSpec 重核：唯一读计划行、ref 权限/hash/范围全等重算。"""
    found = load_contract_ref(work_spec)
    if found is None:
        return None
    contract_ref, contract = found
    try:
        _categories, stage = prov.required_categories(work_spec)
    except ValueError:
        stage = None
    if stage != 'review':
        return None
    if not isinstance(prompt, str) or not prompt:
        raise ConfigError('review_prompt_invalid')
    try:
        template = resource_policy.read_ref(
            _file_ref(contract['prompt_template_ref'])).decode('utf-8')
    except (OSError, ValueError, TypeError, UnicodeDecodeError) as exc:
        raise ConfigError('review_prompt_template_unavailable') from exc
    if not prompt.startswith(template):
        raise ConfigError('review_prompt_template_mismatch')
    lines = [line for line in prompt.split('\n') if line.startswith(PLAN_MARKER)]
    if len(lines) != 1:
        raise ConfigError('review_prompt_plan_line')
    tail = lines[0][len(PLAN_MARKER):].strip(' \t')
    if not tail:
        raise ConfigError('review_prompt_plan_line')
    plan_ref = _file_ref(_decode(tail.encode('utf-8')))
    try:
        plan = _decode(resource_policy.read_ref(plan_ref))
    except (OSError, ValueError, TypeError) as exc:
        raise ConfigError('review_plan_unavailable') from exc
    _validate_plan(plan)
    if resolved_work_spec_ref is not None:
        if not _same_ref(_file_ref(resolved_work_spec_ref), plan['work_spec_ref']):
            raise ConfigError('review_plan_work_spec')
    if not _same_ref(plan['contract_ref'], contract_ref):
        raise ConfigError('review_plan_contract')
    if canonical_digest(_spec_of(plan['work_spec_ref'])) != canonical_digest(work_spec):
        raise ConfigError('review_plan_work_spec')
    expected = build_read_plan(work_spec, contract_ref,
                               resolved_work_spec_ref=plan['work_spec_ref'])
    if canonical_digest(expected) != canonical_digest(plan):
        raise ConfigError('review_plan_mismatch')
    return None


def _freeze_bytes(path, data):
    from agent_coop.paths import _reject_reparse_chain
    target = Path(path)
    _reject_reparse_chain(target.absolute())
    target.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0)
    try:
        handle = os.open(target, flags, 0o666)
    except FileExistsError:
        try:
            existing = target.read_bytes()
        except OSError as exc:
            raise ConfigError('review_artifact_unreadable') from exc
        if existing != data:
            raise ConfigError('review_artifact_conflict')
    else:
        with os.fdopen(handle, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    return {'path': canonical_absolute(path),
            'sha256': hashlib.sha256(data).hexdigest()}


def _freeze_json(path, value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':')).encode('utf-8')
    target = Path(path)
    try:
        write_json(target, value, exclusive=True)
    except FileExistsError:
        try:
            existing = target.read_bytes()
        except OSError as exc:
            raise ConfigError('review_artifact_unreadable') from exc
        if existing != data:
            raise ConfigError('review_artifact_conflict')
    return {'path': canonical_absolute(path),
            'sha256': hashlib.sha256(data).hexdigest()}


def _tag(work_ref):
    return hashlib.sha256(work_ref.encode('utf-8')).hexdigest()[:16]


def _compose_prompt(contract, plan_ref):
    try:
        template = resource_policy.read_ref(
            _file_ref(contract['prompt_template_ref'])).decode('utf-8')
    except (OSError, ValueError, TypeError, UnicodeDecodeError) as exc:
        raise ConfigError('review_prompt_template_unavailable') from exc
    line = PLAN_MARKER + ' ' + json.dumps(
        plan_ref, sort_keys=True, separators=(',', ':'))
    base = template if template.endswith('\n') else template + '\n'
    return base + '\n' + line + '\n'


def _attributed(store, state, parent_work_ref, factory):
    """核 factory 真实 CodeBinding/FileRef 沿已收 registration SourceUse 归因。"""
    from agent_coop import work_dispatch
    try:
        registered = work_dispatch.read_registered_work(store, state, parent_work_ref)
        record = registered.get('registration_record')
    except (ConfigError, ValueError, KeyError) as exc:
        raise ConfigError('review_input_source_use_unproven') from exc
    document = record.get('document') if isinstance(record, dict) else None
    observation = document.get('observation') if isinstance(document, dict) else None
    if not isinstance(observation, dict):
        raise ConfigError('review_input_source_use_unproven')
    try:
        source_use = _decode(resource_policy.read_ref(
            _file_ref(observation.get('source_use_ref'))))
    except (ConfigError, OSError, ValueError, TypeError) as exc:
        raise ConfigError('review_input_source_use_unproven') from exc
    refs = source_use.get('source_refs') if isinstance(source_use, dict) else None
    if not isinstance(refs, list) or not refs:
        raise ConfigError('review_input_source_use_unproven')
    keys = set()
    for ref in refs:
        value = _file_ref(ref)
        keys.add((canonical_absolute(value['path']), value['sha256']))
    try:
        binding = resource_policy.controller_binding(factory)
    except (OSError, TypeError, ValueError) as exc:
        raise ConfigError('review_input_factory_unproven') from exc
    actual = (canonical_absolute(binding['path']), binding['sha256'])
    if actual not in keys:
        raise ConfigError('review_input_factory_unattributed')


class ReviewInputProvider:
    """包装既有 base_provider；仅新合同 review model 子席，经显式 factory 重绑 manifest。"""

    def __init__(self, base_provider, contract_ref, *, manifest_factory=None):
        if not callable(base_provider):
            raise ValueError('review_input_base_provider_required')
        if manifest_factory is not None and not callable(manifest_factory):
            raise ValueError('review_input_manifest_factory_invalid')
        self._base = base_provider
        self._contract_ref = _file_ref(contract_ref)
        self._manifest_factory = manifest_factory

    def __call__(self, store, state, work_ref):
        proposal = self._base(store, state, work_ref)
        if not isinstance(proposal, dict):
            return proposal
        state = store.read()
        from agent_coop import lifecycle_axes, work_dispatch
        from agent_coop import project_execution_read as reader
        try:
            registered = work_dispatch.read_registered_work(store, state, work_ref)
        except (ConfigError, ValueError, KeyError):
            return proposal
        template = registered.get('work_spec')
        if not isinstance(template, dict) or template.get('execution_kind') != 'model':
            return proposal
        group = lifecycle_axes.review_group(state, work_ref)
        if group is None:
            return proposal
        found = load_contract_ref(template)
        if found is None:
            return proposal
        contract_ref, contract = found
        if not _same_ref(contract_ref, self._contract_ref):
            raise ConfigError('review_input_contract_ref')
        if self._manifest_factory is None:
            raise ConfigError('review_input_manifest_factory_required')
        _attributed(store, state, group['parent'], self._manifest_factory)
        derived = reader.resolve_registered_work(
            store, state, registered['work_spec_ref'],
            parent_work_ref=group['parent'],
            delivery_record_digest=proposal.get('delivery_record_digest'),
            verification_refs=proposal.get('verification_refs'))
        from agent_coop import delivery_view
        delivery = next(item['ref'] for item in derived['input_refs']
                        if item['category'] == 'delivery')
        actual_view = delivery_view.materialize_author_final_view(
            store, proposal['delivery_record_digest'],
            output_path=delivery['path'], contract_ref=contract_ref)
        if actual_view != delivery:
            raise ConfigError('review_input_delivery_mismatch')
        work_spec_path = proposal.get('work_spec_path')
        if not isinstance(work_spec_path, str) or not work_spec_path:
            raise ConfigError('review_input_spec_path')
        # 先以同 trusted resolver 冻结派生 WorkSpec；已存在必须同字节，不利用旧 _freeze 缺核。
        spec_ref = _freeze_json(work_spec_path, derived)
        plan = build_read_plan(derived, contract_ref,
                               resolved_work_spec_ref=spec_ref)
        folder = Path(delivery['path']).parent
        tag = _tag(derived['work_ref'])
        plan_ref = _freeze_json(
            folder / ('review-read-plan-' + tag + '.json'), plan)
        prompt = _compose_prompt(contract, plan_ref)
        prompt_ref = _freeze_bytes(
            folder / ('review-prompt-' + tag + '.txt'), prompt.encode('utf-8'))
        require_prompt_plan(derived, prompt, resolved_work_spec_ref=spec_ref)
        manifest = self._manifest_factory(
            store, work_ref, work_spec_ref=spec_ref, prompt_ref=prompt_ref,
            original_proposal=proposal)
        if not isinstance(manifest, Mapping):
            raise ConfigError('review_input_manifest_factory_result')
        result = dict(proposal)
        result['manifest'] = manifest
        return result


__all__ = [
    'CONTRACT_SCHEMA', 'PLAN_SCHEMA', 'PLAN_MARKER', 'load_contract',
    'load_contract_ref', 'read_contract', 'build_read_plan',
    'require_prompt_plan', 'ReviewInputProvider']
