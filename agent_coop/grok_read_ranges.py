"""Versioned native returned-range coverage; candidate, not authorization.

Request ranges are retained for audit, never used to infer partial coverage.
Every successful return for the source must match its exact native slice or
the complete frozen source. Source bytes verify observations; never fill gaps.
Only an individual observed chunk's final CRLF may render as LF.
"""
import copy
import hashlib
import json
from pathlib import Path

from agent_coop import grok_adapter
from agent_coop.runtime_profiles import canonical_path

PROOF_SCHEMA = 'grok-derived-read-proof/2'
RULE = 'native-source-range-cover/2'
RANGE_KEYS = frozenset({'tool_use_id', 'request_range', 'native_range',
    'total_lines', 'chunk_sha256', 'start_line', 'line_count', 'rendering',
    'native_result', 'range_sha256'})


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest(value):
    return _sha(json.dumps(value, sort_keys=True, ensure_ascii=False,
                           separators=(',', ':')).encode('utf-8'))


def _positive(value):
    return type(value) is int and value > 0


def _range(value):
    if not isinstance(value, dict) or set(value) != {'offset', 'limit'}:
        raise ValueError('read_range_shape')
    if any(item is not None and not _positive(item) for item in value.values()):
        raise ValueError('read_range_invalid')
    return copy.deepcopy(value)


def _lines(raw):
    parts = raw.split(b'\n')
    return [part + b'\n' for part in parts[:-1]] + ([parts[-1]] if parts[-1] else [])


def _source(ref):
    raw = Path(ref['path']).read_bytes()
    if _sha(raw) != ref['sha256']:
        raise ValueError('source_drift')
    raw.decode('utf-8')
    if not raw:
        raise ValueError('read_empty_unsupported')
    return raw


