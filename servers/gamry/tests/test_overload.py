"""Gamry overload decoder: active-low bits, one category per point.

Expected values come from station data (396 PSTAT .hlo files, 2026-12-07):
0x1FFF on normal points, 0x1BFC where |I| sits exactly on the range rail.
"""

import math

import numpy as np

from helao.deploy.hte.servers.gamry import dtaq
from helao.deploy.hte.servers.gamry.overload import (
    CATEGORIES,
    category,
    category_masks,
    cleared_bits,
)


def test_normal_point_has_no_cleared_bits():
    assert cleared_bits(0x1FFF) == []
    assert category(8191.0) is None


def test_cleared_bits_are_active_low():
    assert cleared_bits(0x1BFC) == [0, 1, 10]


def test_rail_wins_over_warning_bits():
    # bits 0, 1 and 10 cleared together: current clipped at the rail
    assert category(0x1BFC) == "I at rail"


def test_each_category():
    assert category(0x1FFE) == "I range warning"  # bit 0
    assert category(0x1BF3) == "I at rail"  # status bits do not hide it
    assert category(0x1FEF) == "other"  # bit 4


def test_status_bits_alone_are_not_overload():
    # ecms3 CA at IERange 9-11, front-panel overload light off: most points
    # read 0x1FF3 (bits 2, 3) or 0x17F3 (bits 2, 3, 11).
    for code in (0x1FF3, 0x1FFB, 0x17F3, 0x17FF):
        assert category(code) is None
    assert not any(m.any() for m in category_masks([0x1FF3, 0x17F3]).values())


def test_missing_values_have_no_category():
    assert category(None) is None
    assert category(math.nan) is None
    assert category("NaN") is None


def test_values_that_are_not_a_13_bit_code_have_no_category():
    # A misaligned column hands over an IERange index or 0, which would
    # otherwise read as "bit 10 cleared" on every point.
    assert category(9.0) is None
    assert category(0) is None
    assert category(0x2000) is None
    assert category(0x13F0) == "I at rail"  # lowest code seen at a station


def test_vectorized_masks_match_the_scalar_rules_on_every_code():
    codes = np.concatenate([np.arange(0, 0x2002, dtype=float), [np.nan, -1.0]])
    masks = category_masks(codes)
    expected = [category(c) for c in codes]
    got = [next((n for n, m in masks.items() if m[i]), None) for i in range(len(codes))]
    assert got == expected


def test_masks_cover_every_category_even_when_empty():
    masks = category_masks(np.array([8191.0, 0x1BFC, 0x1FFE, np.nan]))
    assert list(masks) == list(CATEGORIES)
    assert masks["I at rail"].tolist() == [False, True, False, False]
    assert masks["I range warning"].tolist() == [False, False, True, False]
    assert not masks["other"].any()


def test_chrono_columns_follow_the_manual():
    # Toolkit Reference Manual, IGamryDtaqChrono Cook: Time, Vf, Vu, Im, Q,
    # Vsig, Ach, IERange, Overload, StopTest. A missing Q shifted every label
    # after I_A by one column.
    expected = [
        "t_s",
        "Ewe_V",
        "Vu",
        "I_A",
        "Q_C",
        "Vsig",
        "Ach_V",
        "IERange",
        "Overload_HEX",
        "StopTest",
    ]
    assert dtaq.DTAQ_CHRONOA.output_keys == expected
    assert dtaq.DTAQ_CHRONOP.output_keys == expected
