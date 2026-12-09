"""Runtime 子进程边界：有界墙钟/输出、进程树终止与 invoke 收据。"""
import hashlib
import json
import os
import subprocess
import time
from contextlib import nullcontext
from pathlib import Path

from . import adapters


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _validate_budget(timeout_seconds, output_limit_bytes):
    if timeout_seconds is not None and (
            not isinstance(timeout_seconds, (int, float))
            or isinstance(timeout_seconds, bool)
            or not 0 < timeout_seconds < float('inf')):
        raise ValueError('timeout_seconds must be a positive finite number')
    if (not isinstance(output_limit_bytes, int)
            or isinstance(output_limit_bytes, bool)
            or output_limit_bytes <= 0):
        raise ValueError('output_limit_bytes must be a positive integer')


def _project_custody(custody):
    """返回已验证的 project 凭据：直接已 start 的 C4，或既有 M 包装内同一 inner。"""
    if custody is None:
        return None
    try:
        from agent_coop.project_execution_custody import ProjectExecutionCustody
    except Exception:
        return None
    if (isinstance(custody, ProjectExecutionCustody)
            and getattr(custody, '_started', False) is True):
        return custody
    try:
        from agent_coop.pipeline_runtime import _Custody, ProductionCustody
    except Exception:
        return None
    if type(custody) not in (_Custody, ProductionCustody):
        return None
    inner = getattr(custody, '_inner_custody', None)
    if type(inner) is not ProjectExecutionCustody:
        return None
    if getattr(inner, '_started', False) is not True:
        return None
    if custody._store is not inner.store:
        return None
    if custody._permit != inner.permit_record_digest:
        return None
    return inner


def _resolve_log_dir(cwd, log_dir, custody=None):
    from .paths import checked
    root = Path(cwd).absolute()
    provided = Path(log_dir)
    if not provided.is_absolute():
        provided = root / provided
    try:
        runtime_base = Path(checked(root, '.runtime'))
        try:
            relative = provided.relative_to(root)
        except ValueError:
            raise ValueError('log_dir must be inside the isolation root')
        target = Path(checked(root, relative))
        if target != runtime_base and runtime_base not in target.parents:
            raise ValueError(
                'log_dir must be inside the isolation root .runtime')
        return target
    except ValueError as exc:
        if 'root marker missing' not in str(exc):
            raise
    verified = _project_custody(custody)
    if verified is None:
        raise ValueError('root marker missing')
    return _resolve_project_log_dir(root, provided, verified)


def _resolve_project_log_dir(root, provided, custody):
    """正式 project 分支：须已核 custody 的 cwd/log 与真实 Git 工作树。"""
    from .paths import canonical_absolute, git_root, project_checked
    from agent_coop import project_execution_read as reader
    ctx = reader.permit_context(
        custody.store, custody.store.read(),
        custody.permit_record_digest, False)
    manifest = ctx['launch_manifest']
    actual_root = Path(canonical_absolute(root))
    if actual_root != Path(canonical_absolute(manifest['cwd'])):
        raise ValueError('log_dir must match the permitted execution cwd')
    execution = git_root(actual_root)
    if execution is None:
        raise ValueError('root marker missing')
    canonical = Path(canonical_absolute(provided))
    base = None
    for candidate in (actual_root, execution):
        try:
            relative = canonical.relative_to(candidate)
        except ValueError:
            continue
        base = candidate
        break
    if base is None:
        raise ValueError('log_dir must be inside the execution root')
    target = Path(project_checked(base, relative))
    runtime_base = Path(canonical_absolute(base / '.runtime'))
    if target != runtime_base and runtime_base not in target.parents:
        raise ValueError('log_dir must be inside the execution root .runtime')
    if target != Path(canonical_absolute(manifest['log_dir'])):
        raise ValueError('log_dir must match the permitted manifest log_dir')
    return target


def _verify_project_launch(custody, argv, env):
    """Popen 前对正式 permit 的 argv/env/claim/host 逐项重核。"""
    from agent_coop import project_execution_custody as custody_module
    from agent_coop import project_execution_read as reader
    from agent_coop import profile_launch_runtime
    store = custody.store
    state = store.read()
    ctx = reader.permit_context(
        store, state, custody.permit_record_digest, False)
    manifest = ctx['launch_manifest']
    if list(argv) != list(manifest.get('argv') or []):
        raise ValueError('launch_argv_mismatch')
    custody_module.host_binding(manifest)
    claim = reader.claim(state, ctx['claim_id'])
    if (claim.get('occupancy') != 'held'
            or claim.get('epoch') != ctx['epoch']
            or claim.get('work_ref') != ctx['work_ref']):
        raise ValueError('permit_not_current')
    try:
        expected = profile_launch_runtime.environment_from_spec(
            manifest.get('environment_spec_ref'))
    except Exception as exc:
        raise ValueError('launch_environment_unproven') from exc
    if env is None or dict(env) != expected:
        raise ValueError('launch_environment_mismatch')
    return manifest


