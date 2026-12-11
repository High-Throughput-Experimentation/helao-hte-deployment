"""Reflex panel for a BioLogic potentiostat's per-action data.

Reflex port of ``servers/biologic/bokeh/biologic_vis.py``: one plot pair per
hardware channel -- the running action beside the previous one -- with
selectable x and y columns defaulting to the pair that suits the technique.
Channels are discovered from the ``channel`` column the packets carry, so a
station with any number of them is handled without configuration.
"""

__all__ = ["WS_PATH", "STATE_BASE", "COLUMNS", "AXIS_MAP", "build", "panel_id"]

import numpy as np

from helao.deploy.base.servers.reflex._pstat_panel import make_pstat_panel
from helao.deploy.hte.servers.biologic.overflow import FLAGS, flag_masks

WS_PATH = "ws_data"

#: Columns the BioLogic server streams. It reports impedance as R_ohm/X_ohm
#: rather than Gamry's Zreal/Zimag.
COLUMNS = ["t_s", "Ewe_V", "I_A", "P_W", "R_ohm", "X_ohm"]

#: Default axes per technique.
AXIS_MAP = {
    "run_CA": ("t_s", "I_A"),
    "run_CP": ("t_s", "Ewe_V"),
    "run_CV": ("Ewe_V", "I_A"),
    "run_OCV": ("t_s", "Ewe_V"),
    "run_PEIS": ("R_ohm", "X_ohm"),
    "run_CAOCV": ("t_s", "I_A"),
}


def overflow_markers(segment: dict) -> tuple:
    """One ``(label, color, mask)`` per eclib overflow flag, and no note.

    Labels are the bare flag names on every call, so the chart is not rebuilt
    when a flag appears. A segment without the flag columns (eclib2, olecom)
    gets no markers.
    """
    if not any(key in segment for key, _ in FLAGS.values()):
        return [], ""
    n = max(len(np.asarray(v)) for v in segment.values())
    masks = flag_masks(segment, n)
    return [(name, FLAGS[name][1], mask) for name, mask in masks.items()], ""


STATE_BASE, build, panel_id = make_pstat_panel(
    "biologic",
    "BioLogic",
    COLUMNS,
    AXIS_MAP,
    per_channel=True,
    markers=overflow_markers,
)
