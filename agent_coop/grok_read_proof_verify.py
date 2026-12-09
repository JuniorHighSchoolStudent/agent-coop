"""Proof verification using the original module as the dynamic symbol owner."""
from agent_coop import grok_read_evidence as owner_module


def required_reads_proven(required_reads, observations, proofs, *, binding=None):
    """Validate the full document proof set before covering a category subset."""
    if (not isinstance(required_reads, list) or not required_reads
            or not isinstance(observations, list)
            or proofs is not None and not isinstance(proofs, list)):
        return False
    proof_list = proofs or []
    declared = required_reads
    if proof_list:
        if (not owner_module._binding_complete(binding)
                or binding['observed_tool_results'] != observations):
            return False
        declared = binding.get('required_reads')
        if not isinstance(declared, list) or not declared:
            return False
        if any(want not in declared for want in required_reads):
            return False
    if any(not isinstance(want, dict) or not owner_module._text(want.get('tool'))
            or not owner_module._text(want.get('owner_path'))
            or not owner_module._digest(want.get('sha256')) for want in declared):
        return False
    covered = set()
    for proof in proof_list:
        matches = [want for want in declared
                   if owner_module._same_source(proof, want)]
        if len(matches) != 1:
            return False
        key = (owner_module._canonical(matches[0]['owner_path']),
               matches[0]['sha256'])
        if key in covered:
            return False
        try:
            owner_module.validate_derived_proof(proof, matches[0], binding=binding)
        except (OSError, TypeError, ValueError):
            return False
        covered.add(key)
    for want in required_reads:
        if (not isinstance(want, dict)
                or not owner_module._text(want.get('tool'))
                or not owner_module._text(want.get('owner_path'))
                or not owner_module._digest(want.get('sha256'))):
            return False
        key = (owner_module._canonical(want['owner_path']), want['sha256'])
        if key not in covered and not owner_module._native_supported(want, observations):
            return False
    return True


def _validate_ranges(ranges):
    if not isinstance(ranges, list) or not ranges:
        raise ValueError('proof_ranges_invalid')
    ids, totals = set(), set()
    offsets = []
    previous_end = None
    for item in ranges:
        if not isinstance(item, dict) or set(item) != owner_module.RANGE_KEYS:
            raise ValueError('proof_range_shape')
        tool_id = item.get('tool_use_id')
        if not owner_module._text(tool_id) or tool_id in ids:
            raise ValueError('proof_range_identity')
        ids.add(tool_id)
        if not owner_module._digest(item.get('chunk_sha256')):
            raise ValueError('proof_range_chunk')
        if item.get('range_sha256') != owner_module._range_digest(item):
            raise ValueError('proof_range_digest')
        total, line_count = item.get('total_lines'), item.get('line_count')
        if (not owner_module._is_int(total) or total <= 0
                or not owner_module._is_int(line_count) or line_count < 1):
            raise ValueError('proof_range_count')
        totals.add(total)
        offset, limit, eof = item.get('offset'), item.get('limit'), item.get('eof')
        if not isinstance(eof, bool):
            raise ValueError('proof_range_eof')
        if limit is not None and (not owner_module._is_int(limit) or limit <= 0):
            raise ValueError('proof_range_limit')
        if limit is not None and line_count > limit:
            raise ValueError('proof_range_limit')
        if offset is None:
            if len(ranges) != 1 or limit is not None or eof is not True:
                raise ValueError('proof_range_full')
            if line_count != total:
                raise ValueError('proof_range_full')
            continue
        if (not owner_module._is_int(offset) or offset < 1
                or offset + line_count - 1 > total):
            raise ValueError('proof_range_offset')
        if previous_end is not None and offset != previous_end:
            raise ValueError('proof_range_gap')
        previous_end = offset + line_count
        offsets.append(offset)
    if len(totals) != 1:
        raise ValueError('proof_total_mismatch')
    if offsets:
        if offsets[0] != 1 or previous_end not in (
                next(iter(totals)), next(iter(totals)) + 1):
            raise ValueError('proof_range_bounds')
        eofs = [index for index, item in enumerate(ranges) if item['eof']]
        if eofs != [len(ranges) - 1]:
            raise ValueError('proof_range_eof')


def _validate_identity(proof, schema=owner_module.PROOF_SCHEMA):
    if not isinstance(proof, dict) or set(proof) != owner_module.PROOF_KEYS:
        raise ValueError('proof_shape_invalid')
    if proof.get('schema') != schema or proof.get('origin') != 'derived':
        raise ValueError('proof_origin_invalid')
    source = proof.get('source')
    if not isinstance(source, dict) or set(source) != {'path', 'sha256'}:
        raise ValueError('proof_source_invalid')
    if (owner_module._canonical(source.get('path')) != source['path']
            or not owner_module._digest(source['sha256'])):
        raise ValueError('proof_source_invalid')
    for key in ('raw_stream_sha256', 'observed_sha256'):
        if not owner_module._digest(proof.get(key)):
            raise ValueError('proof_digest_invalid')
    if (not owner_module._text(proof.get('model'))
            or not owner_module._text(proof.get('session_id'))):
        raise ValueError('proof_identity_invalid')
    profile = proof.get('profile')
    if not isinstance(profile, dict):
        raise ValueError('proof_profile_invalid')
    pin, code = owner_module.grok_adapter.profile_pin(profile, 'proof_profile_invalid')
    if code is not None or pin is None or pin['adapter'] != 'grok':
        raise ValueError('proof_profile_invalid')
    if proof['model'] != pin['model']:
        raise ValueError('proof_profile_invalid')
    try:
        owner_module._file_ref(proof.get('package'))
        executable = owner_module._file_ref(proof.get('executable'))
    except ValueError:
        raise ValueError('proof_binding_invalid') from None
    if executable != {'path': pin['executable'],
                      'sha256': pin['executable_sha256']}:
        raise ValueError('proof_executable_invalid')


