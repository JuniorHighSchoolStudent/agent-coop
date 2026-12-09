"""CodeBuddy, Kimi and Grok command and stream-json adapters."""
import copy
import hashlib
import json
import os
from pathlib import Path

from agent_coop import (codebuddy_adapter, grok_adapter, output_schema,
                        runtime_profiles)

PERMISSION_SCOPE = runtime_profiles.PERMISSION_SCOPE
_NATIVE_JSON_DIRECTIVE = '#!agent-coop/native-json-object/1\n'
_FORBIDDEN_RULE_CHARS = frozenset('*?[](){},!')
canonical_path = runtime_profiles.canonical_path
profile_pin = runtime_profiles.profile_pin
same_profile_pin = runtime_profiles.same_profile_pin
_validate_permissions = runtime_profiles.validate_permissions
_PIN_KEYS = ('adapter', 'model', 'tools', 'executable', 'executable_sha256',
             'entry', 'entry_sha256')
_KIMI_PIN_KEYS = ('agent_file', 'agent_file_sha256')
_PIN_PATH_KEYS = frozenset({'executable', 'entry', 'agent_file'})
_PIN_HEX = frozenset('0123456789abcdef')


def native_json_request(prompt):
    return isinstance(prompt, str) and prompt.startswith(_NATIVE_JSON_DIRECTIVE)


def _validate_canonical_field(value, label):
    if not isinstance(value, str) or not value:
        raise ValueError(f'{label} must be a non-empty string')
    if canonical_path(value) != value:
        raise ValueError(f'{label} must be the canonical absolute path: {value!r}')
    return value


def _validate_file_rule(path):
    for char in path:
        if ord(char) < 32 or ord(char) == 127:
            raise ValueError(f'control character in write rule: {ord(char)}')
        if char in _FORBIDDEN_RULE_CHARS:
            raise ValueError(f'forbidden character in write rule: {char!r}')
    return path


def _validate_permissions(profile):
    return runtime_profiles.validate_permissions(profile)


def command(profile, prompt, session_id):
    adapter = profile['adapter']
    if adapter != 'codebuddy' and native_json_request(prompt):
        raise ValueError(f'{adapter} adapter cannot express output schema')
    schema = output_schema.schema_from_prompt(prompt)
    if adapter == 'codebuddy':
        return codebuddy_adapter.command(profile, prompt, session_id, schema=schema)
    if adapter == 'kimi':
        return _kimi_command(profile, prompt)
    if adapter == 'grok':
        return grok_adapter.command(profile, prompt, session_id)
    raise ValueError(f'unknown adapter {adapter}')


def turn_cap_capability(adapter):
    if adapter == 'codebuddy':
        return 'mapped'
    if adapter == 'grok':
        return grok_adapter.turn_cap_capability()
    if adapter == 'kimi':
        return 'unsupported'
    raise ValueError(f'unknown adapter {adapter}')


def _codebuddy_command(profile, prompt, session_id):
    return codebuddy_adapter.command(profile, prompt, session_id)


def _kimi_command(profile, prompt):
    _validate_permissions(profile)
    if profile['permissions']['write_files']:
        raise ValueError('kimi adapter cannot express write_files')
    return [profile['executable'], profile['entry'],
            '--agent-file', profile['agent_file'], '--prompt', prompt,
            '--output-format', 'stream-json']


def parse(profile, stdout, session_id, *, prompt=None):
    adapter = profile['adapter']
    if adapter == 'codebuddy':
        parsed = _parse_codebuddy(profile, stdout, session_id)
    elif adapter == 'kimi':
        parsed = _parse_kimi(profile, stdout, session_id)
    elif adapter == 'grok':
        parsed = grok_adapter.parse(profile, stdout, session_id)
    else:
        raise ValueError(f'unknown adapter {adapter}')
    if prompt is not None:
        if not isinstance(prompt, str) or not prompt:
            raise ValueError('prompt must be a non-empty str')
        output_schema.validate_output(prompt, parsed.get('result'))
    return parsed


def delivery_format_failure(profile, stdout, session_id):
    adapter = profile.get('adapter') if isinstance(profile, dict) else None
    if adapter == 'codebuddy':
        return codebuddy_adapter.delivery_format_failure(profile, stdout, session_id)
    raise ValueError(f'unknown adapter {adapter}')


def _events(stdout):
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError as exc:
            raise ValueError(f'invalid JSONL line: {exc}') from exc
        if not isinstance(event, dict):
            raise ValueError('JSONL line is not a json object')
        yield event


def _check_tools(profile, observed):
    allowed = list(profile.get('tools') or [])
    over = [name for name in observed if name not in allowed]
    if over:
        raise ValueError(f'tool outside profile tools: {sorted(set(over))}')


def _tool_summary(observed, tool_errors, tool_errors_unknown):
    return (f'{len(observed)} tools observed, '
            f'{tool_errors} errors, {tool_errors_unknown} unknown')


def _target(value):
    if not isinstance(value, dict):
        return None
    for key in ('path', 'file_path', 'target'):
        item = value.get(key)
        if isinstance(item, str):
            return item
    return None


def _content_kind(value):
    if isinstance(value, str):
        return 'text'
    if (isinstance(value, list) and value
            and all(isinstance(block, dict)
                    and block.get('type') == 'text' for block in value)):
        return 'text_blocks'
    return 'absent' if value is None else 'unknown'


