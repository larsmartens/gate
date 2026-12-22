# gate

Der Pflichtcheck `gate` aller Repos von larsmartens als ein wiederverwendbarer Workflow
(`.github/workflows/pflichtcheck.yml`). Jedes Repo ruft ihn aus `.github/workflows/gate.yml` auf;
`neu/ci/gate-rollout` in agent-harness rendert diesen Aufrufer aus `neu/ci/gate-repos.tsv`.

`setup` nennt die Werkzeuge vor dem Prüfbefehl: uv, node, bun, pnpm, rust, mit Version als node@26, bun@1.4.5, pnpm@12.26.0 oder rust@1.92 (`rust` allein: stable über rustup). `pnpm` ohne Version nimmt die Version aus `packageManager` der package.json und entfällt, wo sie kein pnpm nennt.

Ein Lauf ist ein Job:

| Ereignis | Was passiert |
| --- | --- |
| `pull_request_target` (PR geöffnet oder neuer Kopf) | Status `gate` auf pending, Merge des PR-Kopfs auf seine Basis, Prüfbefehl des Repos (`BASE` = Basis), Ergebnis als Status `gate-tests`, dann das Urteil |
| `pull_request_target` an einem Entwurf, ausgelöst von einem anderen Konto als dem Inhaber | nichts, keine Minute; „Ready for review“ startet den Lauf wie oben |
| Re-run durch ein anderes Konto als den Inhaber | nichts, keine Minute; ein neuer Kopf oder „Ready for review“ prüft neu |
| `issue_comment` eines anderen Kontos als des Inhabers | nichts, keine Minute; sein `LAND` liest erst der nächste PR-Lauf |
| `issue_comment` mit `LAND <sha>` | nur das Urteil, wenn `gate-tests` am aktuellen Kopf grün ist |
| `push` auf den Standardzweig (vom Inhaber) | nur das Urteil über jeden offenen PR mit grünem `gate`: rot, wenn die Basis seit seinem Test ihn berührt |
| `schedule`, `workflow_dispatch` | Volllauf des Repos auf dem Standardzweig (nur wo der Aufrufer einen nennt) |

Urteil: `gate` ist grün, wenn der Prüfbefehl grün ist und der PR keinen Prüfpfad berührt
(`.github/review-paths` als Glob, Liste `hoch` in `.agents/review-stufen.toml` als Regex, beides aus dem
Standardzweig) oder ein Konto mit Schreibrecht den Kopf mit `LAND <Kopf-SHA>` in der ersten Kommentarzeile freigibt.

In jedem Repo sind außerdem Prüfpfad, unabhängig von seinen Listen: Dateien, die ein Agent, ein Editor oder GitHub
schon beim Öffnen oder Pushen ausführt oder befolgt, etwa `.claude/settings.json`, `.gemini/`, `.cursor/`,
`.vscode/`, `.mcp.json` und `.github/`. Maßgeblich ist die Liste `AGENTEN` im Schritt Urteil. Über solche Dateien
verbreitet sich der Wurm AI Hulud. Skills, `AGENTS.md` und `CLAUDE.md` starten nichts von selbst und ändern sich oft;
sie bleiben Sache der Listen des Repos. Grenze: Wer ein Token mit Schreibrecht hat, kann auch `LAND` kommentieren;
das Gate macht eine solche Änderung sichtbar, es beweist nicht, wer sie freigab.

Nach einem Rebase gilt das letzte LAND desselben PRs weiter, wenn Git den freigegebenen Stand
konfliktfrei auf die neue gemeinsame Basis übertragen kann und der gesamte Dateibaum genau dem neuen
Kopf entspricht. Bei unveränderter gemeinsamer Basis darf seit dem letzten LAND ausschließlich
der Inhalt regulärer `.py`-Dateien geändert sein. Für jede davon muss Ruff 0.17.6 den freigegebenen Inhalt
bytegenau in den neuen überführen (isoliert, Zeilenlänge 120, Ziel Python 3.12 wie in agent-harness).
Beide Python-Syntaxbäume müssen bis auf Quellpositionen gleich sein, damit etwa ein geänderter
Docstring ein neues Review erfordert. Der Vergleich liest Git-Objekte ohne Checkout und verwendet
keine Konfiguration aus dem PR.

