"""Shared Ask planning and execution for the bounded command contract."""
import uuid

import commands_contract
import commands_policy
import compact_runner


class NoProposal:
    """Keep legacy deterministic jobs available without loading their models."""
    def __init__(self, label='grammar only'):
        self.label = label

    def reset(self):
        pass

    def complete(self, _request):
        return {'type': 'call', 'function_calls': []}


class Catalog(NoProposal):
    """The apps job's closed catalog, limited to one complete reading."""
    def complete(self, request):
        import apps
        import router
        calls = router._apps_calls(request)
        actions = apps.interpret(request, calls)
        if (len(actions) == 1 and isinstance(actions[0], apps.Action)
                and apps.explicit(request, actions[0])):
            return {'type': 'call', 'function_calls': calls}
        return super().complete(request)


class Session:
    def __init__(self, backend='grammar', *, provider=None, cwd=None,
                 model_only=False, operation_id=None, host=None, journal=None):
        if model_only and backend == 'grammar':
            raise ValueError('model-only needs Needle3 or LFM2')
        if operation_id is not None:
            compact_runner.check_operation_id(operation_id)
        self.backend, self.provider, self.cwd = backend, provider, cwd
        self.model_only, self.operation_id = model_only, operation_id
        self.host, self.journal = host, journal
        self.decisions, self.operations = {}, {}
        self.previews = {}

    @staticmethod
    def recognizes(request, job=None):
        import agents
        if agents.subagent_request(request):
            return False
        calls = commands_contract.exact_calls(request)
        if not calls:
            return False
        # A malformed supported command is still handled here and refused;
        # it must not be retried through an older, broader interpreter.
        if job is None:
            return True
        admission = commands_contract.admit(request, calls)
        return admission.job == job

    def decide(self, request):
        if request not in self.decisions:
            self.decisions[request] = commands_policy.decide(
                request, provider=self.provider, backend=self.backend,
                grammar_first=not self.model_only, cwd=self.cwd)
        return self.decisions[request]

    def run(self, request, *, dry_run, assume_yes=False, confirm=lambda _q: False):
        decision = self.decide(request)
        operation_id = self.operations.setdefault(
            request, self.operation_id or 'ask-' + uuid.uuid4().hex)
        metadata = {'request': request, 'operation_id': operation_id,
                    'interpretation': decision.source, 'calls': decision.calls,
                    'interpretation_seconds': decision.seconds,
                    'model_seconds': decision.model_seconds}
        if not decision.admission.actions:
            return {**metadata, 'status': 1, 'items': [], 'note': decision.admission.reason}
        kwargs = dict(operation_id=operation_id, cwd=self.cwd, host=self.host, journal=self.journal)
        plan = None if dry_run else self.previews.pop(request, None)
        if plan is None:
            plan = compact_runner.run(request, decision.calls, dry_run=True, **kwargs)
        if dry_run:
            self.previews[request] = plan
        if dry_run or plan['status']:
            return {**plan, **metadata}
        if not assume_yes and not confirm('Run the planned command actions?'):
            return {**plan, **metadata, 'status': 1, 'note': 'not run',
                    'items': [{**item, 'outcome': 'declined'} for item in plan['items']]}
        return {**compact_runner.run(request, decision.calls, expected_plan=plan['plan_id'], **kwargs),
                **metadata}


def render(record):
    lines = []
    for item in record.get('items', []):
        step = item.get('step', {})
        detail = step.get('kind', '')
        if step.get('args'):
            detail += ' ' + repr(step['args'])
        if step.get('target'):
            detail += f" (pane {step['target']['pane_id']})"
        # Executed items carry the created pane in their receipt.
        created = ((item.get('receipt') or {}).get('evidence') or {}).get('pane') or {}
        if not detail and isinstance(created, dict) and isinstance(created.get('pane_id'), int):
            detail = f"pane {created['pane_id']}"
        if item.get('reason'):
            reason = ''.join(ch if ch.isprintable() else ' ' for ch in str(item['reason']))
            detail += ('. ' if detail else '') + reason[:240]
        lines.append((item.get('outcome', '') + ': ' + detail).rstrip(': '))
    if record.get('note'):
        lines.append(record['note'])
    if record.get('operation_id'):
        lines.append('operation: ' + record['operation_id'])
    return '\n'.join(lines)
