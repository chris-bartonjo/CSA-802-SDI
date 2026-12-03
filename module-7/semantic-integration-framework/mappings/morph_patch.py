"""Work-around for a bug in Morph-KGC 2.10.0.

When a mapping function returns a literal, Morph-KGC escapes a column called 'reference_results' instead of the
function output. That column only exists if an earlier template created it, so mappings whose subject is also a
function stop with KeyError, and in other cases the function output is never escaped. The corrected version
below escapes the function output itself. It also drops rows where the function returned None, which
Morph-KGC would otherwise write out as the text "None". Call apply() before morph_kgc.materialize().
"""
import morph_kgc.materializer as M
from morph_kgc.fnml.fnml_executer import execute_fnml

def _escape(col):
    return (col.str.replace("\\", "\\\\", regex=False).str.replace("\n", "\\n", regex=False)
            .str.replace("\r", "\\r", regex=False).str.replace('"', '\\"', regex=False))


def _fixed(results_df, fnml_execution, fnml_df, config, position, termtype=M.RML_LITERAL, datatype=""):
    results_df = execute_fnml(results_df, fnml_df, fnml_execution, config)
    keep = results_df[fnml_execution].notna() & (results_df[fnml_execution].astype(str) != "None")
    results_df = results_df[keep].copy()
    col = results_df[fnml_execution].astype(str)
    if termtype.strip() == M.RML_IRI:
        results_df[position] = "<" + col.str.strip() + ">"
    elif termtype.strip() == M.RML_BLANK_NODE:
        results_df[position] = "_:" + col
    else:
        if datatype == M.XSD_INTEGER:
            col = col.astype(float).astype(int).astype(str)
        results_df[fnml_execution] = _escape(col)
        results_df[position] = '"' + results_df[fnml_execution] + '"'
    return results_df


def apply():
    M._materialize_fnml_execution = _fixed
