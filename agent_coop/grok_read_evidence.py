"""Construct Grok required-read proofs from successful observed raw chunks.

Source bytes verify observations; they never become observed evidence.
Rendering permits identity or the exact terminal CRLF-to-LF replacement.
"""
import copy
import hashlib
import json
from pathlib import Path
from agent_coop import grok_adapter
from agent_coop.runtime_profiles import canonical_path

PROOF_SCHEMA = 'grok-derived-read-proof/1'
IDENTITY_RULE = 'identity'
TERMINAL_CRLF_RULE = 'terminal-crlf-lf/1'
RENDERING_RULES = frozenset({IDENTITY_RULE, TERMINAL_CRLF_RULE})
PROOF_KEYS = frozenset({
    'schema', 'origin', 'source', 'raw_stream_sha256', 'model', 'session_id',
    'profile', 'package', 'executable', 'rendering', 'ranges',
    'reconstructed_content', 'observed_sha256'})
RANGE_KEYS = frozenset({
    'tool_use_id', 'offset', 'limit', 'line_count', 'total_lines', 'eof',
    'chunk_sha256', 'range_sha256'})
BINDING_KEYS = frozenset({
    'observed_tool_results', 'stdout_sha256', 'session_id', 'profile',
    'read_evidence_package_ref'})
_HEX = frozenset('0123456789abcdef')
_RANGE_FIELDS = ('tool_use_id', 'offset', 'limit', 'line_count', 'total_lines',
                 'eof', 'chunk_sha256')


def _range_digest(item):
    value = {key: item.get(key) for key in _RANGE_FIELDS}
    data = json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(',', ':')).encode('utf-8')
    return _byte_digest(data)


def _text(value):
    return (isinstance(value, str) and bool(value) and len(value) <= 512
            and '\n' not in value and '\r' not in value)


def _digest(value):
    return (isinstance(value, str) and len(value) == 64
            and all(char in _HEX for char in value))


def _byte_digest(value):
    return hashlib.sha256(value).hexdigest()


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _canonical(value):
    if not isinstance(value, str):
        raise ValueError('path_invalid')
    return canonical_path(value)


def _same_path(left, right):
    try:
        return _canonical(left) == _canonical(right)
    except (OSError, TypeError, ValueError):
        return left == right


def _file_ref(value):
    if not isinstance(value, dict) or set(value) != {'path', 'sha256'}:
        raise ValueError('file_ref_invalid')
    if not _text(value['path']) or not Path(value['path']).is_absolute():
        raise ValueError('file_ref_invalid')
    if not _digest(value['sha256']):
        raise ValueError('file_ref_invalid')
    return {'path': _canonical(value['path']), 'sha256': value['sha256']}


def _native_supported(want, observations):
    if want.get('coverage_status') not in (None, 'supported'):
        return False
    tool, owner = want.get('tool'), want.get('owner_path')
    if not _text(tool) or not _text(owner):
        return False
    rows = [seen for seen in observations if isinstance(seen, dict)
            and seen.get('name') == tool and _same_path(seen.get('target'), owner)
            and seen.get('is_error') is False
            and seen.get('content_kind') in ('text', 'text_blocks')]
    return grok_adapter.supported_read_matches(
        rows, {'path': owner, 'sha256': want.get('sha256')})


def _proof_source(proof):
    return proof.get('source') if isinstance(proof, dict) else None


def _same_source(proof, want):
    source = _proof_source(proof)
    if not isinstance(source, dict):
        return False
    try:
        return (_canonical(source.get('path')) == _canonical(want['owner_path'])
                and source.get('sha256') == want.get('sha256'))
    except (OSError, TypeError, ValueError):
        return False


