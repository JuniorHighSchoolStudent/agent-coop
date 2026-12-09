"""Grok 1.0.50 离线 profile/argv/stream 适配：纯映射，不启动进程。

公开面：``profile_pin``/``command``/``parse``/``turn_cap_capability``。``command``
只做 CLI 表面映射（不 Popen），``parse`` 仅证明离线协议格式，不冒 ActualCapture、
typed 或生产/实际证据。``turn_cap_capability`` 的 ``mapped`` 仅指参数映射，
非实测 verified 的 max-turns 边界语义。

本模块只依赖 ``runtime_profiles``（不导入 ``adapters``），避免 shared writer 让
``adapters`` 分派到本模块时形成循环。
"""
import hashlib
import json
from pathlib import Path

from .runtime_profiles import (
    PERMISSION_SCOPE,
    canonical_path,
    profile_pin as _profile_pin,
    validate_permissions,
)

OUTPUT_FORMAT = 'streaming-messages-json'
_PERMISSION_MODE = 'dontAsk'
_ALLOWED_TOOLS = frozenset({'Read', 'Glob', 'Grep'})
_TOOL_MAP = {'read_file': 'Read', 'grep': 'Grep', 'list_dir': 'Glob'}
_RESULT_KEYS = ('absolute_path', 'offset', 'total_lines', 'raw_output',
                'content', 'content_concise')


def profile_pin(profile, missing_code):
    """Grok profile 仅接受 adapter=='grok'；pin 形状由 runtime_profiles 定义。"""
    if not isinstance(profile, dict) or profile.get('adapter') != 'grok':
        return None, 'profile_invalid'
    return _profile_pin(profile, missing_code)


def turn_cap_capability():
    """仅参数映射；真实 max-turns 边界须专项实测后才能标 verified。"""
    return 'mapped'


def _rules_text(profile):
    """核 agent_file 真实 SHA 后返回其 UTF-8 文本（供 --rules 实际消费）。"""
    path = profile.get('agent_file')
    expected = profile.get('agent_file_sha256')
    if not isinstance(path, str) or not Path(path).is_absolute():
        raise ValueError('agent_file must be an absolute path')
    target = Path(path)
    if not target.is_file():
        raise ValueError('agent_file is not a regular file')
    actual = hashlib.sha256(target.read_bytes()).hexdigest()
    if not isinstance(expected, str) or actual != expected:
        raise ValueError('agent_file sha256 mismatch')
    return target.read_text(encoding='utf-8')


def _native_prefix(profile):
    """native 单文件 CLI 前缀：exe 与 entry 为同一准确规范路径时仅 ``[exe]``。

    只按原 canonical/reparse/path 约束比较两个规范路径；同名 basename、相同 SHA 或
    其它启发都不充当同一路径，也不做自动 fallback。distinct 路径脚本包装保留双前缀。
    """
    executable = profile['executable']
    entry = profile['entry']
    try:
        same = canonical_path(executable) == canonical_path(entry)
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError('executable/entry canonical path required') from exc
    return [executable] if same else [executable, entry]


def command(profile, prompt, session_id):
    """把 grok profile/prompt/session 映射为 argv；只映射，不启动进程。"""
    if not isinstance(prompt, str) or not prompt:
        raise ValueError('prompt must be a non-empty str')
    if not isinstance(session_id, str) or not session_id:
        raise ValueError('session_id must be a non-empty str')
    permissions = validate_permissions(profile)
    if permissions['write_files']:
        raise ValueError('grok adapter cannot express write_files')
    tools = list(profile.get('tools') or [])
    forbidden = [tool for tool in tools if tool not in _ALLOWED_TOOLS]
    if forbidden:
        raise ValueError(
            f'grok tool outside Read/Glob/Grep: {sorted(forbidden)}')
    rules = _rules_text(profile)
    argv = _native_prefix(profile) + [
        '-p', prompt,
        '--model', profile['model'],
        '--session-id', session_id,
        '--output-format', OUTPUT_FORMAT,
        '--permission-mode', _PERMISSION_MODE,
        '--rules', rules,
        '--tools', ','.join(tools),
    ]
    for tool in tools:
        argv += ['--allow', tool]
    max_turns = profile.get('max_turns')
    if max_turns is not None:
        if (isinstance(max_turns, bool) or not isinstance(max_turns, int)
                or max_turns <= 0):
            raise ValueError('max_turns must be a positive integer')
        argv += ['--max-turns', str(max_turns)]
    return argv


def _events(stdout):
    for line in stdout.splitlines():
        text = line.strip()
        if not text:
            continue
        try:
            event = json.loads(text)
        except ValueError as exc:
            raise ValueError(f'invalid JSONL line: {exc}') from exc
        if not isinstance(event, dict):
            raise ValueError('JSONL line is not a json object')
        yield event


def _result_object(raw):
    if not isinstance(raw, str):
        raise ValueError('result is not a json string')
    try:
        value = json.loads(raw)
    except ValueError as exc:
        raise ValueError('result is not valid json') from exc
    if not isinstance(value, dict):
        raise ValueError('result is not a json object')
    return value


