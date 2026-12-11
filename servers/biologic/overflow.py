"""Decode the BioLogic eclib overflow flags into marker categories.

The EC-Lab Development Package manual documents three int32 flags in
``TCurrentValues``: ``Eoverflow`` ("Potential overflow"), ``Ioverflow``
("Current overflow") and ``Saturation`` ("E or/and I saturation"). The eclib
driver copies them onto every row of a poll as ``_Eoverflow``, ``_Ioverflow``
and ``_Saturation`` (``biologic/driver.py``), so a flag marks a whole poll,
not a single point. The eclib2 and olecom backends emit none of these columns,
and their plots get no markers.
"""

__all__ = ["FLAGS", "flag_masks"]

import numpy as np

from helao.ui.shared.palette import CONDITION_MARKERS

#: Category -> (data column, marker colour), most severe first. A point with
#: several flags set takes the first.
FLAGS = {
    "I overflow": ("_Ioverflow", CONDITION_MARKERS[0]),
    "E overflow": ("_Eoverflow", CONDITION_MARKERS[1]),
    "saturation": ("_Saturation", CONDITION_MARKERS[2]),
}


def flag_masks(columns: dict, n: int) -> dict:
    """One boolean mask of length ``n`` per category, every category present.

    A flag is set when its value is finite and non-zero; a missing column,
    NaN or the ``"NaN"`` pad string is not set. Vectorized: the Reflex panel
    calls this on every tick over the whole window (see gamry/overload.py).
    """
    taken = np.zeros(n, dtype=bool)
    masks = {}
    for name, (key, _) in FLAGS.items():
        mask = np.zeros(n, dtype=bool)
        values = columns.get(key)
        if values is not None:
            values = np.asarray(values, dtype=float)[:n]
            mask[: len(values)] = np.isfinite(values) & (values != 0)
        mask &= ~taken
        taken |= mask
        masks[name] = mask
    return masks
