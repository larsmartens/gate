"""Die ty-Konfiguration eines Projekts, für hooks/ty-skripte und hooks/ty-altfunde.py."""

import tomllib
from pathlib import Path


def ty_konfig(projekt):
    """Datei und Inhalt der ty-Konfiguration: ty.toml geht [tool.ty] in pyproject.toml vor, wie bei ty."""
    datei = Path(projekt, "ty.toml")
    if not datei.is_file():
        pyproject = datei.with_name("pyproject.toml")
        if pyproject.is_file() and (daten := tomllib.loads(pyproject.read_text("utf-8")).get("tool", {}).get("ty")):
            return pyproject, daten
        return datei, {}
    return datei, tomllib.loads(datei.read_text("utf-8"))