def _observations(rows, path):
    matched = []
    for row in rows:
        if not isinstance(row, dict) or row.get('name') != 'Read':
            continue
        target = row.get('target')
        if not isinstance(target, str) or canonical_path(target) != path:
            continue
        if row.get('is_error') is not False:
            continue
        if row.get('content_kind') not in ('text', 'text_blocks'):
            raise ValueError('read_format_unsupported')
        matched.append(row)
    ids = [row.get('tool_use_id') for row in matched]
    if (not matched or any(not isinstance(i, str) or not i for i in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError('read_evidence_identity')
    return sorted(matched, key=lambda row: row['tool_use_id'])


def _qualify(source, fields, path):
    if not isinstance(fields, dict) or fields.get('truncated') is True:
        raise ValueError('read_truncated_or_unsupported')
    if canonical_path(fields.get('absolute_path')) != path:
        raise ValueError('read_path_mismatch')
    native = _range({'offset': fields.get('offset'), 'limit': fields.get('limit')})
    total = fields.get('total_lines')
    if type(total) is not int or total != len(source.split(b'\n')):
        raise ValueError('read_total_mismatch')
    raw = fields.get('raw_output')
    if not isinstance(raw, str):
        raise ValueError('read_format_unsupported')
    raw = raw.encode('utf-8')
    if raw == source:
        return raw, native, 0, len(_lines(source)), 'identity'
    if native['offset'] is None:
        raise ValueError('read_native_range_missing')
    start, count = native['offset'] - 1, len(_lines(raw))
    lines = _lines(source)
    if (start > len(lines) or start + count > len(lines)
            or native['limit'] is not None and count > native['limit']):
        raise ValueError('read_range_invalid')
    if not count and not (raw == b'' and start == len(lines) and total == start + 1):
        raise ValueError('read_range_invalid')
    expected = b''.join(lines[start:start + count])
    if raw == expected:
        rule = 'identity'
    elif expected.endswith(b'\r\n') and raw == expected[:-2] + b'\n':
        rule = 'terminal-crlf-lf/1'
    else:
        raise ValueError('read_rendering_mismatch')
    return raw, native, start, start + count, rule


def _cover(source, path, rows, requests, native):
    chosen, ranges = {}, []
    for row in _observations(rows, path):
        tool_id = row['tool_use_id']
        request = _range(requests[tool_id])
        fields = row.get('file_content')
        content = native.get(tool_id)
        parsed = grok_adapter._file_content(content)
        if not isinstance(fields, dict) or parsed is None:
            raise ValueError('read_format_unsupported')
        if grok_adapter._digest(content) != row.get('tool_result_sha256'):
            raise ValueError('read_native_result_mismatch')
        for key in ('absolute_path', 'total_lines', 'raw_output', 'offset'):
            if fields.get(key) != parsed.get(key):
                raise ValueError('read_observation_mismatch')
        # BASE drops native offset/limit/truncated from the projection; re-derive
        # them from the bound tool_result content so neither a stale projection
        # offset nor truncated returns can pass.
        merged = dict(fields, offset=parsed.get('offset'),
                      truncated=parsed.get('truncated'), limit=parsed.get('limit'))
        raw, native_range, start, end, rule = _qualify(source, merged, path)
        item = {'tool_use_id': tool_id, 'request_range': request,
                'native_range': native_range, 'total_lines': merged['total_lines'],
                'chunk_sha256': _sha(raw), 'start_line': start + 1,
                'line_count': end - start, 'rendering': rule,
                'native_result': copy.deepcopy(content)}
        item['range_sha256'] = _digest(item)
        ranges.append(item)
        for index, part in enumerate(_lines(raw), start):
            chosen.setdefault(index, part)
    if set(chosen) != set(range(len(_lines(source)))):
        raise ValueError('read_range_gap')
    return ranges, b''.join(chosen[index] for index in sorted(chosen))


def build(want, parsed, profile, package, raw_sha, uses, results):
    """Called only after the original v1 builder could not express the return set."""
    try:
        path = canonical_path(want['owner_path'])
        source_ref = {'path': path, 'sha256': want['sha256']}
        source = _source(source_ref)
        for use in uses.values():
            if not isinstance(use, dict) or not isinstance(use.get('input'), dict):
                return None, 'read_input_invalid'
        requests = {key: {'offset': use['input'].get('offset'),
                          'limit': use['input'].get('limit')} for key, use in uses.items()}
        native = {key: row.get('content') for key, row in results.items()
                  if isinstance(row, dict)}
        ranges, content = _cover(source, path, parsed['observed_tool_results'],
                                 requests, native)
        pin, code = grok_adapter.profile_pin(profile, 'profile_invalid')
        if code is not None:
            return None, code
        proof = {'schema': PROOF_SCHEMA, 'origin': 'derived', 'source': source_ref,
                 'raw_stream_sha256': raw_sha, 'model': parsed['actual_model'],
                 'session_id': parsed['session_id'], 'profile': copy.deepcopy(profile),
                 'package': copy.deepcopy(package), 'rendering': RULE, 'ranges': ranges,
                 'executable': {'path': pin['executable'], 'sha256': pin['executable_sha256']},
                 'reconstructed_content': content.decode('utf-8'), 'observed_sha256': _sha(content)}
        return proof, None
    except (OSError, TypeError, ValueError, KeyError, UnicodeError) as error:
        return None, str(error) or 'proof_invalid'


def validate(proof, binding):
    """Common identity/binding was checked by gre; re-prove all native returns here.

    Historical documents bind native observations, not the raw tool-use inputs.
    request_range is audit-only and cannot authorize or fill any coverage. Each
    range preserves the native tool_result content, re-hashed against the bound
    observation's tool_result_sha256 so its truncated/limit flags are re-proven.
    """
    if proof.get('rendering') != RULE:
        raise ValueError('proof_rendering_invalid')
    ranges = proof.get('ranges')
    if not isinstance(ranges, list) or not ranges:
        raise ValueError('proof_ranges_invalid')
    requests, native = {}, {}
    for item in ranges:
        if not isinstance(item, dict) or set(item) != RANGE_KEYS:
            raise ValueError('proof_range_shape')
        key = item.get('tool_use_id')
        if not isinstance(key, str) or not key or key in requests:
            raise ValueError('proof_range_identity')
        requests[key] = _range(item['request_range'])
        native[key] = item.get('native_result')
    source = _source(proof['source'])
    native_ids = {row['tool_use_id'] for row in
                  _observations(binding['observed_tool_results'], proof['source']['path'])}
    if set(requests) != native_ids:
        raise ValueError('proof_observation_identity')
    expected, content = _cover(source, proof['source']['path'],
                               binding['observed_tool_results'], requests, native)
    if ranges != expected:
        raise ValueError('proof_observation_mismatch')
    if (proof.get('reconstructed_content') != content.decode('utf-8')
            or proof.get('observed_sha256') != _sha(content)):
        raise ValueError('proof_reconstruction_mismatch')
