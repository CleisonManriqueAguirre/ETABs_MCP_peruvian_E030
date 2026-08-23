# -*- coding: utf-8 -*-
"""
ETABS MCP Server - Shared ETABS connection

Exposes module-level `etabs` / `model` globals that etabs_tables and
seismic_e030 read directly as `etabs_connection.model`.

ETABS is expected to already be running with the model open, so there is no
explicit "connect" step: every tool calls ensure_connected(), which attaches on
first use and silently re-attaches if the cached COM handle went stale (which
happens when ETABS is closed and reopened between calls).
"""

import comtypes.client

# Global variables
etabs = None
model = None

# The unified CSI API type library (generated as comtypes.gen.CSiAPIv1).
CSI_TYPELIB = ("{F896D55D-8BDF-4232-B9AB-4B210897A81D}", 1, 0)


def _api_module():
    """Return the generated CSI API wrapper to bind interfaces through.

    ETABS registers two type libraries. The legacy `ETABSv1` one generates
    interfaces that are missing many members - cFunctionRS.SetUser among them -
    so binding through it makes response-spectrum writes fail with a bare
    com_error "No such interface supported" that looks like a permissions or
    version problem but is really a wrong-typelib problem. The unified
    `CSiAPIv1` library is complete, so prefer it and keep ETABSv1 only as a
    last resort.
    """
    try:
        return comtypes.client.GetModule(CSI_TYPELIB)
    except Exception:
        import comtypes.gen.ETABSv1 as legacy
        return legacy


def connect_to_existing() -> str:
    """Attach to the running ETABS instance and cache the SapModel handle."""
    global etabs, model

    try:
        api = _api_module()
        etabs_raw = comtypes.client.GetActiveObject("CSI.ETABS.API.ETABSObject")
        etabs = etabs_raw.QueryInterface(api.cOAPI)
        model = etabs.SapModel

        model_name = model.GetModelFilename()
        return f"Connected to: {model_name}"

    except Exception as e:
        etabs = None
        model = None
        return f"Failed to connect: {e}"


def is_connected() -> bool:
    """True only if the cached handle still answers a live ETABS instance.
    Makes one cheap round-trip, so a handle left over from an ETABS session
    that has since been closed reports False instead of failing later."""
    if model is None:
        return False
    try:
        model.GetModelFilename()
        return True
    except Exception:
        return False


def ensure_connected() -> str:
    """Attach to the running ETABS if not already attached, or re-attach if the
    cached handle went stale. Returns "" when ready to use, otherwise a message
    explaining what the user has to fix. Every tool calls this first."""
    if is_connected():
        return ""

    detail = connect_to_existing()
    if model is None:
        return (
            "No running ETABS instance found. Open ETABS with your model "
            f"(materials and sections already defined), then retry. [{detail}]"
        )
    return ""


def connection_status() -> str:
    """Read-only: human-readable connection state, attaching if needed."""
    err = ensure_connected()
    if err:
        return err
    try:
        filename = model.GetModelFilename()
    except Exception as e:
        return f"Attached to ETABS but could not read the model filename: {e}"

    if not filename:
        return (
            "Connected to ETABS, but the open model has never been saved to disk. "
            "Save it in ETABS before running the analysis."
        )
    return f"Connected to ETABS. Open model: {filename}"


def run_model_analysis(save_first: bool = True) -> str:
    """
    Run analysis on whatever model is currently connected (Analyze.RunAnalysis).
    Generic - not tied to any specific seismic/wind workflow; works for any
    model and re-runs every load case currently flagged to run.

    WRITES/RUNS: overwrites existing results for cases flagged to run. Call
    deliberately, after the model/loads/cases are set up as intended.

    Args:
        save_first: if True (default), saves the model to its existing path
            before running. ETABS requires the model to have been saved to
            disk at least once before it will run analysis.
    """
    err = ensure_connected()
    if err:
        return err

    try:
        filename = model.GetModelFilename()
    except Exception as e:
        return f"Could not read model filename: {e}"

    if not filename:
        return (
            "This model has never been saved to disk. ETABS requires a saved "
            "model before it will run analysis - save it first (File > Save "
            "in ETABS, or via the File API), then retry run_model_analysis()."
        )

    if save_first:
        try:
            model.File.Save()
        except Exception:
            pass  # non-fatal - fall through and let RunAnalysis use the last saved state

    try:
        ret = model.Analyze.RunAnalysis()
    except Exception as e:
        return f"Analyze.RunAnalysis() call failed: {e}"

    code = ret[-1] if isinstance(ret, (list, tuple)) else ret
    if code != 0:
        return (
            f"Analyze.RunAnalysis() returned code {code} for '{filename}'. "
            f"Analysis may have failed or produced warnings - check the ETABS "
            f"log/window for details."
        )

    return (
        f"Analysis completed for '{filename}'. Next: get_modal_summary(), "
        f"check_e030_drifts(), and the irregularity checks."
    )
