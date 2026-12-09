"""Custody, model execution and recovery; dependencies resolve on the owner."""
from agent_coop import pipeline_runtime as owner_module


def _prompt_bytes(manifest):
    data = owner_module._file_bytes(manifest.get('prompt_ref'))
    if not data:
        raise ValueError('prompt_invalid')
    return data


def _write_exclusive(path, value, loader):
    from agent_coop.paths import write_json
    try:
        write_json(path, value, exclusive=True)
    except FileExistsError:
        existing, code = loader(path)
        if code is not None or existing != value:
            raise ValueError('record_already_present')


def _stop_evidence(store, digest):
    envelope = owner_module._reader(
        'project_execution', 'read_execution_receipt')(store, digest)
    observation = owner_module._document(envelope).get('observation')
    if not isinstance(observation, dict):
        raise ValueError('stop_observation_invalid')
    return (observation,
            owner_module.provenance.validate_snapshot(observation['execution_snapshot']),
            owner_module.provenance.validate_capture(observation['capture']),
            owner_module.provenance.validate_native_stop(owner_module._reader(
                'project_execution', 'read_native_stop')(store, digest)))


def _review_origin(store, permit_digest, work_spec):
    value = owner_module._reader('project_execution', 'review_origin')(store, permit_digest)
    if not isinstance(value, dict) or set(value) != {
            'terminal', 'execution_receipt', 'verification_evidence'}:
        raise ValueError('review_origin_invalid')
    terminal, receipt, evidence = (value[key] for key in (
        'terminal', 'execution_receipt', 'verification_evidence'))
    if (not isinstance(terminal, dict) or not isinstance(receipt, dict)
            or not isinstance(evidence, list) or not evidence):
        raise ValueError('review_origin_invalid')
    owner_module._row_digest(terminal)
    document = terminal.get('document')
    if not isinstance(document, dict):
        raise ValueError('review_origin_invalid')
    _observation, snapshot, _capture, _native = owner_module._formal_stop(
        store, receipt.get('record_digest'))
    if (document.get('authority_scope') != 'pipeline_execution'
            or document.get('execution_receipt_digest') != receipt.get('record_digest')
            or document.get('head_identity') != snapshot['head_identity']
            or document.get('input_digest') != snapshot['input_digest']
            or document.get('subject_sha256') != owner_module.provenance.subject_from_snapshot(snapshot)):
        raise ValueError('review_origin_mismatch')
    for item in evidence:
        item = owner_module.provenance.validate_verification(item)
        if (item['delivery_record_digest'] != terminal.get('record_digest')
                or item['subject_sha256'] != document['subject_sha256']
                or item['input_digest'] != document['input_digest']):
            raise ValueError('review_origin_mismatch')
    candidate = owner_module.provenance.candidate_refs(snapshot)
    return {'subject_sha256': document['subject_sha256'],
            'head_identity': document['head_identity'],
            'input_digest': document['input_digest'], 'candidate_refs': candidate}


def _build_seal(store, execution_observation, manifest, work_spec, receipt,
                profile, snapshot, capture, native, prompt, origin=None):
    stdout = owner_module._file_bytes(capture['stdout_ref'])
    if owner_module.hashlib.sha256(stdout).hexdigest() != capture['stdout_sha256']:
        raise ValueError('stdout_hash_mismatch')
    parsed = owner_module.adapters.parse(profile, stdout.decode('utf-8'), manifest['session_id'])
    if not isinstance(parsed.get('raw_text'), str) or not parsed['raw_text']:
        raise ValueError('final_missing')
    return owner_module.provenance.build_stage_seal(
        work_spec, manifest, execution_observation, store.read()['config_digest'],
        snapshot, stdout_sha256=capture['stdout_sha256'], exit_code=native['exit_code'],
        final_sha256=owner_module.hashlib.sha256(parsed['raw_text'].encode('utf-8')).hexdigest(),
        profile=profile, execution_receipt_digest=receipt,
        producer_binding=work_spec['handler_ref'], prompt_data=prompt, origin=origin)


