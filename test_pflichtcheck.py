"""pflichtcheck.yml as a calling repository meets it: which event starts what, on which runner, and the judgment.

The job's expressions (if, runs-on, step conditions, env) are evaluated with GitHub's rules by a small evaluator
below; the steps' scripts run as the runner runs them (bash -e, env from their expressions) against a fake gh that
answers from recorded API responses, one file per path, --jq through the real jq.
"""
import json
import math
import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

HERE = Path(__file__).resolve().parent
JOBS = yaml.load((HERE / '.github/workflows/pflichtcheck.yml').read_text(),
                 Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader))['jobs']
JOB = JOBS['pruefung']
SCHRITTE = {s.get('id') or s.get('uses', '').split('@')[0] or s['name']: s for s in JOB['steps']}

INHABER, ANDERER = 'larsmartens', 'mitarbeiter'
REPO, R = 'larsmartens/x', 'repos/larsmartens/x'
SHA, BASIS, ALT, NEU = 'a' * 40, 'b' * 40, 'e' * 40, 'f' * 40
TOKEN = 'token-nur-fuer-statusschritte'
HOCH = "hoch = ['^bin/agent-harness-deploy', '(?i)secret']\n"

pytestmark = pytest.mark.skipif(not shutil.which('jq'), reason='jq fehlt')


# GitHub expressions: literals, contexts, ! == != && || (), startsWith, fromJSON and the status functions, which read
# job.status (success, failure or cancelled) as left by the steps before.
_TOKEN = re.compile(r"\s*(?:'((?:[^']|'')*)'|(\d+(?:\.\d+)?)|(==|!=|&&|\|\||[!(),.])|([A-Za-z_][\w-]*))")
_FUNKTIONEN = {
    'startswith': lambda a, b: _text(a).casefold().startswith(_text(b).casefold()),
    'fromjson': lambda a: json.loads(a),
}
_STATUS = {'success': lambda s: s == 'success', 'failure': lambda s: s == 'failure',
           'cancelled': lambda s: s == 'cancelled', 'always': lambda s: True}


def _text(v):
    if v is None:
        return ''
    if isinstance(v, bool):
        return str(v).lower()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _zahl(v):
    if v is None or isinstance(v, (bool, int, float)):
        return float(v or 0)
    try:
        return float(v.strip() or 0) if isinstance(v, str) else math.nan
    except ValueError:
        return math.nan


def _gleich(a, b):
    """Strings compare ignoring case; values of different types compare as numbers (null and '' are 0)."""
    if isinstance(a, str) and isinstance(b, str):
        return a.casefold() == b.casefold()
    if type(a) is type(b) and not isinstance(a, (int, float)):
        return a == b
    return _zahl(a) == _zahl(b)


def _wahr(v):
    return not (v is None or v is False or v == '' or (isinstance(v, (int, float)) and (v == 0 or v != v)))


def _parse(text):
    toks, pos = [], 0
    while pos < len(text.rstrip()):
        m = _TOKEN.match(text, pos)
        assert m and m.end() > pos, f'Ausdruck nicht lesbar ab {text[pos:]!r}'
        pos = m.end()
        s, n, op, name = m.groups()
        toks.append(('wert', s.replace("''", "'")) if s is not None else ('wert', float(n)) if n
                    else ('op', op) if op else ('name', name))
    i = 0

    def da(op):
        return i < len(toks) and toks[i] == ('op', op)

    def nimm(op=None):
        nonlocal i
        assert op is None or da(op), f'{op} erwartet in {text!r}'
        i += 1
        return toks[i - 1]

    def oder():
        f = und()
        while da('||'):
            nimm()
            f = (lambda f, g: lambda c: v if _wahr(v := f(c)) else g(c))(f, und())
        return f

    def und():
        f = vergleich()
        while da('&&'):
            nimm()
            f = (lambda f, g: lambda c: g(c) if _wahr(v := f(c)) else v)(f, vergleich())
        return f

    def vergleich():
        f = nicht()
        while da('==') or da('!='):
            gleich = nimm()[1] == '=='
            f = (lambda f, g, gleich: lambda c: _gleich(f(c), g(c)) == gleich)(f, nicht(), gleich)
        return f

    def nicht():
        if da('!'):
            nimm()
            f = nicht()
            return lambda c: not _wahr(f(c))
        return einfach()

    def einfach():
        art, wert = nimm()
        if (art, wert) == ('op', '('):
            f = oder()
            nimm(')')
            return f
        if art == 'wert':
            return lambda c: wert
        if da('('):
            nimm()
            args = []
            while not da(')'):
                args.append(oder())
                if da(','):
                    nimm()
            nimm(')')
            if wert.lower() in _STATUS:
                status = _STATUS[wert.lower()]
                return lambda c: status((c.get('job') or {}).get('status', 'success'))
            fn = _FUNKTIONEN[wert.lower()]
            return lambda c: fn(*(a(c) for a in args))
        if wert in ('true', 'false', 'null'):
            return lambda c: {'true': True, 'false': False, 'null': None}[wert]
        pfad = [wert]
        while da('.'):
            nimm()
            pfad.append(nimm()[1])

        def lies(c):
            for k in pfad:
                c = c.get(k) if isinstance(c, dict) else None
            return c
        return lies

    f = oder()
    assert i == len(toks), f'Rest in {text!r}'
    return f


def ausdruck(text, ctx):
    """The value of an if (bare) or of a value that is exactly one ${{ }}."""
    m = re.fullmatch(r'\s*\$\{\{(.*)\}\}\s*', text, re.S)
    return _parse(m.group(1) if m and '${{' not in m.group(1) else text)(ctx)