resolve_log_dir = _resolve_log_dir

# 旧私有采集名的兼容别名；唯一实现已迁至 runtime_capture（保持公开入口不变）。
from . import runtime_capture as _capture_module  # noqa: E402
_pump_stream = _capture_module.pump_stream
_supervise = _capture_module.supervise
_classify_failure = _capture_module.classify_failure
_terminate_tree = _capture_module.terminate_tree
_close = _capture_module.close
_write_logs = _capture_module.write_logs


def _collect(proc, timeout_seconds, output_limit_bytes):
    return _capture_module.collect(proc, timeout_seconds, output_limit_bytes)


def _recorded_capture_failure(failure, returncode):
    """非零进程 exit 留在 native returncode；capture.failure 只留传输错误。"""
    from . import execution_capture as release
    if failure == release.legacy_exit_failure(returncode):
        return None
    return failure


def run_bounded(argv, cwd, log_dir, timeout_seconds, output_limit_bytes,
                env=None, *, custody=None):
    from . import runtime_capture as capture
    _validate_budget(timeout_seconds, output_limit_bytes)
    start = time.monotonic()

    popen_kwargs = {}
    if os.name != 'nt':
        popen_kwargs['start_new_session'] = True
    if env is not None:
        popen_kwargs['env'] = env
    with capture.prestart_boundary(custody, argv, cwd, log_dir) as boundary:
        with custody.start(argv) if custody is not None else nullcontext():
            verified = _project_custody(custody)
            log_path = _resolve_log_dir(cwd, log_dir, verified)
            if verified is not None:
                _verify_project_launch(verified, argv, env)
            log_path.mkdir(parents=True, exist_ok=custody is None)
            boundary.enter_popen()
            proc = subprocess.Popen(
                argv, cwd=str(cwd), shell=False,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, **popen_kwargs,
            )
    observed = False
    try:
        if custody is not None:
            custody.observe('spawn', proc)
            observed = True
    except Exception:
        capture.terminate_tree(proc)
        raise
    finally:
        out_bytes, err_bytes, failure, drained, reader_eof = capture.collect(
            proc, timeout_seconds, output_limit_bytes)
        recorded_failure = _recorded_capture_failure(failure, proc.returncode)
        try:
            capture.write_logs(log_path, out_bytes, err_bytes)
        finally:
            if observed:
                finish = getattr(custody, 'finish', None)
                if callable(finish):
                    actual = capture.build_capture(
                        log_path, out_bytes, err_bytes, recorded_failure,
                        drained, reader_eof)
                    capture.deliver(proc, actual, finish)
                elif drained:
                    custody.observe('stop', proc)
    wall = time.monotonic() - start
    if failure:
        raise RuntimeError(failure)
    return {
        'stdout': out_bytes.decode('utf-8'),
        'stderr': err_bytes.decode('utf-8'),
        'exit_code': proc.returncode,
        'wall_seconds': wall,
        'stdout_sha256': hashlib.sha256(out_bytes).hexdigest(),
        'stderr_sha256': hashlib.sha256(err_bytes).hexdigest(),
    }


def _validate_turn_capability(adapter, max_turns):
    if max_turns is None:
        return
    if (not isinstance(max_turns, int)
            or isinstance(max_turns, bool)
            or max_turns <= 0):
        raise ValueError('max_turns must be a positive integer')
    if adapters.turn_cap_capability(adapter) != 'mapped':
        raise ValueError('turn_cap_unsupported')


def _validate_model_call_limit(profile):
    if 'model_call_limit' not in profile:
        return
    limit = profile['model_call_limit']
    if limit is None:
        return
    if (not isinstance(limit, int) or isinstance(limit, bool)
            or limit < 0):
        raise ValueError('budget_invalid')
    if limit == 0:
        raise ValueError('model_call_limit_zero')
    raise ValueError('cost_unmetered')


