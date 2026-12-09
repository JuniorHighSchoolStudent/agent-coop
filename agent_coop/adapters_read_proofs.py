"""Required-read parsing, coverage and proof helpers."""
import copy
import hashlib


def _owner():
    import importlib
    return importlib.import_module('agent_coop.adapters')


def parse_required_reads(profile, data, session_id, final_sha256,
                         required_reads):
    try:
        parsed = _owner().parse(profile, data.decode('utf-8'), session_id)
    except (OSError, ValueError, TypeError):
        return None, None, None, None, 'capture_invalid'
    if parsed.get('session_id') != session_id:
        return None, None, None, None, 'session_mismatch'
    if parsed.get('tool_errors') or parsed.get('tool_errors_unknown'):
        return None, None, None, None, 'tool_error'
    final = parsed.get('raw_text')
    if not isinstance(final, str) or not final:
        return None, None, None, None, 'final_missing'
    observed = hashlib.sha256(final.encode('utf-8')).hexdigest()
    if observed != final_sha256:
        return None, None, None, None, 'final_hash_mismatch'
    values = parsed.get('observed_tool_results')
    if not isinstance(values, list):
        return None, None, None, None, 'capture_invalid'
    states = []
    for want in required_reads:
        item = next((value for value in values
                     if value.get('name') == want['tool']
                     and value.get('target') == want['owner_path']), None)
        if (item is None or item.get('is_error') is not False
                or item.get('content_kind') not in ('text', 'text_blocks')
                or item.get('coverage_status') not in (
                    'supported', 'unsupported', 'unknown')):
            return None, None, None, None, 'required_read_missing'
        states.append(item['coverage_status'])
    if 'unknown' in states:
        coverage = 'unknown'
    elif all(state == 'supported' for state in states):
        coverage = 'supported'
    else:
        coverage = 'unsupported'
    return parsed, copy.deepcopy(values), coverage, observed, None


def parse_final(profile, data, session_id, final_sha256):
    try:
        parsed = _owner().parse(profile, data.decode('utf-8'), session_id)
    except (OSError, ValueError, TypeError):
        return None, None, 'capture_invalid'
    if parsed.get('session_id') != session_id:
        return None, None, 'session_mismatch'
    final = parsed.get('raw_text')
    if not isinstance(final, str) or not final:
        return None, None, 'final_missing'
    observed = hashlib.sha256(final.encode('utf-8')).hexdigest()
    if observed != final_sha256:
        return None, None, 'final_mismatch'
    return parsed, observed, None


def prove_required_reads(profile, raw_stdout, parsed, required_reads, *,
                         cwd, package_ref):
    adapter = profile.get('adapter') if isinstance(profile, dict) else None
    if adapter == 'codebuddy':
        return _owner().codebuddy_adapter.prove_required_reads(
            profile, raw_stdout, parsed, required_reads,
            cwd=cwd, package_ref=package_ref)
    if adapter == 'grok':
        return _owner()._grok_reads(parsed, required_reads)
    return None, 'required_read_unproven'


def prove_required_reads_v2(profile, raw_stdout, parsed, required_reads, *,
                            cwd, package_ref):
    adapter = profile.get('adapter') if isinstance(profile, dict) else None
    if adapter == 'grok':
        from agent_coop import grok_read_evidence
        proofs, code = grok_read_evidence.build_derived_read_proofs(
            profile, raw_stdout, parsed, required_reads,
            cwd=cwd, package_ref=package_ref)
        if code is not None:
            return None, None, None, code
        values = parsed.get('observed_tool_results')
        if not isinstance(values, list):
            return None, None, None, 'required_read_unproven'
        coverage, code = _owner().required_read_coverage(required_reads, values)
        return copy.deepcopy(values), proofs, coverage, code
    values, code = _owner().prove_required_reads(
        profile, raw_stdout, parsed, required_reads,
        cwd=cwd, package_ref=package_ref)
    if code is not None:
        return None, None, None, code
    coverage, code = _owner().required_read_coverage(required_reads, values)
    return values, [], coverage, code


