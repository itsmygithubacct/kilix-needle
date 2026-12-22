"""Shared Ask planning and execution for the bounded command contract."""
import uuid

import ask_policy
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
        import router
        return {'type': 'call', 'function_calls': router.catalog_calls(request)}


def _automatic(plan, decision, metadata):
    """Only a complete, bound host plan can remove a human prompt."""
    items = plan.get('items') or []
    actions = decision.admission.actions
    if (plan.get('status') != 0 or not plan.get('plan_id') or len(items) != 1
            or len(actions) != 1 or items[0].get('outcome') != 'would'):
        metadata['needs_confirmation'] = True
        return False
    step = items[0].get('step') or {}
    params = step.get('params') or {}
    args = actions[0].args
    kind = actions[0].kind
    if kind == 'launch':
        bound = (step.get('kind') == 'app' and step.get('operation') == 'pane.open'
                 and params.get('title') == args.get('app')
                 and 'KILIX_APP_AUTO_INSTALL=0' in (params.get('argv') or []))
        if 'file_path' in args:
            kind = 'open_file'
    elif kind == 'agent':
        bound = (step.get('kind') == kind and step.get('operation') == 'agent.launch'
                 and params.get('agent') == args.get('agent') and bool(params.get('cwd'))
                 and params.get('trust_folder') is False)
    elif kind in ('tell', 'wait'):
        target = step.get('target') or {}
        bound = (step.get('kind') == kind and type(target.get('pane_id')) is int
                 and target['pane_id'] > 0 and bool(target.get('broker'))
                 and bool(step.get('agent')) and bool(args.get('pane') or args.get('session')))
    else:
        bound = False
    return ask_policy.mark(metadata, kind, exact=decision.source == 'grammar', unique=bound)


def _describe_result(item, step):
    """Attach what was attempted without changing the durable receipt."""
    result = dict(item)
    kind = step.get('kind')
    args = step.get('args') or {}
    if kind in ('wait', 'tell') and step.get('target'):
        what = 'message to' if kind == 'tell' else 'wait for'
        result['summary'] = f"{what} {step['agent']} in pane {step['target']['pane_id']}"
    elif kind in ('agent', 'app'):
        created = ((item.get('receipt') or {}).get('evidence') or {}).get('pane') or {}
        ident = created.get('pane_id') if isinstance(created, dict) else None
        if kind == 'agent':
            detail = f"{step.get('agent')} in {step.get('cwd')!r}"
            if args.get('model'):
                detail += f" using {args['model']}"
            if args.get('prompt'):
                detail += " with an initial task"
        else:
            detail = str(args.get('app'))
            if args.get('file_path'):
                detail += f" with {args['file_path']!r}"
        if type(ident) is int and ident > 0:
            detail += f" in pane {ident}"
            unit = 'tab containing pane' if args.get('place', 'tab') == 'tab' else 'pane'
            result['undo'] = f"Close the new {unit} {ident} when it is safe."
        result['summary'] = detail
    return result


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

    def run(self, request, *, dry_run, assume_yes=False, confirm=lambda _q: False, human=False):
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

        def invoke(*, dry=False, **options):
            # The bare CLI and Ask must both return a record for host errors.
            # A lost receipt during execution is not evidence of a refusal.
            import agents_kilix
            import kilix
            try:
                if dry:
                    options['dry_run'] = True
                return compact_runner.run(request, decision.calls, **options, **kwargs)
            except (compact_runner.WorkflowError, agents_kilix.AgentsError,
                    kilix.KilixError, OSError, ValueError) as error:
                return {'status': 1, 'items': [{'outcome': 'refused' if dry else 'uncertain',
                                                'reason': str(error)}],
                        'note': '' if dry else 'Check this operation ID before retrying.'}

        plan = None if dry_run else self.previews.pop(request, None)
        if plan is None:
            plan = invoke(dry=True)
        automatic = human and _automatic(plan, decision, metadata)
        if dry_run:
            self.previews[request] = plan
        if dry_run or plan['status']:
            return {**plan, **metadata}
        if not assume_yes and not automatic and not confirm(render(plan) + '\nRun this plan? [y/N] '):
            return {**plan, **metadata, 'status': 1, 'note': 'not run',
                    'items': [{**item, 'outcome': 'declined'} for item in plan['items']]}
        done = invoke(expected_plan=plan['plan_id'])
        if human and len(done['items']) <= len(plan['items']):
            done = {**done, 'items': [_describe_result(item, preview.get('step') or {})
                                     for item, preview in zip(done['items'], plan['items'])]}
        return {**done, **metadata}


def render(record):
    lines = []
    for item in record.get('items', []):
        step = item.get('step', {})
        detail = item.get('summary') or step.get('kind', '')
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
        if item.get('undo'):
            lines.append(item['undo'])
    if record.get('note'):
        lines.append(record['note'])
    if record.get('operation_id'):
        lines.append('operation: ' + record['operation_id'])
    return '\n'.join(lines)
