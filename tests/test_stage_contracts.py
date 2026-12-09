"""阶段职责合同校验：纯值合同正反例、确定性、无入参修改、无 I/O。"""
import copy
import json
import os
import subprocess
import sys
import unittest

from agent_coop.stage_contracts import validate_stage_contracts

SHA = 'a' * 64


def ref(artifact_id):
    return {'artifact_id': artifact_id, 'sha256': SHA}


def make_role(requires=(), independent_from=()):
    return {
        'contract_ref': ref('contract'),
        'profile_ref': ref('profile'),
        'requires': list(requires),
        'independent_from': list(independent_from),
    }


def make_stage(stage_id, slot, depends_on=(), coverage_ids=(),
               in_refs=('i',), out_refs=('o',)):
    return {
        'id': stage_id,
        'slot': slot,
        'depends_on': list(depends_on),
        'input_contract_refs': [ref(a) for a in in_refs],
        'output_contract_refs': [ref(a) for a in out_refs],
        'coverage_ids': list(coverage_ids),
    }


def make_coverage(coverage_id, required_stage_ids):
    return {
        'coverage_id': coverage_id,
        'contract_ref': ref('coverage'),
        'required_stage_ids': list(required_stage_ids),
    }


def make_workflow(stages, coverage, bindings, workflow_id='wf', revision=1):
    return {
        'schema': 'stage-contracts/1',
        'workflow_id': workflow_id,
        'revision': revision,
        'workflow_bindings': dict(bindings),
        'coverage_requirements': coverage,
        'stages': stages,
    }


def base_valid():
    stages = [
        make_stage('design', 'd_slot', coverage_ids=('cov_e',)),
        make_stage('review', 'r_slot', depends_on=('design',), coverage_ids=('cov_q',)),
    ]
    coverage = [make_coverage('cov_e', ('design',)),
                make_coverage('cov_q', ('review',))]
    bindings = {'d_slot': 'designer', 'r_slot': 'reviewer'}
    roles = {'designer': make_role(), 'reviewer': make_role()}
    return make_workflow(stages, coverage, bindings), roles


def single_valid():
    stages = [make_stage('a', 's', coverage_ids=('c',))]
    coverage = [make_coverage('c', ('a',))]
    return make_workflow(stages, coverage, {'s': 'r'}), {'r': make_role()}


def multicycle_workflow():
    """含两个互不相交环（a↔b 与 c↔d）的完整 workflow/roles。"""
    stages = [
        make_stage('a', 's1', depends_on=('b',), coverage_ids=('c',)),
        make_stage('b', 's2', depends_on=('a',), coverage_ids=('c',)),
        make_stage('c', 's3', depends_on=('d',), coverage_ids=('c',)),
        make_stage('d', 's4', depends_on=('c',), coverage_ids=('c',)),
    ]
    coverage = [make_coverage('c', ('a',))]
    wf = make_workflow(stages, coverage,
                       {'s1': 'r', 's2': 'r', 's3': 'r', 's4': 'r'})
    return wf, {'r': make_role()}


