"""受权 schema 单一 owner：prompt marker、严格 FileRef/schema 与输出验证。

native 首行 directive 保持精确字节；新 schema 只认第二行
``#!agent-coop/json-schema-ref/1`` 后接严格两键 FileRef。普通 prompt 正文即使
写有 schema 文本也不激活。schema 仅经该 FileRef 读取一次授权字节；不使用网络、
外部 file/URL 或 ``$id`` 解析；缺成熟 jsonschema 时显式 unsupported，不 fallback。
"""
import copy
import json
import re

NATIVE_DIRECTIVE = '#!agent-coop/native-json-object/1\n'
SCHEMA_REF_MARKER = '#!agent-coop/json-schema-ref/1'
DRAFT7_URI = 'http://json-schema.org/draft-07/schema#'
GENERIC_SCHEMA = {'type': 'object'}
_MARKER_PREFIX = '#!agent-coop/'
_HEX64 = re.compile('[0-9a-f]{64}')
_BOM = b'\xef\xbb\xbf'


class OutputSchemaUnsupported(ValueError):
    """成熟 jsonschema 库缺失；不退回自制评估器。"""

    code = 'output_schema_unsupported'

    def __init__(self):
        super().__init__(self.code)


def _jsonschema():
    try:
        import jsonschema
    except ImportError as exc:
        raise OutputSchemaUnsupported() from exc
    return jsonschema


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate JSON key: {key}')
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError(f'nonfinite JSON constant: {value}')


def _finite_float(value):
    number = float(value)
    if number != number or number in (float('inf'), float('-inf')):
        raise ValueError(f'nonfinite JSON number: {value}')
    return number


def strict_json(text):
    """严格 JSON 解析：拒 duplicate keys/NaN/Infinity，保留原值不转换清洗。"""
    if isinstance(text, (bytes, bytearray)):
        try:
            text = bytes(text).decode('utf-8')
        except UnicodeDecodeError as exc:
            raise ValueError('output_schema_json_encoding') from exc
    if not isinstance(text, str):
        raise TypeError('strict_json expects str or bytes')
    try:
        return json.loads(text, object_pairs_hook=_unique_object,
                          parse_constant=_reject_constant,
                          parse_float=_finite_float)
    except ValueError as exc:
        raise ValueError('output_schema_json_invalid') from exc


def _reject_nonfinite(value, code):
    if isinstance(value, float) and (
            value != value or value in (float('inf'), float('-inf'))):
        raise ValueError(code)
    if isinstance(value, dict):
        for item in value.values():
            _reject_nonfinite(item, code)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _reject_nonfinite(item, code)


def _local_pointer(ref):
    return isinstance(ref, str) and (ref == '#' or ref.startswith('#/'))


