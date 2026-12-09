"""CodeBuddy 2.179.3：command/parse 迁移 + v2 mandatory Read 证明入口。

command/parse 精确承接旧 ``adapters._codebuddy_command``/``_parse_codebuddy`` 的
argv、DTO、v1 coverage 与 model/session 校验；旧公共/私有名仍由 adapters 兼容导出。
package/raw/parsed 绑定与 2.179.3 renderer Read 证明实现在
``agent_coop.codebuddy_read_proof``，本模块按原语义重导出 prove_required_reads
与全部共享 helper，保持原模块顶层符号集合不变。
"""
import copy
import hashlib
import json
from pathlib import Path

from agent_coop import output_schema, runtime_profiles
from agent_coop.codebuddy_read_proof import (
    prove_required_reads, _ProofError, _PACKAGE_NAME, _PACKAGE_VERSION,
    _READ_TOOL, _ARROW, _reject_nonfinite, _finite_float, _capture_events,
    _prove_reads, _canonical_target, _safe_target, _read_source,
    _render_source, _rendered_text, _verify_package)

_NATIVE_OBJECT_SCHEMA = {'type': 'object'}
_NATIVE_OUTPUT_TOOL = 'StructuredOutput'


def command(profile, prompt, session_id, *, schema=None):
    """旧 CodeBuddy argv 精确迁移；settings/strictMCP/工具/权限边界不变。

    schema=None 保持旧 argv 逐字；generic 或已受验证项目 schema 追加
    --json-schema 与 side-effect-free StructuredOutput 到 --tools/--allowedTools，
    不增加 Read/Write/Edit/Shell/MCP/FS 权限；非法 schema 显式拒。
    """
    if schema is not None and schema != _NATIVE_OBJECT_SCHEMA:
        schema = output_schema.validate_schema(schema)
    if 'max_turns' not in profile:
        raise ValueError('max_turns must be a positive integer')
    max_turns = profile['max_turns']
    if max_turns is not None and (
            not isinstance(max_turns, int) or isinstance(max_turns, bool)
            or max_turns <= 0):
        raise ValueError('max_turns must be a positive integer')
    tools = list(profile.get('tools') or [])
    if schema is not None and _NATIVE_OUTPUT_TOOL not in tools:
        tools = tools + [_NATIVE_OUTPUT_TOOL]
    permissions = runtime_profiles.validate_permissions(profile)
    argv = [
        profile['executable'],
        profile['entry'],
        '-p', prompt,
        '--model', profile['model'],
        '--session-id', session_id,
        '--tools', ','.join(tools),
        '--permission-mode', 'dontAsk',
        '--setting-sources', 'none',
        '--disallowedTools', 'Bash',
        '--disallowedTools', 'PowerShell',
        '--strict-mcp-config',
        '--mcp-config', '{"mcpServers":{}}',
    ]
    if max_turns is not None:
        argv += ['--max-turns', str(max_turns)]
    argv += ['--output-format', 'stream-json', '--verbose']
    for tool in tools:
        if tool in ('Read', 'Glob', 'Grep'):
            argv += ['--allowedTools', tool]
    for path in permissions['write_files']:
        argv += ['--allowedTools', f'Write({path})']
        argv += ['--allowedTools', f'Edit({path})']
    if schema is not None:
        argv += ['--json-schema', json.dumps(schema, separators=(',', ':')),
                 '--allowedTools', _NATIVE_OUTPUT_TOOL]
    return argv


def parse(profile, stdout, session_id):
    """严格 stream-json 解析精确迁移；DTO/v1 coverage 不变（common helper 复用）。

    严格核唯一 init/result、正确 model 与 init/final 双 session、is_error=false、
    duplicate JSON keys/NaN/Infinity/nonobject 拒；原生 structured_output 字段存在
    时必须为有效对象并产生非空权威终文，不回退 result；缺少时仅接受旧整串 JSONObject。
    """
    from agent_coop import adapters
    (init, init_count, result_event, result_count, observed,
     tool_uses, tool_results, tool_errors, tool_errors_unknown) = _collect_stream(stdout)
    if init_count != 1 or init is None:
        raise ValueError('exactly one init event required')
    if result_count != 1 or result_event is None:
        raise ValueError('exactly one result event required')
    actual_model = init.get('model')
    actual_session = init.get('session_id')
    if actual_model != profile.get('model'):
        raise ValueError(f'model mismatch: {actual_model}')
    if actual_session != session_id:
        raise ValueError(f'session mismatch: {actual_session}')
    if result_event.get('session_id') != actual_session:
        raise ValueError('final session mismatch')
    if result_event.get('is_error') is not False:
        raise ValueError('result is_error must be explicitly false')
    native = 'structured_output' in result_event
    result, raw_text = _authoritative_result(result_event)
    _check_native_tools(profile, observed, native)
    return {
        'adapter': 'codebuddy',
        'requested_model': profile.get('model'),
        'actual_model': actual_model,
        'requested_session_id': session_id,
        'session_id': actual_session,
        'result': result,
        'raw_text': raw_text,
        'exit_code': 0,
        'observed_tool_calls': observed,
        'observed_tool_results': adapters._pair_tool_results(
            tool_uses, tool_results),
        'init_catalog': init.get('tools'),
        'tool_errors': tool_errors,
        'tool_errors_unknown': tool_errors_unknown,
        'tool_summary': adapters._tool_summary(
            observed, tool_errors, tool_errors_unknown),
        'permission_scope': adapters.PERMISSION_SCOPE,
    }