class ValidContractTests(unittest.TestCase):
    def test_non_preset_roles_and_responsibilities_are_valid(self):
        wf, roles = base_valid()
        result = validate_stage_contracts(wf, roles)
        self.assertTrue(result['valid'])
        self.assertEqual(result['violations'], [])
        self.assertEqual(result['schema'], 'stage-contract-report/1')
        self.assertEqual(result['workflow_id'], 'wf')
        self.assertEqual(result['revision'], 1)
        self.assertEqual(result['coverage_mapping'], [
            {'stage_id': 'design', 'role_id': 'designer', 'coverage_ids': ['cov_e']},
            {'stage_id': 'review', 'role_id': 'reviewer', 'coverage_ids': ['cov_q']},
        ])

    def test_one_role_may_serve_multiple_slots(self):
        stages = [make_stage('a', 's1', coverage_ids=('c',)),
                  make_stage('b', 's2', coverage_ids=('c',))]
        coverage = [make_coverage('c', ('a', 'b'))]
        wf = make_workflow(stages, coverage, {'s1': 'r', 's2': 'r'})
        result = validate_stage_contracts(wf, {'r': make_role()})
        self.assertTrue(result['valid'])
        self.assertEqual([m['role_id'] for m in result['coverage_mapping']],
                         ['r', 'r'])

    def test_same_profile_declaration_does_not_assert_independence(self):
        wf, roles = base_valid()
        roles['designer'] = make_role()
        roles['reviewer'] = make_role()
        result = validate_stage_contracts(wf, roles)
        self.assertTrue(result['valid'])

    def test_required_coverage_across_multiple_stages_is_conjunctive(self):
        stages = [make_stage('a', 's1', coverage_ids=('c',)),
                  make_stage('b', 's2', coverage_ids=('c',))]
        coverage = [make_coverage('c', ('a', 'b'))]
        wf = make_workflow(stages, coverage, {'s1': 'r', 's2': 'r'})
        self.assertTrue(validate_stage_contracts(wf, {'r': make_role()})['valid'])

    def test_extra_role_not_used_and_extra_coverage_are_allowed(self):
        stages = [make_stage('a', 's1', coverage_ids=('c',)),
                  make_stage('b', 's2', coverage_ids=('c',))]
        coverage = [make_coverage('c', ('a',))]
        wf = make_workflow(stages, coverage, {'s1': 'r', 's2': 'r'})
        roles = {'r': make_role(), 'unused_role': make_role()}
        result = validate_stage_contracts(wf, roles)
        self.assertTrue(result['valid'])


class ViolationTests(unittest.TestCase):
    def test_unknown_slot(self):
        stages = [make_stage('a', 's', coverage_ids=('c',))]
        coverage = [make_coverage('c', ('a',))]
        wf = make_workflow(stages, coverage, {'other': 'r'})
        result = validate_stage_contracts(wf, {'r': make_role()})
        self.assertFalse(result['valid'])
        self.assertEqual(result['violations'], [
            {'code': 'UNKNOWN_SLOT', 'location': 'stages[0].slot',
             'related_ids': ['s']},
            {'code': 'UNUSED_SLOT', 'location': 'workflow_bindings.other',
             'related_ids': ['other']},
        ])

    def test_unknown_role(self):
        wf, roles = single_valid()
        wf['workflow_bindings'] = {'s': 'ghost'}
        result = validate_stage_contracts(wf, roles)
        self.assertEqual(result['violations'], [
            {'code': 'UNKNOWN_ROLE', 'location': 'workflow_bindings.s',
             'related_ids': ['ghost']},
        ])

    def test_unused_slot(self):
        wf, roles = single_valid()
        wf['workflow_bindings'] = {'s': 'r', 'x': 'r'}
        result = validate_stage_contracts(wf, roles)
        self.assertEqual(result['violations'], [
            {'code': 'UNUSED_SLOT', 'location': 'workflow_bindings.x',
             'related_ids': ['x']},
        ])

    def test_invalid_independence_self_and_missing(self):
        wf, _ = single_valid()
        roles = {'r': make_role(independent_from=['ghost', 'r'])}
        result = validate_stage_contracts(wf, roles)
        self.assertEqual(result['violations'], [
            {'code': 'INVALID_INDEPENDENCE', 'location': 'roles.r.independent_from',
             'related_ids': ['ghost']},
            {'code': 'INVALID_INDEPENDENCE', 'location': 'roles.r.independent_from',
             'related_ids': ['r']},
        ])

    def test_unknown_dependency(self):
        stages = [make_stage('a', 's', depends_on=('nope',), coverage_ids=('c',))]
        coverage = [make_coverage('c', ('a',))]
        wf = make_workflow(stages, coverage, {'s': 'r'})
        result = validate_stage_contracts(wf, {'r': make_role()})
        self.assertEqual(result['violations'], [
            {'code': 'UNKNOWN_DEPENDENCY', 'location': 'stages[0].depends_on',
             'related_ids': ['nope']},
        ])

    def test_dependency_cycle(self):
        stages = [make_stage('a', 's1', depends_on=('b',), coverage_ids=('c',)),
                  make_stage('b', 's2', depends_on=('a',), coverage_ids=('c',))]
        coverage = [make_coverage('c', ('a',))]
        wf = make_workflow(stages, coverage, {'s1': 'r', 's2': 'r'})
        result = validate_stage_contracts(wf, {'r': make_role()})
        self.assertEqual(result['violations'], [
            {'code': 'DEPENDENCY_CYCLE', 'location': 'stages',
             'related_ids': ['a', 'b']},
        ])

    def test_dependency_self_reference_is_cycle(self):
        stages = [make_stage('a', 's', depends_on=('a',), coverage_ids=('c',))]
        coverage = [make_coverage('c', ('a',))]
        wf = make_workflow(stages, coverage, {'s': 'r'})
        result = validate_stage_contracts(wf, {'r': make_role()})
        self.assertEqual(result['violations'], [
            {'code': 'DEPENDENCY_CYCLE', 'location': 'stages',
             'related_ids': ['a']},
        ])

    def test_unknown_coverage(self):
        stages = [make_stage('a', 's', coverage_ids=('c', 'nope'))]
        coverage = [make_coverage('c', ('a',))]
        wf = make_workflow(stages, coverage, {'s': 'r'})
        result = validate_stage_contracts(wf, {'r': make_role()})
        self.assertEqual(result['violations'], [
            {'code': 'UNKNOWN_COVERAGE', 'location': 'stages[0].coverage_ids',
             'related_ids': ['nope']},
        ])

    def test_unknown_required_stage(self):
        stages = [make_stage('a', 's', coverage_ids=('c',))]
        coverage = [make_coverage('c', ('nope',))]
        wf = make_workflow(stages, coverage, {'s': 'r'})
        result = validate_stage_contracts(wf, {'r': make_role()})
        self.assertEqual(result['violations'], [
            {'code': 'UNKNOWN_REQUIRED_STAGE',
             'location': 'coverage_requirements[0].required_stage_ids',
             'related_ids': ['nope']},
        ])

    def test_missing_coverage(self):
        stages = [make_stage('a', 's', coverage_ids=())]
        coverage = [make_coverage('c', ('a',))]
        wf = make_workflow(stages, coverage, {'s': 'r'})
        result = validate_stage_contracts(wf, {'r': make_role()})
        self.assertEqual(result['violations'], [
            {'code': 'MISSING_COVERAGE',
             'location': 'coverage_requirements[0].required_stage_ids',
             'related_ids': ['a']},
        ])

    def test_missing_coverage_multistage_is_conjunctive(self):
        stages = [make_stage('a', 's1', coverage_ids=('c',)),
                  make_stage('b', 's2', coverage_ids=())]
        coverage = [make_coverage('c', ('a', 'b'))]
        wf = make_workflow(stages, coverage, {'s1': 'r', 's2': 'r'})
        result = validate_stage_contracts(wf, {'r': make_role()})
        self.assertFalse(result['valid'])
        self.assertEqual(result['violations'], [
            {'code': 'MISSING_COVERAGE',
             'location': 'coverage_requirements[0].required_stage_ids',
             'related_ids': ['b']},
        ])


