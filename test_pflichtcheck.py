"""The step Urteil of pflichtcheck.yml against a fake gh that answers from one JSON state, --jq through the real jq.

A review path, from .github/review-paths or a regex in .agents/review-stufen.toml, needs one LAND for the head; a
comment run judges only when gate-tests is green on the current head.
"""
import json
import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest
import yaml

HERE = Path(__file__).resolve().parent
SHA = 'a' * 40
FAKE_GH = textwrap.dedent('''\
    #!/usr/bin/python3 -I
    import json, os, subprocess, sys
    state = json.load(open(os.environ['GH_STATE']))
    args = sys.argv[2:]
    jq = None
    if '--jq' in args:
        i = args.index('--jq'); jq = args[i + 1]; del args[i:i + 2]
    if '-X' in args:
        fields = dict(a.split('=', 1) for a in args if '=' in a and not a.startswith('repos/'))
        fields['sha'] = next(a for a in args if a.startswith('repos/')).rsplit('/', 1)[1]
        with open(os.environ['GH_STATUS'], 'a') as out:
            out.write(json.dumps(fields) + '\\n')
        sys.exit(0)
    path = next(a for a in args if a.startswith('repos/'))
    if '/pulls?' in path:
        data = [{'number': n, 'head': {'sha': kopf}, 'base': {'sha': state['base']}} for n, kopf in state['offen']]
        sys.exit(subprocess.run(['jq', '-r', jq], input=json.dumps(data), text=True).returncode)
    if path.endswith('/status'):
        kopf = path.split('/')[-2]
        if kopf in state['kaputt']:
            print('gh: Server Error (HTTP 502)', file=sys.stderr); sys.exit(1)
        data = {'statuses': [{'context': 'gate', 'state': state['gate'].get(kopf, 'pending'), 'description': ''},
                             {'context': 'gate-tests', 'state': 'success', 'description': state['beschreibung']}]}
        sys.exit(subprocess.run(['jq', '-r', jq], input=json.dumps(data), text=True).returncode)
    if '/contents/' in path:
        name = path.split('/contents/', 1)[1].split('?', 1)[0]
        if name not in state['files']:
            print('gh: Not Found (HTTP 404)', file=sys.stderr); sys.exit(1)
        sys.stdout.write(state['files'][name]); sys.exit(0)
    if '/git/ref/heads/' in path:
        if not state['zweig']:
            print('gh: Server Error (HTTP 502)', file=sys.stderr); sys.exit(1)
        data = {'object': {'sha': state['zweig']}}
    elif '/compare/' in path and path.split('/')[-1].split('...')[0] == state['testbasis']:
        data = {'files': [{'filename': f} for f in state['basis_geaendert']]}
    elif '/compare/' in path:
        data = {'files': [{'filename': f} for f in state['changed']]}
        if state['repo']:
            commits = path.split('/')[-1].split('...')
            base = subprocess.check_output(['git', '-C', state['repo'], 'merge-base', *commits], text=True)
            data['merge_base_commit'] = {'sha': base.strip()}
    elif '/statuses' in path:
        data = [{'context': 'gate-tests', 'state': s, 'description': state['beschreibung']} for s in state['tests']]
    elif '/issues/' in path:
        data = [{'author_association': state.get('association', 'OWNER'), 'body': body} for body in state['comments']]
    else:
        data = {'head': {'sha': state['kopf']}, 'base': {'sha': state['base'], 'ref': 'main'}, 'state': 'open'}
    if jq is None:
        print(json.dumps(data)); sys.exit(0)
    sys.exit(subprocess.run(['jq', '-r', jq], input=json.dumps(data), text=True).returncode)
''')
HOCH = "hoch = ['^bin/agent-harness-deploy', '(?i)secret']\n"


def step_script():
    workflow = yaml.safe_load((HERE / '.github/workflows/pflichtcheck.yml').read_text())
    return next(s['run'] for s in workflow['jobs']['pruefung']['steps'] if s.get('name') == 'Urteil')


