# -*- coding: utf-8 -*-
"""
ETABS MCP Server - PERU E.030 (2026) SEISMIC WORKFLOW

Implements the response-spectrum verification workflow of the Peruvian seismic
norm NTE E.030 "Diseño Sismorresistente" (2026 revision, RM 183-2026-VIVIENDA):

  create_spectrum_function       -> computes Sa/g = Z*U*C*S/R, writes the CSV
                                    ETABS imports (no ETABS needed for this)

  WRITE tools (modify the live ETABS model):
    create_spectrum_cases        -> SISX / SISY response-spectrum cases (CQC)
    create_drift_cases           -> DRIFT_X / DRIFT_Y inelastic-displacement cases
    run_analysis_e030            -> Analyze.RunAnalysis

  READ/CHECK tools:
    check_model_units            -> current units + g used for scale factors
    get_modal_summary            -> periods + participating mass >= 90% (Art. 40)
    get_story_masses             -> mass per story
    check_drifts                 -> story drift vs Tabla 14 limits (Art. 51)
    check_mass_irregularity      -> Tabla 11 "Irregularidad de masa o peso"
    check_stiffness_irregularity -> Tabla 11 "Piso blando" (+ extreme)
    check_torsional_irregularity -> Tabla 12 "Irregularidad torsional" (+ extreme)
    generate_latex_report        -> LaTeX report of everything checked

E.030-2026 SPECTRAL SHAPE (Tabla 6, Art. 18):
    C = 1 + 7.5*(T/Tp)          for T < 0.2*Tp
    C = 2.5                     for 0.2*Tp <= T <= Tp
    C = 2.5*(Tp/T)              for Tp < T < TL
    C = 2.5*(Tp*TL)/T^2         for T > TL

Pseudo-acceleration (Art. 41):  Sa = (Z*U*C*S / R) * g,  R = R0*Ia*Ip (Art. 26)

Inelastic displacements (Art. 50):
    regular:   0.75 * R * elastic
    irregular: 0.85 * R * elastic
The DRIFT_X/DRIFT_Y cases bake this in via scale factor = mult * R * g, so the
drifts ETABS reports for those cases ARE the inelastic drifts directly.

Drift limits (Tabla 14, Art. 51):
    concrete 0.007 | steel 0.010 | masonry 0.005 | timber 0.010 | EMDL 0.004
"""

from . import etabs_connection
from .etabs_tables import etabs_extract, find_table_smart, select_case_or_combo, ret_code
import pandas as pd
import datetime
import os

# ---------------------------------------------------------------- norm data

UNITS_LABELS = {
    1: "lb, in, F", 2: "lb, ft, F", 3: "kip, in, F", 4: "kip, ft, F",
    5: "kN, mm, C", 6: "kN, m, C", 7: "kgf, mm, C", 8: "kgf, m, C",
    9: "N, mm, C", 10: "N, m, C", 11: "Ton, mm, C", 12: "Ton, m, C",
    13: "kN, cm, C", 14: "kgf, cm, C", 15: "N, cm, C", 16: "Ton, cm, C",
}

# g in the length unit implied by each ETABS eUnits code (time is always s)
UNIT_G = {
    1: 386.4, 2: 32.2, 3: 386.4, 4: 32.2,
    5: 9810.0, 6: 9.81, 7: 9810.0, 8: 9.81,
    9: 9810.0, 10: 9.81, 11: 9810.0, 12: 9.81,
    13: 981.0, 14: 981.0, 15: 981.0, 16: 981.0,
}

# Tabla 14 - limites para la distorsion de entrepiso
DRIFT_LIMITS = {
    "concrete": 0.007,
    "steel": 0.010,
    "masonry": 0.005,
    "timber": 0.010,
    "emdl": 0.004,   # edificios de muros de ductilidad limitada
}

# Levels ETABS lists alongside the storeys that are not storeys for Tabla 11
# purposes (the foundation level). Compared lower-case and stripped.
_NON_STOREY_LEVELS = {"base", "foundation"}

# Shared state so later tools (drift cases, checks, report) reuse the spectrum
# parameters and accumulate results for the LaTeX report.
_state: dict = {"params": None, "checks": {}}


def _model():
    return etabs_connection.model


def _require() -> str:
    """Attach to the running ETABS if needed. "" when ready, else the reason."""
    return etabs_connection.ensure_connected()


def check_connection() -> str:
    """Read-only: confirm a live ETABS connection and name the open model."""
    return etabs_connection.connection_status()


def _units():
    """(units_code, label, g) for the model's current units."""
    m = _model()
    code = m.GetPresentUnits()
    return code, UNITS_LABELS.get(code, f"unrecognized code {code}"), UNIT_G.get(code)


# ---------------------------------------------------------------- units

def check_model_units() -> str:
    """Read-only: report the model's current unit system, the g value that will
    be used for response-spectrum scale factors, and the model filename."""
    err = _require()
    if err:
        return err
    try:
        code, label, g = _units()
        filename = _model().GetModelFilename()
        warn = ""
        if g is None:
            warn = ("\nWARNING: unit code not recognized - spectrum case scale "
                    "factors cannot be derived automatically.")
        return (f"Model: {filename}\n"
                f"Units: {label} (ETABS code {code})\n"
                f"g for scale factors: {g} (length unit / s^2){warn}")
    except Exception as e:
        return f"Error reading units: {e}"


# ---------------------------------------------------------------- spectrum math

def _c_factor(T: float, Tp: float, TL: float) -> float:
    """Factor de amplificacion sismica C - Tabla 6, E.030-2026."""
    if T < 0.2 * Tp:
        return 1.0 + 7.5 * (T / Tp)
    elif T <= Tp:
        return 2.5
    elif T < TL:
        return 2.5 * (Tp / T)
    else:
        return 2.5 * (Tp * TL) / (T ** 2)


