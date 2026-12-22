"""Der gemeinsame ty-Hook, wie ihn ein Repo trifft: pre-commit führt ihn aus diesem Repo vor dem Push und im gate aus.

Jeder Fall baut ein kleines Repo mit ty-Baseline und ruft pre-commit wie der globale pre-push-Hook (Bereich des Pushs)
oder wie das gate (PREPUSH: --all-files) auf.
"""

import json
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
PRE_COMMIT = ["uvx", "--quiet", "pre-commit@4.7.0"]
pytestmark = pytest.mark.skipif(not shutil.which("uvx"), reason="uv fehlt")


def sh(*args, cwd, check=True, env=None):
    r = subprocess.run(args, check=False, cwd=cwd, capture_output=True, text=True, env=env)
    if check and r.returncode:
        raise AssertionError(f"{args} rc={r.returncode}\n{r.stdout}\n{r.stderr}")
    return r


def commit(repo, nachricht):
    sh("git", "add", "-A", cwd=repo)
    sh(
        "git",
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-qm",
        nachricht,
        cwd=repo,
    )
    return sh("git", "rev-parse", "HEAD", cwd=repo).stdout.strip()


@pytest.fixture(scope="module")
def hook_repo(tmp_path_factory):
    """Dieser Stand des Hook-Repos als Commit, wie pre-commit ihn per rev holt."""
    ziel = tmp_path_factory.mktemp("hook")
    for name in (".pre-commit-hooks.yaml", "hooks/ty-push", "hooks/ty-gate", "hooks/no-mypy-ignore"):
        (ziel / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(HERE / name, ziel / name)
    sh("git", "init", "-q", cwd=ziel)
    # ein pre-commit-Cache für alle Fälle: er holt den Hook einmal, wie auf einem Rechner mit warmem Cache
    os.environ["PRE_COMMIT_HOME"] = str(tmp_path_factory.mktemp("pre-commit-home"))
    return ziel, commit(ziel, "hook")


@pytest.fixture
def repo(tmp_path, hook_repo):
    """Ein Repo mit einem Altfund in der Baseline, einem importierten Modul und einem Skript ohne Endung."""
    quelle, rev = hook_repo
    r = tmp_path / "repo"
    r.mkdir()
    (r / ".pre-commit-config.yaml").write_text(
        f"default_install_hook_types: [pre-push]\nrepos:\n  - repo: {quelle}\n    rev: {rev}\n"
        "    hooks:\n      - id: ty\n      - id: no-mypy-ignore\n"
    )
    (r / "ty.toml").write_text('baseline = ".github/ty-baseline.json"\n\n[rules]\nunused-ignore-comment = "error"\n')
    (r / "hilfe.py").write_text("def zahl() -> int:\n    return 1\n")
    (r / "haupt.py").write_text("from hilfe import zahl\n\nwert: int = zahl()\n")
    (r / "alt.py").write_text('x: int = "alt"\n')
    (r / "bin").mkdir()
    (r / "bin" / "werkzeug").write_text("#!/usr/bin/env python3\nprint('ok')\n")
    (r / "README.md").write_text("Text\n")
    sh("git", "init", "-q", cwd=r)
    sh(sys.executable, str(quelle / "hooks/ty-gate"), "--baseline", cwd=r)
    assert "alt.py" in json.loads((r / ".github/ty-baseline.json").read_text())["files"]
    commit(r, "start")
    return r


def push(repo, von="HEAD~1"):
    """Der Hook wie vor dem Push: pre-commit mit dem Bereich vom letzten Push bis HEAD."""
    von = sh("git", "rev-parse", von, cwd=repo).stdout.strip()
    return sh(
        *PRE_COMMIT,
        "run",
        "--verbose",
        "--hook-stage",
        "pre-push",
        "--from-ref",
        von,
        "--to-ref",
        "HEAD",
        cwd=repo,
        check=False,
    )


def gate(repo):
    """Der Hook wie im gate: PREPUSH über alle Dateien."""
    return sh(
        *PRE_COMMIT,
        "run",
        "--hook-stage",
        "pre-push",
        "--all-files",
        cwd=repo,
        check=False,
    )


def test_unveraendert_gruen(repo):
    r = gate(repo)
    assert r.returncode == 0, r.stdout + r.stderr


UEBERSPRUNGEN = "ty: der Push ändert nur Doku"


def test_push_nur_mit_markdown_ueberspringt_ty(repo):
    (repo / "README.md").write_text("Anderer Text\n")
    (repo / "docs").mkdir()
    (repo / "docs" / "neu.MD").write_text("Neu\n")
    commit(repo, "nur Text")
    r = push(repo)
    assert r.returncode == 0, r.stdout + r.stderr
    assert UEBERSPRUNGEN in r.stdout


def test_push_nur_mit_bildern_und_geloeschter_doku_ueberspringt_ty(repo):
    for name in (
        "bild.png",
        "foto.jpg",
        "foto.jpeg",
        "anim.gif",
        "grafik.svg",
        "bild.webp",
    ):
        (repo / name).write_bytes(b"\x89")
    (repo / "README.md").unlink()
    commit(repo, "Bilder, README weg")
    r = push(repo)
    assert r.returncode == 0, r.stdout + r.stderr
    assert UEBERSPRUNGEN in r.stdout


def test_leerer_push_ueberspringt_ty(repo):
    sh(
        "git",
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "leer",
        cwd=repo,
    )
    r = push(repo)
    assert r.returncode == 0, r.stdout + r.stderr
    assert UEBERSPRUNGEN in r.stdout


def test_commit_plus_revert_ueberspringt_ty(repo):
    """Ein Commit samt Revert im selben Push ändert am Ende keine Datei (Abnahme aus agent-harness#1267)."""
    vorher = (repo / "haupt.py").read_text()
    (repo / "haupt.py").write_text("from hilfe import zahl\n\nwert: str = zahl()\n")
    commit(repo, "Fund")
    (repo / "haupt.py").write_text(vorher)
    commit(repo, "Revert")
    r = push(repo, von="HEAD~2")
    assert r.returncode == 0, r.stdout + r.stderr
    assert UEBERSPRUNGEN in r.stdout
    # der Commit allein ist rot, nur der ganze Bereich ist leer
    sh("git", "checkout", "-q", "HEAD~1", cwd=repo)
    assert push(repo).returncode == 1


def test_geloeschtes_skript_ohne_endung_mit_altfund_rot(repo):
    """Der Push löscht nur ein Skript ohne Endung, das die Baseline nennt: ihr Eintrag verwaist
    (Review von agent-harness#1267)."""
    (repo / "bin" / "werkzeug").write_text("#!/usr/bin/env python3\nzahl: int = 'eins'\n")
    sh(
        *PRE_COMMIT,
        "run",
        "ty",
        "--hook-stage",
        "pre-push",
        "--all-files",
        cwd=repo,
        check=False,
        env={**os.environ, "TY_GATE": "baseline"},
    )
    assert "bin/werkzeug" in json.loads((repo / ".github/ty-baseline.json").read_text())["files"]
    commit(repo, "Altfund im Skript")
    (repo / "bin" / "werkzeug").unlink()
    commit(repo, "Skript weg")
    for r in (push(repo), gate(repo)):
        assert r.returncode == 1, r.stdout + r.stderr
        assert "bin/werkzeug: 1 behoben" in r.stdout, r.stdout


@pytest.mark.parametrize("inhalt", ["", "{", "[]", "{}"], ids=["leer", "abgeschnitten", "liste", "ohne-files"])
def test_kaputte_baseline_rot_mit_erklaerung(repo, inhalt):
    """Eine unlesbare Baseline ist rot und nennt Datei und Weg zurück, statt mit einem Traceback zu enden
    (Review von agent-harness#1264)."""
    (repo / ".github/ty-baseline.json").write_text(inhalt)
    commit(repo, "Baseline kaputt")
    r = push(repo)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "fehlt oder ist keine ty-Baseline" in r.stdout, r.stdout
    assert "Traceback" not in r.stdout + r.stderr


def test_nur_gitignore_mit_wirkung_auf_ty_rot(repo):
    """ty liest .gitignore: eine ignorierte Datei mit Altfund fällt aus der Prüfung, ihr Baseline-Eintrag verwaist,
    obwohl der Push keine Python-Datei ändert (Gegenprobe der Ursachensuche in agent-harness#1267)."""
    (repo / ".gitignore").write_text("/alt.py\n")
    commit(repo, "ignoriert alt.py")
    for r in (push(repo), gate(repo)):
        assert r.returncode == 1, r.stdout + r.stderr
        assert "alt.py: 1 behoben" in r.stdout, r.stdout


def test_python_skript_am_selben_pfad_zu_shell_rot(repo):
    """Ein Skript ohne Endung mit Altfund wird am selben Pfad zu Shell: ty prüft es nicht mehr, der Eintrag verwaist
    (Gegenprobe der Ursachensuche in agent-harness#1267)."""
    (repo / "bin" / "werkzeug").write_text("#!/usr/bin/env python3\nzahl: int = 'eins'\n")
    sh(
        *PRE_COMMIT,
        "run",
        "ty",
        "--hook-stage",
        "pre-push",
        "--all-files",
        cwd=repo,
        check=False,
        env={**os.environ, "TY_GATE": "baseline"},
    )
    assert "bin/werkzeug" in json.loads((repo / ".github/ty-baseline.json").read_text())["files"]
    commit(repo, "Altfund im Skript")
    (repo / "bin" / "werkzeug").write_text("#!/bin/sh\necho ok\n")
    commit(repo, "Skript wird Shell")
    for r in (push(repo), gate(repo)):
        assert r.returncode == 1, r.stdout + r.stderr
        assert "bin/werkzeug: 1 behoben" in r.stdout, r.stdout


def test_python_datei_zu_doku_umbenannt_rot(repo):
    """Der alte Pfad einer Umbenennung zählt: alt.py wird zu alt.md, sein Baseline-Eintrag verwaist."""
    sh("git", "mv", "alt.py", "alt.md", cwd=repo)
    commit(repo, "alt.py wird Doku")
    r = push(repo)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "alt.py: 1 behoben" in r.stdout, r.stdout


def test_doku_und_python_im_selben_push_rot(repo):
    (repo / "README.md").write_text("Anderer Text\n")
    (repo / "haupt.py").write_text("from hilfe import zahl\n\nwert: str = zahl()\n")
    commit(repo, "Text und Fund")
    r = push(repo)
    assert r.returncode == 1 and "invalid-assignment" in r.stdout, r.stdout


def test_push_der_nur_ein_importiertes_modul_loescht_rot(repo):
    (repo / "hilfe.py").unlink()
    commit(repo, "löscht hilfe.py")
    r = push(repo)
    assert r.returncode == 1, r.stdout
    assert "import-not-found" in r.stdout, r.stdout


def test_neuer_fund_rot_vor_dem_push_und_im_gate(repo):
    (repo / "haupt.py").write_text("from hilfe import zahl\n\nwert: str = zahl()\n")
    commit(repo, "neuer Fund")
    for r in (push(repo), gate(repo)):
        assert r.returncode == 1
        assert "invalid-assignment" in r.stdout


def test_behobener_altfund_ohne_geschrumpfte_baseline_rot(repo):
    (repo / "alt.py").write_text('x: str = "alt"\n')
    commit(repo, "behebt den Altfund")
    r = gate(repo)
    assert r.returncode == 1
    assert "Funde, die es nicht mehr gibt" in r.stdout and "alt.py: 1 behoben" in r.stdout
    # die geschrumpfte Baseline mitcommittet ist grün
    sh(
        *PRE_COMMIT,
        "run",
        "ty",
        "--hook-stage",
        "pre-push",
        "--all-files",
        cwd=repo,
        check=False,
        env={**os.environ, "TY_GATE": "baseline"},
    )
    assert "alt.py" not in json.loads((repo / ".github/ty-baseline.json").read_text())["files"]
    commit(repo, "Baseline geschrumpft")
    assert gate(repo).returncode == 0


def test_syntaxfehler_rot(repo):
    (repo / "haupt.py").write_text("def kaputt(:\n")
    commit(repo, "Syntaxfehler")
    r = push(repo)
    assert r.returncode == 1
    assert "invalid-syntax" in r.stdout


def test_kaputte_ty_toml_rot(repo):
    (repo / "ty.toml").write_text('baseline = ".github/ty-baseline.json"\n[rules\n')
    commit(repo, "kaputte ty.toml")
    r = push(repo)
    assert r.returncode == 1 and "exit code: 2" in r.stdout, r.stdout + r.stderr


def test_unbekannte_regel_rot(repo):
    (repo / "ty.toml").write_text('baseline = ".github/ty-baseline.json"\n[rules]\ngibt-es-nicht = "error"\n')
    commit(repo, "unbekannte Regel")
    assert push(repo).returncode != 0


def test_fund_in_skript_ohne_endung_rot(repo):
    (repo / "bin" / "werkzeug").write_text("#!/usr/bin/env python3\nzahl: int = 'eins'\n")
    commit(repo, "Fund im Skript")
    r = push(repo)
    assert r.returncode == 1
    assert "bin/werkzeug" in r.stdout


def test_fund_in_uv_skript_ohne_endung_rot(repo):
    """Ein PEP-723-Skript, das `uv run --script` startet, nennt python nicht in seiner ersten Zeile."""
    (repo / "bin" / "uv-werkzeug").write_text("#!/usr/bin/env -S uv run --script\nzahl: int = 'eins'\n")
    commit(repo, "Fund im uv-Skript")
    r = push(repo)
    assert r.returncode == 1
    assert "bin/uv-werkzeug" in r.stdout


def test_echter_push_aus_verknuepfter_arbeitskopie_projekt_im_unterordner(repo, tmp_path):
    """git push aus einer Arbeitskopie von git worktree: git setzt für den Hook GIT_DIR ohne GIT_WORK_TREE. Das Skript
    ohne Endung im Projekt-Unterordner wird trotzdem geprüft (gt#5505)."""
    app = repo / "app"
    (app / "tools").mkdir(parents=True)
    (app / "ty.toml").write_text('baseline = "ty-baseline.json"\n')
    (app / "modul.py").write_text('x: int = "alt"\n')
    (app / "tools" / "werkzeug").write_text("#!/usr/bin/env python3\nprint('ok')\n")
    config = (
        (repo / ".pre-commit-config.yaml")
        .read_text()
        .replace("- id: ty\n", "- id: ty\n        args: [--project, app]\n")
    )
    (repo / ".pre-commit-config.yaml").write_text(config)
    sh("git", "add", "-A", cwd=repo)
    sh(
        *PRE_COMMIT,
        "run",
        "ty",
        "--hook-stage",
        "pre-push",
        "--all-files",
        cwd=repo,
        check=False,
        env={**os.environ, "TY_GATE": "baseline"},
    )
    commit(repo, "Projekt im Unterordner")
    # nur der von pre-commit installierte Hook, nicht ein globaler core.hooksPath dieses Rechners
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    entfernt = tmp_path / "entfernt.git"
    sh("git", "init", "-q", "--bare", str(entfernt), cwd=tmp_path)
    sh("git", "remote", "add", "origin", str(entfernt), cwd=repo)
    sh("git", "push", "-q", "origin", "HEAD:refs/heads/main", cwd=repo, env=env)
    sh(*PRE_COMMIT, "install", "-t", "pre-push", cwd=repo, env=env)
    kopie = tmp_path / "kopie"
    sh("git", "worktree", "add", "-q", "-b", "zweig", str(kopie), cwd=repo)
    (kopie / "app" / "tools" / "werkzeug").write_text("#!/usr/bin/env python3\nzahl: int = 'eins'\n")
    sh("git", "add", "app/tools/werkzeug", cwd=kopie)
    sh(
        "git",
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit",
        "-qm",
        "Fund im Skript",
        cwd=kopie,
    )
    r = sh("git", "push", "origin", "zweig", cwd=kopie, check=False, env=env)
    assert r.returncode != 0, r.stdout + r.stderr
    assert "tools/werkzeug" in r.stdout + r.stderr


def test_ueberfluessige_ausnahme_rot(repo):
    (repo / "hilfe.py").write_text("def zahl() -> int:\n    return 1  # ty: ignore[invalid-return-type]\n")
    commit(repo, "überflüssige Ausnahme")
    r = push(repo)
    assert r.returncode == 1
    assert "unused-ignore-comment" in r.stdout


def test_fehlende_baseline_rot(repo):
    (repo / ".github/ty-baseline.json").unlink()
    commit(repo, "Baseline weg")
    r = push(repo)
    assert r.returncode == 1
    assert "fehlt oder ist keine ty-Baseline" in r.stdout


def test_mypy_ausnahme_rot(repo):
    (repo / "haupt.py").write_text("from hilfe import zahl\n\nwert: int = zahl()  # type: ignore[assignment]\n")
    commit(repo, "mypy-Ausnahme")
    r = push(repo)
    assert r.returncode == 1
    assert "haupt.py:3:" in r.stdout, r.stdout


def test_requirements_umgebung_loest_drittpakete_auf(repo, tmp_path):
    """--requirements: ty sieht die festgeschriebenen Pakete, ohne sie ist der Import rot."""
    (repo / "netz.py").write_text('import inflection\n\nprint(inflection.camelize("a_b"))\n')
    commit(repo, "Drittpaket")
    assert gate(repo).returncode == 1
    (repo / "ty-requirements.txt").write_text("inflection==0.5.1\n")
    config = (
        (repo / ".pre-commit-config.yaml")
        .read_text()
        .replace(
            "- id: ty\n",
            "- id: ty\n        args: [--requirements, ty-requirements.txt]\n",
        )
    )
    (repo / ".pre-commit-config.yaml").write_text(config)
    commit(repo, "festgeschrieben")
    env = {**os.environ, "XDG_CACHE_HOME": str(tmp_path / "cache")}
    r = sh(
        *PRE_COMMIT,
        "run",
        "--hook-stage",
        "pre-push",
        "--all-files",
        cwd=repo,
        check=False,
        env=env,
    )
    assert r.returncode == 0, r.stdout + r.stderr


def test_uv_projekt_im_unterordner(repo):
    """--project und --uv-run: ty läuft im uv-Projekt eines Unterordners mit dessen Konfiguration und Baseline."""
    app = repo / "app"
    app.mkdir()
    (app / "pyproject.toml").write_text(
        '[project]\nname = "app"\nversion = "0"\nrequires-python = ">=3.12"\ndependencies = []\n\n'
        '[tool.ty]\nbaseline = "ty-baseline.json"\n'
    )
    (app / "modul.py").write_text('x: int = "alt"\n')
    sh("uv", "lock", "-q", cwd=app)
    config = (
        (repo / ".pre-commit-config.yaml")
        .read_text()
        .replace(
            "- id: ty\n",
            "- id: ty\n        args: [--project, app, '--uv-run=--frozen']\n",
        )
    )
    (repo / ".pre-commit-config.yaml").write_text(config)
    sh("git", "add", "-A", cwd=repo)  # pre-commit verlangt eine gestagte Konfiguration
    r = sh(
        *PRE_COMMIT,
        "run",
        "ty",
        "--hook-stage",
        "pre-push",
        "--all-files",
        cwd=repo,
        check=False,
        env={**os.environ, "TY_GATE": "baseline"},
    )
    assert (app / "ty-baseline.json").exists(), r.stdout
    assert "modul.py" in json.loads((app / "ty-baseline.json").read_text())["files"]
    commit(repo, "uv-Projekt")
    assert gate(repo).returncode == 0
    (app / "modul.py").write_text('x: int = "alt"\ny: str = 1\n')
    commit(repo, "neuer Fund")
    r = push(repo)
    assert r.returncode == 1 and "modul.py:2" in r.stdout, r.stdout


def test_ordner_ausserhalb_des_projekts(repo):
    """--include: ein Ordner neben dem ty-Projekt wird mitgeprüft. ty nimmt Funde außerhalb des Projektordners nicht in
    die Baseline auf, ein solcher Fund bleibt also immer rot; ein Push ohne Python überspringt weiter."""
    app = repo / "apps" / "api"
    app.mkdir(parents=True)
    (app / "pyproject.toml").write_text('[tool.ty]\nbaseline = "../../.github/api-baseline.json"\n')
    (app / "m.py").write_text('x: int = "alt"\n')
    (repo / "scripts").mkdir()
    (repo / "scripts" / "werkzeug.py").write_text("from pathlib import Path\n\nprint(Path.cwd())\n")
    config = (
        (repo / ".pre-commit-config.yaml")
        .read_text()
        .replace(
            "- id: ty\n",
            "- id: ty\n        args: [--project, apps/api, --include, ../../scripts]\n",
        )
    )
    (repo / ".pre-commit-config.yaml").write_text(config)
    sh("git", "add", "-A", cwd=repo)
    sh(
        *PRE_COMMIT,
        "run",
        "ty",
        "--hook-stage",
        "pre-push",
        "--all-files",
        cwd=repo,
        check=False,
        env={**os.environ, "TY_GATE": "baseline"},
    )
    assert "m.py" in json.loads((repo / ".github/api-baseline.json").read_text())["files"]
    commit(repo, "Projekt mit scripts")
    assert gate(repo).returncode == 0
    (repo / "scripts" / "werkzeug.py").write_text("z: str = 1\n")
    commit(repo, "neuer Fund in scripts")
    r = push(repo)
    assert r.returncode == 1 and "scripts/werkzeug.py" in r.stdout, r.stdout
    assert gate(repo).returncode == 1


def test_start_ohne_baseline_laedt_keine_schweren_module():
    # Ein Push mit Python-Änderung zahlt den Start von ty-gate; argparse, tomllib, pathlib, tempfile, json, hashlib und
    # shutil kosteten dort zusammen rund 0,07 s (agenten-werkzeuge-84bn1.21). Sie lädt erst der Weg, der sie braucht.
    pruefung = (
        "import sys; p = sys.argv[1]; exec(compile(open(p).read(), p, 'exec'), {'__name__': 'geladen'});"
        "print(*sorted({'argparse', 'tomllib', 'pathlib', 'tempfile', 'json', 'hashlib', 'shutil'} & set(sys.modules)))"
    )
    lauf = subprocess.run(
        [sys.executable, "-I", "-c", pruefung, str(HERE / "hooks/ty-gate")], capture_output=True, text=True, check=True
    )
    assert lauf.stdout.strip() == ""


@pytest.mark.parametrize(
    "argv",
    [
        ["--uv-run=--no-sync", "--ty-version", "projekt"],
        ["--requirements", "requirements-test.txt", "--python", "3.14"],
        ["--project", "app", "--include", "../x", "--include=../y", "--baseline", "a.py", "b"],
        [],
    ],
)
def test_eigener_parser_wie_argparse(argv):
    g = runpy.run_path(str(HERE / "hooks/ty-gate"), run_name="geladen")
    assert vars(g["argumente"](argv)) == vars(g["parser"]().parse_args(argv))


@pytest.mark.parametrize("argv", [["--proj", "x"], ["--uv-run"], ["--uv-run=x", "--requirements", "r"], ["-h"], ["--"]])
def test_unbekannter_aufruf_geht_an_argparse(argv):
    g = runpy.run_path(str(HERE / "hooks/ty-gate"), run_name="geladen")
    assert g["argumente"](argv) is None