def judge(tmp_path, changed, comments, files=None, association='OWNER', event='issue_comment', pruef='',
          merge='', tests=('success',), kopf=SHA, repo=None, base='b' * 40, tested=SHA, testbasis='',
          zweig=None, basis_geaendert=(), ok=True, offen=(), gates=None, kaputt=()):
    """The statuses the step sets, as (context, state, sha) in order.

    testbasis: the base the command was tested on (the PR run's merge step, or the gate-tests description a comment
    run reads); zweig: the base branch now, testbasis unless given; basis_geaendert: files changed between the two.
    """
    tmp_path.mkdir(exist_ok=True)
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    (bindir / 'gh').write_text(FAKE_GH)
    (bindir / 'gh').chmod(0o755)
    state = tmp_path / 'state.json'
    state.write_text(json.dumps({'kopf': kopf, 'changed': changed, 'comments': comments, 'association': association,
                                 'tests': list(tests), 'repo': str(repo) if repo else None, 'base': base,
                                 'testbasis': testbasis, 'zweig': testbasis if zweig is None else zweig,
                                 'basis_geaendert': list(basis_geaendert), 'offen': list(offen),
                                 'gate': gates or {}, 'kaputt': list(kaputt),
                                 'beschreibung': f'Prüfbefehl grün auf Basis {testbasis}' if testbasis else 'Prüfbefehl grün',
                                 'files': {'.github/review-paths': 'bin/*\n', '.agents/review-stufen.toml': HOCH}
                                 if files is None else files}))
    status = tmp_path / 'status'
    status.touch()
    env = dict(os.environ, PATH=f'{bindir}:{os.environ["PATH"]}', GH_STATE=str(state), GH_STATUS=str(status),
               RUNNER_TEMP=str(tmp_path), R='larsmartens/x', MAIN='main', EVENT=event, PR='7', GH_TOKEN='x',
               GITHUB_SERVER_URL=tmp_path.as_uri(), KOPF_SHA=tested if event == 'pull_request_target' else '', PRUEF=pruef, MERGE=merge,
               TESTBASIS=testbasis if event == 'pull_request_target' else '', GITHUB_REF='refs/heads/main')
    done = subprocess.run(['bash', '-c', step_script()], env=env, text=True, capture_output=True)
    assert (done.returncode == 0) == ok, done.stdout + done.stderr
    return [(s['context'], s['state'], s['sha']) for s in map(json.loads, status.read_text().splitlines())]


def gate(statuses):
    return [state for context, state, _ in statuses if context == 'gate'][-1:] or [None]


pytestmark = pytest.mark.skipif(not shutil.which('jq'), reason='jq fehlt')


def test_no_review_path_needs_no_land(tmp_path):
    assert gate(judge(tmp_path, ['docs/a.md'], [])) == ['success']


def test_review_path_waits_for_land(tmp_path):
    assert gate(judge(tmp_path, ['bin/zusage'], [])) == ['pending']


def test_land_for_the_head_lands(tmp_path):
    assert gate(judge(tmp_path, ['bin/zusage'], [f'LAND {SHA}'])) == ['success']


def test_regex_path_one_land_lands(tmp_path):
    """Former stufe hoch: one LAND from one reviewer is enough, with or without a Prüfer: line."""
    assert gate(judge(tmp_path, ['bin/agent-harness-deploy'], [f'LAND {SHA}\r\nPrüfer: sol\r\n'])) == ['success']
    assert gate(judge(tmp_path / 'b', ['agents/tools/secret_store.py'], [f'LAND {SHA}'])) == ['success']


def test_land_for_another_head_waits(tmp_path):
    assert gate(judge(tmp_path, ['agents/tools/secret_store.py'], [f'LAND {"c" * 40}\nPrüfer: sol'])) == ['pending']


@pytest.mark.parametrize('event', ['pull_request_target', 'issue_comment'])
@pytest.mark.parametrize('change,expected', [('clean', 'success'), ('conflict', 'pending'), ('indent', 'pending')])
def test_rebase_after_land(tmp_path, event, change, expected):
    repo = tmp_path / 'larsmartens/x.git'
    repo.mkdir(parents=True)

    def git(*args):
        return subprocess.check_output(['git', '-C', repo, *args], text=True).strip()

    git('init', '-q', '-b', 'main')
    git('config', 'user.name', 'test')
    git('config', 'user.email', 'test@localhost')
    git('config', 'uploadpack.allowFilter', 'true')
    path = repo / 'script.py'
    path.write_text('if ok:\n    run()\n')
    git('add', '.')
    git('commit', '-qm', 'base')
    git('switch', '-qc', 'pr')
    path.write_text('if ok:\n    check()\n')
    git('commit', '-qam', 'reviewed')
    approved = git('rev-parse', 'HEAD')
    git('switch', '-q', 'main')
    if change == 'conflict':
        path.write_text('if ok:\n    other()\n')
    (repo / 'other').touch()
    git('add', '.')
    git('commit', '-qm', 'advance main')
    base = git('rev-parse', 'HEAD')
    if change == 'conflict':
        # The author resolved the conflict by replacing main's edit.
        path.write_text('if ok:\n    resolved()\n')
        git('commit', '-qam', 'resolved')
    else:
        git('rebase', '-q', 'main', 'pr')
        if change == 'indent':
            path.write_text('if ok:\n        check()\n')
            git('commit', '-qam', 'different whitespace, same stable patch-id')
    head = git('rev-parse', 'HEAD')
    statuses = judge(tmp_path, ['script.py'], [f'LAND {approved}'], files={'.github/review-paths': '*'},
                     event=event, pruef='success', merge='success', kopf=head, tested=head, repo=repo, base=base)
    assert statuses[-1] == ('gate', expected, head)


