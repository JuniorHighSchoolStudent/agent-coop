"""stage合法转换唯一归约；技术终态不授予业务接收。"""


TECHNICAL_TERMINALS = frozenset({'done', 'superseded', 'withdrawn'})
STAGE_STATUSES = TECHNICAL_TERMINALS | {'pending', 'running', 'failed'}


def all_terminal(steps):
    """调度终态；不表示业务已接收或所有步骤成功。"""
    return all(item['status'] in TECHNICAL_TERMINALS for item in steps)


def _exit_failed(state, entry, payload):
    if (entry['status'] != 'failed' or not isinstance(payload, dict)
            or payload.get('disposition') not in {'superseded', 'withdrawn'}
            or not payload.get('successor_work_refs')
            or not payload.get('evidence_refs')
            or not payload.get('request_digest')):
        raise ValueError('invalid failed work exit')
    entry['failure'] = {'revision': entry['terminal_revision'],
                        'error': state.get('error')}
    entry.update(status=payload['disposition'], accepted=False,
                 successor_work_refs=list(payload['successor_work_refs']),
                 exit_evidence_refs=list(payload['evidence_refs']),
                 exit_request_digest=payload['request_digest'],
                 terminal_revision=state['revision'] + 1)
    state.update(current_step=None, error=None)
    if any(item['status'] == 'failed' for item in state['steps']):
        state['phase'] = 'blocked'
    else:
        state['phase'] = ('complete' if all_terminal(state['steps']) else
                          'paused' if state.get('paused') else 'ready')


def transition(state, name, action, payload=None):
    entry = next((item for item in state['steps'] if item['name'] == name), None)
    if entry is None:
        raise KeyError(f'unknown step {name}')
    if action == 'exit_failed_work':
        _exit_failed(state, entry, payload)
        return
    if action == 'recover_prestart':
        # 受管失败→running：只翻转当前步，保留原失败 revision/事件，不 begin/新 start。
        if entry['status'] != 'failed':
            raise ValueError(f'step {name} is {entry["status"]}, not failed')
        entry['status'] = 'running'
        state.update(current_step=name, phase='running', error=None)
        return
    if action in ('recover_delivery', 'retry_verification'):
        # 受准 consume 的唯一归约：failed→pending，保留原 terminal_revision/历史。
        if entry['status'] != 'failed':
            raise ValueError(f'step {name} is {entry["status"]}, not failed')
        entry['status'] = 'pending'
        state.update(current_step=None,
                     phase='paused' if state.get('paused') else 'ready',
                     error=None)
        return
    if action == 'recover_review_prepared':
        # 受准 prepared consume 的唯一归约：父 failed→pending/ready，保原 terminal 与 held tuple。
        if entry['status'] != 'failed':
            raise ValueError(f'step {name} is {entry["status"]}, not failed')
        entry['status'] = 'pending'
        state.update(current_step=None,
                     phase='paused' if state.get('paused') else 'ready',
                     error=None)
        return
    if action == 'recover_verification_prestart_successor':
        # 新 kind consume：父 V 仅 failed→pending，绝不 done/PASS；原 terminal/旧 kind 保持。
        if entry['status'] != 'failed':
            raise ValueError(f'step {name} is {entry["status"]}, not failed')
        entry['status'] = 'pending'
        state.update(current_step=None,
                     phase='paused' if state.get('paused') else 'ready',
                     error=None)
        return
    if action == 'recover_verification':
        # 受准 consume 的唯一归约：该已停 verification 步 failed→done，清 current/error。
        if entry['status'] != 'failed':
            raise ValueError(f'step {name} is {entry["status"]}, not failed')
        entry['status'] = 'done'
        entry['terminal_revision'] = state['revision'] + 1
        state.update(current_step=None, error=None)
        if all_terminal(state['steps']):
            state['phase'] = 'complete'
        else:
            state['phase'] = 'paused' if state.get('paused') else 'ready'
        return
    expected = 'pending' if action == 'begin' else 'running'
    if entry['status'] != expected:
        raise ValueError(f'step {name} is {entry["status"]}, not {expected}')
    if action == 'begin':
        entry['status'] = 'running'
        state.update(current_step=name, phase='running', error=None)
        return
    if state['current_step'] != name:
        raise ValueError('current_step mismatch; reconcile first')
    if action not in ('finish', 'fail'):
        raise ValueError('unknown stage transition')
    entry['status'] = 'done' if action == 'finish' else 'failed'
    entry['terminal_revision'] = state['revision'] + 1
    state['current_step'] = None
    if action == 'fail':
        state.update(phase='blocked', error=payload)
        return
    data = dict(state.get('data') or {})
    data.update(payload or {})
    state.update(data=data, error=None)
    if all_terminal(state['steps']):
        state['phase'] = 'complete'
    else:
        state['phase'] = 'paused' if state['paused'] else 'ready'
