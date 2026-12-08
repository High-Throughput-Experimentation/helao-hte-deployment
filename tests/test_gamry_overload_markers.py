"""Overload markers on the Gamry live plots, Bokeh and Reflex.

0x1FFF is a normal point; 0x1BFC is |I| on the range rail (overload.py).
"""

import asyncio
from types import SimpleNamespace

import numpy as np
from bokeh.document import Document
from bokeh.models import GroupFilter, HoverTool

SERV_KEY = "PSTAT"
CODES = [8191.0, 7164.0, 8190.0, 8191.0]


class _FakeVis:
    def __init__(self, doc):
        self.doc = doc
        self.server_cfg = {"params": {}}
        self.world_cfg = {"servers": {SERV_KEY: {"host": "127.0.0.1", "port": 8004}}}


def _bokeh_vis():
    from helao.deploy.hte.servers.gamry.bokeh import gamry_vis

    async def _make():
        vis = gamry_vis.C_vis(_FakeVis(Document()), SERV_KEY)
        vis.IOloop_data_run = False
        vis.IOtask.cancel()
        return vis

    return asyncio.run(_make())


def _package(codes):
    n = len(codes)
    return SimpleNamespace(
        action_name="run_CA",
        action_uuid="a1",
        datamodel=SimpleNamespace(
            status="active",
            data={
                "a1": {
                    "t_s": list(range(n)),
                    "Ewe_V": [0.0] * n,
                    "I_A": [1e-3] * n,
                    "Overload_HEX": list(codes),
                    "StopTest": [0.0] * n,
                }
            },
        ),
    )


def test_bokeh_streams_a_category_per_point():
    vis = _bokeh_vis()
    vis.add_points([_package(CODES)])
    data = vis.datasource.data
    assert list(data["ovl"]) == ["", "I at rail", "I range warning", ""]
    # The overload code stays out of the axis selectors.
    assert "Overload_HEX" not in vis.xaxis_selector_group.options


def test_bokeh_draws_one_filtered_scatter_per_category_with_hex_hover():
    from helao.deploy.hte.servers.gamry.overload import CATEGORIES

    vis = _bokeh_vis()
    vis.add_points([_package(CODES)])
    groups = [
        r.view.filter.group
        for r in vis.plot.renderers
        if isinstance(r.view.filter, GroupFilter)
    ]
    assert groups == list(CATEGORIES)
    hovers = [t for t in vis.plot.tools if isinstance(t, HoverTool)]
    assert len(hovers) == 1
    assert "%X" in hovers[0].tooltips[0][1]


def test_bokeh_replot_does_not_stack_hover_tools():
    vis = _bokeh_vis()
    vis.add_points([_package(CODES)])
    vis._add_plots()
    assert sum(isinstance(t, HoverTool) for t in vis.plot.tools) == 1


def test_reflex_markers_keep_stable_labels_and_note_the_raw_codes():
    from helao.deploy.hte.servers.gamry.overload import CATEGORIES
    from helao.deploy.hte.servers.gamry.reflex.gamry_vis import overload_markers

    marks, note = overload_markers({"Overload_HEX": np.array(CODES)})
    assert [m[0] for m in marks] == list(CATEGORIES)
    assert [m[1] for m in marks] == [c for _, c in CATEGORIES.values()]
    assert marks[0][2].tolist() == [False, True, False, False]
    assert note == "overload 1BFC, 1FFE"
    assert overload_markers({"Overload_HEX": np.array([8191.0])})[1] == ""
    assert overload_markers({"t_s": np.array([0.0])}) == ([], "")


def test_reflex_figure_overlays_flagged_points_on_the_running_action():
    from helao.deploy.base.servers.reflex._pstat_panel import MARKER_SIZE
    from helao.deploy.hte.servers.gamry.reflex import gamry_vis

    snapshot = {
        "t_s": np.arange(4.0),
        "I_A": np.array([1.0, 2.0, 3.0, 4.0]),
        "Overload_HEX": np.array(CODES),
    }
    me = SimpleNamespace(x_column="t_s", y_column="I_A")
    figures = gamry_vis.STATE_BASE._figures(me, snapshot)
    heading, traces = figures[0]
    assert heading.endswith("overload 1BFC, 1FFE")
    by_label = {t["label"]: t for t in traces}
    rail = by_label["I at rail"]
    assert rail["kind"] == "scatter" and rail["size"] == MARKER_SIZE
    assert np.isnan(rail["y"][0]) and rail["y"][1] == 2.0
    # The line itself is untouched, and the previous action gets no markers.
    assert "kind" not in by_label["I_A"]
    assert all("kind" not in t for t in figures[1][1])


def test_plots_traces_honours_per_item_kind_and_colour():
    from helao.ui.reflex import plots

    payload = plots.traces(
        [
            {"label": "line", "x": [0.0, 1.0], "y": [0.0, 1.0]},
            {
                "label": "mark",
                "x": [0.0, 1.0],
                "y": [np.nan, 1.0],
                "kind": "scatter",
                "color": plots.series_color(5),
            },
        ]
    )
    kinds = [t["kind"] for t in payload.spec["traces"]]
    assert kinds[0] != kinds[1]