def _collect_stream(text):
    """严格收集 init/result/tool 观察与计数，供 parse 复用；不丢原记录/计数。"""
    from agent_coop import adapters
    init = result_event = None
    init_count = result_count = 0
    observed = []
    tool_uses = []
    tool_results = []
    tool_errors = 0
    tool_errors_unknown = 0
    for event in _strict_events(text):
        etype = event.get('type')
        if etype == 'system' and event.get('subtype') == 'init':
            init_count += 1
            init = event
        elif etype == 'assistant':
            for item in (event.get('message') or {}).get('content') or []:
                if isinstance(item, dict) and item.get('type') == 'tool_use':
                    observed.append(item.get('name'))
                    tool_uses.append({
                        'name': item.get('name'),
                        'tool_use_id': item.get('id'),
                        'target': adapters._target(item.get('input'))})
        elif etype == 'user':
            for item in (event.get('message') or {}).get('content') or []:
                if isinstance(item, dict) and item.get('type') == 'tool_result':
                    has_error = 'is_error' in item
                    if has_error:
                        if item.get('is_error'):
                            tool_errors += 1
                    else:
                        tool_errors_unknown += 1
                    tool_results.append({
                        'tool_use_id': item.get('tool_use_id'),
                        'has_is_error': has_error,
                        'is_error': item.get('is_error'),
                        'content': item.get('content')})
        elif etype == 'result':
            result_count += 1
            result_event = event
    return (init, init_count, result_event, result_count, observed,
            tool_uses, tool_results, tool_errors, tool_errors_unknown)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate JSON key: {key}')
        result[key] = value
    return result


def _strict_events(text):
    """严格 JSONL：拒重复键(含嵌套)/NaN/Infinity/nonobject；parse 与 proof 共用。"""
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            event = json.loads(stripped, object_pairs_hook=_unique_object,
                               parse_constant=_reject_nonfinite,
                               parse_float=_finite_float)
        except ValueError as exc:
            raise ValueError(f'invalid strict JSONL: {exc}') from exc
        if not isinstance(event, dict):
            raise ValueError('JSONL line is not a json object')
        yield event


def _authoritative_result(result_event):
    """parse/prove_required_reads/Store 共用严格 native object extractor。

    原生 structured_output 字段存在（含 null/数组）必须为有效对象，并以严格确定
    JSON 序列化（sort_keys/无空格 separators/UTF8）产生非空权威终文，不回退 result；
    字段不存在时才用旧整串有效 JSONObject（严格拒 duplicate keys/NaN/Infinity），
    raw_text 逐字保留。返回 (result_object, raw_text)。
    """
    raw = result_event.get('result')
    if 'structured_output' in result_event:
        structured = result_event['structured_output']
        if not isinstance(structured, dict):
            raise ValueError('structured_output is not a json object')
        authoritative = json.dumps(structured, sort_keys=True,
                                   separators=(',', ':'), ensure_ascii=False)
        return structured, authoritative
    return _strict_result_object(raw), raw


def _strict_result_object(raw):
    """旧整段终文 JSONObject 的严格解析：拒 duplicate keys/NaN/Infinity/nonobject。"""
    if not isinstance(raw, str):
        raise ValueError('result is not a json string')
    try:
        value = json.loads(raw, object_pairs_hook=_unique_object,
                           parse_constant=_reject_nonfinite,
                           parse_float=_finite_float)
    except ValueError as exc:
        raise ValueError('result is not valid json') from exc
    if not isinstance(value, dict):
        raise ValueError('result is not a json object')
    return value


def _capture_text(raw_stdout):
    if isinstance(raw_stdout, str):
        return raw_stdout
    if isinstance(raw_stdout, (bytes, bytearray)):
        return bytes(raw_stdout).decode('utf-8')
    raise TypeError('capture must be str or bytes')


def _check_native_tools(profile, observed, native):
    """工具授权：native 模式仅额外允许协议输出工具 StructuredOutput，不泛白名单。"""
    from agent_coop import adapters
    if native:
        observed = [name for name in observed if name != _NATIVE_OUTPUT_TOOL]
    adapters._check_tools(profile, observed)


def delivery_format_failure(profile, stdout, session_id):
    """格式失败分类：非格式门（唯一 init/result、identity/model/init-final session、
    is_error=false、工具授权）全过且确实仅旧整段终文 JSON 对象格式失败才返回
    {'code':'result_format_invalid','final_text':原producer终文字串}，否则 None。

    不把工具/身份/IO/多 init 错误分类成格式错；也不吞非格式异常（仅显式捕获
    已知捕获/结构/工具/格式 ValueError，其余异常照常抛出）。
    """
    try:
        text = _capture_text(stdout)
    except (UnicodeDecodeError, TypeError):
        return None
    try:
        capture = _capture_events(text)
    except ValueError:
        return None
    if capture['init_count'] != 1 or capture['result_count'] != 1:
        return None
    init, term = capture['init'], capture['result']
    if init is None or term is None or term.get('is_error') is not False:
        return None
    init_session = init.get('session_id')
    init_model = init.get('model')
    if (not isinstance(init_session, str) or not init_session
            or term.get('session_id') != init_session
            or init_model != profile.get('model')
            or init_session != session_id):
        return None
    native = 'structured_output' in term
    try:
        _check_native_tools(profile, capture['observed'], native)
    except ValueError:
        return None
    raw = term.get('result')
    if native:
        return None
    try:
        _strict_result_object(raw)
    except ValueError:
        return {'code': 'result_format_invalid', 'final_text': raw}
    return None