class SchemaRejectionTests(unittest.TestCase):
    def test_workflow_schema_rejections(self):
        mutations = [
            ('not object', lambda wf: (None, None)),
            ('bad schema', lambda wf: wf.update(schema='other')),
            ('revision float', lambda wf: wf.update(revision=1.5)),
            ('revision bool', lambda wf: wf.update(revision=True)),
            ('revision string', lambda wf: wf.update(revision='1')),
            ('revision zero', lambda wf: wf.update(revision=0)),
            ('workflow_id empty', lambda wf: wf.update(workflow_id='')),
            ('unknown key', lambda wf: wf.update(extra=1)),
            ('empty bindings', lambda wf: wf.update(workflow_bindings={})),
            ('empty stages', lambda wf: wf.update(stages=[])),
            ('empty coverage', lambda wf: wf.update(coverage_requirements=[])),
            ('stage unknown key', lambda wf: wf['stages'][0].update(extra=1)),
            ('duplicate stage id', lambda wf: wf.update(
                stages=[dict(wf['stages'][0]), dict(wf['stages'][0])])),
            ('duplicate coverage id', lambda wf: wf.update(
                coverage_requirements=[dict(wf['coverage_requirements'][0]),
                                       dict(wf['coverage_requirements'][0])])),
            ('duplicate depends_on', lambda wf: wf['stages'][1].update(
                depends_on=['design', 'design'])),
            ('duplicate coverage_ids', lambda wf: wf['stages'][0].update(
                coverage_ids=['cov_e', 'cov_e'])),
            ('empty input refs', lambda wf: wf['stages'][0].update(
                input_contract_refs=[])),
            ('bad ref sha', lambda wf: wf['stages'][0].update(
                input_contract_refs=[{'artifact_id': 'x', 'sha256': 'ZZZ'}])),
            ('ref unknown key', lambda wf: wf['stages'][0].update(
                input_contract_refs=[{'artifact_id': 'x', 'sha256': SHA, 'extra': 1}])),
            ('duplicate ref artifact', lambda wf: wf['stages'][0].update(
                input_contract_refs=[ref('x'), ref('x')])),
            ('empty required_stage_ids', lambda wf: wf['coverage_requirements'][0].update(
                required_stage_ids=[])),
        ]
        for name, mutate in mutations:
            with self.subTest(name):
                wf, roles = base_valid()
                if name == 'not object':
                    with self.assertRaises(ValueError):
                        validate_stage_contracts(None, roles)
                    continue
                mutate(wf)
                with self.assertRaises(ValueError):
                    validate_stage_contracts(wf, roles)

    def test_role_schema_rejections(self):
        wf, _ = base_valid()
        bad_roles = [
            ('not object', None),
            ('empty', {}),
            ('value not object', {'a': 1}),
            ('unknown key', {'a': {**make_role(), 'extra': 1}}),
            ('missing key', {'a': {'profile_ref': ref('p'), 'requires': [],
                                   'independent_from': []}}),
            ('requires not list', {'a': {**make_role(), 'requires': 'x'}}),
            ('requires duplicate', {'a': make_role(requires=['p', 'p'])}),
            ('independent duplicate', {'a': make_role(independent_from=['b', 'b'])}),
            ('bad profile ref', {'a': {**make_role(),
                                       'profile_ref': {'artifact_id': 'x', 'sha256': 'bad'}}}),
        ]
        for name, roles in bad_roles:
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    validate_stage_contracts(wf, roles)


