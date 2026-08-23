"""Claude-compatible MCP server for ETABS - NTE E.030 (2026) seismic verification.

The server exposes ONLY the Peruvian E.030 response-spectrum workflow:
connect -> check units -> spectrum -> load cases -> drift cases -> run ->
modal/mass/drift/irregularity checks -> LaTeX report.
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from tools import seismic_e030 as e030


mcp = FastMCP(
    name="ETABS MCP - E.030",
    instructions=(
        "Seismic verification of the open ETABS model per Peru NTE E.030 (2026). "
        "ETABS is expected to be already running with the model open; every tool "
        "attaches to it automatically, so there is no connect step. "
        "Workflow: check_model_units -> create_e030_spectrum (all seismic "
        "parameters MUST come from the user - never invent Z, U, S, R0, Ia, Ip, "
        "Tp or TL) -> create_e030_spectrum_cases -> create_e030_drift_cases -> "
        "run_analysis -> checks -> generate_e030_latex_report."
    ),
)


@mcp.tool()
def ping() -> str:
    """Confirm the server is reachable from Claude."""
    return "ETABS MCP server (E.030) is running."


@mcp.tool()
def run_e030_verification(
    Z: float,
    U: float,
    S: float,
    R0: float,
    Ia: float,
    Ip: float,
    Tp: float,
    TL: float,
    regular: bool = True,
    material: str = "concrete",
    project_name: str = "Proyecto",
    run_analysis_first: bool = False,
    drift_case_x: str = "DRIFT_X",
    drift_case_y: str = "DRIFT_Y",
    spectrum_case_x: str = "SISX",
    spectrum_case_y: str = "SISY",
) -> str:
    """DO EVERYTHING IN ONE CALL - prefer this over the individual tools.

    Runs the complete NTE E.030 (2026) verification: builds the design
    spectrum, runs every check (modal participating mass, story masses, drifts
    vs Tabla 14, and the mass / soft-storey / torsional irregularity checks),
    and writes the LaTeX report that the report pane displays. Steps that
    cannot run are skipped rather than aborting the run, and the reply is a
    short per-step status list plus the E.030 verdicts.

    The eight seismic parameters MUST come from the user - ask for Z, U, S,
    R0, Ia, Ip, Tp and TL if they were not given; never invent them.
    Set run_analysis_first=True to re-run the ETABS analysis before checking.
    The four case-name arguments default to the cases this server creates; point
    them at existing case names to check a model that already has its own
    seismic cases defined.
    """
    return e030.run_full_verification(
        Z, U, S, R0, Ia, Ip, Tp, TL,
        regular=regular, material=material, project_name=project_name,
        run_analysis_first=run_analysis_first,
        drift_case_x=drift_case_x, drift_case_y=drift_case_y,
        spectrum_case_x=spectrum_case_x, spectrum_case_y=spectrum_case_y,
    )


@mcp.tool()
def check_etabs_connection() -> str:
    """Read-only: verify that a running ETABS instance with an open model is
    reachable, and report which model it is. Attaching happens automatically
    inside every tool, so this is a status check, not a required first step -
    use it to confirm the right model is open before writing to it."""
    return e030.check_connection()


@mcp.tool()
def check_model_units() -> str:
    """Read-only: report the model's current unit system, the g value that will
    be used for response-spectrum scale factors, and the model filename.
    Verify units BEFORE creating the spectrum."""
    return e030.check_model_units()


@mcp.tool()
def create_e030_spectrum(
    Z: float,
    U: float,
    S: float,
    R0: float,
    Ia: float,
    Ip: float,
    Tp: float,
    TL: float,
    function_name: str = "E030_SPECTRUM",
    damping: float = 0.05,
    spectrum_file: str = "E030_SPECTRUM.csv",
) -> str:
    """Compute the E.030-2026 design spectrum (Sa/g = Z*U*C*S/R, Tabla 6 shape,
    R = R0*Ia*Ip) and write it to `spectrum_file` as a two-column
    period,Sa/g CSV that ETABS imports via Define > Functions > Response
    Spectrum > From File.

    The spectrum is computed in Python and handed to ETABS as a file because
    the ETABS API has no method to define a response-spectrum function. Pure
    computation: this step needs no ETABS connection. Import the CSV once,
    then the load-case tools reference it by name. A spectrum already defined
    in the model can be used instead by passing its name to the case tools.

    ALL eight seismic parameters are REQUIRED and must be provided by the USER.
    If the user has not stated them, ASK - do not guess. Reference values
    (E.030-2026): Z per Tabla 1 (Z4=0.45, Z3=0.35, Z2=0.25, Z1=0.10); U per
    Tabla 7 (A=1.5, B=1.3, C=1.0); S/Tp/TL per Tablas 4-5 (zone + soil profile
    S0..S4); R0 per Tabla 10 (concrete: frames 8, dual 7, walls 6, EMDL 3.5;
    masonry 3); Ia/Ip per Tablas 11-12 (1.0 if regular)."""
    return e030.create_spectrum_function(
        Z, U, S, R0, Ia, Ip, Tp, TL, function_name=function_name,
        damping=damping, spectrum_file=spectrum_file,
    )


@mcp.tool()
def create_e030_spectrum_cases(
    function_name: str = "E030_SPECTRUM",
    case_name_x: str = "SISX",
    case_name_y: str = "SISY",
    scale_factor_override: float | None = None,
) -> str:
    """WRITES: create/overwrite the X (U1) and Y (U2) response-spectrum load
    cases with CQC modal combination, referencing the E.030 spectrum function.
    Scale factor = g in the model's units unless overridden."""
    return e030.create_spectrum_cases(
        function_name=function_name,
        case_name_x=case_name_x,
        case_name_y=case_name_y,
        scale_factor_override=scale_factor_override,
    )