def _same_observed_target(left, right):
    try:
        return _owner().canonical_path(left) == _owner().canonical_path(right)
    except (OSError, TypeError, ValueError):
        return left == right


def required_read_coverage(required_reads, observations):
    if not isinstance(required_reads, list) or not isinstance(observations, list):
        return None, 'required_read_missing'
    states = []
    for want in required_reads:
        matches = [seen for seen in observations
                   if isinstance(seen, dict)
                   and seen.get('name') == want.get('tool')
                   and _owner()._same_observed_target(
                       seen.get('target'), want.get('owner_path'))]
        item = next((seen for seen in matches
                     if seen.get('is_error') is False
                     and seen.get('content_kind') in ('text', 'text_blocks')
                     and seen.get('coverage_status') in (
                         'supported', 'unsupported', 'unknown', 'partial')), None)
        if item is None:
            return None, 'required_read_missing'
        states.append('unsupported' if item['coverage_status'] == 'partial'
                      else item['coverage_status'])
    if 'unknown' in states:
        return 'unknown', None
    return ('supported' if all(state == 'supported' for state in states)
            else 'unsupported'), None


def _native_required_reads(required_reads, observations):
    if (not isinstance(required_reads, list) or not required_reads
            or not isinstance(observations, list)):
        return False
    for want in required_reads:
        if (not isinstance(want, dict)
                or want.get('coverage_status') not in (None, 'supported')
                or not isinstance(want.get('tool'), str) or not want['tool']
                or not isinstance(want.get('owner_path'), str)
                or not want['owner_path']):
            return False
        found = any(
            isinstance(seen, dict) and seen.get('name') == want['tool']
            and _owner()._same_observed_target(seen.get('target'), want['owner_path'])
            and seen.get('is_error') is False
            and seen.get('content_kind') in ('text', 'text_blocks')
            and seen.get('coverage_status') == 'supported'
            for seen in observations)
        if not found:
            return False
    return True


def required_reads_proven(required_reads, observations, proofs, *, binding=None):
    if proofs is not None and not isinstance(proofs, list):
        return False
    profile = binding.get('profile') if isinstance(binding, dict) else None
    adapter = profile.get('adapter') if isinstance(profile, dict) else None
    if adapter not in ('grok', 'codebuddy'):
        return False
    proof_list = proofs or []
    if adapter == 'grok':
        from agent_coop import grok_read_evidence
        return grok_read_evidence.required_reads_proven(
            required_reads, observations, proof_list, binding=binding)
    if proof_list or not _owner()._native_required_reads(
            required_reads, observations):
        return False
    for want in required_reads:
        if not any(isinstance(row, dict)
                   and row.get('name') == want['tool']
                   and _owner()._same_observed_target(
                       row.get('target'), want['owner_path'])
                   and row.get('coverage_status') == 'supported'
                   and row.get('is_error') is False
                   and row.get('content_kind') in ('text', 'text_blocks')
                   and isinstance(row.get('file_content'), dict)
                   and row['file_content'].get('file_sha256') == want.get('sha256')
                   and _owner()._same_observed_target(
                       row['file_content'].get('absolute_path'),
                       want['owner_path'])
                   for row in observations):
            return False
    return True


def _grok_reads(parsed, required_reads):
    values = parsed.get('observed_tool_results') if isinstance(parsed, dict) else None
    if not isinstance(values, list) or not isinstance(required_reads, list):
        return None, 'required_read_unproven'
    for item in required_reads:
        if not isinstance(item, dict):
            return None, 'required_read_unproven'
        ref = {'path': item.get('owner_path', item.get('path')),
               'sha256': item.get('sha256')}
        if not _owner().grok_adapter.supported_read_matches(values, ref):
            return None, 'required_read_unproven'
    return copy.deepcopy(values), None
