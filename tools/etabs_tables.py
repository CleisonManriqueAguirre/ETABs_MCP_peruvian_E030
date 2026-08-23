# -*- coding: utf-8 -*-
"""
ETABS MCP Server - table extraction and result-set selection helpers.

Two ways of getting numbers out of ETABS, both used by seismic_e030:

  * Database tables (etabs_extract / find_table_smart) - anything shown under
    Display > Show Tables, read as CSV via GetTableForDisplayCSVString.
    Table names differ between ETABS versions, so look them up live with
    find_table_smart() instead of hardcoding a name.

  * Results API (select_case_or_combo + model.Results.*) - pulls results for
    exactly ONE case/combo, independent of what happens to be selected in the
    ETABS GUI.
"""

from io import StringIO
from typing import Optional

import pandas as pd

from . import etabs_connection


def ret_code(ret):
    """comtypes returns COM out-params in declaration order with the return
    code last. Handles both tuple returns and bare-int returns."""
    return ret[-1] if isinstance(ret, (list, tuple)) else ret


# ---------------------------------------------------------------- tables

def etabs_extract(table_name: str) -> Optional[pd.DataFrame]:
    """Extract one ETABS database table into a DataFrame, or None if the table
    is empty/unavailable (e.g. results requested before running the analysis)."""
    try:
        # GetTableForDisplayCSVString(TableKey, ref FieldKeyList, GroupName,
        #   ref TableVersion, ref csvString, sepChar)
        # -> [FieldKeyList, TableVersion, csvString, ReturnCode]
        ret = etabs_connection.model.DatabaseTables.GetTableForDisplayCSVString(
            table_name, [], "", 0, "", ","
        )
        csv_string = ret[2]
        if ret_code(ret) == 0 and csv_string and len(csv_string) > 20:
            return pd.read_csv(StringIO(csv_string))
        return None
    except Exception as e:
        print(f"Table extraction failed for '{table_name}': {e}")
        return None


def get_available_table_names() -> list:
    """Every table key ETABS currently exposes for the open model.

    Only tables that actually have data are listed, so result tables (drifts,
    modal participating mass, story stiffness) appear only after the analysis
    has been run - an empty result here usually means "not analysed yet"
    rather than "wrong ETABS version".
    """
    if etabs_connection.model is None:
        return []
    try:
        # GetAvailableTables(ref NumberTables, ref TableKey, ref TableName,
        #                    ref ImportType) -> (n, keys, names, import_types, code)
        ret = etabs_connection.model.DatabaseTables.GetAvailableTables()
        if not isinstance(ret, (list, tuple)) or len(ret) < 2:
            return []
        return list(ret[1]) if ret[1] else []
    except Exception as e:
        print(f"Could not list available tables: {e}")
        return []


def find_table_smart(keywords: list) -> Optional[str]:
    """First live table name containing ALL keywords (case-insensitive).
    Version-proof: matches against what this ETABS actually exposes now."""
    names = get_available_table_names()
    if not names:
        return None
    kw = [k.lower() for k in keywords]
    matches = [n for n in names if all(k in n.lower() for k in kw)]
    return matches[0] if matches else None


# ---------------------------------------------------------------- results API

def select_case_or_combo(case_or_combo_name: str) -> str:
    """Deselect everything currently selected for output, then select exactly
    `case_or_combo_name` (tried as a load case first, then as a combination).
    Returns "" on success or an error message."""
    err = etabs_connection.ensure_connected()
    if err:
        return err
    model = etabs_connection.model

    setup = model.Results.Setup
    try:
        setup.DeselectAllCasesAndCombosForOutput()
    except Exception as e:
        return f"Could not clear the current output selection: {e}"

    case_code = ret_code(setup.SetCaseSelectedForOutput(case_or_combo_name))
    if case_code == 0:
        return ""

    combo_code = ret_code(setup.SetComboSelectedForOutput(case_or_combo_name))
    if combo_code == 0:
        return ""

    return (
        f"'{case_or_combo_name}' was not accepted as a load case (code {case_code}) "
        f"or a load combination (code {combo_code}). Check the exact name in ETABS "
        f"under Define > Load Cases / Load Combinations."
    )