def schritt_laeuft(step, ctx):
    """A step's if; GitHub puts success() && in front of one without a status function."""
    bedingung = step.get('if', 'success()')
    if not re.search(r'\b(success|failure|cancelled|always)\s*\(', bedingung, re.I):
        bedingung = f'success() && ({bedingung})'
    return _wahr(ausdruck(bedingung, ctx))


def einsetzen(wert, ctx):
    return re.sub(r'\$\{\{(.*?)\}\}', lambda m: _text(_parse(m.group(1))(ctx)), str(wert), flags=re.S)


def kontext(event='pull_request_target', akteur=INHABER, ausloeser=None, autor=INHABER, entwurf=False, versuch='1',
            fork=None, kopf=SHA, steps=None, inputs=None):
    ereignis = {'repository': {'default_branch': 'main'}}
    if event == 'pull_request_target':
        ereignis['pull_request'] = {'number': 7, 'draft': entwurf, 'user': {'login': autor}, 'base': {'ref': 'main'},
                                    'head': {'sha': kopf, 'repo': {'full_name': fork or REPO}}}
    elif event == 'issue_comment':
        ereignis['issue'] = {'number': 7, 'user': {'login': autor}, 'pull_request': {}}
    return {'github': {'event_name': event, 'event': ereignis, 'actor': akteur, 'triggering_actor': ausloeser or akteur,
                       'repository_owner': INHABER, 'repository': REPO, 'run_attempt': versuch, 'run_id': '5',
                       'token': TOKEN},
            'inputs': {'runner': 'self-hosted', 'setup': '', 'pruefbefehl': 'true', 'volllauf': '', **(inputs or {})},
            'steps': steps or {}}


# The fake gh: `gh api` reads $GH_DIR/<path without query, / as %>, <file>.fehler is an error, no file is HTTP 404;
# -X POST (only statuses) appends its fields to $GH_STATUS.
FAKE_GH = r'''#!/bin/bash
filter= post= pfad= felder=()
shift
while [ $# -gt 0 ]; do
  case "$1" in
    -X) post=1; shift ;;
    --jq) filter=$2; shift ;;
    -H) shift ;;
    -f) felder+=(--arg "${2%%=*}" "${2#*=}"); shift ;;
    repos/*) pfad=$1 ;;
  esac
  shift
done
if [ -n "$post" ]; then jq -cn "${felder[@]}" --arg sha "${pfad##*/}" '$ARGS.named' >> "$GH_STATUS"; exit; fi
datei="$GH_DIR/$(printf %s "${pfad%%\?*}" | tr / %)"
if [ -f "$datei.fehler" ]; then cat "$datei.fehler" >&2; exit 1; fi
if [ ! -f "$datei" ]; then echo 'gh: Not Found (HTTP 404)' >&2; exit 1; fi
if [ -n "$filter" ]; then exec jq -r "$filter" "$datei"; fi
cat "$datei"
'''


class Fehler(str):
    """A failing gh call, its text on stderr."""


