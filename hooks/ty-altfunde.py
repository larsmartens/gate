# /// script
# requires-python = ">=3.12"
# dependencies = ["pyyaml==6.0.3"]
# ///
"""Zusatz neben dem offiziellen Hook astral-sh/ty-pre-commit: hält die Baseline nur Funde, die es noch gibt?

ty 1.5.0 meldet einen behobenen Altfund nicht. Sein Eintrag bliebe stehen und deckte denselben Fehler, wenn er
wiederkommt. Dieser Hook schreibt die Baseline in eine neue Datei und vergleicht; neue Funde meldet der Hook ty selbst.

Er braucht einen zweiten ty-Lauf, darum läuft er nur im Pflichtcheck (pre-commit run --all-files), nicht vor dem Push
(Einstieg hooks/ty-altfunde; Lars 22.12.2026, agenten-werkzeuge-lp4p3). Version und Argumente liest er vom Hook ty in
.pre-commit-config.yaml, so laufen beide gleich.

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


def offizieller_hook():
    """ty-Version und Argumente des offiziellen Hooks in diesem Repo."""
    config = yaml.safe_load(Path(".pre-commit-config.yaml").read_text(encoding="utf-8"))
    for repo in config["repos"]:
        if repo["repo"].removesuffix(".git").endswith(OFFIZIELL):
            for hook in repo["hooks"]:
                if hook["id"] == "ty":
                    version = re.fullmatch(r"v(\d+\.\d+\.\d+\S*)", repo["rev"])
                    if not version:
                        sys.exit(f"ty-altfunde: rev von {OFFIZIELL} ist kein Versionsstand: {repo['rev']}")
                    return version[1], [str(a) for a in hook.get("args", [])]
    sys.exit(f"ty-altfunde: .pre-commit-config.yaml bindet den Hook ty aus {OFFIZIELL} nicht ein")


def lesen(pfad):
    return {
        datei: Counter(json.dumps(e, sort_keys=True) for e in eintraege)
        for datei, eintraege in json.loads(Path(pfad).read_text(encoding="utf-8"))["files"].items()
    }


def main():
    # Sie zeigt auf die Umgebung dieses Skripts; ein Repo ohne uv-Projekt löste sonst seine Importe daraus auf.
    os.environ.pop("VIRTUAL_ENV", None)
    version, args = offizieller_hook()
    optionen = argparse.ArgumentParser(allow_abbrev=False)
    optionen.add_argument("--directory", default=".")
    datei, konfig = ty_konfig(optionen.parse_known_args(args)[0].directory)
    if not konfig.get("baseline"):
        return 0
    baseline = datei.parent / konfig["baseline"]
    ty = ["uv", "run", "--quiet", *args, "--with", f"ty=={version}", "ty", "check", "--update-baseline"]
    if os.environ.get("TY_GATE") == "baseline":
        return subprocess.run(ty, check=False).returncode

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
        lauf = subprocess.run([*ty, "--baseline", str(frisch)], check=False)
        if lauf.returncode:
            return lauf.returncode
        neu = lesen(frisch)
    weg = {datei: (alt[datei] - neu.get(datei, Counter())).total() for datei in sorted(alt)}
    if not any(weg.values()):
        return 0
    for datei, zahl in weg.items():
        if zahl:
            print(f"  {datei}: {zahl} behoben", file=sys.stderr)
    print(
        "ty: Die Baseline hält Funde, die es nicht mehr gibt. Sie schrumpft mit TY_GATE=baseline pre-commit run"
        f" ty-altfunde --hook-stage pre-push --all-files; die geänderte {baseline} mitcommitten.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