class PurityTests(unittest.TestCase):
    def test_same_value_is_deterministic(self):
        wf, roles = base_valid()
        first = validate_stage_contracts(wf, roles)
        second = validate_stage_contracts(wf, roles)
        self.assertEqual(first, second)

    def test_inputs_are_not_mutated(self):
        wf, roles = base_valid()
        wf_snapshot = copy.deepcopy(wf)
        roles_snapshot = copy.deepcopy(roles)
        validate_stage_contracts(wf, roles)
        self.assertEqual(wf, wf_snapshot)
        self.assertEqual(roles, roles_snapshot)

    def test_no_filesystem_or_process_imports(self):
        import agent_coop.stage_contracts as module
        for name in ('os', 'sys', 'io', 'pathlib', 'subprocess', 'json',
                     'tempfile', 'shutil'):
            self.assertNotIn(name, vars(module))


class CrossSeedDeterminismTests(unittest.TestCase):
    _SCRIPT = (
        "import json, sys\n"
        "from agent_coop.stage_contracts import validate_stage_contracts\n"
        "workflow, roles = json.loads(sys.stdin.read())\n"
        "print(json.dumps(validate_stage_contracts(workflow, roles), "
        "sort_keys=True))\n"
    )
    SEEDS = ('1', '4', '7')

    def test_multicycle_report_is_stable_across_hash_seeds(self):
        wf, roles = multicycle_workflow()
        payload = json.dumps([wf, roles])
        reports = {}
        for seed in self.SEEDS:
            env = dict(os.environ)
            env['PYTHONHASHSEED'] = seed
            proc = subprocess.run(
                [sys.executable, '-c', self._SCRIPT],
                input=payload,
                capture_output=True,
                text=True,
                env=env,
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            reports[seed] = json.loads(proc.stdout)
        self.assertEqual(len({json.dumps(r, sort_keys=True)
                              for r in reports.values()}), 1)
        cycle = [v for v in reports[self.SEEDS[0]]['violations']
                 if v['code'] == 'DEPENDENCY_CYCLE']
        self.assertEqual(len(cycle), 1)
        self.assertEqual(cycle[0]['related_ids'],
                         sorted(set(cycle[0]['related_ids'])))


if __name__ == '__main__':
    unittest.main()
