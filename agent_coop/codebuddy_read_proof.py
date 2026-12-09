"""CodeBuddy 2.179.3 v2 mandatory Read 证明叶子。

核已 pin package 的真实字节与 ``@tencent-ai/codebuddy-code`` 2.179.3、真实 raw 与
parsed 的 init/session/final 绑定、唯一 Read use/result（is_error=false）配对、
canonical 目标等于授权 Ref，再按源原字节 SHA + 2.179.3 renderer 整体相等证明；
返回 parsed 的 deepcopy，不修改入参。stream/result 核心 helper 由 adapter 维护，
本模块运行时经 owner 动态调用，保持原模块顶层符号与 mock.patch 语义。
"""
import copy
import hashlib
import json
from pathlib import Path

from agent_coop import runtime_profiles

_PACKAGE_NAME = '@tencent-ai/codebuddy-code'
_PACKAGE_VERSION = '2.179.3'
_READ_TOOL = 'Read'
_ARROW = '\u2192'


class _ProofError(Exception):
    """proof 拒绝，携带 store_terminal 可直接消费的 code。"""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def prove_required_reads(profile, raw_stdout, parsed, required_reads, *,
                         cwd, package_ref):
    """v2 边界：核 package/raw/parsed 与每条 mandatory Read，返回 (values, code)。"""
    from agent_coop import codebuddy_adapter as owner
    if not isinstance(profile, dict) or profile.get('adapter') != 'codebuddy':
        return None, 'required_read_unproven'
    if not isinstance(parsed, dict):
        return None, 'capture_invalid'
    if not isinstance(required_reads, list) or not required_reads:
        return None, 'required_read_mismatch'
    try:
        _verify_package(package_ref)
    except (OSError, TypeError, ValueError):
        return None, 'required_read_unproven'
    try:
        text = owner._capture_text(raw_stdout)
    except (UnicodeDecodeError, TypeError):
        return None, 'capture_invalid'
    try:
        capture = _capture_events(text)
    except ValueError:
        return None, 'capture_invalid'
    if capture['init_count'] != 1 or capture['result_count'] != 1:
        return None, 'capture_invalid'
    init, term = capture['init'], capture['result']
    if term.get('is_error') is not False:
        return None, 'capture_invalid'
    init_session = init.get('session_id')
    final_session = term.get('session_id')
    init_model = init.get('model')
    try:
        _, authoritative_final = owner._authoritative_result(term)
    except ValueError:
        return None, 'capture_binding'
    if (not isinstance(init_session, str) or not init_session
            or not isinstance(final_session, str) or final_session != init_session
            or init_model != profile.get('model')
            or parsed.get('actual_model') != init_model
            or parsed.get('requested_model') != init_model
            or parsed.get('session_id') != init_session
            or parsed.get('requested_session_id') != init_session
            or authoritative_final != parsed.get('raw_text')):
        return None, 'capture_binding'
    try:
        recomputed = owner.parse(profile, text, init_session)
    except (ValueError, TypeError):
        return None, 'capture_binding'
    if recomputed != parsed:
        return None, 'capture_binding'
    values = copy.deepcopy(parsed.get('observed_tool_results'))
    if not isinstance(values, list):
        return None, 'capture_invalid'
    try:
        _prove_reads(capture, values, required_reads, cwd)
    except _ProofError as exc:
        return None, exc.code
    return values, None


def _reject_nonfinite(value):
    raise ValueError(f'nonfinite JSON constant: {value}')


def _finite_float(value):
    number = float(value)
    if number != number or number in (float('inf'), float('-inf')):
        raise ValueError(f'nonfinite JSON number: {value}')
    return number


def _capture_events(text):
    from agent_coop import adapters, codebuddy_adapter as owner
    init = term = None
    init_count = term_count = 0
    uses = []
    use_ids = set()
    duplicate_use_ids = set()
    results = {}
    duplicate_ids = set()
    observed = []
    for event in owner._strict_events(text):
        etype = event.get('type')
        if etype == 'system' and event.get('subtype') == 'init':
            init_count += 1
            init = event
        elif etype == 'assistant':
            for item in (event.get('message') or {}).get('content') or []:
                if not isinstance(item, dict) or item.get('type') != 'tool_use':
                    continue
                tool_id = item.get('id')
                name = item.get('name')
                observed.append(name)
                if tool_id in use_ids:
                    duplicate_use_ids.add(tool_id)
                else:
                    use_ids.add(tool_id)
                if name == _READ_TOOL:
                    uses.append({'tool_use_id': tool_id,
                                 'target': adapters._target(item.get('input'))})
        elif etype == 'user':
            for item in (event.get('message') or {}).get('content') or []:
                if isinstance(item, dict) and item.get('type') == 'tool_result':
                    tool_id = item.get('tool_use_id')
                    if tool_id in results:
                        duplicate_ids.add(tool_id)
                    else:
                        results[tool_id] = item
        elif etype == 'result':
            term_count += 1
            term = event
    return {'init': init, 'init_count': init_count, 'result': term,
            'result_count': term_count, 'uses': uses, 'results': results,
            'use_ids': use_ids, 'duplicate_use_ids': duplicate_use_ids,
            'duplicate_ids': duplicate_ids, 'observed': observed}