def _budget_gate(profile):
    if 'timeout_seconds' not in profile:
        raise ValueError('budget_unconfigured: timeout_seconds')
    if 'max_turns' not in profile:
        raise ValueError('budget_unconfigured: max_turns')
    if ('output_limit_bytes' not in profile
            or profile['output_limit_bytes'] is None):
        raise ValueError('output_limit_unconfigured')
    _validate_budget(profile['timeout_seconds'],
                     profile['output_limit_bytes'])
    _validate_turn_capability(profile['adapter'], profile['max_turns'])
    _validate_model_call_limit(profile)


def invoke(profile, prompt, cwd, log_dir, session_id, *, custody=None):
    _verify_hashes(profile)
    _verify_cwd(profile, cwd)
    _budget_gate(profile)
    argv = adapters.command(profile, prompt, session_id)
    env = _build_env(profile['permissions']['environment'])
    custody_options = {} if custody is None else {'custody': custody}
    bounded = run_bounded(argv, cwd, log_dir, profile['timeout_seconds'],
                          profile['output_limit_bytes'], env=env, **custody_options)
    receipt = adapters.parse(profile, bounded['stdout'], session_id,
                             prompt=prompt)
    receipt['exit_code'] = bounded['exit_code']
    receipt['wall_seconds'] = bounded['wall_seconds']
    receipt['stdout_sha256'] = bounded['stdout_sha256']
    receipt['stderr_sha256'] = bounded['stderr_sha256']
    return receipt


SEAL_NAME = 'terminal-seal.json'
FAILURE_NAME = 'terminal-seal-failure.json'
SEAL_SCHEMA = 'typed-terminal-seal/1'
SEAL_REQUEST_KEYS = ('attempt_id', 'work_ref', 'actor_id', 'subject_sha256',
                     'config_digest', 'required_reads')


def _seal_write(log_path, name, value):
    path = Path(log_path) / name
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        from .paths import write_json
        write_json(path, value)
    except (OSError, ValueError):
        pass


def _seal_log_path(cwd, log_dir):
    try:
        return _resolve_log_dir(cwd, log_dir)
    except (OSError, TypeError, ValueError):
        return None


def _seal_failure(log_path, exc):
    if log_path is None:
        return
    _seal_write(log_path, FAILURE_NAME, {
        'schema': SEAL_SCHEMA + ':failure',
        'reason': str(exc)[:512]})


def _seal_request_value(request):
    if not isinstance(request, dict):
        raise ValueError('seal request must be an object')
    for key in SEAL_REQUEST_KEYS:
        if key not in request:
            raise ValueError(f'seal request missing {key}')
    if 'head_identity' in request:
        raise ValueError('head_identity is not supplied by the caller')
    if not isinstance(request['required_reads'], list):
        raise ValueError('required_reads must be a list')


def _prompt_bytes(prompt):
    if not isinstance(prompt, str) or not prompt:
        raise ValueError('prompt must be a non-empty str')
    try:
        return prompt.encode('utf-8')
    except UnicodeEncodeError as exc:
        raise ValueError('prompt must encode as UTF-8') from exc


def _write_input(log_path, data):
    path = Path(log_path) / 'input.txt'
    try:
        with path.open('xb') as handle:
            handle.write(data)
    except FileExistsError as exc:
        raise ValueError('input.txt already exists') from exc


def _seal(profile, receipt, parsed, request, cwd, input_digest):
    final = parsed.get('raw_text')
    if not isinstance(final, str) or not final:
        raise RuntimeError('final text missing')
    if parsed.get('session_id') != receipt.get('session_id'):
        raise RuntimeError('session identity mismatch')
    pin, code = adapters.profile_pin(profile, 'profile_invalid')
    if pin is None:
        raise RuntimeError(f'profile pin {code}')
    return {
        'schema': SEAL_SCHEMA,
        'attempt_id': request['attempt_id'],
        'session_id': parsed['session_id'],
        'actor_id': request['actor_id'],
        'subject_sha256': request['subject_sha256'],
        'input_digest': input_digest,
        'config_digest': request['config_digest'],
        'work_ref': request['work_ref'],
        'cwd': adapters.canonical_path(cwd),
        'required_reads': [dict(item) for item in request['required_reads']],
        'stdout_sha256': receipt['stdout_sha256'],
        'process_exit_code': receipt['exit_code'],
        'seal_final_sha256': hashlib.sha256(final.encode('utf-8')).hexdigest(),
        'head_identity': None,
        'profile': pin,
    }