def schritt(tmp_path, sid, ctx, antworten=(), server=None, cwd=None):
    """Run one step's script as the runner would, in cwd (the workspace, else tmp_path); statuses are (context,
    state, sha)."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / 'bin').mkdir()
    (tmp_path / 'bin/gh').write_text(FAKE_GH)
    (tmp_path / 'bin/gh').chmod(0o755)
    (tmp_path / 'github').mkdir()
    for pfad, wert in dict(antworten).items():
        datei = tmp_path / 'github' / pfad.replace('/', '%')
        if isinstance(wert, Fehler):
            datei = datei.with_name(datei.name + '.fehler')
        datei.write_text(wert if isinstance(wert, str) else json.dumps(wert))
    ausgabe, status = tmp_path / 'output', tmp_path / 'status'
    ausgabe.touch()
    status.touch()
    step = SCHRITTE[sid]
    env = {k: einsetzen(v, ctx) for k, v in {**JOB.get('env', {}), **step.get('env', {})}.items()}
    cwd = cwd or tmp_path
    env.update(PATH=f'{tmp_path}/bin:{os.environ["PATH"]}', HOME=str(tmp_path), LANG='C.UTF-8',
               RUNNER_TEMP=str(tmp_path), GITHUB_WORKSPACE=str(cwd), GITHUB_OUTPUT=str(ausgabe),
               GITHUB_SERVER_URL=(server or tmp_path).as_uri(), GITHUB_REF='refs/heads/main',
               GH_DIR=str(tmp_path / 'github'), GH_STATUS=str(status))
    if server:
        env['UV_CACHE_DIR'] = subprocess.check_output(['uv', 'cache', 'dir'], text=True).strip()
    done = subprocess.run(['bash', '-e', '-c', step['run']], env=env, cwd=cwd, text=True, capture_output=True)
    gesetzt = [json.loads(z) for z in status.read_text().splitlines()]
    return SimpleNamespace(rc=done.returncode, out=done.stdout + done.stderr,
                           ausgaben=dict(z.split('=', 1) for z in ausgabe.read_text().splitlines() if '=' in z),
                           status=[(s['context'], s['state'], s['sha']) for s in gesetzt],
                           beschreibung=[s['description'] for s in gesetzt])


# Which events start what (README table). PR_LAUF: the steps of a PR run that matter.
SICHTBAR = {'actions/checkout', 'merge', 'actions/cache/restore', 'pruef', 'voll', 'actions/cache/save', 'urteil'}
PR_LAUF = {'actions/checkout', 'merge', 'actions/cache/restore', 'pruef', 'urteil'}
PENDING = [('gate-tests', 'pending'), ('gate', 'pending')]


# Actions outside GitHub's own that every calling repository with a list of allowed actions allows.
FREIGEGEBEN = {'astral-sh/setup-uv', 'dtolnay/rust-toolchain', 'oven-sh/setup-bun', 'pnpm/action-setup'}


def test_a_new_action_is_allowed_in_the_calling_repositories_first():
    """GitHub holds every action of this workflow against the calling repository's list before the first step, needed or
    not: in December 2026 a new action ended every gate run of such a repository with startup_failure."""
    fremd = {name for s in JOB['steps'] if (name := s.get('uses', '').split('@')[0]) and not name.startswith('actions/')}
    assert fremd <= FREIGEGEBEN, 'hier eintragen und vor dem Merge in agent-harness `neu/ci/gate-rollout aktionen <Zweig> --freigeben`'


@pytest.mark.parametrize('ereignis,schritte,status', [
    (dict(), PR_LAUF, PENDING),
    (dict(rot='pruef'), PR_LAUF, PENDING),                            # a red command is still judged
    (dict(entwurf=True, akteur=ANDERER), None, None),                 # a draft, another account's push
    (dict(entwurf=True), PR_LAUF, PENDING),                           # the owner's draft
    (dict(akteur=ANDERER, autor=ANDERER), PR_LAUF, PENDING),          # ready for review, another account
    (dict(versuch='2', ausloeser=ANDERER), None, None),               # re-run by another account
    (dict(versuch='2'), PR_LAUF, PENDING),
    (dict(fork='fremd/x'), set(), [('gate', 'failure')]),             # fork: red, nothing of its code runs
    (dict(event='issue_comment', akteur=ANDERER), None, None),
    (dict(event='issue_comment'), {'urteil'}, []),
    (dict(event='push', akteur=ANDERER), None, None),
    (dict(event='push'), {'urteil'}, []),
    (dict(event='schedule', inputs={'volllauf': 'make test'}), {'actions/checkout', 'voll', 'actions/cache/save'}, []),
    (dict(event='schedule', inputs={'volllauf': 'make test'}, rot='voll'),           # the trace marks red tests
     {'actions/checkout', 'voll', 'actions/cache/save'}, []),
    (dict(event='schedule'), set(), []),
])
def test_what_an_event_starts(tmp_path, ereignis, schritte, status):
    """rot: the step that fails when it runs; only steps whose condition allows it run after it."""
    ctx = kontext(**{k: v for k, v in ereignis.items() if k != 'rot'})
    if not _wahr(ausdruck(JOB['if'], ctx)):
        assert schritte is None
        return
    art = schritt(tmp_path, 'art', ctx)
    assert art.rc == 0, art.out
    ctx['steps'] = {'art': {'outputs': art.ausgaben}}
    danach = list(SCHRITTE)[list(SCHRITTE).index('art') + 1:]
    ctx['job'], laeuft = {'status': 'success'}, set()
    for k in danach:
        if schritt_laeuft(SCHRITTE[k], ctx):
            laeuft.add(k)
            if k == ereignis.get('rot'):
                ctx['job']['status'] = 'failure'
    assert (laeuft & SICHTBAR, [(c, s) for c, s, _ in art.status]) == (schritte, status)
    assert all(sha == SHA for _, _, sha in art.status)


@pytest.mark.parametrize('ereignis,ergebnis,letzter_schritt,startet', [
    (dict(), 'failure', False, True),                                 # the runner lost its connection
    (dict(event='issue_comment'), 'failure', False, True),
    (dict(event='push'), 'failure', False, True),
    (dict(), 'failure', True, False),                                 # a red command: the judgment is made
    (dict(), 'success', True, False),
    (dict(), 'cancelled', False, False),                              # a new head took over
    (dict(), 'skipped', False, False),
    (dict(event='schedule'), 'failure', False, False),                # a full run has no status to set
    (dict(versuch='2'), 'failure', False, True),
    (dict(versuch='2', ausloeser=ANDERER), 'failure', False, False),  # re-run by another account
])
def test_a_job_whose_runner_died_runs_once_more(tmp_path, ereignis, ergebnis, letzter_schritt, startet):
    ctx, zweiter = kontext(**ereignis), JOBS['zweiter_versuch']
    ctx['job'], ausgaben = {'status': ergebnis}, {}
    if letzter_schritt:
        assert schritt_laeuft(SCHRITTE['ende'], ctx)
        ctx['steps'] = {'ende': {'outputs': schritt(tmp_path, 'ende', ctx).ausgaben}}
        ausgaben = {k: ausdruck(v, ctx) for k, v in JOB['outputs'].items()}
    ctx['needs'] = {zweiter['needs']: {'result': ergebnis, 'outputs': ausgaben}}
    assert _wahr(ausdruck(zweiter['if'], ctx)) == startet
    assert all(zweiter.get(k) == JOB[k] for k in JOB.keys() - {'if', 'outputs', 'concurrency'})
    assert zweiter['concurrency'] == {'group': JOB['concurrency']['group'], 'cancel-in-progress': False}
    # GitHub reports the loss after ten minutes; the time limit plus five minutes would end the job as cancelled before.
    assert not startet or ausdruck(JOB['timeout-minutes'], ctx) + 5 > 11


@pytest.mark.parametrize('ereignis,runner', [
    (dict(), 'self-hosted'),
    (dict(inputs={'runner': '["self-hosted", "jit"]'}), ['self-hosted', 'jit']),
    (dict(event='schedule'), 'self-hosted'),
    (dict(autor=ANDERER), 'ubuntu-latest'),                           # the owner's push to another's PR
    (dict(akteur=ANDERER), 'ubuntu-latest'),                          # another's push to the owner's PR
    (dict(event='issue_comment', autor=ANDERER), 'ubuntu-latest'),    # the owner's LAND on another's PR
])
def test_only_the_owners_own_prs_reach_the_callers_runner(ereignis, runner):
    assert ausdruck(JOB['runs-on'], kontext(**ereignis)) == runner


@pytest.mark.parametrize('ereignis,startet', [
    (dict(event='issue_comment'), True),
    (dict(event='issue_comment', akteur=ANDERER), False),
    (dict(versuch='2'), True),
    (dict(versuch='2', ausloeser=ANDERER), False),
    (dict(event='push'), True),
    (dict(event='push', akteur=ANDERER), False),
    (dict(entwurf=True), True),
    (dict(entwurf=True, akteur=ANDERER), False),
])
def test_an_organizations_repository_starts_like_the_owners(ereignis, startet):
    """There github.repository_owner is the organization, which triggers nothing itself; the host has no runner for it."""
    ctx = kontext(**ereignis)
    ctx['github']['repository_owner'] = 'firma'
    assert _wahr(ausdruck(JOB['if'], ctx)) == startet
    assert ausdruck(JOB['runs-on'], ctx) == 'ubuntu-latest'


# The judgment (step urteil) against a fake GitHub. Defaults: the command went green on ALT, the base branch is
# still ALT, the PR changes docs/a.md, review paths are bin/* and the regex list HOCH.
def dateien(namen):
    return {'files': [{'filename': f} for f in namen]}


def pr_github(*, dateien_pr=('docs/a.md',), kommentare=(), zugehoerig='OWNER', tests=('success',), getestet=SHA,
              kopf=None, testbasis=ALT, zweig=None, basis_geaendert=(), review_paths='bin/*\n', hoch=HOCH):
    kopf, zweig = kopf or getestet, zweig or testbasis
    antworten = {
        f'{R}/pulls/7': {'head': {'sha': kopf}, 'base': {'sha': BASIS, 'ref': 'main'}, 'state': 'open'},
        f'{R}/commits/{kopf}/statuses': [{'context': 'gate-tests', 'state': s,
                                          'description': f'Prüfbefehl grün auf Basis {testbasis}'} for s in tests],
        f'{R}/compare/{BASIS}...{getestet}': dateien(dateien_pr),
        f'{R}/issues/7/comments': [{'user': {'login': INHABER if zugehoerig == 'OWNER' else ANDERER},
                                    'author_association': zugehoerig, 'body': k} for k in kommentare],
        f'{R}/git/ref/heads/main': zweig if isinstance(zweig, Fehler) else {'object': {'sha': zweig}},
        f'{R}/compare/{testbasis}...{zweig}': dateien(basis_geaendert),
    }
    if review_paths is not None:
        antworten[f'{R}/contents/.github/review-paths'] = review_paths
    if hoch is not None:
        antworten[f'{R}/contents/.agents/review-stufen.toml'] = hoch
    return antworten


def urteil(tmp_path, event='issue_comment', pruef='success', getestet=SHA, testbasis=ALT, ok=True, server=None,
           antworten=None, **github):
    """The statuses the judgment sets. A PR run knows its command's outcome and base; a comment run reads both."""
    steps = {'pruef': {'outcome': 'skipped'}}
    if event == 'pull_request_target':
        steps = {'pruef': {'outcome': pruef}, 'merge': {'outputs': {'basis': testbasis}}}
    r = schritt(tmp_path, 'urteil', kontext(event, kopf=getestet, steps=steps),
                antworten or pr_github(getestet=getestet, testbasis=testbasis, **github), server)
    assert (r.rc == 0) == ok, r.out
    return r


