"""eclib overflow markers on the BioLogic live plots, Bokeh and Reflex.

The flags (_Ioverflow, _Eoverflow, _Saturation) are copied onto every row of
a poll; non-zero means set (EC-Lab Development Package manual).
"""

import asyncio
from types import SimpleNamespace

import numpy as np
from bokeh.document import Document
from bokeh.models import GroupFilter, HoverTool

from helao.deploy.hte.servers.biologic.overflow import FLAGS, flag_masks

SERV_KEY = "PSTAT"
IOVF = [0, 1, 0, 1]
EOVF = [0, 0, 1, 1]
SAT = [0, 0, 0, 1]


class _FakeVis:
    def __init__(self, doc):
        self.doc = doc
        self.server_cfg = {"params": {}}
        self.world_cfg = {"servers": {SERV_KEY: {"host": "127.0.0.1", "port": 8004}}}


def _bokeh_vis():
    from helao.deploy.hte.servers.biologic.bokeh import biologic_vis

    async def _make():
        vis = biologic_vis.C_vis(_FakeVis(Document()), SERV_KEY)
        vis.IOloop_data_run = False
        vis.IOtask.cancel()
        return vis

    return asyncio.run(_make())


def _package(flags=True):
    n = len(IOVF)
    row = {"t_s": list(range(n)), "Ewe_V": [0.0] * n, "I_A": [1e-3] * n}
    if flags:
        row |= {"_Ioverflow": IOVF, "_Eoverflow": EOVF, "_Saturation": SAT}
    row["channel"] = [0] * n
    return SimpleNamespace(
        action_name="run_CA",
        action_uuid="a1",
        datamodel=SimpleNamespace(status="active", data={"a1": row}),
    )


def test_first_set_flag_wins_and_missing_or_nan_is_unset():
    masks = flag_masks(
        {"_Ioverflow": IOVF, "_Eoverflow": EOVF, "_Saturation": [np.nan, "NaN", 0, 1]},
        4,
    )
    assert list(masks) == list(FLAGS)
    assert masks["I overflow"].tolist() == [False, True, False, True]
    assert masks["E overflow"].tolist() == [False, False, True, False]
    assert not masks["saturation"].any()
    assert not any(m.any() for m in flag_masks({}, 3).values())


def test_bokeh_streams_a_category_per_point():
    vis = _bokeh_vis()
    vis.add_points([_package()])
    data = vis.channel_datasources[0].data
    assert list(data["ovl"]) == ["", "I overflow", "E overflow", "I overflow"]
    assert "_Ioverflow" not in vis.xaxis_selector_group.options


def test_bokeh_without_flag_columns_marks_nothing():
    vis = _bokeh_vis()
    vis.add_points([_package(flags=False)])
    assert list(vis.channel_datasources[0].data["ovl"]) == [""] * 4


def test_bokeh_draws_one_filtered_scatter_per_flag_and_one_hover():
    vis = _bokeh_vis()
    vis.add_points([_package()])
    vis._add_plots(0)
    plot = vis.channel_plots[0]
    groups = [
        r.view.filter.group
        for r in plot.renderers
        if isinstance(r.view.filter, GroupFilter)
    ]
    assert groups == list(FLAGS)
    assert sum(isinstance(t, HoverTool) for t in plot.tools) == 1


def test_reflex_markers_keep_stable_labels():
    from helao.deploy.hte.servers.biologic.reflex.biologic_vis import (
        overflow_markers,
    )

    marks, note = overflow_markers(
        {"t_s": np.arange(4.0), "_Ioverflow": np.array(IOVF, dtype=float)}
    )
    assert [m[0] for m in marks] == list(FLAGS)
    assert marks[0][2].tolist() == [False, True, False, True]
    assert not marks[1][2].any()
    assert note == ""
    assert overflow_markers({"t_s": np.arange(2.0)}) == ([], "")


def test_reflex_figure_overlays_flagged_points():
    from helao.deploy.hte.servers.biologic.reflex import biologic_vis

    snapshot = {
        "t_s": np.arange(4.0),
        "I_A": np.array([1.0, 2.0, 3.0, 4.0]),
        "_Ioverflow": np.array(IOVF, dtype=float),
    }
    me = SimpleNamespace(x_column="t_s", y_column="I_A")
    figures = biologic_vis.STATE_BASE._figures(me, snapshot)
    by_label = {t["label"]: t for t in figures[0][1]}
    mark = by_label["I overflow"]
    assert mark["kind"] == "scatter"
    assert np.isnan(mark["y"][0]) and mark["y"][1] == 2.0