def invoke_sealed(profile, prompt, cwd, log_dir, session_id, seal_request, *, custody=None):
    """现有 invoke 的薄包装：只写日志目录 seal，不写 Store。"""
    prompt_data = _prompt_bytes(prompt)
    _seal_request_value(seal_request)
    log_path = _seal_log_path(cwd, log_dir)
    custody_options = {} if custody is None else {'custody': custody}
    try:
        receipt = invoke(profile, prompt, cwd, log_dir, session_id, **custody_options)
    except Exception as exc:
        if custody is None:
            _seal_failure(log_path, exc)
        raise
    if log_path is None:
        return receipt
    try:
        _write_input(log_path, prompt_data)
        data = (log_path / 'stdout.log').read_bytes()
        if hashlib.sha256(data).hexdigest() != receipt.get('stdout_sha256'):
            raise RuntimeError('stdout sha256 mismatch')
        parsed = adapters.parse(profile, data.decode('utf-8'), session_id,
                                prompt=prompt)
        _seal_write(log_path, SEAL_NAME, _seal(
            profile, receipt, parsed, seal_request, cwd,
            hashlib.sha256(prompt_data).hexdigest()))
        return receipt
    except Exception as exc:
        _seal_failure(log_path, exc)
        return receipt


def _verify_cwd(profile, cwd):
    permissions = profile.get('permissions')
    if not isinstance(permissions, dict):
        raise ValueError('permissions are required')
    root = permissions.get('root')
    if not isinstance(root, str) or not root:
        raise ValueError('permissions.root is required')
    actual = adapters.canonical_path(cwd)
    if root != actual:
        raise ValueError(f'cwd does not match permissions.root: {actual} != {root}')


def _build_env(environment):
    if not isinstance(environment, dict):
        raise ValueError('permissions.environment must be an object')
    if set(environment) != {'inherit', 'set'}:
        raise ValueError(
            'permissions.environment must contain exactly inherit and set')
    inherit = environment['inherit']
    if not isinstance(inherit, (list, tuple)):
        raise ValueError('environment.inherit must be a list')
    seen = {}
    for name in inherit:
        if not isinstance(name, str) or not name:
            raise ValueError(
                'environment.inherit names must be non-empty strings')
        key = name.casefold()
        if key in seen:
            raise ValueError(
                f'duplicate or case-ambiguous inherit name: {name}')
        seen[key] = name
    set_values = environment['set']
    if not isinstance(set_values, dict):
        raise ValueError('environment.set must be an object')
    set_seen = set()
    for key, value in set_values.items():
        if not isinstance(key, str) or not key:
            raise ValueError('environment.set keys must be non-empty strings')
        if not isinstance(value, str):
            raise ValueError('environment.set values must be strings')
        folded = key.casefold()
        if folded in seen and seen[folded] != key:
            raise ValueError(
                f'set key case-conflicts with inherit name: {key}')
        if folded in set_seen:
            raise ValueError(
                f'duplicate or case-ambiguous set key: {key}')
        set_seen.add(folded)
    env = {}
    for name in inherit:
        if name in os.environ:
            env[name] = os.environ[name]
    env.update(set_values)
    if not env.get('PATH'):
        raise ValueError('PATH must be non-empty in the subprocess environment')
    if os.name == 'nt' and not env.get('SYSTEMROOT'):
        raise ValueError('SYSTEMROOT must be non-empty on Windows')
    return env


def _verify_hashes(profile):
    _verify_file_hash(profile.get('executable'),
                      profile.get('executable_sha256'), 'executable')
    _verify_file_hash(profile.get('entry'),
                      profile.get('entry_sha256'), 'entry')
    if profile.get('adapter') == 'kimi':
        _verify_file_hash(profile.get('agent_file'),
                          profile.get('agent_file_sha256'), 'agent_file')


def _verify_file_hash(path, expected, label):
    if not path:
        raise ValueError(f'{label} is required')
    if not expected:
        raise ValueError(f'{label}_sha256 is required')
    resolved = Path(path)
    if not resolved.is_absolute():
        raise ValueError(f'{label} must be an absolute path: {path}')
    if not resolved.is_file():
        raise ValueError(f'{label} is not a regular file: {path}')
    actual = _sha256(resolved)
    if actual != expected:
        raise ValueError(f'{label} sha256 mismatch: {actual} != {expected}')