def gate(r):
    return [state for context, state, _ in r.status if context == 'gate'][-1:] or [None]


def test_pr_run_records_green_tests_with_their_base_and_judges_the_tested_head(tmp_path):
    """The API already shows a newer head; the statuses stay on the head that was tested."""
    r = urteil(tmp_path, 'pull_request_target', kopf='d' * 40)
    assert r.status == [('gate-tests', 'success', SHA), ('gate', 'success', SHA)]
    assert ALT in r.beschreibung[0]   # a comment run reads the tested base from there


def test_pr_run_with_a_red_command_fails_both(tmp_path):
    r = urteil(tmp_path, 'pull_request_target', pruef='failure', kommentare=[f'LAND {SHA}'])
    assert [(c, s) for c, s, _ in r.status] == [('gate-tests', 'failure'), ('gate', 'failure')]


def test_review_path_waits_for_land(tmp_path):
    assert gate(urteil(tmp_path, dateien_pr=['bin/zusage'])) == ['pending']


def test_land_for_the_head_in_the_first_line_lands(tmp_path):
    assert gate(urteil(tmp_path, dateien_pr=['bin/zusage'], kommentare=[f'LAND {SHA}\r\nPrüfer: sol\r\n'])) == [
        'success']


def test_land_for_another_head_waits(tmp_path):
    assert gate(urteil(tmp_path, dateien_pr=['bin/zusage'], kommentare=[f'LAND {"c" * 40}'])) == ['pending']


@pytest.mark.parametrize('konto,rolle,besitzer,erwartet', [
    (INHABER, 'OWNER', INHABER, 'success'),
    (INHABER, 'MEMBER', 'firma', 'success'),            # an organization's repository
    (ANDERER, 'MEMBER', 'firma', 'pending'),
    (ANDERER, 'COLLABORATOR', INHABER, 'pending'),      # write access is not enough
    (ANDERER, 'NONE', INHABER, 'pending'),
])
def test_only_a_land_from_the_owners_account_counts(tmp_path, konto, rolle, besitzer, erwartet):
    antworten = pr_github(dateien_pr=['bin/zusage'])
    antworten[f'{R}/issues/7/comments'] = [{'user': {'login': konto}, 'author_association': rolle,
                                            'body': f'LAND {SHA}'}]
    ctx = kontext('issue_comment')
    ctx['github']['repository_owner'] = besitzer
    r = schritt(tmp_path, 'urteil', ctx, antworten)
    assert gate(r) == [erwartet], r.out


