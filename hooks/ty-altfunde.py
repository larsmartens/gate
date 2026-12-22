# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Zusatz neben dem offiziellen Hook astral-sh/ty-pre-commit: vergleicht den vollen ty-Lauf mit der Baseline.

Rot in zwei Fällen, die der Hook ty nicht meldet:
- Ein neuer Fund in einer Datei, die `uv check` auslässt. Das sind Dateien mit PEP-723-Kopf (`# /// script`; uv übergibt
  ty immer --exclude-scripts, astral-sh/ty-pre-commit#54) und Workspace-Mitglieder ohne --all-packages.
- Ein behobener Altfund. ty 1.5.0 meldet ihn nicht; sein Eintrag bliebe stehen und deckte denselben Fehler, wenn er
  wiederkommt.

Der volle Lauf kostet einen zweiten ty-Lauf und kommt darum nur im Pflichtcheck (pre-commit run --all-files; Lars
22.12.2026, agenten-werkzeuge-lp4p3). Vor dem Push nennt der Einstieg hooks/ty-altfunde die Dateien mit PEP-723-Kopf, und
nur sie werden geprüft. Version und Argumente kommen von jedem Hook ty in .pre-commit-config.yaml, so laufen beide gleich.

Baseline neu schreiben: TY_GATE=baseline pre-commit run ty-altfunde --hook-stage pre-push --all-files
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

import yaml
from ty_konfig import ty_konfig

OFFIZIELL = "astral-sh/ty-pre-commit"


def offizielle_hooks():
    """ty-Version und Argumente jedes offiziellen Hooks ty in diesem Repo; ein Repo kann zwei Ordner prüfen."""
    gefunden = []
    config = yaml.safe_load(Path(".pre-commit-config.yaml").read_text(encoding="utf-8"))
    for repo in config["repos"]:
        if repo["repo"].removesuffix(".git").endswith(OFFIZIELL):
            for hook in repo["hooks"]:
                if hook["id"] == "ty":
                    version = re.fullmatch(r"v(\d+\.\d+\.\d+\S*)", repo["rev"])
                    if not version:
                        sys.exit(f"ty-altfunde: rev von {OFFIZIELL} ist kein Versionsstand: {repo['rev']}")
                    gefunden.append((version[1], [str(a) for a in hook.get("args", [])]))
    return gefunden or sys.exit(f"ty-altfunde: .pre-commit-config.yaml bindet den Hook ty aus {OFFIZIELL} nicht ein")


def lesen(pfad):
    """Je Datei die Einträge einer Baseline in ihrer Reihenfolge."""
    dateien = json.loads(Path(pfad).read_text(encoding="utf-8"))["files"]
    return {datei: [json.dumps(e, sort_keys=True) for e in eintraege] for datei, eintraege in dateien.items()}


def pruefen(version, args, mit_kopf):
    """Ein Projekt: vor dem Push nur die Dateien mit PEP-723-Kopf, sonst der volle Lauf gegen die Baseline."""
    # Sie zeigt auf die Umgebung dieses Skripts; ein Repo ohne uv-Projekt löste sonst seine Importe daraus auf.
    os.environ.pop("VIRTUAL_ENV", None)
    optionen = argparse.ArgumentParser(allow_abbrev=False)
    optionen.add_argument("--directory", default=".")
    datei, konfig = ty_konfig(optionen.parse_known_args(args)[0].directory)
    check = ["uv", "run", "--quiet", *args, "--with", f"ty=={version}", "ty", "check"]
    # --force-exclude hält src.include und src.exclude auch für genannte Dateien ein.
    nur = [*check, "--force-exclude", "--"]
    if mit_kopf:
        im_projekt = [str(Path(d).relative_to(datei.parent)) for d in mit_kopf if Path(d).is_relative_to(datei.parent)]
        return subprocess.call([*nur, *im_projekt]) if im_projekt else 0
    if not konfig.get("baseline"):
        return 0 if os.environ.get("TY_GATE") == "baseline" else subprocess.call(check)
    baseline = datei.parent / konfig["baseline"]
    ty = [*check, "--update-baseline"]
    if os.environ.get("TY_GATE") == "baseline":
        return subprocess.call(ty)

    try:
        alt = lesen(baseline)
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        print(
            f"ty: {baseline} fehlt oder ist keine ty-Baseline. Wiederherstellen mit"
            f" git checkout origin/HEAD -- {baseline}; neu schreiben (TY_GATE=baseline) nur, wenn der Baum keine"
            " neuen Funde hat, sonst nimmt sie sie auf.",
            file=sys.stderr,
        )
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        frisch = Path(tmp) / "ty-baseline.json"
        # Funde im Code enden hier mit 0; ein Syntaxfehler oder eine kaputte Konfiguration nicht.
        if rot := subprocess.call([*ty, "--baseline", str(frisch)]):
            return rot
        neu = lesen(frisch)
    # Ob ein Fund neu und ob er rot ist, entscheidet ty: Es vergleicht die Einträge einer Datei der Reihe nach, und eine
    # Warnung ist nur mit error-on-warning rot. Gezählt bliebe ein verschobener Fund gleicher Art unbemerkt.
    anders = sorted(datei for datei, eintraege in neu.items() if eintraege != alt.get(datei))
    if anders and (rot := subprocess.call([*nur, *anders])):
        return rot
    weg = {datei: (Counter(alt[datei]) - Counter(neu.get(datei, []))).total() for datei in alt}
    weg = {datei: zahl for datei, zahl in weg.items() if zahl}
    if not weg:
        return 0
    for datei, zahl in sorted(weg.items()):
        print(f"  {datei}: {zahl} behoben", file=sys.stderr)
    print(
        "ty: Die Baseline hält Funde, die es nicht mehr gibt. Sie schrumpft mit TY_GATE=baseline pre-commit run"
        f" ty-altfunde --hook-stage pre-push --all-files; die geänderte {baseline} mitcommitten.",
        file=sys.stderr,
    )
    return 1


def main():
    return max([pruefen(version, args, sys.argv[1:]) for version, args in offizielle_hooks()])


if __name__ == "__main__":
    sys.exit(main())