def _append_typed(store, manifest, work_spec):
    request = {'schema': 'typed-terminal-request/2',
               'idempotency_key': 'terminal:%s:%s' % (
                   manifest['session_id'], work_spec['work_ref']),
               'work_ref': work_spec['work_ref'],
               'log_dir': str(owner_module.Path(manifest['log_dir'])),
               'authority_scope': 'pipeline_execution'}
    try:
        result = store.append_typed_terminal(request, expected_revision=store.read()['revision'])
    except (TypeError, ValueError):
        return None
    return result if isinstance(result, dict) and result.get('decision') in ('appended', 'idempotent') else None


class _Custody:
    def __init__(self, store, permit_record_digest, host_ref):
        self._store = store
        self._permit = permit_record_digest
        self._host_ref = host_ref
        self._inner_custody = None
        self.digest = None

    def _inner(self):
        if self._inner_custody is None:
            factory = owner_module._reader('project_execution', 'ProjectExecutionCustody')
            self._inner_custody = factory(self._store, self._permit)
        return self._inner_custody

    def start(self, argv):
        owner_module.provenance.require_host_runtime(self._host_ref)
        return self._inner().start(argv)

    def observe(self, kind, proc):
        return self._inner().observe(kind, proc)

    def finish(self, proc, actual):
        result = self._inner().finish(proc, actual)
        self.digest = owner_module.provenance.execution_receipt_digest(result)
        return result


class ProductionCustody(_Custody):
    """Publish a seal after the stop; retain receipt and HOLD on failure."""
    def __init__(self, store, permit_record_digest, *, manifest, work_spec,
                 profile, origin=None):
        super().__init__(store, permit_record_digest, manifest.get('host_interpreter_ref'))
        self._manifest = manifest
        self._work_spec = work_spec
        self._profile = profile
        self._origin = origin
        self.receipt = None
        self.hold = None

    def finish(self, proc, actual):
        result = super().finish(proc, actual)
        self.receipt = self.digest
        try:
            self._publish(self.receipt)
        except (OSError, ValueError) as error:
            self.hold = str(error) or 'seal_failed'
            return result
        if owner_module._append_typed(self._store, self._manifest, self._work_spec) is None:
            self.hold = 'typed_unavailable'
        return result

    def _publish(self, receipt):
        observation, snapshot, capture, native = owner_module._formal_stop(self._store, receipt)
        seal = owner_module._build_seal(
            self._store, observation, self._manifest, self._work_spec, receipt,
            self._profile, snapshot, capture, native,
            owner_module._prompt_bytes(self._manifest), self._origin)
        owner_module._write_exclusive(
            owner_module.Path(self._manifest['log_dir']) / owner_module.provenance.SEAL_NAME,
            seal, owner_module.provenance.load_seal)


def run_model(store, permit_record_digest, *, expected_revision):
    state = owner_module._state(store, expected_revision)
    permit, manifest, work_spec = owner_module._permit(store, permit_record_digest)
    if work_spec.get('execution_kind') != owner_module.MODEL:
        raise ValueError('execution_kind_mismatch')
    owner_module._goal_gate(store, state, permit)
    owner_module.provenance.require_host_runtime(manifest.get('host_interpreter_ref'))
    _categories, stage = owner_module._categories_proven(work_spec)
    origin = (owner_module._review_origin(store, permit_record_digest, work_spec)
              if stage == 'review' else None)
    profile = owner_module._reader('project_execution', 'read_model_profile')(
        store, permit_record_digest)
    prompt = owner_module._prompt_bytes(manifest).decode('utf-8')
    if owner_module.adapters.command(profile, prompt, manifest['session_id']) != manifest['argv']:
        raise ValueError('compiled_argv_mismatch')
    custody = owner_module.ProductionCustody(
        store, permit_record_digest, manifest=manifest, work_spec=work_spec,
        profile=profile, origin=origin)
    receipt = owner_module.runtime.invoke(
        profile, prompt, manifest['cwd'], manifest['log_dir'], manifest['session_id'],
        custody=custody)
    if custody.hold is not None:
        return {'decision': 'hold', 'code': custody.hold,
                'execution_receipt_digest': custody.receipt, 'invoke_receipt': receipt}
    return receipt