def test_regex_in_list_hoch_is_a_review_path(tmp_path):
    assert gate(urteil(tmp_path, dateien_pr=['agents/tools/secret_store.py'])) == ['pending']


def test_without_list_hoch_only_review_paths_count(tmp_path):
    assert gate(urteil(tmp_path, dateien_pr=['agents/tools/secret_store.py'], hoch=None)) == ['success']


def test_unreadable_list_hoch_sets_no_green(tmp_path):
    """Only a missing list means none; a failing GitHub must not let a regex path pass without LAND."""
    r = urteil(tmp_path, dateien_pr=['agents/tools/secret_store.py'], hoch=Fehler('gh: Server Error (HTTP 502)'),
               ok=False)
    assert gate(r) == [None]


def test_without_review_paths_file_every_path_is_one(tmp_path):
    assert gate(urteil(tmp_path, review_paths=None, hoch=None)) == ['pending']


@pytest.mark.parametrize('datei', [
    '.claude/settings.json', '.gemini/settings.json', '.cursor/rules/setup.mdc', '.vscode/tasks.json',   # AI Hulud
    '.github/workflows/ci.yml', '.mcp.json', 'app/.codex/config.toml', '.claude/hooks/start.sh', 'x.code-workspace',
    '.Claude/settings.json', '.claude',   # another case on macOS and Windows; a symlink in place of the folder
])
def test_agent_settings_wait_for_land_in_every_repository(tmp_path, datei):
    """The repository's own lists name none of them."""
    assert gate(urteil(tmp_path / 'ohne', dateien_pr=['README.md', datei], hoch=None)) == ['pending']
    assert gate(urteil(tmp_path / 'mit', dateien_pr=['README.md', datei], hoch=None, kommentare=[f'LAND {SHA}'])) == [
        'success']


def test_skills_rules_and_similar_names_need_no_land_by_themselves(tmp_path):
    dateien = ['AGENTS.md', 'app/CLAUDE.md', '.claude/skills/x/SKILL.md', '.agents/skills/x/SKILL.md',
               'src/claude/settings.json', 'docs/agents.md.txt', 'my.claude/x', 'vscode/tasks.json', 'mcp.json']
    assert gate(urteil(tmp_path, dateien_pr=dateien, hoch=None)) == ['success']


def test_comment_run_sets_nothing_unless_the_newest_gate_tests_on_the_head_is_green(tmp_path):
    """The head's own run judges when its command ends; a LAND before that changes nothing."""
    assert urteil(tmp_path, dateien_pr=['bin/zusage'], kommentare=[f'LAND {SHA}'], tests=('pending', 'success')
                  ).status == []


@pytest.mark.parametrize('basis_geaendert,erwartet', [
    (['agents/tools/other.py', 'docs/x.md', 'AGENTS.md'], 'success'),   # nothing of the PR, no configuration
    (['agents/tools/hostblick.py'], 'failure'),                         # a file of the PR
    (['pyproject.toml'], 'failure'),                                    # tool configuration at the root
    (['.github/gate.sh'], 'failure'),
])
def test_moved_base_takes_the_green_only_where_it_reaches_the_pr(tmp_path, basis_geaendert, erwartet):
    r = urteil(tmp_path, 'pull_request_target', dateien_pr=['agents/tools/hostblick.py'], zweig=NEU,
               basis_geaendert=basis_geaendert)
    assert gate(r) == [erwartet]


def test_land_does_not_land_a_green_from_before_the_base_moved(tmp_path):
    r = urteil(tmp_path, dateien_pr=['bin/zusage'], kommentare=[f'LAND {SHA}'], zweig=NEU,
               basis_geaendert=['bin/zusage'])
    assert gate(r) == ['failure']


def test_unreadable_base_branch_sets_no_green(tmp_path):
    r = urteil(tmp_path, 'pull_request_target', zweig=Fehler('gh: Server Error (HTTP 502)'), ok=False)
    assert gate(r) == [None]


def repository(server):
    repo = server / f'{REPO}.git'
    repo.mkdir(parents=True)

    def git(*args):
        return subprocess.check_output(['git', '-C', repo, *args], text=True,
                                       env=dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull)).strip()

    def commit(text, nachricht):
        (repo / 'script.py').write_text(text)
        git('add', '.')
        git('commit', '-qm', nachricht)
        return git('rev-parse', 'HEAD')

    git('init', '-q', '-b', 'main')
    git('config', 'user.name', 'test')
    git('config', 'user.email', 'test@localhost')
    git('config', 'uploadpack.allowFilter', 'true')
    return repo, git, commit


@pytest.fixture(scope='module')
def rebase_repo(tmp_path_factory):
    """One approved change, then three ways the PR moved to a newer main: a clean rebase, the same change with
    different whitespace (same stable patch-id) and a conflict the author resolved by replacing main's edit."""
    server = tmp_path_factory.mktemp('server')
    repo, git, commit = repository(server)
    commit('if ok:\n    run()\n', 'base')
    git('switch', '-qc', 'pr')
    freigegeben = commit('if ok:\n    check()\n', 'reviewed')
    git('switch', '-q', 'main')
    (repo / 'other').touch()
    weiter = commit('if ok:\n    run()\n', 'advance main')
    git('switch', '-qc', 'sauber')
    sauber = commit('if ok:\n    check()\n', 'reviewed')
    eingerueckt = commit('if ok:\n        check()\n', 'different whitespace')
    git('switch', '-qc', 'konflikt', 'main~1')
    (repo / 'other').touch()
    konflikt_basis = commit('if ok:\n    other()\n', 'advance main differently')
    konflikt = commit('if ok:\n    resolved()\n', 'resolved')
    return SimpleNamespace(server=server, git=git, freigegeben=freigegeben, varianten={
        'sauber': (weiter, sauber), 'eingerueckt': (weiter, eingerueckt), 'konflikt': (konflikt_basis, konflikt)})


