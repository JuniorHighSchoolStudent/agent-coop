"""Review author final view：从正式已收 author terminal 派生可重算、非权威 view。

范围：只按 Store 中的 typed-terminals 准确 record_digest 重新核 author terminal、完整
膨胀摘要、正式 stop/native/capture 双 SHA、受信 profile 重 parse，并以原 stdout 的
parsed.raw_text UTF8 SHA 精确对齐 terminal/observed/seal 三处 final 摘要。派生 view
只写已批准证据域（author 原 log_dir）内的独占文件，冲突即拒、同字节幂等；绝不移交、
strip、unwrap 或采信模型自报终文。不写 Store、不改原 stop/raw/seal。
"""
import hashlib
import json
from pathlib import Path

from agent_coop import resource_policy
from agent_coop import terminal_provenance as prov
from agent_coop.authority_guard import ConfigError
from agent_coop.paths import canonical_absolute, write_json
from agent_coop.store import canonical_digest

VIEW_SCHEMA = 'review-author-final-view/1'
VIEW_NAME = 'review-author-final-view.json'


def _digest(value):
    if not prov.is_digest(value):
        raise ConfigError('delivery_terminal_unproven')
    return value


def _terminal(state, digest):
    data = state.get('data') if isinstance(state, dict) else None
    rows = data.get('typed_terminals') if isinstance(data, dict) else None
    if not isinstance(rows, list):
        raise ConfigError('delivery_terminal_unproven')
    matches = [row for row in rows
               if isinstance(row, dict) and row.get('record_digest') == digest]
    if len(matches) != 1:
        raise ConfigError('delivery_terminal_unproven')
    row = matches[0]
    body = {key: value for key, value in row.items() if key != 'record_digest'}
    if row['record_digest'] != canonical_digest(body):
        raise ConfigError('delivery_terminal_unproven')
    document = row.get('document')
    if not isinstance(document, dict):
        raise ConfigError('delivery_terminal_unproven')
    return row, document


def _capture(observation):
    try:
        capture = prov.validate_capture(observation.get('capture'))
    except ValueError as exc:
        raise ConfigError('delivery_capture_unproven') from exc
    for key in ('stdout', 'stderr'):
        try:
            data = resource_policy.read_ref(capture[key + '_ref'])
        except (OSError, ValueError, TypeError) as exc:
            raise ConfigError('delivery_capture_unproven') from exc
        if hashlib.sha256(data).hexdigest() != capture[key + '_sha256']:
            raise ConfigError('delivery_capture_unproven')
    return capture


def _profile(store, permit_digest, seal):
    from agent_coop import adapters
    from agent_coop import profile_launch_runtime
    try:
        trusted = profile_launch_runtime.read_model_profile(store, permit_digest)
    except (ConfigError, ValueError, OSError, TypeError) as exc:
        raise ConfigError('delivery_profile_unproven') from exc
    seal_pin, seal_code = adapters.profile_pin(seal.get('profile'), 'delivery_profile')
    trusted_pin, trusted_code = adapters.profile_pin(trusted, 'delivery_profile')
    if (seal_code is not None or trusted_code is not None
            or not adapters.same_profile_pin(seal_pin, trusted_pin)):
        raise ConfigError('delivery_profile_unproven')
    return trusted