def _prove_reads(capture, values, required_reads, cwd):
    if capture['duplicate_use_ids'] or capture['duplicate_ids']:
        raise _ProofError('required_read_mismatch')
    if capture['use_ids'] != set(capture['results']):
        raise _ProofError('required_read_mismatch')
    for tool_id in capture['use_ids']:
        if capture['results'][tool_id].get('is_error') is not False:
            raise _ProofError('required_read_mismatch')
    rows = {row.get('tool_use_id'): row
            for row in values if isinstance(row, dict)}
    proven = set()
    for want in required_reads:
        if not isinstance(want, dict) or want.get('tool') not in (None, _READ_TOOL):
            raise _ProofError('required_read_mismatch')
        ref_path = want.get('owner_path', want.get('path'))
        ref_sha = want.get('sha256')
        if not isinstance(ref_path, str) or not isinstance(ref_sha, str):
            raise _ProofError('required_read_mismatch')
        target = _canonical_target(ref_path, cwd)
        matches = [use for use in capture['uses']
                   if _safe_target(use.get('target'), cwd) == target]
        if not matches:
            raise _ProofError('required_read_mismatch')
        data = _read_source(target, ref_sha)
        expected_render, raw_text, total = _render_source(data)
        witness = None
        for use in matches:
            use_id = use.get('tool_use_id')
            if use_id is None or use_id in proven:
                continue
            result = capture['results'].get(use_id)
            if (result is not None
                    and _rendered_text(result.get('content')) == expected_render):
                witness = use_id
                break
        if witness is None:
            raise _ProofError('required_read_unproven')
        row = rows.get(witness)
        if row is None:
            raise _ProofError('required_read_mismatch')
        row['coverage_status'] = 'supported'
        row['file_sha256'] = ref_sha
        row['absolute_path'] = target
        row['total_lines'] = total
        row['file_content'] = {'absolute_path': target, 'offset': None,
                               'total_lines': total, 'raw_output': raw_text,
                               'file_sha256': ref_sha}
        proven.add(witness)


def _canonical_target(path, cwd):
    if not isinstance(path, str) or not path:
        raise _ProofError('required_read_mismatch')
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = Path(cwd) / candidate
    try:
        return runtime_profiles.canonical_path(str(candidate))
    except (OSError, TypeError, ValueError):
        raise _ProofError('required_read_mismatch')


def _safe_target(path, cwd):
    try:
        return _canonical_target(path, cwd)
    except _ProofError:
        return None


def _read_source(target, ref_sha):
    try:
        data = Path(target).read_bytes()
    except OSError:
        raise _ProofError('required_read_unproven')
    if hashlib.sha256(data).hexdigest() != ref_sha:
        raise _ProofError('required_read_unproven')
    return data


def _render_source(data):
    """已核源原字节 -> 2.179.3 Read renderer 文本；否则拒。"""
    if data.startswith(b'\xef\xbb\xbf'):
        raise _ProofError('required_read_unproven')
    try:
        raw_text = data.decode('utf-8')
    except UnicodeDecodeError:
        raise _ProofError('required_read_unproven')
    text = raw_text.replace('\r\n', '\n')
    if '\r' in text:
        raise _ProofError('required_read_unproven')
    lines = text.split('\n')
    rendered = '\n'.join(str(index + 1).rjust(4) + _ARROW + line
                         for index, line in enumerate(lines))
    return rendered, raw_text, len(lines)


def _rendered_text(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list) or not content:
        return None
    parts = []
    for block in content:
        if not isinstance(block, dict) or block.get('type') != 'text':
            return None
        text = block.get('text')
        if not isinstance(text, str):
            return None
        parts.append(text)
    return ''.join(parts)


def _verify_package(package_ref):
    if not isinstance(package_ref, dict) or set(package_ref) != {'path', 'sha256'}:
        raise ValueError('package_ref_invalid')
    path, expected = package_ref['path'], package_ref['sha256']
    if not isinstance(path, str) or not isinstance(expected, str):
        raise ValueError('package_ref_invalid')
    try:
        target = runtime_profiles.canonical_path(path)
        data = Path(target).read_bytes()
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError('package_unavailable') from exc
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('package_hash_mismatch')
    try:
        document = json.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError('package_invalid') from exc
    if (not isinstance(document, dict)
            or document.get('name') != _PACKAGE_NAME
            or document.get('version') != _PACKAGE_VERSION):
        raise ValueError('package_version_unproven')