def test_land_from_reader_does_not_count(tmp_path):
    assert gate(judge(tmp_path, ['bin/zusage'], [f'LAND {SHA}'], association='NONE')) == ['pending']


def test_no_hoch_list_means_only_review_paths(tmp_path):
    files = {'.github/review-paths': 'bin/*\n'}
    assert gate(judge(tmp_path, ['bin/agent-harness-deploy'], [f'LAND {SHA}'], files)) == ['success']


def test_no_review_paths_file_makes_every_path_one(tmp_path):
    assert gate(judge(tmp_path, ['docs/a.md'], [], files={})) == ['pending']


def test_comment_run_without_green_tests_on_the_head_sets_nothing(tmp_path):
    """The head's own run judges when its command ends; a LAND before that changes nothing."""
    assert judge(tmp_path, ['bin/zusage'], [f'LAND {SHA}'], tests=()) == []
    assert judge(tmp_path / 'b', ['bin/zusage'], [f'LAND {SHA}'], tests=('pending', 'success')) == []
    assert judge(tmp_path / 'c', ['bin/zusage'], [f'LAND {SHA}'], tests=('failure',)) == []


def test_pr_run_records_green_tests_before_it_judges(tmp_path):
    statuses = judge(tmp_path, ['bin/zusage'], [f'LAND {SHA}'], event='pull_request_target', pruef='success',
                     merge='success', tests=())
    assert statuses == [('gate-tests', 'success', SHA), ('gate', 'success', SHA)]


@pytest.mark.parametrize(('pruef', 'merge', 'grund'), [
    ('failure', 'success', 'Prüfbefehl rot'),
    ('cancelled', 'success', 'Prüfbefehl abgebrochen'),
    ('skipped', 'failure', 'Konflikt mit der Basis'),
    ('skipped', 'skipped', 'Prüfbefehl nicht gelaufen'),
])
def test_pr_run_without_green_command_fails_both(tmp_path, pruef, merge, grund):
    statuses = judge(tmp_path, ['docs/a.md'], [f'LAND {SHA}'], event='pull_request_target', pruef=pruef, merge=merge)
    assert [(c, s) for c, s, _ in statuses] == [('gate-tests', 'failure'), ('gate', 'failure')]
    text = (tmp_path / 'status').read_text()
    assert grund in json.loads(text.splitlines()[-1])['description']


def test_pr_run_judges_the_tested_head_not_a_newer_one(tmp_path):
    """The API already shows a newer head; the run's statuses stay on the head it tested."""
    statuses = judge(tmp_path, ['docs/a.md'], [], event='pull_request_target', pruef='success', merge='success',
                     kopf='d' * 40)
    assert statuses == [('gate-tests', 'success', SHA), ('gate', 'success', SHA)]


def test_only_the_status_steps_get_the_token():
    """The command runs the PR's code; it must not hold the token that sets gate (review PR agent-harness#503)."""
    job = yaml.safe_load((HERE / '.github/workflows/pflichtcheck.yml').read_text())['jobs']['pruefung']
    assert 'GH_TOKEN' not in job.get('env', {})
    with_token = [step['name'] for step in job['steps'] if 'GH_TOKEN' in step.get('env', {})]
    assert with_token == ['Art des Laufs', 'Urteil']
    assert not any('github.token' in str(step.get('run', '')) + str(step.get('with', ''))
                   for step in job['steps'] if step.get('name') not in with_token)


def werkzeuge_script():
    workflow = yaml.safe_load((HERE / '.github/workflows/pflichtcheck.yml').read_text())
    return next(s['run'] for s in workflow['jobs']['pruefung']['steps'] if s.get('name') == 'Werkzeuge')


