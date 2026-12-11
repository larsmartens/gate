# gate

Der Pflichtcheck `gate` aller Repos von larsmartens als ein wiederverwendbarer Workflow
(`.github/workflows/pflichtcheck.yml`). Jedes Repo ruft ihn aus `.github/workflows/gate.yml` auf;
`neu/ci/gate-rollout` in agent-harness rendert diesen Aufrufer aus `neu/ci/gate-repos.tsv`.

`setup` nennt die Werkzeuge vor dem Prüfbefehl: uv, node, bun, pnpm, mit Version als node@26, bun@1.4.5 oder pnpm@12.26.0. `pnpm` ohne Version nimmt die Version aus `packageManager` der package.json und entfällt, wo sie kein pnpm nennt.

Ein Lauf ist ein Job:

| Ereignis | Was passiert |
| --- | --- |
| `pull_request_target` (PR geöffnet oder neuer Kopf) | Status `gate` auf pending, Merge des PR-Kopfs auf seine Basis, Prüfbefehl des Repos (`BASE` = Basis), Ergebnis als Status `gate-tests`, dann das Urteil |
| `issue_comment` mit `LAND <sha>` | nur das Urteil, wenn `gate-tests` am aktuellen Kopf grün ist |
| `schedule`, `workflow_dispatch` | Volllauf des Repos auf dem Standardzweig (nur wo der Aufrufer einen nennt) |

Urteil: `gate` ist grün, wenn der Prüfbefehl grün ist und der PR keinen Prüfpfad berührt
(`.github/review-paths` als Glob, Liste `hoch` in `.agents/review-stufen.toml` als Regex, beides aus dem
Standardzweig) oder ein Kommentar eines Kontos mit Schreibrecht mit `LAND <Kopf-SHA>` beginnt.

Beide Ereignisse laufen in der Fassung des Standardzweigs, und der Aufrufer nimmt diesen Workflow von `main`:
ein PR kann sein eigenes Urteil nicht ändern. PRs aus Forks bekommen `gate` rot ohne Lauf.

Tests: `uv run --no-project --with pytest --with pyyaml python -m pytest -q test_pflichtcheck.py`.