@pytest.mark.parametrize('variante,erwartet', [('sauber', 'success'), ('eingerueckt', 'pending'),
                                               ('konflikt', 'pending')])
def test_land_carries_over_only_a_clean_unchanged_rebase(tmp_path, rebase_repo, variante, erwartet):
    basis, kopf = rebase_repo.varianten[variante]
    alt = rebase_repo.freigegeben
    antworten = pr_github(dateien_pr=['script.py'], kommentare=[f'LAND {alt}'], getestet=kopf, review_paths='*')
    antworten[f'{R}/pulls/7']['base']['sha'] = basis
    del antworten[f'{R}/compare/{BASIS}...{kopf}']
    neu = rebase_repo.git('merge-base', basis, kopf)
    antworten[f'{R}/compare/{basis}...{kopf}'] = {**dateien(['script.py']), 'merge_base_commit': {'sha': neu}}
    antworten[f'{R}/compare/{neu}...{alt}'] = {'merge_base_commit': {'sha': rebase_repo.git('merge-base', neu, alt)}}
    r = urteil(tmp_path, 'pull_request_target', getestet=kopf, server=rebase_repo.server, antworten=antworten)
    assert r.status[-1] == ('gate', erwartet, kopf)


# Reduced from agent-harness #568 (quoting) and #968 (multiline decorator).
QUOTING = r'''FILES = {
    "agents/shims/rm": "#!/bin/sh\nexec /usr/bin/rm \"$@\"\n",
}
'''
QUOTED = r'''FILES = {
    "agents/shims/rm": '#!/bin/sh\nexec /usr/bin/rm "$@"\n',
}
'''
DECORATOR = '''@pytest.mark.parametrize("change", [
    {},
    {"active": 1},
    {"list": listing(row(2, 100, 5), row(3, 10, 3))},
])
def test_worker_rechecks_a_manual_switch(cli, change):
    cli.scenario(10.0)
'''
WRAPPED = '''@pytest.mark.parametrize(
    "change",
    [
        {},
        {"active": 1},
        {"list": listing(row(2, 100, 5), row(3, 10, 3))},
    ],
)
def test_worker_rechecks_a_manual_switch(cli, change):
    cli.scenario(10.0)
'''


@pytest.mark.parametrize('variante,erwartet', [
    ('568', 'success'), ('968', 'success'), ('string', 'pending'), ('block', 'pending'),
    ('mode', 'pending'), ('mixed', 'pending'), ('invalid', 'pending'), ('docstring', 'pending'),
    ('unauthorized', 'pending'), ('red', 'failure'),
])
def test_land_after_ruff(tmp_path, variante, erwartet):
    repo, git, commit = repository(tmp_path)
    basis = commit('', 'base')
    git('switch', '-qc', 'pr')
    vor, nach = QUOTING, QUOTED
    if variante == '968':
        vor, nach = DECORATOR, WRAPPED
    elif variante == 'string':
        nach = nach.replace('exec ', 'exec  ')
    elif variante == 'block':
        vor, nach = 'if ok:\n    a()\n    b()\n', 'if ok:\n    a()\nb()\n'
    elif variante == 'invalid':
        vor, nach = 'if (', 'if (\n'
    elif variante == 'docstring':  # Ruff itself trims whitespace here, changing __doc__.
        vor = 'def f():\n    """Doc.   \n    hi  \n    """\n'
        nach = 'def f():\n    """Doc.\n    hi\n    """\n'
    alt = commit(vor, 'reviewed')
    if variante == 'mode':
        (repo / 'script.py').chmod(0o755)
    elif variante == 'mixed':
        (repo / 'extra').touch()
    kopf = commit(nach, 'after review')
    antworten = pr_github(dateien_pr=['script.py'], kommentare=[f'LAND {alt}'], getestet=kopf, review_paths='*',
                          zugehoerig='COLLABORATOR' if variante == 'unauthorized' else 'OWNER')
    antworten[f'{R}/compare/{BASIS}...{kopf}']['merge_base_commit'] = {'sha': basis}
    antworten[f'{R}/compare/{basis}...{alt}'] = {'merge_base_commit': {'sha': basis}}
    r = urteil(tmp_path / 'run', 'issue_comment' if variante == '968' else 'pull_request_target',
               getestet=kopf, server=tmp_path, antworten=antworten, pruef='failure' if variante == 'red' else 'success')
    assert r.status[-1] == ('gate', erwartet, kopf), r.out


@pytest.fixture(scope='module')
def viele_dateien(tmp_path_factory):
    """PRs forked off main one commit ago and later states of main, each with more files than compare names (300).
    GitHub sorts by path, so the last file of each is one that compare leaves out."""
    server = tmp_path_factory.mktemp('server')
    repo, git, commit = repository(server)
    commit('', 'fork point')
    git('branch', 'gabel')
    (repo / 'src').mkdir()
    (repo / 'src/main.py').touch()   # on main only: no file of the PRs
    staende = {'basis': commit('', 'base')}
    texte = [f'docs/{i:03}.md' for i in range(231)] + [f'protokolle/x/{i:03}.jsonl' for i in range(231)]
    for name, von, dateien_neu in [
            ('texte', 'gabel', texte), ('logik', 'gabel', [*texte[:-1], 'src/logik.py']),
            ('latin1', 'gabel', [*texte[:-1], os.fsdecode(b'x/\xfc.code-workspace')]),
            ('main_fremd', 'main', [f'andere/{i:03}.py' for i in range(462)]),
            ('main_beruehrt', 'main', [f'andere/{i:03}.py' for i in range(461)] + texte[-1:])]:
        git('switch', '-qc', name, von)
        for f in dateien_neu:
            (repo / f).parent.mkdir(parents=True, exist_ok=True)
            (repo / f).write_text(name)
        staende[name] = commit('', name)

    def vergleich(a, b):
        namen = git('diff', '--name-only', f'{a}...{b}').splitlines()
        return {**dateien(namen[:300]), 'merge_base_commit': {'sha': git('merge-base', a, b)}}
    return SimpleNamespace(server=server, vergleich=vergleich, **staende)