@pytest.mark.parametrize('setup,outputs', [
    ('', {}),
    ('uv node', {'uv': 'ja', 'node': '24'}),
    ('node@26 bun@1.4.5', {'node': '26', 'bun': '1.4.5'}),
    ('bun', {'bun': 'latest'}),
])
def test_setup_words_become_one_output_per_toolchain(tmp_path, setup, outputs):
    """kleinanzeigen-studio needs node 26 and yt2kb bun 1.4.5 (their gate.yml before the central workflow)."""
    out = tmp_path / 'out'
    out.touch()
    subprocess.run(['bash', '-c', werkzeuge_script()], env={**os.environ, 'SETUP': setup, 'GITHUB_OUTPUT': str(out)},
                   check=True, capture_output=True)
    assert dict(line.split('=', 1) for line in out.read_text().split()) == outputs


def test_unknown_setup_word_fails():
    done = subprocess.run(['bash', '-c', werkzeuge_script()],
                          env={**os.environ, 'SETUP': 'python', 'GITHUB_OUTPUT': '/dev/null'}, capture_output=True, text=True)
    assert done.returncode and 'setup kennt python nicht' in done.stdout


@pytest.mark.parametrize('manifest,setup,outputs', [
    ('{"packageManager": "pnpm@12.26.0"}', 'node pnpm', {'node': '24', 'pnpm': 'package.json'}),
    ('{"name": "noch-npm"}', 'node pnpm', {'node': '24'}),
    (None, 'pnpm', {}),
    ('{"name": "unterordner"}', 'pnpm@12.26.0', {'pnpm': '12.26.0'}),
])
def test_pnpm_follows_the_pin_in_package_json(tmp_path, manifest, setup, outputs):
    """pnpm/action-setup refuses a version next to packageManager; a repository still on npm gets no pnpm
    (gt-h2lduf.16.46: the npm repositories switch one at a time under the same caller)."""
    if manifest is not None:
        (tmp_path / 'package.json').write_text(manifest)
    out = tmp_path / 'out'
    out.touch()
    subprocess.run(['bash', '-c', werkzeuge_script()], env={**os.environ, 'SETUP': setup, 'GITHUB_OUTPUT': str(out)},
                   cwd=tmp_path, check=True, capture_output=True)
    assert dict(line.split('=', 1) for line in out.read_text().split()) == outputs


def test_full_run_trace_reaches_pr_runs_on_every_runner():
    """actions/cache versions a cache by its path text, so a runner-specific path (runner.temp, github.workspace)
    never matches; it archives a path relative to the workspace, so only a path inside the checkout lands at the same
    place on every runner (~ lies elsewhere on a GCP runner); and it rejects '.' and '..' segments (run 49817556990
    saved nothing)."""
    steps = yaml.safe_load((HERE / '.github/workflows/pflichtcheck.yml').read_text())['jobs']['pruefung']['steps']
    by_name = {step.get('name'): step for step in steps}
    restore, save = by_name['Spur des letzten Volllaufs'], by_name['Spur sichern']
    assert restore['uses'].split('@')[0] == 'actions/cache/restore'
    assert save['uses'].split('@')[0] == 'actions/cache/save'
    path = restore['with']['path']
    assert path == save['with']['path'] == '.git/testspur'
    assert not {'.', '..', '~'} & set(path.split('/')) and not path.startswith('/') and '${{' not in path
    assert save['with']['key'].startswith(restore['with']['restore-keys'])
    export = f'export SPUR="$GITHUB_WORKSPACE/{path}/spur.jsonl"'
    for name in ('Prüfbefehl', 'Volllauf'):
        step = by_name[name]
        assert 'SPUR' not in step.get('env', {})
        lines = step['run'].splitlines()
        assert lines.index(export) < lines.index('bash -c "$BEFEHL"')


ALT, NEU = 'e' * 40, 'f' * 40
EREIGNISSE = pytest.mark.parametrize('event', ['pull_request_target', 'issue_comment'])


def basis(tmp_path, event, changed, basis_geaendert, comments=(), zweig=NEU):
    """gate after the command went green on ALT while the base branch moved on to zweig."""
    return judge(tmp_path, changed, list(comments), event=event, pruef='success', merge='success',
                 testbasis=ALT, zweig=zweig, basis_geaendert=basis_geaendert)


@EREIGNISSE
def test_replay_289_294_new_gate_step_on_the_base_refuses_the_old_green(tmp_path, event):
    """#294 (hostblick) was tested before #289 added the ruff step to .github/gate.sh; it landed 19 s after #289
    and main turned red (agent-harness run 48543472568)."""
    statuses = basis(tmp_path, event, ['agents/tools/hostblick.py', 'tests/test_hostblick.py'],
                     ['.github/gate.sh', '.github/gate-ruff.sh', 'pyproject.toml'])
    assert gate(statuses) == ['failure']
    text = json.loads((tmp_path / 'status').read_text().splitlines()[-1])['description']
    assert '.github/gate.sh' in text and 'gh pr update-branch 7' in text


