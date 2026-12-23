"""Der offizielle ty-Hook samt Zusätzen aus diesem Repo, wie ihn ein Repo vor dem Push und im Pflichtcheck trifft."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
PRE_COMMIT = ["uvx", "--quiet", "pre-commit@4.7.0", "run", "--hook-stage", "pre-push"]
OFFIZIELL = "https://github.com/astral-sh/ty-pre-commit"
pytestmark = pytest.mark.skipif(not shutil.which("uvx"), reason="uv fehlt")


def sh(*args, cwd, check=True, env=None):
    r = subprocess.run(args, check=False, cwd=cwd, capture_output=True, text=True, env=env)
    if check and r.returncode:
        raise AssertionError(f"{args} rc={r.returncode}\n{r.stdout}\n{r.stderr}")
    return r


def commit(repo):
    sh("git", "add", "-A", cwd=repo)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "stand", cwd=repo)
    return sh("git", "rev-parse", "HEAD", cwd=repo).stdout.strip()


@pytest.fixture(scope="module")
def hook_repo(tmp_path_factory):
    """Dieser Stand des Hook-Repos als Commit, wie pre-commit ihn per rev holt."""
    ziel = tmp_path_factory.mktemp("hook")
    shutil.copy2(HERE / ".pre-commit-hooks.yaml", ziel)
    shutil.copytree(HERE / "hooks", ziel / "hooks")
    sh("git", "init", "-q", cwd=ziel)
    os.environ["PRE_COMMIT_HOME"] = str(tmp_path_factory.mktemp("pre-commit-home"))
    return ziel, commit(ziel)


def einbinden(repo, hook_repo, ty_args="[]", skripte_args="[]"):
    quelle, rev = hook_repo
    (repo / ".pre-commit-config.yaml").write_text(
        f"repos:\n  - repo: {OFFIZIELL}\n    rev: v1.5.0\n    hooks:\n      - id: ty\n        args: {ty_args}\n"
        f"  - repo: {quelle}\n    rev: {rev}\n    hooks:\n      - id: ty-skripte\n        args: {skripte_args}\n"
        "      - id: ty-altfunde\n      - id: no-mypy-ignore\n"
    )


@pytest.fixture(scope="module")
def vorlage(tmp_path_factory, hook_repo):
    """Ein Repo ohne pyproject.toml, mit einem Altfund und einem eingetragenen Skript ohne Endung."""
    r = tmp_path_factory.mktemp("vorlage") / "repo"
    (r / "bin").mkdir(parents=True)
    (r / ".github").mkdir()
    einbinden(r, hook_repo)
    (r / "ty.toml").write_text('baseline = ".github/ty-baseline.json"\n\n[src]\ninclude = ["/", "bin/werkzeug"]\n')
    (r / "hilfe.py").write_text("def zahl() -> int:\n    return 1\n")
    (r / "haupt.py").write_text("from hilfe import zahl\n\nwert: int = zahl()\n")
    (r / "alt.py").write_text('x: int = "alt"\n')
    (r / "bin" / "werkzeug").write_text("#!/usr/bin/env python3\nprint('ok')\n")
    (r / "bin" / "shell").write_text("#!/bin/sh\necho python\n")
    sh("git", "init", "-q", cwd=r)
    sh("git", "add", "-A", cwd=r)
    baseline(r)
    assert list(json.loads((r / ".github/ty-baseline.json").read_text())["files"]) == ["alt.py"]
    commit(r)
    return r


@pytest.fixture
def repo(tmp_path, vorlage):
    return shutil.copytree(vorlage, tmp_path / "repo")


def gate(repo):
    """Wie im Pflichtcheck (PREPUSH): alle Dateien."""
    if sh("git", "status", "--porcelain", cwd=repo).stdout:
        commit(repo)
    return sh(*PRE_COMMIT, "--all-files", cwd=repo, check=False)


def push(repo):
    """Wie vor dem Push: der Bereich des letzten Commits."""
    if sh("git", "status", "--porcelain", cwd=repo).stdout:
        commit(repo)
    return sh(*PRE_COMMIT, "--from-ref", "HEAD~1", "--to-ref", "HEAD", cwd=repo, check=False)


def baseline(repo):
    """Der dokumentierte Weg, die Baseline neu zu schreiben; ändert er eine eingecheckte, meldet pre-commit das rot."""
    umgebung = {**os.environ, "TY_GATE": "baseline"}
    r = sh(*PRE_COMMIT, "ty-altfunde", "--all-files", cwd=repo, env=umgebung, check=False)
    assert r.returncode == 0 or "files were modified by this hook" in r.stdout, r.stdout + r.stderr


def urteile(lauf):
    """Je Hook, der nicht grün ist, seine id."""
    return [z.split(": ")[1] for z in lauf.stdout.splitlines() if z.startswith("- hook id: ")]


def test_unveraendert_gruen(repo):
    r = gate(repo)
    assert r.returncode == 0, r.stdout + r.stderr


@pytest.mark.parametrize("datei", ["haupt.py", "bin/werkzeug"])
def test_neuer_fund_rot_vor_dem_push_und_im_gate(repo, datei):
    with (repo / datei).open("a") as f:
        f.write('y: int = "neu"\n')
    # Im Pflichtcheck sieht ihn auch der volle Lauf von ty-altfunde.
    for lauf, rot in ((push(repo), ["ty"]), (gate(repo), ["ty", "ty-altfunde"])):
        assert urteile(lauf) == rot, lauf.stdout
        assert f"--> {datei}" in lauf.stdout


def test_mypy_ausnahme_rot(repo):
    (repo / "haupt.py").write_text("from hilfe import zahl\n\nwert: int = zahl()  # type: ignore[assignment]\n")
    r = push(repo)
    assert urteile(r) == ["no-mypy-ignore"], r.stdout
    assert "haupt.py:3:" in r.stdout


def test_geloeschtes_importiertes_modul_rot(repo):
    (repo / "hilfe.py").unlink()
    assert urteile(push(repo)) == ["ty"]


@pytest.mark.parametrize("kopf", ["#!/usr/bin/env python3", "#!/usr/bin/env -S uv run --script"])
def test_nicht_eingetragenes_skript_rot(repo, kopf):
    (repo / "bin/neu").write_text(f"{kopf}\nprint('ok')\n")
    r = push(repo)
    assert urteile(r) == ["ty-skripte"], r.stdout
    assert '"bin/neu",' in r.stdout
    assert "bin/shell" not in r.stdout


def test_ausgenommenes_skript_gruen(repo):
    (repo / "fremd").mkdir()
    (repo / "fremd/neu").write_text("#!/usr/bin/env python3\n")
    with (repo / "ty.toml").open("a") as f:
        f.write('exclude = ["fremd/"]\n')
    r = push(repo)
    assert r.returncode == 0, r.stdout


def test_punkt_als_include_rot(repo):
    """ty 1.5.0 trifft mit "." nichts: ein Fund im übrigen Baum bliebe grün."""
    konfig = repo / "ty.toml"
    konfig.write_text(konfig.read_text().replace('"/"', '"."'))
    (repo / "haupt.py").write_text('y: int = "neu"\n')
    r = push(repo)
    assert urteile(r) == ["ty-skripte"], r.stdout


def test_behobener_altfund_rot_nur_im_gate(repo):
    (repo / "alt.py").write_text("x: int = 1\n")
    vorher = push(repo)
    assert vorher.returncode == 0, vorher.stdout
    r = gate(repo)
    assert urteile(r) == ["ty-altfunde"], r.stdout
    assert "alt.py: 1 behoben" in r.stdout
    baseline(repo)
    danach = gate(repo)
    assert danach.returncode == 0, danach.stdout


@pytest.mark.parametrize("inhalt", ["", "[]", "{}"])
def test_kaputte_baseline_rot_mit_weg_zurueck(repo, inhalt):
    (repo / ".github/ty-baseline.json").write_text(inhalt)
    r = gate(repo)
    assert "ty-altfunde" in urteile(r)
    assert "git checkout origin/HEAD -- .github/ty-baseline.json" in r.stdout


def test_syntaxfehler_und_kaputte_konfiguration_rot(repo):
    (repo / "haupt.py").write_text("def (:\n")
    assert "ty" in urteile(push(repo))
    (repo / "ty.toml").write_text("[src\n")
    assert "ty" in urteile(push(repo))


def test_uv_projekt_im_unterordner(tmp_path, hook_repo):
    """Drittpakete kommen aus dem uv-Projekt, die Altfund-Prüfung nimmt Ordner und Argumente vom Hook ty."""
    r = tmp_path / "repo"
    (r / "app").mkdir(parents=True)
    einbinden(r, hook_repo, "[--directory, app, --frozen, --extra, x]", "[--directory, app]")
    (r / "app/pyproject.toml").write_text(
        '[project]\nname = "app"\nversion = "0"\nrequires-python = ">=3.12"\ndependencies = []\n'
        '[project.optional-dependencies]\nx = ["iniconfig==2.3.0"]\n[tool.uv]\npackage = false\n'
        '[tool.ty]\nbaseline = "ty-baseline.json"\n'
    )
    (r / "app/a.py").write_text('import iniconfig\n\nx: int = iniconfig.IniConfig("a")\n')
    (r / ".gitignore").write_text(".venv\n")
    sh("uv", "lock", "--quiet", cwd=r / "app")
    sh("git", "init", "-q", cwd=r)
    sh("git", "add", "-A", cwd=r)
    baseline(r)
    eintraege = json.loads((r / "app/ty-baseline.json").read_text())["files"]
    assert "unresolved-import" not in json.dumps(eintraege) and list(eintraege) == ["a.py"]
    gruen = gate(r)
    assert gruen.returncode == 0, gruen.stdout
    (r / "app/a.py").write_text("import iniconfig\n\nx = iniconfig.IniConfig\n")
    (r / "app/werkzeug").write_text("#!/usr/bin/env python3\n")
    assert urteile(gate(r)) == ["ty-skripte", "ty-altfunde"]


KOPF = '# /// script\n# requires-python = ">=3.12"\n# ///\n'
FEHLER = 'y: int = "neu"\n'


def test_skript_mit_abhaengigkeitskopf_rot_vor_dem_push_und_im_gate(repo):
    """uv check lässt Dateien mit PEP-723-Kopf aus (--exclude-scripts), mit und ohne Endung."""
    (repo / "kopf.py").write_text(KOPF + FEHLER)
    (repo / "bin/werkzeug").write_text("#!/usr/bin/env -S uv run --script\n" + KOPF + FEHLER)
    for lauf in (push(repo), gate(repo)):
        assert urteile(lauf) == ["ty-altfunde"], lauf.stdout
        assert "--> kopf.py" in lauf.stdout and "--> bin/werkzeug" in lauf.stdout


def test_skript_mit_abhaengigkeitskopf_ohne_fund_oder_ausgenommen_gruen(repo):
    (repo / "kopf.py").write_text(KOPF + "y: int = 1\n")
    (repo / "fremd").mkdir()
    (repo / "fremd/kopf.py").write_text(KOPF + FEHLER)
    with (repo / "ty.toml").open("a") as f:
        f.write('exclude = ["fremd/"]\n')
    for lauf in (push(repo), gate(repo)):
        assert lauf.returncode == 0, lauf.stdout


def test_skript_ausserhalb_von_include_gruen(repo):
    konfig = repo / "ty.toml"
    konfig.write_text(konfig.read_text().replace('"/", "bin/werkzeug"', '"alt.py", "bin/werkzeug"'))
    (repo / "kopf.py").write_text(KOPF + FEHLER)
    for lauf in (push(repo), gate(repo)):
        assert lauf.returncode == 0, lauf.stdout


def test_skript_mit_abhaengigkeitskopf_als_altfund_gruen(repo):
    (repo / "kopf.py").write_text(KOPF + FEHLER)
    sh("git", "add", "-A", cwd=repo)
    baseline(repo)
    for lauf in (push(repo), gate(repo)):
        assert lauf.returncode == 0, lauf.stdout


def test_verschobener_fund_gleicher_art_rot(repo):
    """Ein Altfund geht, ein gleicher kommt an anderer Stelle: gleich viele Einträge, für ty trotzdem ein neuer Fund."""
    anderer = "zahl: str = 1\n"
    (repo / "kopf.py").write_text(KOPF + FEHLER + anderer)
    sh("git", "add", "-A", cwd=repo)
    baseline(repo)
    commit(repo)
    (repo / "kopf.py").write_text(KOPF + anderer + FEHLER)
    for lauf in (push(repo), gate(repo)):
        assert urteile(lauf) == ["ty-altfunde"], lauf.stdout
        assert "--> kopf.py" in lauf.stdout


def test_skript_mit_abhaengigkeitskopf_rot_ohne_baseline(repo):
    konfig = repo / "ty.toml"
    konfig.write_text(konfig.read_text().replace('baseline = ".github/ty-baseline.json"\n', ""))
    (repo / ".github/ty-baseline.json").unlink()
    (repo / "alt.py").write_text("x: int = 1\n")
    assert gate(repo).returncode == 0
    (repo / "kopf.py").write_text(KOPF + FEHLER)
    for lauf in (push(repo), gate(repo)):
        assert urteile(lauf) == ["ty-altfunde"], lauf.stdout


def test_skript_mit_abhaengigkeitskopf_rot_aus_git_worktree(repo, tmp_path):
    """Beim Push aus einer git-worktree-Kopie setzt git für den Hook GIT_DIR ohne GIT_WORK_TREE."""
    kopie = tmp_path / "kopie"
    sh("git", "worktree", "add", "-q", "-b", "zweig", str(kopie), cwd=repo)
    (kopie / "kopf.py").write_text(KOPF + FEHLER)
    commit(kopie)
    umgebung = {**os.environ, "GIT_DIR": sh("git", "rev-parse", "--absolute-git-dir", cwd=kopie).stdout.strip()}
    r = sh(*PRE_COMMIT, "--from-ref", "HEAD~1", "--to-ref", "HEAD", cwd=kopie, env=umgebung, check=False)
    assert urteile(r) == ["ty-altfunde"] and "--> kopf.py" in r.stdout, r.stdout + r.stderr


@pytest.mark.parametrize("args, rot", [("[--frozen]", ["ty-altfunde"]), ("[--frozen, --all-packages]", ["ty"])])
def test_workspace_mitglied_rot_im_gate(tmp_path, hook_repo, args, rot):
    """uv check prüft Workspace-Mitglieder nur mit --all-packages; fehlt es, meldet der volle Lauf den Fund."""
    r = tmp_path / "repo"
    (r / "teil").mkdir(parents=True)
    einbinden(r, hook_repo, args)
    projekt = '[project]\nname = "{}"\nversion = "0"\nrequires-python = ">=3.12"\n[tool.uv]\npackage = false\n'
    (r / "pyproject.toml").write_text(
        projekt.format("wurzel") + '[tool.uv.workspace]\nmembers = ["teil"]\n[tool.ty.src]\ninclude = ["/"]\n'
    )
    (r / "teil/pyproject.toml").write_text(projekt.format("teil"))
    (r / "teil/a.py").write_text("y: int = 1\n")
    (r / ".gitignore").write_text(".venv\n")
    sh("uv", "lock", "--quiet", cwd=r)
    sh("git", "init", "-q", cwd=r)
    gruen = gate(r)
    assert gruen.returncode == 0, gruen.stdout
    (r / "teil/a.py").write_text(FEHLER)
    lauf = gate(r)
    assert "teil/a.py:1:" in lauf.stdout, lauf.stdout
    assert set(rot) <= set(urteile(lauf)), lauf.stdout


def test_zweiter_ty_hook_zaehlt_mit(tmp_path, hook_repo):
    """Ein Repo kann zwei Ordner mit je einem Hook ty prüfen; beide bekommen den vollen Lauf."""
    r = tmp_path / "repo"
    for ordner in ("a", "b"):
        (r / ordner).mkdir(parents=True)
        (r / ordner / "ty.toml").write_text('[src]\ninclude = ["/"]\n')
        (r / ordner / "m.py").write_text(KOPF + "y: int = 1\n")
    einbinden(r, hook_repo, "[--directory, a]\n      - id: ty\n        args: [--directory, b]", "[--directory, a]")
    sh("git", "init", "-q", cwd=r)
    commit(r)
    assert gate(r).returncode == 0
    (r / "b/m.py").write_text(KOPF + FEHLER)
    for lauf in (push(r), gate(r)):
        assert urteile(lauf) == ["ty-altfunde"], lauf.stdout