def _scan_schema(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError('output_schema_invalid')
            if key == '$id':
                raise ValueError('output_schema_id_forbidden')
            if key == '$schema' and item != DRAFT7_URI:
                raise ValueError('output_schema_dialect_unsupported')
            if key == '$ref' and not _local_pointer(item):
                raise ValueError('output_schema_ref_forbidden')
            _scan_schema(item)
    elif isinstance(value, list):
        for item in value:
            _scan_schema(item)


def validate_schema(schema):
    """校验并返回独立 schema 深拷贝，供 leaf ``--json-schema`` 复用。"""
    if not isinstance(schema, dict):
        raise ValueError('output_schema_invalid')
    if schema.get('$schema') != DRAFT7_URI:
        raise ValueError('output_schema_dialect_unsupported')
    _scan_schema(schema)
    _reject_nonfinite(schema, 'output_schema_invalid')
    jsonschema = _jsonschema()
    try:
        jsonschema.Draft7Validator.check_schema(schema)
    except jsonschema.exceptions.SchemaError as exc:
        raise ValueError('output_schema_invalid') from exc
    return copy.deepcopy(schema)


def _file_ref(value):
    if not isinstance(value, dict) or set(value) != {'path', 'sha256'}:
        raise ValueError('output_schema_ref_invalid')
    path, sha256 = value['path'], value['sha256']
    if (not isinstance(path, str) or not path
            or not isinstance(sha256, str) or not _HEX64.fullmatch(sha256)):
        raise ValueError('output_schema_ref_invalid')
    return {'path': path, 'sha256': sha256}


def _read_ref(ref):
    from agent_coop import resource_policy
    try:
        data = resource_policy.read_ref(ref)
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError('output_schema_ref_invalid') from exc
    if data.startswith(_BOM):
        raise ValueError('output_schema_ref_encoding')
    try:
        data.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError('output_schema_ref_encoding') from exc
    return data


def schema_from_prompt(prompt):
    """返回 prompt 绑定的 schema；无 native 返回 None，旧 native 为 generic。"""
    if not isinstance(prompt, str) or not prompt.startswith(NATIVE_DIRECTIVE):
        return None
    body = prompt[len(NATIVE_DIRECTIVE):]
    if not body:
        return copy.deepcopy(GENERIC_SCHEMA)
    newline = body.find('\n')
    line = body if newline < 0 else body[:newline]
    if not line.startswith(_MARKER_PREFIX):
        return copy.deepcopy(GENERIC_SCHEMA)
    if '\r' in line or not line.startswith(SCHEMA_REF_MARKER):
        raise ValueError('output_schema_directive_unknown')
    tail = line[len(SCHEMA_REF_MARKER):]
    if not tail or tail[0] not in ' \t{':
        raise ValueError('output_schema_directive_unknown')
    if newline < 0:
        raise ValueError('output_schema_directive_line')
    ref = _file_ref(strict_json(tail.strip(' \t')))
    text = _read_ref(ref).decode('utf-8')
    schema = strict_json(text)
    if not isinstance(schema, dict):
        raise ValueError('output_schema_invalid')
    return validate_schema(schema)


def validate_output(prompt, value):
    """按同一受信 prompt 的 schema 验证原对象；不剥壳、不转换、不清洗。

    字段名完全由项目 schema 决定；旧 generic 只保持对象门，不额外 hardcode
    任何字段名。显式 schema 的允许/拒绝也全部交给 Draft7Validator。
    """
    schema = schema_from_prompt(prompt)
    if schema is None:
        return None
    _reject_nonfinite(value, 'output_schema_instance_invalid')
    if schema == GENERIC_SCHEMA:
        if not isinstance(value, dict):
            raise ValueError('output_schema_object_required')
        return None
    jsonschema = _jsonschema()
    try:
        jsonschema.Draft7Validator(schema).validate(value)
    except jsonschema.exceptions.ValidationError as exc:
        raise ValueError('output_schema_instance_invalid') from exc
    return None


def require_receipt(store, receipt):
    """PE typed 读回消费者薄门：只认已核 permit 的 promptRef，不信 caller/raw。"""
    from agent_coop import adapters, project_execution
    from agent_coop import project_execution_read as reader, resource_policy
    document = receipt.get('document') if isinstance(receipt, dict) else None
    if not isinstance(document, dict):
        raise ValueError('execution_receipt_unproven')
    observation = document.get('observation')
    if not isinstance(observation, dict):
        raise ValueError('execution_receipt_unproven')
    permit_digest = observation.get('permit_record_digest')
    if not isinstance(permit_digest, str):
        return None
    permit = reader.read_permit(store, permit_digest)
    manifest = permit['launch_manifest']
    if manifest.get('execution_kind') != 'model':
        return None
    try:
        prompt_data = resource_policy.read_ref(manifest['prompt_ref'])
        prompt = prompt_data.decode('utf-8')
    except (UnicodeDecodeError, OSError, TypeError, ValueError) as exc:
        raise ValueError('output_schema_prompt_invalid') from exc
    schema = schema_from_prompt(prompt)
    if schema is None or schema == GENERIC_SCHEMA:
        return None
    capture = observation.get('capture')
    if not isinstance(capture, dict):
        raise ValueError('output_schema_capture_missing')
    stdout_ref = capture.get('stdout_ref')
    if not isinstance(stdout_ref, dict):
        raise ValueError('output_schema_capture_missing')
    raw = resource_policy.read_ref(stdout_ref)
    profile = project_execution.read_model_profile(store, permit_digest)
    adapters.parse(profile, raw.decode('utf-8'), manifest['session_id'],
                   prompt=prompt)
    return None


__all__ = [
    'NATIVE_DIRECTIVE', 'SCHEMA_REF_MARKER', 'DRAFT7_URI', 'GENERIC_SCHEMA',
    'OutputSchemaUnsupported', 'schema_from_prompt', 'validate_output',
    'strict_json', 'validate_schema', 'require_receipt',
]