def generate_spectrum_points(Z: float, U: float, S: float, R: float,
                             Tp: float, TL: float,
                             t_max: float = 4.0, n_points: int = 200):
    """(periods, Sa/g) arrays for the E.030-2026 spectrum. Pure math."""
    if R <= 0:
        raise ValueError("R must be > 0")
    step = t_max / n_points
    periods = {round(i * step, 4) for i in range(n_points + 1)}
    for special in (0.2 * Tp, Tp, TL):
        if 0 < special <= t_max:
            periods.add(round(special, 4))
    periods = sorted(periods)
    values = [Z * U * _c_factor(T, Tp, TL) * S / R for T in periods]
    return periods, values


def write_spectrum_csv(path: str, periods, values) -> int:
    """Write the spectrum as the two-column period/value file ETABS imports.

    No header row and no units: ETABS's "From File" reader wants bare
    `period,value` pairs, and the response-spectrum function is dimensionless
    (Sa/g), the units only entering later through the load-case scale factor.
    Returns the number of points written.
    """
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for T, sa in zip(periods, values):
            f.write(f"{T:.4f},{sa:.6f}\n")
    return len(periods)


def plot_spectrum(path: str, periods, values, Tp: float, TL: float,
                  R: float, damping: float) -> str:
    """Render Sa/g vs T as a print figure for the report.

    One data series, so no legend - the caption names it. The three branch
    changes of Tabla 6 (0.2Tp, Tp, TL) are drawn as recessive guides rather
    than as extra series, since they are annotations on the same curve.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    SERIES, GRID, AXIS, MUTED, INK = "#2a78d6", "#e1e0d9", "#c3c2b7", "#898781", "#0b0b0b"

    fig, ax = plt.subplots(figsize=(6.4, 3.6), dpi=200)
    fig.patch.set_facecolor("#fcfcfb")
    ax.set_facecolor("#fcfcfb")

    peak = max(values)
    # Guides are labelled along the bottom: 0.2Tp and Tp sit close together on
    # the period axis, so keeping them clear of the plateau annotation at the
    # top is what stops the three labels colliding on short-period spectra.
    for T, label in ((0.2 * Tp, "0,2$T_P$"), (Tp, "$T_P$"), (TL, "$T_L$")):
        if periods[0] <= T <= periods[-1]:
            ax.axvline(T, color=AXIS, lw=1, ls=(0, (4, 3)), zorder=1)
            ax.annotate(label, (T, peak * 0.02), color=MUTED, fontsize=8,
                        ha="center", va="bottom")

    ax.plot(periods, values, color=SERIES, lw=2, solid_capstyle="round", zorder=3)

    ax.set_xlabel("Periodo $T$ (s)", color=MUTED, fontsize=9)
    ax.set_ylabel("$S_a/g$", color=MUTED, fontsize=9)
    ax.set_xlim(0, periods[-1])
    ax.set_ylim(0, peak * 1.18)
    ax.grid(True, color=GRID, lw=0.8, zorder=0)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(AXIS)
    ax.tick_params(colors=MUTED, labelsize=8, length=0)

    # Direct-label the plateau instead of numbering every point.
    ax.annotate(f"máx $S_a/g$ = {peak:.4f}", (Tp, peak), color=INK, fontsize=8,
                ha="left", va="bottom", xytext=(8, 4), textcoords="offset points")

    fig.tight_layout(pad=0.6)
    fig.savefig(path, facecolor=fig.get_facecolor())
    plt.close(fig)
    return path


# ---------------------------------------------------------------- WRITE tools

def _ensure_cqc(m, case_name: str) -> str:
    """Make the case use CQC modal combination and report what it ended up with.

    SetModalComb is rejected by some ETABS builds (-99) even though CQC is
    already the default, so a failed write is only worth reporting if the
    read-back disagrees. Modal combination type 1 = CQC.
    """
    try:
        ret_code(m.LoadCases.ResponseSpectrum.SetModalComb(case_name, 1))
    except Exception:
        pass
    try:
        combo = m.LoadCases.ResponseSpectrum.GetModalComb(case_name)[0]
    except Exception as e:
        return f"unverified ({e})"
    return "CQC" if combo == 1 else f"type {combo} (NOT CQC - set it in ETABS)"



def create_spectrum_function(Z: float, U: float, S: float,
                             R0: float, Ia: float, Ip: float,
                             Tp: float, TL: float,
                             function_name: str = "E030_SPECTRUM",
                             damping: float = 0.05,
                             spectrum_file: str = "E030_SPECTRUM.csv") -> str:
    """
    Compute the E.030-2026 design spectrum and write it as a CSV that ETABS
    imports directly (Define > Functions > Response Spectrum > From File).

    The spectrum is built here in Python rather than through the ETABS API:
    the OAPI has no method to define a response-spectrum function, and a plain
    period/value file is the interchange ETABS provides for exactly this. Pure
    computation - no ETABS connection is required to run this step.

    ALL seismic parameters are REQUIRED and must come from the user - never
    guess them. If the user has not stated them, ask for:
      Z  - zone factor (Tabla 1: Z4=0.45, Z3=0.35, Z2=0.25, Z1=0.10)
      U  - use factor (Tabla 7: A=1.5, B=1.3, C=1.0)
      S  - soil factor (Tabla 4, depends on zone + soil profile S0..S4)
      R0 - basic reduction coefficient (Tabla 10, e.g. concrete frames 8,
           dual 7, walls 6, EMDL 3.5, masonry 3)
      Ia, Ip - irregularity factors in height / plan (Tablas 11-12; 1.0 if regular)
      Tp, TL - site periods (Tabla 5, per soil profile)

    R = R0 * Ia * Ip is applied per Art. 26. Sa/g = Z*U*C*S/R with the 2026
    C shape (Tabla 6, including the rising branch below 0.2*Tp).
    """
    R = R0 * Ia * Ip
    try:
        periods, values = generate_spectrum_points(Z, U, S, R, Tp, TL)
    except Exception as e:
        return f"Error building spectrum: {type(e).__name__}: {e}"

    try:
        n = write_spectrum_csv(spectrum_file, periods, values)
    except Exception as e:
        return f"Spectrum computed but could not write '{spectrum_file}': {e}"

    # Figure for the report, saved beside the CSV. A missing matplotlib must
    # not cost the caller the spectrum itself, so the failure is only reported.
    plot_path = os.path.splitext(spectrum_file)[0] + ".png"
    try:
        plot_spectrum(plot_path, periods, values, Tp, TL, R, damping)
        plot_note = f"\nPlot written to '{plot_path}' (included in the report)."
    except Exception as e:
        plot_path, plot_note = None, f"\nCould not draw the spectrum plot: {e}"

    # Units are only needed for the later load-case scale factors, so read them
    # if ETABS happens to be open and carry on regardless if it is not.
    label, g = "not read (ETABS not connected)", None
    if not _require():
        try:
            _, label, g = _units()
        except Exception:
            pass

    _state["params"] = {
        "Z": Z, "U": U, "S": S, "R0": R0, "Ia": Ia, "Ip": Ip, "R": R,
        "Tp": Tp, "TL": TL, "damping": damping,
        "function_name": function_name, "units": label, "g": g,
        "spectrum_file": spectrum_file, "plot_file": plot_path,
    }

    return (
        f"E.030-2026 spectrum written to '{spectrum_file}' ({n} points, "
        f"T = 0..{periods[-1]}s, comma-separated period,Sa/g).{plot_note}\n"
        f"Z={Z}, U={U}, S={S}, R0={R0}, Ia={Ia}, Ip={Ip} -> R={R:.3f}; "
        f"Tp={Tp}s, TL={TL}s, damping={damping}\n"
        f"Peak Sa/g = {max(values):.4f} on the plateau (0.2Tp..Tp). "
        f"Model units: {label}.\n\n"
        f"Import it into ETABS once:\n"
        f"  Define > Functions > Response Spectrum > Function Type 'From File' "
        f"> Add New Function\n"
        f"  Function Name: {function_name}\n"
        f"  Browse to the file above; Header Lines to Skip = 0; "
        f"Values are 'Period vs Value'; Damping = {damping}; OK.\n\n"
        f"Then run create_spectrum_cases(function_name='{function_name}'). "
        f"A spectrum already defined in the model can be used instead by "
        f"passing its name to create_spectrum_cases and create_drift_cases."
    )


def create_spectrum_cases(function_name: str = "E030_SPECTRUM",
                          case_name_x: str = "SISX",
                          case_name_y: str = "SISY",
                          scale_factor_override: float | None = None) -> str:
    """
    WRITE: create/overwrite the two horizontal response-spectrum load cases
    (X -> U1, Y -> U2), CQC modal combination, referencing `function_name`.
    Scale factor defaults to g in the model's current units so the unitless
    Sa/g function becomes true spectral acceleration.
    """
    err = _require()
    if err:
        return err
    m = _model()
    try:
        code, label, g = _units()
        sf = scale_factor_override if scale_factor_override is not None else g
        if sf is None:
            return (f"ERROR: unit code {code} not recognized; pass "
                    f"scale_factor_override with the correct g.")

        lines = []
        for case, dof in [(case_name_x, "U1"), (case_name_y, "U2")]:
            rc_case = ret_code(m.LoadCases.ResponseSpectrum.SetCase(case))
            rc_loads = ret_code(m.LoadCases.ResponseSpectrum.SetLoads(
                case, 1, [dof], [function_name], [sf], ["Global"], [0]))
            cqc = _ensure_cqc(m, case)
            ok = "OK" if rc_case == 0 and rc_loads == 0 else "CHECK CODES"
            lines.append(f"  {case} [{dof}] case={rc_case} loads={rc_loads} combo={cqc} [{ok}]")

        if _state["params"]:
            _state["params"]["cases"] = [case_name_x, case_name_y]
        return (f"Spectrum cases created with SF = {sf} ({label}):\n" + "\n".join(lines)
                + "\nNext: create_drift_cases() then run_analysis_e030().")
    except Exception as e:
        return f"Error creating spectrum cases: {e}"


def create_drift_cases(regular: bool,
                       R: float | None = None,
                       function_name: str | None = None,
                       case_name_x: str = "DRIFT_X",
                       case_name_y: str = "DRIFT_Y") -> str:
    """
    WRITE: create the inelastic-displacement response-spectrum cases per
    E.030-2026 Art. 50: displacements = 0.75*R (regular) or 0.85*R (irregular)
    times the elastic reduced results. The cases use scale factor
    mult * R * g so the drifts ETABS reports for them ARE the inelastic
    drifts - no post-scaling needed.

    `regular` is REQUIRED - ask the user whether the structure is regular.
    R and function_name default to the values used in create_spectrum_function.
    """
    err = _require()
    if err:
        return err

    params = _state.get("params") or {}
    R = R if R is not None else params.get("R")
    function_name = function_name or params.get("function_name")
    if R is None or function_name is None:
        return ("Spectrum parameters unknown. Run create_spectrum_function first, "
                "or pass R= and function_name= explicitly.")

    m = _model()
    mult = 0.75 if regular else 0.85
    try:
        code, label, g = _units()
        if g is None:
            return f"ERROR: unit code {code} not recognized."
        sf = mult * R * g

        lines = []
        for case, dof in [(case_name_x, "U1"), (case_name_y, "U2")]:
            rc_case = ret_code(m.LoadCases.ResponseSpectrum.SetCase(case))
            rc_loads = ret_code(m.LoadCases.ResponseSpectrum.SetLoads(
                case, 1, [dof], [function_name], [sf], ["Global"], [0]))
            cqc = _ensure_cqc(m, case)
            ok = "OK" if rc_case == 0 and rc_loads == 0 else "CHECK CODES"
            lines.append(f"  {case} [{dof}] case={rc_case} loads={rc_loads} combo={cqc} [{ok}]")

        _state["drift"] = {"regular": regular, "mult": mult, "R": R,
                           "cases": [case_name_x, case_name_y], "sf": sf}
        return (f"Inelastic drift cases created (Art. 50, {'regular' if regular else 'irregular'}: "
                f"{mult} x R = {mult} x {R} -> SF = {sf:.3f} incl. g):\n" + "\n".join(lines)
                + "\nNext: run_analysis_e030(), then check_drifts().")
    except Exception as e:
        return f"Error creating drift cases: {e}"


def run_analysis_e030(save_first: bool = True) -> str:
    """WRITE/RUN: run the ETABS analysis (all cases flagged to run; overwrites
    their results). The model must have been saved to disk at least once."""
    return etabs_connection.run_model_analysis(save_first=save_first)


# ---------------------------------------------------------------- READ helpers

def _drift_df(case_name: str):
    """Story drifts for exactly one case via Results.StoryDrifts -> DataFrame."""
    err = select_case_or_combo(case_name)
    if err:
        raise RuntimeError(err)
    ret = _model().Results.StoryDrifts()
    if ret_code(ret) != 0:
        raise RuntimeError(f"Results.StoryDrifts() code {ret_code(ret)} for '{case_name}' "
                           f"- has the analysis been run for it?")
    (n, story, ocase, stype, snum, direction, drift, label, x, y, z, _c) = ret
    if not n:
        raise RuntimeError(f"No drift results for '{case_name}'.")
    df = pd.DataFrame({"Story": story, "Direction": direction,
                       "Drift": pd.to_numeric(drift, errors="coerce")})
    return df


# ---------------------------------------------------------------- READ tools

def get_modal_summary() -> str:
    """Read-only: modal periods and participating mass ratios; verifies the
    E.030-2026 Art. 40 requirement (sum of effective masses >= 90% per direction,
    minimum 3 modes)."""
    err = _require()
    if err:
        return err

    table = find_table_smart(["modal", "participating", "mass"]) or \
        find_table_smart(["modal", "mass"])
    df = etabs_extract(table) if table else None
    if df is None or df.empty:
        return "No modal participating mass table found. Run the analysis first."

    cols = {c.lower(): c for c in df.columns}
    period = cols.get("period")
    sumux = next((c for lc, c in cols.items() if lc in ("sumux", "sum ux")), None)
    sumuy = next((c for lc, c in cols.items() if lc in ("sumuy", "sum uy")), None)

    for c in (period, sumux, sumuy):
        if c:
            df[c] = pd.to_numeric(df[c], errors="coerce")

    result = {"table": table, "n_modes": len(df)}
    lines = [f"Modal summary ({table}, {len(df)} modes)"]
    if period is not None:
        lines.append(f"Fundamental period T1 = {df[period].iloc[0]:.4f} s")
        result["T1"] = float(df[period].iloc[0])
    for c, tag in [(sumux, "X"), (sumuy, "Y")]:
        if c is None:
            continue
        total = float(df[c].iloc[-1])
        ok = total >= 0.90
        result[f"mass_{tag}"] = total
        result[f"mass_{tag}_ok"] = ok
        lines.append(f"Sum participating mass {tag}: {total:.1%} "
                     f"{'>= 90% OK' if ok else '< 90% NOT OK (add modes, Art. 40)'}")
    lines.append(f"Minimum 3 modes: {'OK' if len(df) >= 3 else 'NOT OK'}")
    lines.append(f"\nFirst 6 modes:\n{df.head(6).to_string(max_cols=8)}")

    _state["checks"]["modal"] = result
    return "\n".join(lines)


def get_story_masses() -> str:
    """Read-only: mass per story (used for the Tabla 11 mass-irregularity check
    and for the report)."""
    err = _require()
    if err:
        return err

    table = find_table_smart(["mass", "summary", "story"]) or \
        find_table_smart(["story", "mass"]) or find_table_smart(["mass", "summary"])
    df = etabs_extract(table) if table else None
    if df is None or df.empty:
        return "No story-mass table found on this ETABS version. Run the analysis first."

    _state["checks"]["masses_table"] = {"table": table, "df": df}
    return f"Story masses ({table}):\n{df.to_string(index=False, max_cols=8)}"


def check_drifts(material: str = "concrete",
                 case_name_x: str = "DRIFT_X",
                 case_name_y: str = "DRIFT_Y") -> str:
    """
    Read-only: inelastic story drifts from the DRIFT_X/DRIFT_Y cases vs the
    E.030-2026 Tabla 14 limit for `material`:
      concrete 0.007 | steel 0.010 | masonry 0.005 | timber 0.010 | emdl 0.004
    The drift cases already include the 0.75R/0.85R multiplier (Art. 50), so
    values are compared to the limit directly.
    """
    err = _require()
    if err:
        return err
    limit = DRIFT_LIMITS.get(material.lower())
    if limit is None:
        return f"Unknown material '{material}'. Choose one of: {list(DRIFT_LIMITS)}"

    results = {}
    lines = [f"E.030-2026 drift check - material '{material}', limit = {limit}"]
    if "drift" in _state:
        d = _state["drift"]
        lines.append(f"(cases include {d['mult']} x R = {d['mult']} x {d['R']} per Art. 50)")

    all_ok = True
    for case in (case_name_x, case_name_y):
        try:
            df = _drift_df(case)
        except RuntimeError as e:
            return str(e)
        by_story = df.groupby("Story", sort=False)["Drift"].max()
        worst = float(by_story.max())
        ok = worst <= limit
        all_ok &= ok
        results[case] = {"by_story": by_story, "worst": worst, "ok": ok}
        status = by_story.map(lambda v: "OK" if v <= limit else "EXCEEDS")
        table = pd.DataFrame({"Drift": by_story, "Status": status})
        lines.append(f"\n[{case}] max drift = {worst:.5f} -> "
                     f"{'OK' if ok else 'EXCEEDS LIMIT'}\n{table.to_string()}")

    lines.append(f"\nVERDICT: {'ALL STORIES COMPLY' if all_ok else 'DRIFT LIMIT EXCEEDED'} "
                 f"(Tabla 14, Art. 51)")
    _state["checks"]["drifts"] = {"material": material, "limit": limit,
                                   "results": results, "ok": all_ok}
    return "\n".join(lines)


def check_mass_irregularity() -> str:
    """
    Read-only: Tabla 11 'Irregularidad de masa o peso' - a story is irregular
    if its mass exceeds 1.5x an adjacent story's mass (roof/azotea excluded).
    If irregular, Ia = 0.90 applies.
    """
    err = _require()
    if err:
        return err

    table = find_table_smart(["mass", "summary", "story"]) or \
        find_table_smart(["story", "mass"]) or find_table_smart(["mass", "summary"])
    df = etabs_extract(table) if table else None
    if df is None or df.empty:
        return "No story-mass table found. Run the analysis first."

    cols = {c.lower(): c for c in df.columns}
    story_col = cols.get("story")
    mass_col = next((c for lc, c in cols.items() if lc in ("ux", "mass x", "massx")), None)
    if story_col is None or mass_col is None:
        return (f"Could not identify Story/Mass columns in '{table}'. "
                f"Columns: {list(df.columns)}")

    df = df[[story_col, mass_col]].copy()
    df[mass_col] = pd.to_numeric(df[mass_col], errors="coerce")
    df = df.dropna()
    # Tabla 11 excludes azoteas and sotanos; the foundation level ETABS reports
    # as "Base" is not a storey at all, and comparing the lowest storey against
    # its small mass invents an irregularity that the norm does not intend.
    df = df[~df[story_col].astype(str).str.strip().str.lower().isin(_NON_STOREY_LEVELS)]
    df = df.reset_index(drop=True)  # ETABS lists top story first

    rows, irregular = [], False
    for i in range(len(df)):
        mass = df[mass_col][i]
        flags = []
        # skip the roof (first row) per Tabla 11 note
        if i != 0:
            for j in (i - 1, i + 1):
                if 0 <= j < len(df):
                    adjacent = df[mass_col][j]
                    if adjacent > 0 and mass > 1.5 * adjacent:
                        flags.append(f"> 1.5 x {df[story_col][j]}")
        if flags:
            irregular = True
        rows.append({"Story": df[story_col][i], "Mass": mass,
                     "Check": "; ".join(flags) if flags else "OK"})

    out = pd.DataFrame(rows)
    verdict = ("IRREGULAR - Ia = 0.90 applies (Tabla 11); recompute R and the spectrum."
               if irregular else "No mass irregularity (Ia = 1.0 for this criterion).")
    _state["checks"]["mass_irregularity"] = {"table": out, "irregular": irregular}
    return (f"Mass irregularity check (Tabla 11) - source table '{table}':\n"
            f"{out.to_string(index=False)}\n\nVERDICT: {verdict}")


def check_stiffness_irregularity(case_name_x: str = "SISX",
                                 case_name_y: str = "SISY") -> str:
    """
    Read-only: Tabla 11 'Piso blando' (soft story) using the ETABS Story
    Stiffness table. A story is irregular if lateral stiffness < 70% of the
    story above, or < 80% of the average of the 3 stories above (Ia = 0.75);
    EXTREME if < 60% / < 70% respectively (Ia = 0.50).
    """
    err = _require()
    if err:
        return err

    table = find_table_smart(["story", "stiffness"])
    df = etabs_extract(table) if table else None
    if df is None or df.empty:
        return ("No 'Story Stiffness' table found - run the analysis first "
                "(ETABS computes story stiffness from the seismic cases).")

    cols = {c.lower(): c for c in df.columns}
    story_col = cols.get("story")
    case_col = cols.get("outputcase") or cols.get("output case") or cols.get("case")
    checks, worst = [], "regular"

    for case, stiff_key in [(case_name_x, "stiffx"), (case_name_y, "stiffy")]:
        stiff_col = next((c for lc, c in cols.items()
                          if lc.replace(" ", "") == stiff_key), None)
        if stiff_col is None or story_col is None:
            continue
        sub = df
        if case_col is not None:
            sub = df[df[case_col].astype(str).str.upper() == case.upper()]
            if sub.empty:
                # Same reasoning as the torsional check: silently widening to
                # every case would report gravity-case stiffness as a seismic
                # soft-storey result.
                continue
        sub = sub[[story_col, stiff_col]].copy()
        sub[stiff_col] = pd.to_numeric(sub[stiff_col], errors="coerce")
        sub = sub.dropna().reset_index(drop=True)  # top story first

        for i in range(len(sub)):
            k = sub[stiff_col][i]
            story = sub[story_col][i]
            flags = []
            if i >= 1:
                k_above = sub[stiff_col][i - 1]
                if k_above > 0:
                    ratio = k / k_above
                    if ratio < 0.60:
                        flags.append(f"k/k_above={ratio:.2f} < 0.60 EXTREME")
                    elif ratio < 0.70:
                        flags.append(f"k/k_above={ratio:.2f} < 0.70")
            if i >= 3:
                k_avg3 = sub[stiff_col][i - 3:i].mean()
                if k_avg3 > 0:
                    ratio3 = k / k_avg3
                    if ratio3 < 0.70:
                        flags.append(f"k/avg3={ratio3:.2f} < 0.70 EXTREME")
                    elif ratio3 < 0.80:
                        flags.append(f"k/avg3={ratio3:.2f} < 0.80")
            if flags:
                if any("EXTREME" in f for f in flags):
                    worst = "extreme"
                elif worst == "regular":
                    worst = "irregular"
            checks.append({"Case": case, "Story": story, "Stiffness": k,
                           "Check": "; ".join(flags) if flags else "OK"})

    if not checks:
        if case_col is not None:
            available = sorted(set(df[case_col].astype(str)))
            wanted = {case_name_x.upper(), case_name_y.upper()}
            if not wanted & {a.upper() for a in available}:
                return (f"No rows in '{table}' for cases {case_name_x} / "
                        f"{case_name_y}. Create the seismic cases first, or pass "
                        f"case names that exist. Cases present: {', '.join(available)}")
        return (f"Story Stiffness table '{table}' found, but no stiffness column "
                f"could be identified. Columns: {list(df.columns)}")

    out = pd.DataFrame(checks)
    verdict = {
        "regular": "No soft-story irregularity (Ia = 1.0 for this criterion).",
        "irregular": "SOFT STORY - Ia = 0.75 applies (Tabla 11).",
        "extreme": "EXTREME soft story - Ia = 0.50; check Tabla 13 restrictions "
                   "(extreme irregularities are prohibited in many category/zone combos).",
    }[worst]
    _state["checks"]["stiffness_irregularity"] = {"table": out, "status": worst}
    return (f"Soft-story check (Tabla 11) - source '{table}':\n"
            f"{out.to_string(index=False)}\n\nVERDICT: {verdict}")


def check_torsional_irregularity(material: str = "concrete",
                                 case_name_x: str = "DRIFT_X",
                                 case_name_y: str = "DRIFT_Y") -> str:
    """
    Read-only: Tabla 12 'Irregularidad torsional' using the ETABS
    'Story Max Over Avg Drifts' table: irregular if max/avg displacement ratio
    > 1.3 (Ip = 0.75), EXTREME if > 1.5 (Ip = 0.60). Per Tabla 12 the criterion
    only applies at stories where the max drift exceeds 50% of the Tabla 14
    limit for `material`.
    """
    err = _require()
    if err:
        return err
    limit = DRIFT_LIMITS.get(material.lower())
    if limit is None:
        return f"Unknown material '{material}'. Choose one of: {list(DRIFT_LIMITS)}"

    table = find_table_smart(["max", "avg", "drift"])
    df = etabs_extract(table) if table else None
    if df is None or df.empty:
        return ("No 'Story Max Over Avg Drifts' table found - run the analysis "
                "first, and make sure diaphragms are assigned.")

    cols = {c.lower(): c for c in df.columns}
    story_col = cols.get("story")
    case_col = cols.get("outputcase") or cols.get("output case")
    ratio_col = next((c for lc, c in cols.items() if "ratio" in lc), None)
    drift_col = next((c for lc, c in cols.items() if lc in ("max drift", "maxdrift", "drift")), None)
    if not all([story_col, ratio_col]):
        return f"Could not identify columns in '{table}'. Columns: {list(df.columns)}"

    sub = df.copy()
    if case_col is not None:
        wanted = {case_name_x.upper(), case_name_y.upper()}
        sub = sub[sub[case_col].astype(str).str.upper().isin(wanted)]
        if sub.empty:
            # Falling back to every case would put Dead/Live gravity ratios in
            # an E.030 torsional check, which is meaningless and floods the
            # report - say which cases exist instead.
            available = sorted(set(df[case_col].astype(str)))
            return (f"No rows in '{table}' for cases {case_name_x} / {case_name_y}. "
                    f"Create the inelastic drift cases first "
                    f"(create_drift_cases), or pass case names that exist. "
                    f"Cases present in this table: {', '.join(available)}")
    sub[ratio_col] = pd.to_numeric(sub[ratio_col], errors="coerce")
    if drift_col:
        sub[drift_col] = pd.to_numeric(sub[drift_col], errors="coerce")

    rows, worst = [], "regular"
    for _, r in sub.iterrows():
        ratio = r[ratio_col]
        applies = True
        note = ""
        if drift_col is not None and pd.notna(r[drift_col]):
            applies = r[drift_col] > 0.5 * limit
            if not applies:
                note = "criterion not applicable (drift <= 50% of limit)"
        if pd.isna(ratio):
            continue
        if applies:
            if ratio > 1.5:
                note = f"ratio {ratio:.3f} > 1.5 EXTREME"
                worst = "extreme"
            elif ratio > 1.3:
                note = f"ratio {ratio:.3f} > 1.3 IRREGULAR"
                if worst == "regular":
                    worst = "irregular"
            else:
                note = "OK"
        rows.append({"Story": r[story_col],
                     "Case": r[case_col] if case_col else "-",
                     "Ratio": ratio, "Check": note})

    out = pd.DataFrame(rows)
    verdict = {
        "regular": "No torsional irregularity (Ip = 1.0 for this criterion).",
        "irregular": "TORSIONAL IRREGULARITY - Ip = 0.75 (Tabla 12); recompute R.",
        "extreme": "EXTREME torsional irregularity - Ip = 0.60; check Tabla 13 "
                   "restrictions (prohibited for many category/zone combos).",
    }[worst]
    _state["checks"]["torsional_irregularity"] = {"table": out, "status": worst}
    return (f"Torsional irregularity check (Tabla 12) - source '{table}', "
            f"50% x limit = {0.5 * limit}:\n{out.to_string(index=False)}\n\nVERDICT: {verdict}")


# ---------------------------------------------------------------- LaTeX report

def _tex_escape(s) -> str:
    s = str(s)
    for a, b in [("\\", r"\textbackslash{}"), ("&", r"\&"), ("%", r"\%"),
                 ("$", r"\$"), ("#", r"\#"), ("_", r"\_"), ("{", r"\{"),
                 ("}", r"\}"), ("~", r"\textasciitilde{}"), ("^", r"\^{}"),
                 ("<", r"\textless{}"), (">", r"\textgreater{}")]:
        s = s.replace(a, b)
    return s


def _df_to_tex(df: pd.DataFrame) -> str:
    cols = " | ".join("l" for _ in df.columns)
    header = " & ".join(_tex_escape(c) for c in df.columns) + r" \\ \hline"
    body = "\n".join(
        " & ".join(_tex_escape(round(v, 5) if isinstance(v, float) else v) for v in row)
        + r" \\" for row in df.itertuples(index=False))
    return ("\\begin{center}\\begin{tabular}{|" + cols + "|}\n\\hline\n"
            + header + "\n" + body + "\n\\hline\n\\end{tabular}\\end{center}\n")


def generate_latex_report(output_path: str = "e030_report.tex",
                          project_name: str = "Proyecto") -> str:
    """
    Write a LaTeX (.tex) verification report per NTE E.030-2026 collecting
    everything computed this session: spectrum parameters, modal summary,
    drift check vs Tabla 14, and the mass / soft-story / torsional
    irregularity checks. Run the check tools first - only checks that were
    actually executed appear in the report.
    """
    params = _state.get("params")
    checks = _state.get("checks", {})
    if not params and not checks:
        return ("Nothing to report yet. Run create_spectrum_function and the "
                "check_* tools first, then generate the report.")

    today = datetime.date.today().isoformat()
    parts = [
        r"\documentclass[11pt]{article}",
        # Optional packages only - a minimal TeX install without geometry or
        # amsmath must still compile the report rather than stopping to prompt.
        r"\IfFileExists{inputenc.sty}{\usepackage[utf8]{inputenc}}{}",
        r"\IfFileExists{geometry.sty}{\usepackage[margin=2.5cm]{geometry}}{}",
        r"\IfFileExists{amsmath.sty}{\usepackage{amsmath}}{}",
        r"\IfFileExists{graphicx.sty}{\usepackage{graphicx}}{}",
        r"\title{Verificaci\'on S\'ismica seg\'un NTE E.030 (2026)\\" +
        _tex_escape(project_name) + "}",
        r"\date{" + today + "}",
        r"\begin{document}\maketitle",
    ]

    if params:
        parts.append(r"\section{Par\'ametros s\'ismicos}")
        p = params
        parts.append(
            r"\begin{itemize}"
            f"\n\\item Factor de zona $Z = {p['Z']}$ (Tabla 1)"
            f"\n\\item Factor de uso $U = {p['U']}$ (Tabla 7)"
            f"\n\\item Factor de suelo $S = {p['S']}$ (Tabla 4); $T_P = {p['Tp']}$ s, $T_L = {p['TL']}$ s (Tabla 5)"
            f"\n\\item Coeficiente b\\'asico $R_0 = {p['R0']}$ (Tabla 10); $I_a = {p['Ia']}$, $I_p = {p['Ip']}$"
            f"\n\\item $R = R_0 \\cdot I_a \\cdot I_p = {p['R']:.3f}$ (Art. 26)"
            f"\n\\item Amortiguamiento: {p['damping'] * 100:g}\\%; funci\\'on ETABS: {_tex_escape(p['function_name'])}"
            f"\n\\item Unidades del modelo: {_tex_escape(p['units'])}"
            "\n\\end{itemize}"
            "\nEspectro: $S_a = \\frac{Z\\,U\\,C\\,S}{R}\\,g$ con $C$ seg\\'un Tabla 6 (Art. 18)."
        )

        # The figure sits next to the .tex, so reference it by bare name and
        # guard it: a report whose plot is missing must still compile.
        plot = params.get("plot_file")
        if plot and os.path.exists(plot):
            try:
                rel = os.path.relpath(plot, os.path.dirname(os.path.abspath(output_path)) or ".")
            except ValueError:
                rel = plot
            rel = rel.replace("\\", "/")
            parts.append(
                "\\IfFileExists{" + rel + "}{%\n"
                "\\begin{figure}[h]\\centering\n"
                "\\includegraphics[width=0.85\\textwidth]{" + rel + "}\n"
                "\\caption{Espectro inel\\'astico de pseudo-aceleraciones "
                "$S_a/g$ seg\\'un NTE E.030 (2026), Tabla 6.}\n"
                "\\end{figure}}{}"
            )

    if "modal" in checks:
        m = checks["modal"]
        parts.append(r"\section{An\'alisis modal (Art. 40)}")
        items = [f"N\\'umero de modos: {m['n_modes']}"]
        if "T1" in m:
            items.append(f"Periodo fundamental $T_1 = {m['T1']:.4f}$ s")
        for tag in ("X", "Y"):
            if f"mass_{tag}" in m:
                ok = "cumple" if m[f"mass_{tag}_ok"] else "NO cumple"
                items.append(f"Masa participativa {tag}: {m[f'mass_{tag}'] * 100:.1f}\\% "
                             f"($\\geq 90\\%$: {ok})")
        parts.append(r"\begin{itemize}" +
                     "".join(f"\n\\item {i}" for i in items) + "\n\\end{itemize}")

    if "drifts" in checks:
        d = checks["drifts"]
        parts.append(r"\section{Derivas de entrepiso (Art. 50--51)}")
        drift_state = _state.get("drift", {})
        mult_txt = ""
        if drift_state:
            mult_txt = (f"Los casos de deriva incluyen el factor "
                        f"${drift_state['mult']} \\cdot R = {drift_state['mult']} "
                        f"\\cdot {drift_state['R']} = {drift_state['mult'] * drift_state['R']:.3f}$ (Art. 50). ")
        parts.append(mult_txt +
                     f"L\\'imite Tabla 14 ({_tex_escape(d['material'])}): "
                     f"$\\Delta_i/h_{{ei}} \\leq {d['limit']}$.")
        for case, r in d["results"].items():
            df = r["by_story"].reset_index()
            df.columns = ["Story", "Drift"]
            df["Status"] = df["Drift"].map(lambda v: "OK" if v <= d["limit"] else "EXCEDE")
            parts.append(f"\\subsection*{{{_tex_escape(case)}}}")
            parts.append(_df_to_tex(df))
        verdict = "CUMPLE" if d["ok"] else "NO CUMPLE"
        parts.append(f"\\textbf{{Veredicto: {verdict} los l\\'imites de la Tabla 14.}}")

    for key, title in [("mass_irregularity", "Irregularidad de masa o peso (Tabla 11)"),
                       ("stiffness_irregularity", "Irregularidad de rigidez -- piso blando (Tabla 11)"),
                       ("torsional_irregularity", "Irregularidad torsional (Tabla 12)")]:
        if key in checks:
            c = checks[key]
            parts.append(f"\\section{{{title}}}")
            parts.append(_df_to_tex(c["table"]))
            status = c.get("status", "irregular" if c.get("irregular") else "regular")
            label = {"regular": "Regular (factor = 1.0)",
                     "irregular": "IRREGULAR",
                     "extreme": "IRREGULARIDAD EXTREMA (verificar Tabla 13)"}[status]
            parts.append(f"\\textbf{{Resultado: {label}}}")

    parts.append(r"\end{document}")
    tex = "\n\n".join(parts)

    try:
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(tex)
    except Exception as e:
        return f"Could not write '{output_path}': {e}"

    sections = [k for k in ("modal", "drifts", "mass_irregularity",
                            "stiffness_irregularity", "torsional_irregularity") if k in checks]
    return (f"LaTeX report written to '{output_path}' "
            f"({len(tex)} chars; sections: parameters"
            + ("".join(", " + s for s in sections)) +
            "). Compile with pdflatex.")


# ---------------------------------------------------------------- orchestrator

def default_output_dir() -> str:
    """The `latex/` folder beside the server, which the web UI also serves."""
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(here, "latex")


def _step(label: str, fn, *args, **kwargs) -> tuple:
    """Run one workflow step, capturing failures instead of aborting the run.

    The orchestrator exists so a weak model can get the whole verification from
    a single call, and a run that stops dead on the first hiccup would defeat
    that - a later check usually still works when an earlier one did not.
    """
    try:
        out = fn(*args, **kwargs)
    except Exception as e:
        return label, f"{type(e).__name__}: {e}", False
    text = str(out)
    # The tools report problems in prose, so detect the phrases they actually
    # use, anywhere in the first line - not just at the start, since messages
    # like "'DRIFT_X' was not accepted as a load case" lead with the case name.
    first_line = text.strip().splitlines()[0].lower() if text.strip() else ""
    markers = ("error", "not connected", "not accepted", "no rows", "no data",
               "not found", "could not", "unknown", "unavailable", "failed",
               "has been run", "run the analysis", "no story", "no modal",
               "not identified", "could be identified")
    failed = first_line.startswith("no ") or any(m in first_line for m in markers)
    return label, text, not failed


def run_full_verification(Z: float, U: float, S: float,
                          R0: float, Ia: float, Ip: float,
                          Tp: float, TL: float,
                          regular: bool = True,
                          material: str = "concrete",
                          project_name: str = "Proyecto",
                          output_dir: str | None = None,
                          run_analysis_first: bool = False,
                          drift_case_x: str = "DRIFT_X",
                          drift_case_y: str = "DRIFT_Y",
                          spectrum_case_x: str = "SISX",
                          spectrum_case_y: str = "SISY") -> str:
    """
    Run the whole E.030 verification in one call and write the report.

    Order: spectrum -> (optional analysis) -> modal, masses, drifts and the
    three irregularity checks -> LaTeX report. Every step is attempted even if
    an earlier one failed, and the reply is a short per-step status list rather
    than the full output of each tool, so a small model can act on it.

    The eight seismic parameters and `regular` must come from the user.
    """
    out_dir = output_dir or default_output_dir()
    os.makedirs(out_dir, exist_ok=True)
    spectrum_csv = os.path.join(out_dir, "E030_SPECTRUM.csv")
    report_tex = os.path.join(out_dir, "e030_report.tex")

    steps = []
    steps.append(_step("connection", check_connection))
    steps.append(_step("units", check_model_units))
    steps.append(_step("spectrum", create_spectrum_function, Z, U, S, R0, Ia, Ip,
                       Tp, TL, spectrum_file=spectrum_csv))

    if run_analysis_first:
        steps.append(_step("analysis", run_analysis_e030))

    steps.append(_step("modal", get_modal_summary))
    steps.append(_step("story masses", get_story_masses))
    steps.append(_step("drifts", check_drifts, material=material,
                       case_name_x=drift_case_x, case_name_y=drift_case_y))
    steps.append(_step("mass irregularity", check_mass_irregularity))
    steps.append(_step("soft storey", check_stiffness_irregularity,
                       case_name_x=spectrum_case_x, case_name_y=spectrum_case_y))
    steps.append(_step("torsion", check_torsional_irregularity, material=material,
                       case_name_x=drift_case_x, case_name_y=drift_case_y))
    steps.append(_step("report", generate_latex_report,
                       output_path=report_tex, project_name=project_name))

    done = sum(1 for _, _, ok in steps if ok)
    lines = [f"E.030 verification: {done}/{len(steps)} steps completed.", ""]
    for label, text, ok in steps:
        first = text.strip().splitlines()[0] if text.strip() else "(no output)"
        lines.append(f"[{'OK  ' if ok else 'SKIP'}] {label}: {first[:150]}")

    # Surface the verdicts, which are what the caller actually has to report.
    verdicts = []
    for key, name in (("drifts", "Derivas (Tabla 14)"),
                      ("mass_irregularity", "Irregularidad de masa (Tabla 11)"),
                      ("stiffness_irregularity", "Piso blando (Tabla 11)"),
                      ("torsional_irregularity", "Irregularidad torsional (Tabla 12)")):
        c = _state["checks"].get(key)
        if not c:
            continue
        if key == "drifts":
            verdicts.append(f"  {name}: {'CUMPLE' if c['ok'] else 'NO CUMPLE'}")
        else:
            status = c.get("status", "irregular" if c.get("irregular") else "regular")
            verdicts.append(f"  {name}: {status}")
    if verdicts:
        lines += ["", "Veredictos:"] + verdicts

    lines += ["", f"Report: {report_tex}", f"Spectrum: {spectrum_csv}",
              "The web UI's report pane shows the compiled PDF once pdflatex has run."]
    return "\n".join(lines)