def _content_kind(value):
    if isinstance(value, str):
        return 'text'
    if (isinstance(value, list) and value
            and all(isinstance(block, dict) and block.get('type') == 'text'
                    for block in value)):
        return 'text_blocks'
    return 'absent' if value is None else 'unknown'


def _digest(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(data).hexdigest()


def _logical(name):
    if not isinstance(name, str):
        return None
    return _TOOL_MAP.get(name, name)


def _target(value):
    if not isinstance(value, dict):
        return None
    for key in ('path', 'file_path', 'target', 'target_file', 'target_directory'):
        item = value.get(key)
        if isinstance(item, str):
            return item
    return None


def _file_content(content):
    """从 read_file 的 tool_result content 解出 FileContent dict；否则 None。"""
    if isinstance(content, dict):
        payload = content
    elif isinstance(content, str):
        try:
            payload = json.loads(content)
        except ValueError:
            return None
    else:
        return None
    if not isinstance(payload, dict) or payload.get('type') != 'ReadFile':
        return None
    fields = payload.get('FileContent')
    return fields if isinstance(fields, dict) else None


def _list_dir_content(content):
    """解析 list_dir 的 ListDir/Content 结果；非此 1.0.50 形状返回 None。"""
    if isinstance(content, dict):
        payload = content
    elif isinstance(content, str):
        try:
            payload = json.loads(content)
        except ValueError:
            return None
    else:
        return None
    if not isinstance(payload, dict) or payload.get('type') != 'ListDir':
        return None
    fields = payload.get('Content')
    return fields if isinstance(fields, dict) else None


def _read_coverage(fields):
    """仅完整、未截断、行数自洽的 ReadFile 才 supported；其余 partial/unknown。

    不做任意文本归一化：行数以 len(raw_output.split('\\n')) 计（CLI1.0.50 含末 LF
    后的空行），与 total_lines 精确比较；CRLF 呈现差异交由上层按版本要素再核，不在此泛化。
    """
    if not isinstance(fields, dict):
        return 'unknown'
    if fields.get('truncated') is True:
        return 'partial'
    absolute = fields.get('absolute_path')
    offset = fields.get('offset')
    total = fields.get('total_lines')
    raw = fields.get('raw_output')
    content = fields.get('content')
    concise = fields.get('content_concise')
    if not isinstance(absolute, str) or not Path(absolute).is_absolute():
        return 'unknown'
    if isinstance(offset, bool) or (offset is not None
                                    and (not isinstance(offset, int)
                                         or offset != 0)):
        return 'partial'
    if isinstance(total, bool) or not isinstance(total, int) or total < 0:
        return 'unknown'
    if not all(isinstance(item, str) for item in (raw, content, concise)):
        return 'unknown'
    if len(raw.split('\n')) != total:
        return 'partial'
    return 'supported'


def _observation(use, result):
    """单条工具观测；仅精确配对（use 与 result 同时存在）才可能 supported。"""
    name = _logical(use.get('name')) if use is not None else None
    tool_id = use.get('tool_use_id') if use is not None else None
    if tool_id is None and result is not None:
        tool_id = result.get('tool_use_id')
    has_error = bool(result is not None and result.get('has_is_error'))
    is_error = result.get('is_error') if has_error else None
    content = result.get('content') if result is not None else None
    kind = _content_kind(content) if result is not None else 'absent'
    coverage = 'unknown'
    fields = None
    if (use is not None and result is not None and has_error
            and is_error is False and kind in ('text', 'text_blocks')):
        read = _file_content(content)
        if read is not None:
            coverage = _read_coverage(read)
            fields = {key: read.get(key) for key in _RESULT_KEYS}
        elif name == 'Glob' and _list_dir_content(content) is not None:
            kind = 'list_dir'
            coverage = 'unsupported'
        else:
            coverage = 'unsupported'
    row = {
        'name': name,
        'raw_name': use.get('name') if use is not None else None,
        'target': use.get('target') if use is not None else None,
        'tool_use_id': tool_id,
        'is_error': is_error,
        'content_kind': kind,
        'tool_result_sha256': _digest(content) if result is not None else None,
        'coverage_status': coverage,
    }
    if fields is not None:
        row['file_content'] = fields
    return row


def _pair(uses, results):
    """按唯一 tool_use_id 精确配对；孤儿/重复 id 一律 unknown，不冒充配对。"""
    counts = {}
    for result in results:
        tool_id = result.get('tool_use_id')
        if tool_id is not None:
            counts[tool_id] = counts.get(tool_id, 0) + 1
    by_id = {}
    for index, result in enumerate(results):
        tool_id = result.get('tool_use_id')
        if tool_id is not None and counts[tool_id] == 1 and tool_id not in by_id:
            by_id[tool_id] = index
    paired_results, paired_uses, rows = set(), set(), []
    for index, use in enumerate(uses):
        tool_id = use.get('tool_use_id')
        if tool_id is not None and tool_id in by_id:
            result_index = by_id[tool_id]
            if result_index not in paired_results:
                paired_results.add(result_index)
                paired_uses.add(index)
                rows.append((index, _observation(use, results[result_index])))
    for index, use in enumerate(uses):
        if index not in paired_uses:
            rows.append((index, _observation(use, None)))
    for index, result in enumerate(results):
        if index not in paired_results:
            rows.append((len(uses) + index, _observation(None, result)))
    rows.sort(key=lambda item: item[0])
    return [row for _order, row in rows]


def _check_tools(profile, observed):
    allowed = list(profile.get('tools') or [])
    over = [name for name in observed if name not in allowed]
    if over:
        raise ValueError(f'tool outside profile tools: {sorted(set(over))}')


def _summary(observed, tool_errors, tool_errors_unknown):
    return (f'{len(observed)} tools observed, '
            f'{tool_errors} errors, {tool_errors_unknown} unknown')


def parse(profile, stdout, session_id):
    """解析 grok streaming-messages-json；严格 init/model/session 与唯一成功终态。"""
    init = None
    result_event = None
    uses, results = [], []
    tool_errors = 0
    tool_errors_unknown = 0
    for event in _events(stdout):
        etype = event.get('type')
        if etype == 'system' and event.get('subtype') == 'init':
            if init is not None:
                raise ValueError('duplicate init event')
            init = event
        elif etype == 'assistant':
            message = event.get('message') or {}
            for item in message.get('content') or []:
                if isinstance(item, dict) and item.get('type') == 'tool_use':
                    uses.append({
                        'name': item.get('name'),
                        'tool_use_id': item.get('id'),
                        'target': _target(item.get('input'))})
        elif etype == 'user':
            message = event.get('message') or {}
            for item in message.get('content') or []:
                if isinstance(item, dict) and item.get('type') == 'tool_result':
                    has_error = 'is_error' in item
                    if has_error:
                        if item.get('is_error'):
                            tool_errors += 1
                    else:
                        tool_errors_unknown += 1
                    results.append({
                        'tool_use_id': item.get('tool_use_id'),
                        'has_is_error': has_error,
                        'is_error': item.get('is_error'),
                        'content': item.get('content')})
        elif etype == 'result':
            if result_event is not None:
                raise ValueError('duplicate result event')
            result_event = event
    if init is None:
        raise ValueError('init event missing')
    actual_model = init.get('model')
    actual_session = init.get('session_id')
    if actual_model != profile.get('model'):
        raise ValueError(f'model mismatch: {actual_model}')
    if actual_session != session_id:
        raise ValueError(f'session mismatch: {actual_session}')
    if result_event is None:
        raise ValueError('result event missing')
    if result_event.get('is_error') is not False:
        raise ValueError('result is_error must be explicitly false')
    subtype = result_event.get('subtype')
    if subtype is not None and subtype != 'success':
        raise ValueError(f'result subtype is not success: {subtype}')
    result = _result_object(result_event.get('result'))
    observed = [name for name in (_logical(use.get('name')) for use in uses)
                if name is not None]
    _check_tools(profile, observed)
    return {
        'adapter': 'grok',
        'requested_model': profile.get('model'),
        'actual_model': actual_model,
        'requested_session_id': session_id,
        'session_id': actual_session,
        'result': result,
        'raw_text': result_event.get('result'),
        'exit_code': 0,
        'observed_tool_calls': observed,
        'observed_tool_results': _pair(uses, results),
        'init_catalog': init.get('tools'),
        'model_usage': result_event.get('modelUsage'),
        'tool_errors': tool_errors,
        'tool_errors_unknown': tool_errors_unknown,
        'tool_summary': _summary(observed, tool_errors, tool_errors_unknown),
        'permission_scope': PERMISSION_SCOPE,
    }


def supported_read_matches(observed_tool_results, ref):
    """可复用 read 验证 helper（供 M-B/shared writer 接线）。

    ``supported_read_matches(observed_tool_results, ref) -> bool``：当 ``ref`` 为
    ``{path, sha256}`` 且存在一条 coverage_status=='supported' 的读结果，其
    ``file_content.absolute_path`` 与本模块 ``canonical_path(ref['path'])`` 相等、
    且 ``file_content.raw_output`` 的 UTF-8 SHA256 等于 ``ref['sha256']`` 时返回
    True。仅比对观测内容；required_read 的真实版本/来源是否可信仍归 M-B 边界。
    """
    if not isinstance(ref, dict):
        return False
    path, want = ref.get('path'), ref.get('sha256')
    if not isinstance(path, str) or not isinstance(want, str):
        return False
    try:
        expected = canonical_path(path)
    except (OSError, TypeError, ValueError):
        return False
    for row in observed_tool_results or []:
        if not isinstance(row, dict) or row.get('coverage_status') != 'supported':
            continue
        fields = row.get('file_content') or {}
        absolute, raw = fields.get('absolute_path'), fields.get('raw_output')
        if not isinstance(absolute, str) or not isinstance(raw, str):
            continue
        try:
            same = canonical_path(absolute) == expected
        except (OSError, TypeError, ValueError):
            continue
        if same and hashlib.sha256(raw.encode('utf-8')).hexdigest() == want:
            return True
    return False