def _tool_digest(value):
    if value is None:
        return None
    from .store import canonical_digest
    return canonical_digest(value)


def _tool_observation(use, result):
    has_error = bool(result is not None and result.get('has_is_error'))
    is_error = result.get('is_error') if has_error else None
    content = result.get('content') if result is not None else None
    kind = _content_kind(content) if result is not None else 'absent'
    if (result is None or not has_error or is_error is not False
            or kind in ('absent', 'unknown')):
        coverage = 'unknown'
    else:
        coverage = 'unsupported'
    return {
        'name': use.get('name') if use is not None else None,
        'target': use.get('target') if use is not None else None,
        'is_error': is_error,
        'tool_use_id': ((use.get('tool_use_id') if use is not None else None)
                        or (result.get('tool_use_id')
                            if result is not None else None)),
        'content_kind': kind,
        'tool_result_sha256': (_tool_digest(content)
                               if result is not None else None),
        'coverage_status': coverage,
    }


def _pair_tool_results(uses, results):
    pairs = []
    paired_uses, paired_results = set(), set()
    by_id = {}
    for index, result in enumerate(results):
        tool_id = result.get('tool_use_id')
        if tool_id is not None and tool_id not in by_id:
            by_id[tool_id] = index
    for index, use in enumerate(uses):
        tool_id = use.get('tool_use_id')
        if tool_id is not None and tool_id in by_id:
            result_index = by_id[tool_id]
            if result_index not in paired_results:
                pairs.append((index, use, results[result_index]))
                paired_uses.add(index)
                paired_results.add(result_index)
    remaining_uses = [(index, use) for index, use in enumerate(uses)
                      if index not in paired_uses]
    remaining_results = [(index, result) for index, result in enumerate(results)
                         if index not in paired_results]
    for result_index, result in remaining_results:
        if result.get('tool_use_id') is not None or not remaining_uses:
            continue
        use_index, use = remaining_uses.pop(0)
        pairs.append((use_index, use, result))
        paired_uses.add(use_index)
        paired_results.add(result_index)
    for use_index, use in remaining_uses:
        if use.get('tool_use_id') is not None:
            continue
        result = next((item for item in remaining_results
                       if item[0] not in paired_results
                       and item[1].get('tool_use_id') is None), None)
        if result is None:
            continue
        result_index, value = result
        pairs.append((use_index, use, value))
        paired_uses.add(use_index)
        paired_results.add(result_index)
    items = [(order, _tool_observation(use, result))
             for order, use, result in pairs]
    for index, use in enumerate(uses):
        if index not in paired_uses:
            items.append((index, _tool_observation(use, None)))
    for index, result in enumerate(results):
        if index not in paired_results:
            items.append((index, _tool_observation(None, result)))
    items.sort(key=lambda item: item[0])
    return [item for _order, item in items]


def _parse_codebuddy(profile, stdout, session_id):
    return codebuddy_adapter.parse(profile, stdout, session_id)


def _parse_kimi(profile, stdout, session_id):
    resume_hint = None
    final_content = None
    observed, tool_uses, tool_results = [], [], []
    tool_errors = tool_errors_unknown = 0
    for event in _events(stdout):
        role = event.get('role')
        if role == 'meta' and event.get('type') == 'session.resume_hint':
            resume_hint = event.get('session_id')
        elif role == 'assistant':
            tool_calls = event.get('tool_calls') or []
            for call in tool_calls:
                if isinstance(call, dict):
                    function = call.get('function') or {}
                    if function.get('name'):
                        observed.append(function['name'])
                        tool_uses.append({
                            'name': function['name'], 'tool_use_id': call.get('id'),
                            'target': _target(call.get('input')
                                              or function.get('arguments'))})
            content = event.get('content')
            if content is not None and not tool_calls:
                final_content = content
        elif role == 'tool':
            has_error = 'is_error' in event
            if has_error:
                if event.get('is_error'):
                    tool_errors += 1
            else:
                tool_errors_unknown += 1
            tool_results.append({
                'tool_use_id': event.get('tool_call_id') or event.get('id'),
                'has_is_error': has_error, 'is_error': event.get('is_error'),
                'content': event.get('content')})
    if not isinstance(resume_hint, str) or not resume_hint:
        raise ValueError('resume_hint missing')
    if not isinstance(final_content, str) or not final_content:
        raise ValueError('no assistant content without tool_calls')
    result = _result_object(final_content)
    _check_tools(profile, observed)
    return {
        'adapter': 'kimi', 'requested_model': profile.get('model'),
        'actual_model': None, 'requested_session_id': session_id,
        'session_id': resume_hint, 'result': result, 'raw_text': final_content,
        'exit_code': 0, 'observed_tool_calls': observed,
        'observed_tool_results': _pair_tool_results(tool_uses, tool_results),
        'init_catalog': None, 'tool_errors': tool_errors,
        'tool_errors_unknown': tool_errors_unknown,
        'tool_summary': _tool_summary(observed, tool_errors, tool_errors_unknown),
        'permission_scope': PERMISSION_SCOPE,
    }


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


from agent_coop.adapters_read_proofs import (
    parse_required_reads, parse_final, prove_required_reads,
    prove_required_reads_v2, _same_observed_target, required_read_coverage,
    _native_required_reads, required_reads_proven, _grok_reads)