FREI = "hoch = ['^(?!(?:docs|protokolle|x)/)']\n"


@pytest.mark.parametrize('pr,main,erwartet', [
    ('texte', 'basis', 'success'),
    ('logik', 'basis', 'pending'),
    ('latin1', 'basis', 'pending'),          # a review path whose name is no UTF-8
    ('texte', 'main_fremd', 'success'),      # 462 files landed since the test, none of them in the PR
    ('texte', 'main_beruehrt', 'failure'),   # the last one is
])
def test_a_long_list_is_judged_by_its_files(tmp_path, viele_dateien, pr, main, erwartet):
    v = viele_dateien
    kopf, basis, zweig = getattr(v, pr), v.basis, getattr(v, main)
    antworten = pr_github(getestet=kopf, testbasis=basis, zweig=zweig, review_paths='', hoch=FREI)
    antworten[f'{R}/pulls/7']['base']['sha'] = basis
    antworten |= {f'{R}/compare/{basis}...{x}': v.vergleich(basis, x) for x in {kopf, zweig} - {basis}}
    r = urteil(tmp_path, 'pull_request_target', getestet=kopf, testbasis=basis, server=v.server, antworten=antworten)
    assert gate(r) == [erwartet], r.out


@pytest.mark.parametrize('werkzeug', ['tail', 'awk'])
def test_a_file_list_that_breaks_off_sets_no_green(tmp_path, monkeypatch, werkzeug):
    """An empty list has no review path and no file the base could have changed: it must not come from a failed tool."""
    kaputt = tmp_path / 'kaputt'
    kaputt.mkdir()
    (kaputt / werkzeug).write_text('#!/bin/sh\nexit 1\n')
    (kaputt / werkzeug).chmod(0o755)
    monkeypatch.setenv('PATH', f'{kaputt}:{os.environ["PATH"]}')
    r = urteil(tmp_path / 'lauf', 'pull_request_target', zweig=NEU, basis_geaendert=['pyproject.toml'], ok=False)
    assert gate(r) == [None]


def test_a_long_list_that_git_cannot_read_sets_no_green(tmp_path):
    """No repository behind the fake server: the run stops, the next event judges again."""
    antworten = pr_github(dateien_pr=[f'docs/{i}.md' for i in range(300)])
    antworten[f'{R}/compare/{BASIS}...{SHA}']['merge_base_commit'] = {'sha': BASIS}
    assert gate(urteil(tmp_path, 'pull_request_target', antworten=antworten, ok=False)) == [None]


def push_github(gates, basis_geaendert, kaputt=()):
    """Open PRs on BASIS with their gate state, each changing agents/tools/x.py and tested on ALT; main is now NEU."""
    antworten = {f'{R}/pulls': [{'number': n, 'head': {'sha': k}, 'base': {'sha': BASIS}}
                                for n, k in enumerate(gates, start=1)],
                 f'{R}/git/ref/heads/main': {'object': {'sha': NEU}},
                 f'{R}/compare/{ALT}...{NEU}': dateien(basis_geaendert)}
    for kopf, zustand in gates.items():
        antworten[f'{R}/commits/{kopf}/status'] = Fehler('gh: Server Error (HTTP 502)') if kopf in kaputt else {
            'statuses': [{'context': 'gate', 'state': zustand, 'description': ''},
                         {'context': 'gate-tests', 'state': 'success',
                          'description': f'Prüfbefehl grün auf Basis {ALT}'}]}
        antworten[f'{R}/compare/{BASIS}...{kopf}'] = dateien(['agents/tools/x.py'])
    return antworten


def push(tmp_path, gates, basis_geaendert, kaputt=(), ok=True):
    r = schritt(tmp_path, 'urteil', kontext('push'), push_github(gates, basis_geaendert, kaputt))
    assert (r.rc == 0) == ok, r.out
    return r.status


def test_push_takes_the_green_from_a_pr_tested_on_the_old_base(tmp_path):
    """agent-harness #862 went green at 03:28:29, #827 changed .github/gate.sh at 03:28:43, and #862 landed at
    03:29:47 with the green from before (review of gate#13)."""
    assert push(tmp_path, {'1' * 40: 'success'}, ['.github/gate.sh']) == [('gate', 'failure', '1' * 40)]


def test_push_leaves_untouched_waiting_and_red_prs_alone(tmp_path):
    gates = {'1' * 40: 'success', '2' * 40: 'pending', '3' * 40: 'failure'}
    assert push(tmp_path, gates, ['docs/a.md', 'agents/tools/y.py']) == []
    assert push(tmp_path / 'b', gates, ['pyproject.toml']) == [('gate', 'failure', '1' * 40)]


def test_push_judges_the_other_prs_when_one_status_is_unreadable_and_then_fails(tmp_path):
    gates = {'1' * 40: 'success', '2' * 40: 'success'}
    assert push(tmp_path, gates, ['.github/gate.sh'], kaputt=['1' * 40], ok=False) == [('gate', 'failure', '2' * 40)]


