# ETABS MCP — NTE E.030 (2026) Seismic Verification

Drives an already-open CSI ETABS model through the Peruvian seismic norm
E.030 "Diseño Sismorresistente" (2026 revision, RM 183-2026-VIVIENDA):
build the design spectrum, create the inelastic drift cases, run the analysis,
then check drifts and irregularities and emit a LaTeX report.

Your model must already have its geometry, materials and sections defined —
this server does not create or modify structural elements.

## Files

| Path | Purpose |
|---|---|
| `server.py` | MCP server (stdio); one tool per operation |
| `tools/etabs_connection.py` | COM connection to the running ETABS + run analysis |
| `tools/etabs_tables.py` | Table extraction + per-case result selection |
| `tools/seismic_e030.py` | All E.030 logic: spectrum, drifts, irregularities, report |
| `bridge/` | Local web UI (Qwen in-browser or Claude API) — see [bridge/README.md](bridge/README.md) |
| `.mcp.json` | Claude Desktop MCP config |

## Workflow

Run in this order; every tool does exactly one thing.

1. `connect_etabs` — attach to the running ETABS instance.
2. `check_model_units` — confirm the unit system and the `g` used for scale factors.
3. `create_e030_spectrum` — **all eight parameters must come from you**
   (`Z, U, S, R0, Ia, Ip, Tp, TL`); the server never guesses them. Computes
   `Sa/g = Z·U·C·S/R` with `R = R0·Ia·Ip` (Art. 26) and the 2026 `C` shape of
   Tabla 6 (including the rising branch below `0.2·Tp`), then writes
   `E030_SPECTRUM.csv` for ETABS to import plus a `.png` plot for the report.
   ETABS has no API for defining spectrum functions, so this step is pure
   Python and needs no connection; import the CSV once via
   Define > Functions > Response Spectrum > From File.
4. `create_e030_spectrum_cases` — SISX (U1) / SISY (U2), CQC.
5. `create_e030_drift_cases` — DRIFT_X / DRIFT_Y with scale factor `0.75·R·g`
   (regular) or `0.85·R·g` (irregular) per Art. 50, so their drift results
   **are** the inelastic drifts.
6. `run_analysis` — `Analyze.RunAnalysis` (model must have been saved once).
7. Checks: `get_modal_summary` (Art. 40, ≥90 % mass), `get_story_masses`,
   `check_e030_drifts` (Tabla 14), `check_e030_mass_irregularity` (Tabla 11),
   `check_e030_stiffness_irregularity` (Tabla 11 soft story),
   `check_e030_torsional_irregularity` (Tabla 12).
8. `generate_e030_latex_report` — `.tex` covering every check you ran.

## Norm reference values

`Z` Tabla 1 (Z4 0.45, Z3 0.35, Z2 0.25, Z1 0.10) · `U` Tabla 7 (A 1.5, B 1.3,
C 1.0) · `S`, `Tp`, `TL` Tablas 4–5 by zone + soil profile S0–S4 ·
`R0` Tabla 10 (concrete frames 8, dual 7, walls 6, EMDL 3.5, masonry 3) ·
`Ia`/`Ip` Tablas 11–12 (1.0 when regular).

Drift limits, Tabla 14: concrete 0.007 · steel 0.010 · masonry 0.005 ·
timber 0.010 · EMDL 0.004.

## Running

See [how_to_initialize.md](how_to_initialize.md) — `run.bat` starts the server
and the local web UI in one command. For Claude Desktop, point it at `.mcp.json`.
# ETABs_MCP_peruvian_E030