def _tool_index(raw_text):
    uses, results, duplicate = {}, {}, False
    for event in grok_adapter._events(raw_text):
        etype = event.get('type')
        if etype == 'assistant':
            message = event.get('message') or {}
            for item in message.get('content') or []:
                if not isinstance(item, dict) or item.get('type') != 'tool_use':
                    continue
                tool_id = item.get('id')
                if not _text(tool_id) or tool_id in uses:
                    duplicate = True
                    continue
                uses[tool_id] = {'input': item.get('input') or {}}
        elif etype == 'user':
            message = event.get('message') or {}
            for item in message.get('content') or []:
                if not isinstance(item, dict) or item.get('type') != 'tool_result':
                    continue
                tool_id = item.get('tool_use_id')
                if not _text(tool_id) or tool_id in results:
                    duplicate = True
                    continue
                results[tool_id] = item
    return uses, results, duplicate


def _line_count(raw, offset, total):
    if offset is None:
        return len(raw.split('\n'))
    if raw == '':
        return 1 if offset == total else 0
    if raw.endswith('\n'):
        return raw.count('\n')
    return raw.count('\n') + 1


def _chunks_for(want, parsed, uses, results):
    chunks, total = [], None
    for row in parsed.get('observed_tool_results') or []:
        if not isinstance(row, dict) or row.get('name') != want.get('tool'):
            continue
        if not _same_path(row.get('target'), want.get('owner_path')):
            continue
        if row.get('is_error') is not False:
            continue
        if row.get('content_kind') not in ('text', 'text_blocks'):
            continue
        fields = row.get('file_content')
        if not isinstance(fields, dict):
            return None, None, 'read_format_unsupported'
        if fields.get('truncated') is True:
            return None, None, 'read_truncated'
        raw, value = fields.get('raw_output'), fields.get('total_lines')
        if not isinstance(raw, str) or not _is_int(value) or value < 0:
            return None, None, 'read_format_unsupported'
        if not _same_path(fields.get('absolute_path'), want.get('owner_path')):
            return None, None, 'read_path_mismatch'
        if total is None:
            total = value
        elif total != value:
            return None, None, 'read_total_mismatch'
        tool_id = row.get('tool_use_id')
        if not _text(tool_id) or tool_id not in uses or tool_id not in results:
            return None, None, 'read_evidence_identity'
        tool_input = uses[tool_id].get('input')
        if not isinstance(tool_input, dict):
            tool_input = {}
        offset = tool_input.get('offset', fields.get('offset'))
        limit = tool_input.get('limit', fields.get('limit'))
        if (tool_input.get('offset') is not None
                and fields.get('offset') is not None
                and tool_input['offset'] != fields['offset']):
            return None, None, 'read_offset_mismatch'
        if (tool_input.get('limit') is not None
                and fields.get('limit') is not None
                and tool_input['limit'] != fields['limit']):
            return None, None, 'read_limit_mismatch'
        if offset is not None and (not _is_int(offset) or offset < 1):
            return None, None, 'read_offset_invalid'
        if limit is not None and (not _is_int(limit) or limit <= 0):
            return None, None, 'read_limit_invalid'
        count = _line_count(raw, offset, total)
        if count < 1:
            return None, None, 'read_range_invalid'
        chunks.append({'tool_use_id': tool_id, 'offset': offset,
                       'limit': limit, 'line_count': count,
                       'total_lines': total, 'raw_output': raw})
    if not chunks:
        return None, None, 'required_read_unproven'
    return chunks, total, None


def _render(source, observed):
    if observed == source:
        return IDENTITY_RULE
    if source.endswith(b'\r\n') and observed == source[:-2] + b'\n':
        return TERMINAL_CRLF_RULE
    return None


