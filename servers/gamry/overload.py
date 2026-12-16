"""Decode the Gamry ``Overload`` column into marker categories.

The Toolkit Reference Manual calls ``Overload`` only a "Hexadecimal number
representing overload status". Station data (396 PSTAT .hlo files, checked
2026-12-07) shows a 13-bit, **active-low** code: a normal point reads
``0x1FFF`` and a *cleared* bit marks a condition. That matches the 13
positions of the Framework's ``Over`` string, but no Gamry source maps bits to
positions, so the category names below are inferred from the data and are
provisional:

* bit 10 cleared (with bits 0 and 1): ``|I|`` is exactly on the range rail.
* bits 0, 1 alone: frequent, well below the rail.
* bits 2, 3, 11: status, not overload. ecms3 CA data (234 files, Nov-Dec
  2026) clears them on most points at IERange 9-11 with ``|I|`` at most half
  the range rail, while the front-panel overload light stays off. They are
  ignored (:data:`STATUS_BITS`); marking them put a marker on every CA point.

Markers carry the raw hex, so a wrong name never hides the code.
"""

__all__ = ["CATEGORIES", "STATUS_BITS", "category", "category_masks", "cleared_bits"]

import math

import numpy as np

from helao.ui.shared.palette import CONDITION_MARKERS

#: All 13 bits set: no condition flagged.
NORMAL = 0x1FFF

#: Smallest value read as a code: bit 12 set. Smaller values (an IERange
#: index, 0) come from a column that is not the overload code at all.
VALID_MIN = 0x1000

#: Bits that clear during normal operation at high IERange; never a marker.
STATUS_BITS = (2, 3, 11)

#: Category -> (cleared bits that select it, marker colour), most severe first.
#: A point with bits in several categories takes the first one.
CATEGORIES = {
    "I at rail": ((10,), CONDITION_MARKERS[0]),
    "I range warning": ((0, 1), CONDITION_MARKERS[2]),
    "other": (
        tuple(b for b in range(13) if b not in STATUS_BITS),
        CONDITION_MARKERS[3],
    ),
}


def cleared_bits(code) -> list[int]:
    """Bits of the 13-bit active-low code that are cleared, low bit first."""
    return [bit for bit in range(13) if not int(code) >> bit & 1]


def category(code):
    """Marker category for one ``Overload_HEX`` value, or ``None`` if normal.

    Missing values (``None``, NaN, the ``"NaN"`` pad string) have no category.
    """
    try:
        value = float(code)
    except (TypeError, ValueError):
        return None
    # ponytail: plausibility check, not a spec. Bit 12 was never cleared in
    # 275k station points, while a misaligned column (IERange, 0) clears it,
    # so such a value is not a code. Revisit if a real bit-12 flag turns up.
    if not math.isfinite(value) or not VALID_MIN <= value <= NORMAL:
        return None
    cleared = set(cleared_bits(value))
    for name, (bits, _) in CATEGORIES.items():
        if cleared & set(bits):
            return name
    return None


def category_masks(codes) -> dict:
    """One boolean mask per category, every category present, in order.

    Vectorized, and it must stay so: the Reflex panel calls this on every tick
    over the whole window (up to a million points), synchronously inside a
    state handler. A per-point Python loop here took 1.4 s per tick at 1M
    points, blocking the backend until the page froze and the frontend died.
    Same rules as :func:`category` (a test holds the two equal).
    """
    values = np.asarray(codes, dtype=float)
    with np.errstate(invalid="ignore"):
        valid = np.isfinite(values) & (values >= VALID_MIN) & (values <= NORMAL)
    ints = np.where(valid, values, NORMAL).astype(np.int64)
    cleared = ~ints & NORMAL
    taken = np.zeros(values.shape, dtype=bool)
    masks = {}
    for name, (bits, _) in CATEGORIES.items():
        select = sum(1 << bit for bit in bits)
        mask = valid & ((cleared & select) != 0) & ~taken
        taken |= mask
        masks[name] = mask
    return masks