@EREIGNISSE
@pytest.mark.parametrize('basis_geaendert,expected', [
    (['agents/tools/other.py', 'docs/x.md', 'AGENTS.md'], 'success'),   # nothing of the PR, no configuration
    (['agents/tools/hostblick.py'], 'failure'),                         # a file of the PR
    (['pyproject.toml'], 'failure'),                                    # tool configuration at the root
    (['.github/review-paths'], 'failure'),
    ([f'x/{i}.py' for i in range(300)], 'failure'),                     # compare lists no more than 300
])
def test_moved_base_counts_only_where_it_reaches_the_pr(tmp_path, event, basis_geaendert, expected):
    assert gate(basis(tmp_path, event, ['agents/tools/hostblick.py'], basis_geaendert)) == [expected]


@EREIGNISSE
def test_land_does_not_land_an_old_green_either(tmp_path, event):
    statuses = basis(tmp_path, event, ['bin/zusage'], ['bin/zusage'], comments=[f'LAND {SHA}'])
    assert gate(statuses) == ['failure']


@EREIGNISSE
def test_unchanged_base_lands_as_before(tmp_path, event):
    assert gate(basis(tmp_path, event, ['bin/zusage'], ['bin/zusage'], comments=[f'LAND {SHA}'], zweig=ALT)) == [
        'success']


def test_pr_run_records_the_tested_base(tmp_path):
    judge(tmp_path, ['docs/a.md'], [], event='pull_request_target', pruef='success', merge='success', testbasis=ALT)
    first = json.loads((tmp_path / 'status').read_text().splitlines()[0])
    assert (first['context'], first['description']) == ('gate-tests', f'Prüfbefehl grün auf Basis {ALT}')


@EREIGNISSE
def test_unreadable_base_branch_sets_no_green(tmp_path, event):
    statuses = judge(tmp_path, ['docs/a.md'], [], event=event, pruef='success', merge='success', testbasis=ALT,
                     zweig='', ok=False)
    assert gate(statuses) == [None]


def push(tmp_path, gates, basis_geaendert, changed=('agents/tools/x.py',), kaputt=(), ok=True):
    """A push run after the base branch moved from ALT to NEU; gates: {head: gate state} of the open PRs."""
    return judge(tmp_path, list(changed), [], event='push', testbasis=ALT, zweig=NEU, basis_geaendert=basis_geaendert,
                 offen=list(enumerate(gates, start=1)), gates=gates, kaputt=kaputt, ok=ok)


def test_push_takes_the_green_from_a_pr_tested_on_the_old_base(tmp_path):
    """agent-harness #862 (.github/gate.sh) went green at 03:28:29, #827 changed .github/gate.sh at 03:28:43, and
    #862 landed at 03:29:47 with the green from before (review of gate#13)."""
    statuses = push(tmp_path, {'1' * 40: 'success'}, ['.github/gate.sh', 'bin/bd'], changed=['.github/gate.sh'])
    assert statuses == [('gate', 'failure', '1' * 40)]
    assert 'gh pr update-branch 1' in (tmp_path / 'status').read_text()


def test_push_leaves_untouched_waiting_and_red_prs_alone(tmp_path):
    gates = {'1' * 40: 'success', '2' * 40: 'pending', '3' * 40: 'failure'}
    assert push(tmp_path, gates, ['docs/a.md', 'agents/tools/y.py']) == []
    assert push(tmp_path / 'b', gates, ['pyproject.toml']) == [('gate', 'failure', '1' * 40)]


def test_push_judges_the_other_prs_when_one_status_is_unreadable_and_then_fails(tmp_path):
    gates = {'1' * 40: 'success', '2' * 40: 'success'}
    statuses = push(tmp_path, gates, ['.github/gate.sh'], kaputt=['1' * 40], ok=False)
    assert statuses == [('gate', 'failure', '2' * 40)]


def test_push_runs_only_the_judgment():
    job = yaml.safe_load((HERE / '.github/workflows/pflichtcheck.yml').read_text())['jobs']['pruefung']
    art = next(step['run'] for step in job['steps'] if step.get('name') == 'Art des Laufs')
    assert 'issue_comment|push) echo "lauf=nein"' in art
    urteil = next(step for step in job['steps'] if step.get('name') == 'Urteil')
    assert "github.event_name == 'push'" in urteil['if']
    assert "github.event_name != 'push' || github.triggering_actor == github.repository_owner" in job['if']