def resume_terminal(store, execution_receipt_digest, *, expected_revision):
    state = owner_module._state(store, expected_revision)
    if not owner_module.provenance.is_digest(execution_receipt_digest):
        raise ValueError('execution_receipt_digest_invalid')
    observation, snapshot, capture, native = owner_module._formal_stop(
        store, execution_receipt_digest)
    if observation.get('operation') not in ('stop', 'reconcile'):
        raise ValueError('stop_observation_invalid')
    permit_digest = observation.get('permit_record_digest')
    if not owner_module.provenance.is_digest(permit_digest):
        raise ValueError('permit_digest_invalid')
    permit, manifest, work_spec = owner_module._permit(store, permit_digest)
    if work_spec.get('execution_kind') != owner_module.MODEL:
        raise ValueError('execution_kind_mismatch')
    _categories, stage = owner_module._categories_proven(work_spec)
    origin = (owner_module._review_origin(store, permit_digest, work_spec)
              if stage == 'review' else None)
    rows = (state.get('data') or {}).get('typed_terminals')
    if not isinstance(rows, list):
        raise ValueError('terminal_state_invalid')
    existing = [row for row in rows
                if isinstance(row, dict) and owner_module._row_digest(row)
                and (row.get('document') or {}).get('work_ref') == work_spec['work_ref']
                and (row.get('document') or {}).get('session_id') == manifest['session_id']]
    if len(existing) > 1:
        raise ValueError('terminal_ambiguous')
    if existing:
        return {'decision': 'idempotent', 'item_digest': existing[0]['record_digest'],
                'store_revision': state['revision']}
    log_dir = owner_module.Path(manifest['log_dir'])
    seal, _code = owner_module.provenance.load_seal(log_dir / owner_module.provenance.SEAL_NAME)
    if seal is None:
        if native['exit_code'] != 0:
            raise ValueError('process_exit_failed')
        stdout = owner_module._file_bytes(capture['stdout_ref'])
        if owner_module.hashlib.sha256(stdout).hexdigest() != capture['stdout_sha256']:
            raise ValueError('stdout_hash_mismatch')
        prompt = owner_module._prompt_bytes(manifest)
        profile = owner_module._reader('project_execution', 'read_model_profile')(store, permit_digest)
        seal = owner_module._build_seal(
            store, observation, manifest, work_spec, execution_receipt_digest,
            profile, snapshot, capture, native, prompt, origin)
        owner_module._write_exclusive(
            log_dir / owner_module.provenance.SEAL_NAME, seal, owner_module.provenance.load_seal)
    owner_module.provenance.validate_seal_v2(seal)
    if seal['process_exit_code'] != native['exit_code']:
        raise ValueError('recovery_seal_exit_mismatch')
    if seal['execution_receipt_digest'] != execution_receipt_digest:
        raise ValueError('recovery_seal_receipt_mismatch')
    if seal['head_identity'] != snapshot['head_identity']:
        raise ValueError('recovery_seal_snapshot_mismatch')
    if origin is not None and (seal['subject_sha256'], seal['input_digest']) != (
            origin['subject_sha256'], origin['input_digest']):
        raise ValueError('recovery_seal_origin_mismatch')
    result = owner_module._append_typed(store, manifest, work_spec)
    if result is None:
        return {'decision': 'hold', 'code': 'typed_unavailable',
                'execution_receipt_digest': execution_receipt_digest,
                'store_revision': store.read()['revision']}
    return result