Bei Konflikten, anderen Änderungen oder fehlendem Nachweis (etwa ohne `uvx` für Ruff) wartet
`gate` auf ein neues LAND. Der Prüfbefehl läuft für jeden neuen Kopf.

Ein grüner Prüfbefehl gilt nur für die Basis, auf der er lief; `gate-tests` nennt sie in seiner Beschreibung. Hat der
Basiszweig seitdem eine Datei des PRs, etwas unter `.github/` oder eine Datei im Wurzelverzeichnis außer Markdown
(Werkzeugkonfiguration) geändert, setzt das Urteil `gate` rot statt grün: „Basis seit dem Test geändert“. Ohne
strenges Ruleset würde GitHub den PR sonst mit dem alten Grün mergen (agent-harness #294 landete 19 s nach #289, der
einen neuen gate-Schritt brachte, und main wurde rot). `gh pr update-branch` prüft neu, das letzte LAND gilt dabei
weiter wie nach einem Rebase. Ein Push auf den Basiszweig beurteilt jeden offenen PR mit grünem `gate` neu, damit
auch eine Änderung, die erst nach dem Urteil landet, das alte Grün nimmt (agent-harness #862, 16.12.). Es bleibt nur
das Fenster zwischen Push und diesem Lauf.

Spur: Prüfbefehl und Volllauf bekommen in `SPUR` den Pfad `.git/testspur/spur.jsonl` im Checkout. Schreibt der
Volllauf dort eine Spur (agent-harness `bin/testspur`: welche Dateien des Repos jede Testdatei geöffnet hat), legt der
Workflow sie im Actions-Cache ab; der PR-Lauf holt die neueste seines Basiszweigs, auf jedem Runner. Fehlt sie, wählt
der Prüfbefehl ohne Spur.

Beide Ereignisse laufen in der Fassung des Standardzweigs, und der Aufrufer nimmt diesen Workflow von `main`:
ein PR kann sein eigenes Urteil nicht ändern. PRs aus Forks bekommen `gate` rot ohne Lauf.

Der `runner` des Aufrufers (bei privaten Repos Lars' Host) gilt nur, wenn Akteur und PR-Autor der Repo-Inhaber
sind; jeder andere Lauf geht auf `ubuntu-latest` und zählt zu den Actions-Minuten. Auf dem Host setzt das der
Jobstart-Hook der jit-Runner durch (agent-harness `agents/tools/ci_jit.py`, `zulassen`): Wer Schreibrecht hat, kann
auf seinem Zweig einen eigenen Workflow mit `runs-on: jit` anlegen, den dieser Workflow nie sieht.

Tests: `uv run --no-project --with pytest --with pyyaml python -m pytest -q test_pflichtcheck.py test_ty_hook.py`.

## Hooks

`.pre-commit-hooks.yaml` stellt gemeinsame pre-commit-Hooks bereit. Ein Repo bindet sie per `rev` (Commit-SHA dieses
Repos) gepinnt ein, statt eine Kopie zu pflegen; pre-commit holt dieses Repo dafür ohne Anmeldung, auch im Prüfbefehl
des gate, der ohne Token läuft.

```yaml
default_install_hook_types: [pre-push]
repos:
  - repo: https://github.com/astral-sh/ty-pre-commit   # der offizielle Hook, seine Version ist die von ty
    rev: v1.5.0
    hooks:
      - id: ty
        args: [--frozen]                 # Argumente von `uv check`, etwa --all-extras; --directory DIR für einen Unterordner
  - repo: https://github.com/larsmartens/gate
    rev: <sha>
    hooks:
      - id: ty-skripte                   # args: [--directory, DIR] wie am Hook ty
      - id: ty-altfunde
      - id: no-mypy-ignore
```

Der offizielle Hook läuft bei jedem Push über das Projekt und prüft gegen die Baseline aus der ty-Konfiguration, auch wenn
der Push nur ein Modul löscht oder nur Doku ändert. Drittpakete löst er nur aus der `pyproject.toml` im geprüften Ordner auf;
liegt sie woanders (`--project`), prüft er nur jenen Ordner und bleibt für den Rest grün. Er lässt aus, ohne es zu melden:

- Skripte ohne Endung, die nicht einzeln in `src.include` stehen,
- Dateien mit PEP-723-Kopf (`# /// script`); `uv check` übergibt ty immer `--exclude-scripts` (astral-sh/ty-pre-commit#54),
- Mitglieder eines uv-Workspace. Dagegen hilft `--all-packages` in `args`.

Die Zusätze schließen das und melden behobene Altfunde:

- `ty-skripte` (`hooks/ty-skripte`): rot, wenn ein Python-Skript ohne Endung (erste Zeile `#!...python` oder
  `#!...uv run ... --script`) in `src.include` der ty-Konfiguration fehlt; ty prüft es nur, wenn es dort einzeln steht. Für den
  übrigen Baum steht dort `"/"`, denn `"."` trifft in ty 1.5.0 nichts und ist ebenfalls rot.
- `ty-altfunde` (`hooks/ty-altfunde.py`): vergleicht im Pflichtcheck (`--all-files`) den vollen Lauf von `ty check` mit der
  Baseline. Rot bei einem neuen Fund, den der Hook `ty` nicht sieht, und bei einem Altfund, den es nicht mehr gibt. Vor dem
  Push prüft er nur die Dateien mit PEP-723-Kopf; ein Workspace-Mitglied ohne `--all-packages` wird erst im Pflichtcheck rot.
  Version und Argumente nimmt er von jedem Hook `ty` im Repo. Die Baseline schreibt
  `TY_GATE=baseline pre-commit run ty-altfunde --hook-stage pre-push --all-files` neu.
- `no-mypy-ignore`: ty 1.5.0 wertet `# type: ignore[code]` nicht aus und meldet es nicht als überflüssig.

Der frühere gemeinsame Hook bleibt, bis das letzte Repo umgestellt ist (agenten-werkzeuge-84bn1.20):

- `ty` (`hooks/ty-gate`): ty über das ganze Projekt gegen die Baseline aus dessen ty-Konfiguration. Rot sind neue
  Funde, Baseline-Einträge zu Funden, die es nicht mehr gibt, ein Syntaxfehler, eine unbekannte Regel und eine kaputte
  Konfiguration. Python-Skripte ohne Endung (erste Zeile `#!...python` oder `#!...uv run ... --script`) prüft er mit. Er läuft auch bei einem Push,
  der nur ein Modul löscht. Vor dem Push überspringt er ty nur, wenn jede geänderte Datei (auch gelöschte, bei einer
  Umbenennung alter und neuer Pfad) reine Doku ist (Markdown, Bilder) oder der Push nichts ändert.
  Die Baseline schreibt `TY_GATE=baseline pre-commit run ty --hook-stage pre-push --all-files` neu.
  Optionen: `--project DIR` (ty-Projekt in einem Unterordner), `--include PFAD` (weiterer Ordner außerhalb davon,
  relativ zum Projekt; ty nimmt dessen Funde nicht in die Baseline auf, jeder ist rot), `--uv-run=ARGS` (Drittpakete aus dem uv-Projekt),
  `--requirements DATEI` (festgeschriebene Pakete in eigener, zwischengespeicherter Umgebung), `--ty-version`
  (Vorgabe im Skript; `projekt` nimmt das ty des uv-Projekts), `--python VER`.