@mcp.tool()
def create_e030_drift_cases(
    regular: bool,
    R: float | None = None,
    function_name: str | None = None,
    case_name_x: str = "DRIFT_X",
    case_name_y: str = "DRIFT_Y",
) -> str:
    """WRITES: create the inelastic-displacement (drift) response-spectrum
    cases per E.030-2026 Art. 50: scale factor = 0.75*R*g if the structure is
    regular, 0.85*R*g if irregular - so their drift results ARE the inelastic
    drifts. `regular` must come from the USER; ask if unknown. R and
    function_name default to the ones used in create_e030_spectrum."""
    return e030.create_drift_cases(
        regular, R=R, function_name=function_name,
        case_name_x=case_name_x, case_name_y=case_name_y,
    )


@mcp.tool()
def run_analysis(save_first: bool = True) -> str:
    """WRITES/RUNS: run the ETABS analysis (Analyze.RunAnalysis). Re-runs every
    case flagged to run and overwrites their results. The model must have been
    saved to disk at least once."""
    return e030.run_analysis_e030(save_first=save_first)


@mcp.tool()
def get_modal_summary() -> str:
    """Read-only: modal periods and participating mass ratios; checks the
    E.030-2026 Art. 40 requirement (>= 90% participating mass per direction,
    minimum 3 modes). Run after the analysis."""
    return e030.get_modal_summary()


@mcp.tool()
def get_story_masses() -> str:
    """Read-only: mass per story from the ETABS mass summary table (input to
    the Tabla 11 mass-irregularity check and the report)."""
    return e030.get_story_masses()


@mcp.tool()
def check_e030_drifts(
    material: str = "concrete",
    case_name_x: str = "DRIFT_X",
    case_name_y: str = "DRIFT_Y",
) -> str:
    """Read-only: max inelastic story drift per story from the DRIFT_X/DRIFT_Y
    cases vs the E.030-2026 Tabla 14 limit. material: concrete (0.007),
    steel (0.010), masonry (0.005), timber (0.010), emdl (0.004)."""
    return e030.check_drifts(material=material, case_name_x=case_name_x, case_name_y=case_name_y)


@mcp.tool()
def check_e030_mass_irregularity() -> str:
    """Read-only: Tabla 11 mass/weight irregularity - story mass > 1.5x an
    adjacent story (roof excluded). If irregular, Ia = 0.90."""
    return e030.check_mass_irregularity()


@mcp.tool()
def check_e030_stiffness_irregularity(
    case_name_x: str = "SISX", case_name_y: str = "SISY"
) -> str:
    """Read-only: Tabla 11 soft story (piso blando) from the ETABS Story
    Stiffness table: stiffness < 70% of the story above or < 80% of the average
    of the 3 above -> Ia = 0.75; < 60% / < 70% -> EXTREME, Ia = 0.50."""
    return e030.check_stiffness_irregularity(case_name_x=case_name_x, case_name_y=case_name_y)


@mcp.tool()
def check_e030_torsional_irregularity(
    material: str = "concrete",
    case_name_x: str = "DRIFT_X",
    case_name_y: str = "DRIFT_Y",
) -> str:
    """Read-only: Tabla 12 torsional irregularity from the ETABS Story Max Over
    Avg Drifts table: ratio > 1.3 -> Ip = 0.75; > 1.5 -> EXTREME, Ip = 0.60.
    Applies only at stories with drift > 50% of the Tabla 14 limit."""
    return e030.check_torsional_irregularity(
        material=material, case_name_x=case_name_x, case_name_y=case_name_y
    )


@mcp.tool()
def generate_e030_latex_report(
    output_path: str = "e030_report.tex", project_name: str = "Proyecto"
) -> str:
    """Write a LaTeX (.tex) E.030-2026 verification report with the spectrum
    parameters, modal summary, drift check and irregularity checks executed
    this session. Run the check tools first so their results are included."""
    return e030.generate_latex_report(output_path=output_path, project_name=project_name)


def main() -> None:
    """Run the MCP server over stdio for Claude Desktop."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