def _author(store, terminal_digest):
    """按准确 digest 重核正式 author terminal 及其 stop/raw/profile/final 全链。"""
    from agent_coop import adapters, pipeline_runtime
    from agent_coop import project_execution_read as reader
    digest = _digest(terminal_digest)
    state = store.read()
    _row, document = _terminal(state, digest)
    if document.get('authority_scope') != 'pipeline_execution':
        raise ConfigError('delivery_terminal_not_author')
    receipt_digest = document.get('execution_receipt_digest')
    if not prov.is_digest(receipt_digest):
        raise ConfigError('delivery_stop_unproven')
    receipt = reader.read_execution_receipt(store, receipt_digest)
    observation = reader.document(receipt).get('observation')
    if not isinstance(observation, dict):
        raise ConfigError('delivery_stop_unproven')
    capture = _capture(observation)
    if capture['stdout_sha256'] != document.get('stdout_sha256'):
        raise ConfigError('delivery_capture_unproven')
    try:
        prov.validate_native_stop(reader.read_native_stop(store, receipt_digest))
    except (ValueError, ConfigError) as exc:
        raise ConfigError('delivery_stop_unproven') from exc
    permit_digest = observation.get('permit_record_digest')
    permit = reader.read_permit(store, permit_digest)
    work_spec, manifest = permit['work_spec'], permit['launch_manifest']
    try:
        _categories, stage = prov.required_categories(work_spec)
    except ValueError as exc:
        raise ConfigError('delivery_terminal_not_author') from exc
    if stage != 'author':
        raise ConfigError('delivery_terminal_not_author')
    policy = reader.read_pipeline_policy(store, permit_digest)
    try:
        terminal = pipeline_runtime._author_terminal(state, policy)
    except ValueError as exc:
        raise ConfigError('delivery_terminal_unproven') from exc
    if terminal.get('record_digest') != digest:
        raise ConfigError('delivery_terminal_not_author')
    log_dir = manifest.get('log_dir')
    if not isinstance(log_dir, str):
        raise ConfigError('delivery_log_dir_unproven')
    seal, code = prov.load_seal(str(Path(log_dir) / prov.SEAL_NAME))
    if code is not None or seal is None:
        raise ConfigError('delivery_seal_unproven')
    prov.validate_seal_v2(seal)
    prov.verify_typed_bindings(document, seal)
    profile = _profile(store, permit_digest, seal)
    stdout = resource_policy.read_ref(capture['stdout_ref'])
    try:
        parsed = adapters.parse(profile, stdout.decode('utf-8'), seal['session_id'])
    except (OSError, ValueError, TypeError) as exc:
        raise ConfigError('delivery_parse_unproven') from exc
    final_text = parsed.get('raw_text')
    if not isinstance(final_text, str) or not final_text:
        raise ConfigError('delivery_final_missing')
    final_sha = hashlib.sha256(final_text.encode('utf-8')).hexdigest()
    if not (final_sha == document.get('seal_final_sha256')
            == document.get('observed_final_sha256')
            == seal.get('seal_final_sha256')):
        raise ConfigError('delivery_final_unproven')
    for key in ('work_ref', 'attempt_id', 'session_id'):
        if not isinstance(document.get(key), str) or not document[key]:
            raise ConfigError('delivery_terminal_unproven')
    return {'document': document, 'log_dir': log_dir,
            'final_text': final_text, 'final_sha256': final_sha}


def _body(terminal_digest, context):
    document = context['document']
    return {'schema': VIEW_SCHEMA, 'authoritative': False,
            'terminal_digest': terminal_digest,
            'work_ref': document['work_ref'], 'attempt_id': document['attempt_id'],
            'session_id': document['session_id'],
            'final_sha256': context['final_sha256'],
            'final_text': context['final_text']}


def _view(store, terminal_digest, contract_ref):
    from agent_coop import review_inputs
    contract = review_inputs.read_contract(contract_ref)
    if contract.get('delivery_mode') != 'validated-final':
        raise ConfigError('delivery_mode_unsupported')
    context = _author(store, terminal_digest)
    body = _body(_digest(terminal_digest), context)
    data = json.dumps(body, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':')).encode('utf-8')
    return body, data, context['log_dir']


def _under(target, root):
    current = Path(target)
    for parent in (current, *current.parents):
        if parent == Path(root):
            return True
    return False


def expected_author_final_view(store, terminal_digest, *, contract_ref):
    """只读重算派生 Ref；不把本地计算当模型观察，也不写文件。"""
    _body_value, data, log_dir = _view(store, terminal_digest, contract_ref)
    path = canonical_absolute(Path(log_dir) / VIEW_NAME)
    return {'path': path, 'sha256': hashlib.sha256(data).hexdigest()}


def _write_exclusive(path, body, data):
    """复用原 safe JSON writer；其规范字节恰与派生 view 相同。"""
    try:
        write_json(path, body, exclusive=True)
    except FileExistsError:
        try:
            existing = Path(path).read_bytes()
        except OSError as exc:
            raise ConfigError('delivery_view_unreadable') from exc
        if existing != data:
            raise ConfigError('delivery_view_conflict')


def materialize_author_final_view(store, terminal_digest, *, output_path,
                                  contract_ref):
    """独占派生非权威 final view；冲突拒、同字节幂等，返回真实 FileRef。"""
    body, data, log_dir = _view(store, terminal_digest, contract_ref)
    try:
        root = canonical_absolute(log_dir)
        target = canonical_absolute(output_path)
    except (OSError, ValueError, TypeError) as exc:
        raise ConfigError('delivery_output_path_unapproved') from exc
    if not _under(target, root):
        raise ConfigError('delivery_output_path_unapproved')
    try:
        _write_exclusive(target, body, data)
    except OSError as exc:
        raise ConfigError('delivery_view_unwritable') from exc
    return {'path': target, 'sha256': hashlib.sha256(data).hexdigest()}


def read_author_final_view(store, terminal_digest, *, view_ref, contract_ref):
    """重核 terminal 全链后读回 view bytes；view 必须逐字节等于本次重算。"""
    _body_value, data, _log_dir = _view(store, terminal_digest, contract_ref)
    try:
        ref = prov.file_ref(view_ref)
        actual = resource_policy.read_ref(ref)
    except (ValueError, OSError, TypeError) as exc:
        raise ConfigError('delivery_view_unproven') from exc
    if actual != data:
        raise ConfigError('delivery_view_mismatch')
    return actual


__all__ = [
    'VIEW_SCHEMA', 'VIEW_NAME', 'materialize_author_final_view',
    'read_author_final_view']