def _validate_shape(proof):
    owner_module._validate_identity(proof)
    source = proof['source']
    if proof.get('rendering') not in owner_module.RENDERING_RULES:
        raise ValueError('proof_rendering_invalid')
    owner_module._validate_ranges(proof.get('ranges'))
    content = proof.get('reconstructed_content')
    if not isinstance(content, str):
        raise ValueError('proof_content_invalid')
    observed = owner_module._byte_digest(content.encode('utf-8'))
    if observed != proof['observed_sha256']:
        raise ValueError('proof_content_invalid')
    if proof['rendering'] == owner_module.IDENTITY_RULE:
        if observed != source['sha256']:
            raise ValueError('proof_rendering_invalid')
    elif observed == source['sha256']:
        raise ValueError('proof_rendering_invalid')


def _binding_complete(binding):
    if not isinstance(binding, dict) or not owner_module.BINDING_KEYS <= set(binding):
        return False
    if not isinstance(binding['observed_tool_results'], list):
        return False
    if not owner_module._digest(binding['stdout_sha256']):
        return False
    if not owner_module._text(binding['session_id']):
        return False
    if not isinstance(binding['profile'], dict):
        return False
    try:
        owner_module._file_ref(binding['read_evidence_package_ref'])
    except (OSError, TypeError, ValueError):
        return False
    return True


def _validate_source_rendering(proof, binding):
    source_bytes = None
    if isinstance(binding, dict):
        candidate = binding.get('source_bytes')
        if candidate is not None:
            if not isinstance(candidate, (bytes, bytearray)):
                raise ValueError('proof_source_invalid')
            source_bytes = bytes(candidate)
    if source_bytes is None:
        try:
            source_bytes = owner_module.Path(proof['source']['path']).read_bytes()
        except OSError:
            raise ValueError('proof_source_unavailable') from None
    if owner_module._byte_digest(source_bytes) != proof['source']['sha256']:
        raise ValueError('proof_source_drift')
    try:
        source_bytes.decode('utf-8')
    except UnicodeDecodeError:
        raise ValueError('proof_source_encoding') from None
    observed = proof['reconstructed_content'].encode('utf-8')
    if owner_module._render(source_bytes, observed) != proof['rendering']:
        raise ValueError('proof_rendering_mismatch')


def _validate_context(proof, binding):
    if not owner_module._binding_complete(binding):
        raise ValueError('proof_binding_incomplete')
    if binding['stdout_sha256'] != proof['raw_stream_sha256']:
        raise ValueError('proof_stream_mismatch')
    if binding['session_id'] != proof['session_id']:
        raise ValueError('proof_session_mismatch')
    if binding['profile'] != proof['profile']:
        raise ValueError('proof_profile_mismatch')
    actual = binding.get('actual_model')
    if actual is not None and actual != proof['model']:
        raise ValueError('proof_model_mismatch')
    package = owner_module._file_ref(binding['read_evidence_package_ref'])
    if package != proof['package']:
        raise ValueError('proof_package_mismatch')


def _validate_binding(proof, binding):
    owner_module._validate_context(proof, binding)
    rows = binding['observed_tool_results']
    if isinstance(rows, list):
        parts = []
        for item in proof['ranges']:
            row = next((seen for seen in rows if isinstance(seen, dict)
                        and seen.get('tool_use_id') == item['tool_use_id']), None)
            if (row is None or row.get('is_error') is not False
                    or row.get('content_kind') not in ('text', 'text_blocks')
                    or not owner_module._same_path(
                        row.get('target'), proof['source']['path'])):
                raise ValueError('proof_observation_mismatch')
            fields = row.get('file_content')
            if not isinstance(fields, dict):
                raise ValueError('proof_observation_mismatch')
            raw = fields.get('raw_output')
            if (not isinstance(raw, str)
                    or owner_module._byte_digest(raw.encode('utf-8')) != item['chunk_sha256']
                    or fields.get('offset') != item['offset']
                    or fields.get('total_lines') != item['total_lines']
                    or owner_module._line_count(raw, item['offset'],
                                                item['total_lines']) != item['line_count']):
                raise ValueError('proof_observation_mismatch')
            parts.append(raw.encode('utf-8'))
        observed = b''.join(parts)
        if observed != proof['reconstructed_content'].encode('utf-8'):
            raise ValueError('proof_reconstruction_mismatch')
        if owner_module._byte_digest(observed) != proof['observed_sha256']:
            raise ValueError('proof_reconstruction_mismatch')


def validate_derived_proof(proof, required_read=None, *, binding=None):
    """Validate one closed derived proof and its signed document binding."""
    if isinstance(proof, dict) and proof.get('schema') == 'grok-derived-read-proof/2':
        from agent_coop import grok_read_ranges
        owner_module._validate_identity(proof, grok_read_ranges.PROOF_SCHEMA)
        owner_module._validate_context(proof, binding)
        grok_read_ranges.validate(proof, binding)
    else:
        owner_module._validate_shape(proof)
        owner_module._validate_source_rendering(proof, binding)
        owner_module._validate_binding(proof, binding)
    if required_read is not None:
        if not isinstance(required_read, dict):
            raise ValueError('proof_required_read_invalid')
        if (not owner_module._same_path(required_read.get('owner_path'),
                                        proof['source']['path'])
                or required_read.get('sha256') != proof['source']['sha256']):
            raise ValueError('proof_source_mismatch')
    return owner_module.copy.deepcopy(proof)