def _make_proof(want, chunks, parsed, profile, package_ref, raw_sha):
    path = _canonical(want['owner_path'])
    try:
        source = Path(path).read_bytes()
    except OSError:
        return None, 'source_unavailable'
    if _byte_digest(source) != want.get('sha256'):
        return None, 'source_drift'
    try:
        source.decode('utf-8')
    except UnicodeDecodeError:
        return None, 'source_encoding'
    ordered = sorted(chunks, key=lambda item: (
        item['offset'] is None, item['offset'] or 0))
    observed = b''.join(item['raw_output'].encode('utf-8') for item in ordered)
    rendering = _render(source, observed)
    if rendering is None:
        return None, 'read_rendering_mismatch'
    ranges = []
    for item in ordered:
        row = {'tool_use_id': item['tool_use_id'], 'offset': item['offset'],
               'limit': item['limit'], 'line_count': item['line_count'],
               'total_lines': item['total_lines'], 'eof': False,
               'chunk_sha256': _byte_digest(item['raw_output'].encode('utf-8'))}
        row['range_sha256'] = _range_digest(row)
        ranges.append(row)
    if ranges:
        ranges[-1]['eof'] = True
        ranges[-1]['range_sha256'] = _range_digest(ranges[-1])
    pin, code = grok_adapter.profile_pin(profile, 'profile_invalid')
    if code is not None:
        return None, code
    proof = {
        'schema': PROOF_SCHEMA, 'origin': 'derived',
        'source': {'path': path, 'sha256': want['sha256']},
        'raw_stream_sha256': raw_sha,
        'model': parsed.get('actual_model'), 'session_id': parsed.get('session_id'),
        'profile': copy.deepcopy(profile), 'package': package_ref,
        'executable': {'path': pin['executable'],
                       'sha256': pin['executable_sha256']},
        'rendering': rendering, 'ranges': ranges,
        'reconstructed_content': observed.decode('utf-8'),
        'observed_sha256': _byte_digest(observed)}
    try:
        validate_derived_proof(proof, want, binding={
            'stdout_sha256': raw_sha, 'session_id': parsed.get('session_id'),
            'profile': profile, 'actual_model': parsed.get('actual_model'),
            'read_evidence_package_ref': package_ref, 'source_bytes': source,
            'observed_tool_results': parsed.get('observed_tool_results')})
    except (OSError, TypeError, ValueError):
        return None, 'proof_invalid'
    return proof, None


def build_derived_read_proofs(profile, raw_stdout, parsed, required_reads, *,
                              cwd, package_ref):
    """Return (proofs, code), reconstructing required sources from raw output."""
    if not isinstance(profile, dict) or not isinstance(parsed, dict):
        return None, 'profile_invalid'
    pin, code = grok_adapter.profile_pin(profile, 'profile_invalid')
    if code is not None or pin is None:
        return None, code or 'profile_invalid'
    if not isinstance(raw_stdout, (bytes, bytearray)):
        return None, 'raw_invalid'
    try:
        raw_text = bytes(raw_stdout).decode('utf-8')
    except UnicodeDecodeError:
        return None, 'raw_invalid'
    session = parsed.get('session_id')
    if not _text(session):
        return None, 'read_evidence_reparse'
    try:
        reparsed = grok_adapter.parse(profile, raw_text, session)
        uses, results, duplicate = _tool_index(raw_text)
    except (OSError, TypeError, ValueError):
        return None, 'read_evidence_reparse'
    if reparsed != parsed:
        return None, 'read_evidence_reparse'
    try:
        package = _file_ref(package_ref)
    except (OSError, TypeError, ValueError):
        return None, 'proof_binding_invalid'
    if duplicate or set(uses) != set(results):
        return None, 'read_evidence_identity'
    if not isinstance(required_reads, list) or not required_reads:
        return None, 'required_read_unproven'
    raw_sha, proofs = _byte_digest(bytes(raw_stdout)), []
    for want in required_reads:
        if not isinstance(want, dict):
            return None, 'required_read_missing'
        chunks, _total, code = _chunks_for(want, parsed, uses, results)
        if code is not None:
            return None, code
        proof, code = _make_proof(want, chunks, parsed, profile, package, raw_sha)
        if code in ('read_rendering_mismatch', 'proof_invalid'):
            from agent_coop import grok_read_ranges
            proof, code = grok_read_ranges.build(
                want, parsed, profile, package, raw_sha, uses, results)
        if code is not None:
            return None, code
        proofs.append(proof)
    return proofs, None


from agent_coop.grok_read_proof_verify import (
    _binding_complete, _validate_binding, _validate_context, _validate_identity,
    _validate_ranges, _validate_shape, _validate_source_rendering,
    required_reads_proven, validate_derived_proof)
