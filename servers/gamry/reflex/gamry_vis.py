"""Reflex panel for a Gamry potentiostat's per-action data.

Reflex port of ``servers/gamry/bokeh/gamry_vis.py``: the running action's trace
beside the previous action's, with selectable x and y columns defaulting to
the pair that suits the technique. Named for the same ``action_vis`` config
value the Bokeh module answers to, so a station needs no config change.
"""

__all__ = ["WS_PATH", "STATE_BASE", "COLUMNS", "AXIS_MAP", "build", "panel_id"]

import numpy as np

from helao.deploy.base.servers.reflex._pstat_panel import make_pstat_panel
from helao.deploy.hte.servers.gamry.overload import CATEGORIES, category_masks

WS_PATH = "ws_data"

#: Columns the Gamry server streams, and the order the selectors offer them.
COLUMNS = ["t_s", "Ewe_V", "I_A", "Zreal", "Zimag", "Zfreq", "Zphz"]

#: Default axes per technique. Gamry reports impedance as Zreal/Zimag.
AXIS_MAP = {
    "run_CA": ("t_s", "I_A"),
    "run_CP": ("t_s", "Ewe_V"),
    "run_CV": ("Ewe_V", "I_A"),
    "run_OCV": ("t_s", "Ewe_V"),
    "run_RCA": ("t_s", "I_A"),
    "run_LSV": ("Ewe_V", "I_A"),
    "run_PEIS": ("Zreal", "Zimag"),
    "run_GEIS": ("Zreal", "Zimag"),
}

#: Raw codes named in the chart heading, so a provisional category name never
#: hides the code behind it (see ``overload.py``).
MAX_NOTE_CODES = 4


def overload_markers(segment: dict) -> tuple:
    """One ``(label, color, mask)`` per overload category, plus a heading note.

    Labels are the bare category names on every call, so the chart is not
    rebuilt when a code appears. The note names up to :data:`MAX_NOTE_CODES`
    raw hex codes flagged in the segment, e.g. ``"overload 1BFC, 1FFE"``.
    """
    codes = segment.get("Overload_HEX")
    if codes is None:
        return [], ""
    codes = np.asarray(codes, dtype=float)
    masks = category_masks(codes)
    marks = [(name, CATEGORIES[name][1], mask) for name, mask in masks.items()]
    flagged = np.logical_or.reduce(list(masks.values()))
    # np.unique, not a set over the points: this runs every tick on the
    # whole window, and most points can be flagged (see category_masks).
    seen = [f"{int(c):X}" for c in np.unique(codes[flagged])]
    note = ""
    if seen:
        more = " ..." if len(seen) > MAX_NOTE_CODES else ""
        note = f"overload {', '.join(seen[:MAX_NOTE_CODES])}{more}"
    return marks, note


STATE_BASE, build, panel_id = make_pstat_panel(
    "gamry", "Gamry", COLUMNS, AXIS_MAP, per_channel=False, markers=overload_markers
)