# The PR's code: merged onto its base, with BASE and SPUR, without the token.
def test_pr_command_tests_the_merge_of_the_head_onto_its_base(tmp_path):
    origin, ws = tmp_path / 'origin', tmp_path / 'ws'
    origin.mkdir()

    def git(repo, *args):
        return subprocess.check_output(['git', '-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@localhost',
                                        *args], text=True).strip()

    git(origin, 'init', '-q', '-b', 'main')
    (origin / 'a').write_text('1\n')
    git(origin, 'add', '.')
    git(origin, 'commit', '-qm', 'base')
    git(origin, 'switch', '-qc', 'pr')
    (origin / 'b').write_text('pr\n')
    git(origin, 'add', '.')
    git(origin, 'commit', '-qm', 'pr')
    kopf = git(origin, 'rev-parse', 'HEAD')
    git(origin, 'switch', '-q', 'main')
    (origin / 'c').write_text('main\n')
    git(origin, 'add', '.')
    git(origin, 'commit', '-qm', 'main moved')
    basis = git(origin, 'rev-parse', 'HEAD')
    subprocess.run(['git', 'clone', '-q', origin, ws], check=True)
    merge = schritt(tmp_path / 'm', 'merge', kontext(kopf=kopf), cwd=ws)
    assert merge.rc == 0 and merge.ausgaben == {'basis': basis}, merge.out
    befehl = {'pruefbefehl': 'git rev-parse "$BASE" HEAD^2 && ls'}
    pruef = schritt(tmp_path / 'p', 'pruef', kontext(inputs=befehl), cwd=ws)
    assert pruef.rc == 0 and pruef.out.split() == [basis, kopf, 'a', 'b', 'c'], pruef.out


BASISZWEIG = 'stapel/' + 'x' * 150   # longer than the 140 characters of a status


@pytest.mark.parametrize('geloescht,grund', [(True, f'Basiszweig fehlt: {BASISZWEIG}'),
                                             (False, 'Konflikt mit der Basis')])
def test_a_failed_merge_names_its_reason(tmp_path, geloescht, grund):
    """The event of a started run keeps the name of a base branch that was deleted meanwhile."""
    repo, git, commit = repository(tmp_path)
    commit('base\n', 'base')
    git('switch', '-qc', BASISZWEIG)
    commit('moved\n', 'base moved')
    git('switch', '-qc', 'pr', 'main')
    kopf = commit('pr\n', 'pr')
    if geloescht:
        git('branch', '-qD', BASISZWEIG)
    subprocess.run(['git', 'clone', '-q', repo, tmp_path / 'ws'], check=True)
    ctx = kontext(kopf=kopf)
    ctx['github']['event']['pull_request']['base']['ref'] = BASISZWEIG
    merge = schritt(tmp_path / 'm', 'merge', ctx, cwd=tmp_path / 'ws')
    ctx['steps'] = {'merge': {'outcome': 'failure', 'outputs': merge.ausgaben}, 'pruef': {'outcome': 'skipped'}}
    r = schritt(tmp_path / 'u', 'urteil', ctx, pr_github(getestet=kopf))
    assert r.status == [('gate-tests', 'failure', kopf), ('gate', 'failure', kopf)], r.out
    assert r.beschreibung == [grund[:140]] * 2
    assert merge.rc and f'::error::{grund.split()[0]}' in merge.out


def test_commands_get_the_trace_of_the_full_run_and_never_the_token(tmp_path):
    restore, save = SCHRITTE['actions/cache/restore'], SCHRITTE['actions/cache/save']
    pfad = restore['with']['path']
    assert pfad == save['with']['path']
    # actions/cache versions a cache by its path text, archives it relative to the workspace (~ differs between
    # runners) and rejects '.' and '..' segments (run 49817556990 saved nothing).
    assert not {'.', '..', '~'} & set(pfad.split('/')) and not pfad.startswith('/') and '${{' not in pfad
    ctx = kontext()
    assert einsetzen(save['with']['key'], ctx).startswith(einsetzen(restore['with']['restore-keys'], ctx))
    assert SCHRITTE['actions/checkout']['with']['persist-credentials'] is False
    for sid, eingabe in (('pruef', 'pruefbefehl'), ('voll', 'volllauf')):
        r = schritt(tmp_path / sid, sid, kontext(inputs={eingabe: 'echo "$SPUR"; env'}))
        assert r.rc == 0 and r.out.splitlines()[0] == f'{tmp_path / sid}/{pfad}/spur.jsonl'
        assert TOKEN not in r.out, f'{sid}: Token im Befehl sichtbar'


@pytest.mark.parametrize('setup,package_json,ausgaben', [
    ('uv node bun', None, {'uv': 'ja', 'node': '24', 'bun': 'latest'}),
    ('node@26 bun@1.4.5 pnpm@12.26.0', '{"name": "noch-npm"}', {'node': '26', 'bun': '1.4.5', 'pnpm': '12.26.0'}),
    ('pnpm', '{"packageManager": "pnpm@12.26.0"}', {'pnpm': 'package.json'}),   # pnpm/action-setup reads the pin
    ('pnpm', '{"name": "noch-npm"}', {}),                                       # still on npm: no pnpm
    ('rust bun', None, {'rust': 'stable', 'bun': 'latest'}),
    ('rust@1.92', None, {'rust': '1.92'}),
    ('python', None, None),
])
def test_setup_words_become_one_output_per_toolchain(tmp_path, setup, package_json, ausgaben):
    tmp_path.mkdir(exist_ok=True)
    if package_json:
        (tmp_path / 'package.json').write_text(package_json)
    r = schritt(tmp_path, 'werkzeuge', kontext(inputs={'setup': setup}))
    assert (r.ausgaben if r.rc == 0 else None) == ausgaben, r.out
