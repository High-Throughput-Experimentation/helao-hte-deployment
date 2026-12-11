"""NativeGalilMotion.setaxisref_switches against a simulated controller.

The simulator keeps per-axis ``_SC``/``_BG``/``_LF``/``_LR``/``_HM`` state and
answers ``MG`` reads from it, so the phase checks (limit seek, homed stop code,
back-off, zero) run without gclib or a controller.
"""

import asyncio
import re
from typing import Optional

import pytest

from helao.core.error import ErrorCodes
from helao.deploy.hte.servers.galil_motion import galil_motion_native
from helao.deploy.hte.servers.galil_motion.galil_motion_native import NativeGalilMotion


class SimController:
    """Command channel whose ``BG`` outcome per move type is scripted.

    ``outcomes`` maps a move kind (``JG``, ``HM``, ``PR``) to the stop code the
    axis ends with; a list is consumed one ``BG`` at a time. ``busy_polls`` is
    how many ``_BG`` reads report motion after each ``BG``.
    """

    def __init__(
        self,
        axes="A",
        outcomes: Optional[dict] = None,
        busy_polls: int = 0,
        on_reverse_limit=(),
    ):
        self.commands: list = []
        self.closed = False
        self.outcomes = {"JG": 3, "HM": 10, "PR": 1}
        self.outcomes.update(outcomes or {})
        self.busy_polls = busy_polls
        self.state = {
            axl: {
                "SC": 1,
                "BG": 0,
                "LF": 1,
                "LR": 0 if axl in on_reverse_limit else 1,
                "HM": 1,
                "pending": None,
                "busy": 0,
            }
            for axl in axes
        }

    def open(self, connection_string: str) -> None:
        pass

    def close(self) -> None:
        self.closed = True

    def download_program(self, program: str) -> None:
        pass

    def info(self) -> str:
        return "sim"

    def version(self) -> str:
        return "sim-1.0"

    def _outcome(self, kind: str) -> int:
        out = self.outcomes[kind]
        return out.pop(0) if isinstance(out, list) else out

    def command(self, cmd: str) -> str:
        self.commands.append(cmd)
        m = re.fullmatch(r"MG _(SC|BG|LF|LR|HM|MO)([A-H])", cmd)
        if m:
            reg, axl = m.groups()
            if reg == "MO":
                return "0"
            st = self.state[axl]
            if reg == "BG":
                if st["busy"] > 0:
                    st["busy"] -= 1
                    return "1"
                return "0"
            return f"{st[reg]}.0000"
        m = re.fullmatch(r"(JG|HM|PR)([A-H]).*", cmd)
        if m:
            self.state[m.group(2)]["pending"] = m.group(1)
            return ""
        m = re.fullmatch(r"BG([A-H])", cmd)
        if m:
            st = self.state[m.group(1)]
            sc = self._outcome(st["pending"])
            st["SC"] = sc
            st["busy"] = self.busy_polls
            st["LR"] = 0 if sc == 3 else 1
            st["LF"] = 0 if sc == 2 else 1
            return ""
        if cmd == "TC1":
            return "0 No error"
        return "0"


CFG = {
    "axis_id": {"x": "A"},
    "galil_ip_str": "10.0.0.1",
    "count_to_mm": {"A": 0.001},
    "axis_zero": {"A": 5.0},
    "def_speed_count_sec": 10000,
    "max_speed_count_sec": 25000,
    "timeout": 5,
}


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch):
    monkeypatch.setattr(galil_motion_native, "_SWITCH_REF_POLL_S", 0.0)


def _drv(sim: SimController, config: Optional[dict] = None):
    d = NativeGalilMotion(config or dict(CFG), channel=sim)
    d.connect()
    sim.commands.clear()
    return d


def _moves(sim: SimController) -> list:
    queries = ("MG ", "TC", "TP", "PA ?")
    return [c for c in sim.commands if not c.startswith(queries)]


def test_references_from_the_reverse_limit_and_zeros():
    sim = SimController()
    d = _drv(sim)
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.none]
    assert _moves(sim) == [
        "JGA=-10000",
        "BGA",
        "SPA=25000",
        "HMA",
        "BGA",
        "SPA=25000",
        "PRA=-2000",
        "BGA",
        "SPA=1000",
        "HMA",
        "BGA",
        "SPA=10000",
        "PRA=5000",
        "BGA",
        "DPA=0",
    ]
    assert [p["phase"] for p in out["phases"]] == [
        "seek reverse limit",
        "fast home",
        "back off",
        "slow home",
        "move to axis_zero",
        "zero",
    ]
    assert d.motor_busy is False


def test_forward_approach_jogs_and_backs_off_positive():
    sim = SimController(outcomes={"JG": 2})
    d = _drv(sim)
    out = asyncio.run(d.setaxisref_switches(approach="forward"))
    assert out["err_code"] == [ErrorCodes.none]
    assert "JGA=10000" in sim.commands
    assert "PRA=2000" in sim.commands


def test_skips_the_seek_when_already_on_the_approach_limit():
    sim = SimController(on_reverse_limit="A")
    d = _drv(sim)
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.none]
    assert not any(c.startswith("JG") for c in sim.commands)
    assert out["switches_before"]["A"]["reverse_limit"] is True


def test_homing_that_ends_on_a_limit_aborts_before_zeroing():
    sim = SimController(outcomes={"HM": 2})
    d = _drv(sim)
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.motor]
    assert out["phases"][-1]["phase"] == "fast home"
    assert out["phases"][-1]["axes"]["A"]["stop_code"] == 2
    assert not any(c.startswith("DP") for c in sim.commands)
    assert d.motor_busy is False


def test_seek_that_does_not_reach_the_limit_aborts():
    sim = SimController(outcomes={"JG": 4})
    d = _drv(sim)
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.motor]
    assert not any(c.startswith(("HM", "DP")) for c in sim.commands)


def test_back_off_that_reaches_the_limit_aborts():
    sim = SimController(outcomes={"PR": 3})
    d = _drv(sim)
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.motor]
    assert out["phases"][-1]["phase"] == "back off"
    assert not any(c.startswith("DP") for c in sim.commands)


def test_waits_on_BG_through_a_homing_pause():
    # _BG reads 1 for three polls after every BG; the next phase must not be
    # sent until it reads 0, whatever the stop code says meanwhile.
    sim = SimController(busy_polls=3)
    d = _drv(sim)
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.none]
    first_bg = sim.commands.index("BGA")
    next_move = sim.commands.index("SPA=25000", first_bg)
    polls = sim.commands[first_bg:next_move].count("MG _BGA")
    assert polls >= 4


def test_motion_that_never_finishes_halts_and_times_out():
    sim = SimController(busy_polls=10**9)
    d = _drv(sim, dict(CFG, timeout=0.01))
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.timeout]
    assert "STA" in sim.commands
    assert not any(c.startswith("DP") for c in sim.commands)


def test_rejected_begin_is_a_motor_error():
    class Rejecting(SimController):
        def command(self, cmd):
            if cmd == "HMA":
                self.commands.append(cmd)
                raise RuntimeError("question mark returned by controller")
            return super().command(cmd)

    sim = Rejecting()
    d = _drv(sim)
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.motor]
    assert "TC1" in sim.commands
    assert not any(c.startswith("DP") for c in sim.commands)


class FlakyReads(SimController):
    """Answers ``?`` to the first ``fails`` matching status reads."""

    def __init__(self, read: str, fails: int, **kw):
        super().__init__(**kw)
        self.read, self.fails = read, fails

    def command(self, cmd):
        if cmd == self.read and self.fails > 0:
            self.fails -= 1
            self.commands.append(cmd)
            raise RuntimeError("question mark returned by controller")
        return super().command(cmd)


@pytest.fixture
def _no_retry_sleep(monkeypatch):
    monkeypatch.setattr(galil_motion_native, "_MG_RETRY_S", 0.0)


def test_a_rejected_status_read_is_retried(_no_retry_sleep):
    sim = FlakyReads("MG _BGA", fails=2, busy_polls=1)
    d = _drv(sim)
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.none]
    assert "error" not in out
    assert sim.commands.count("TC1") == 2
    assert "DPA=0" in sim.commands


def test_a_read_that_keeps_failing_halts_and_ends_with_an_error(_no_retry_sleep):
    sim = FlakyReads("MG _BGA", fails=10**9)
    d = _drv(sim)
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.motor]
    assert "MG _BGA failed 3 times" in out["error"]
    assert sim.commands.count("MG _BGA") == 3
    assert sim.commands[-1] == "STA"
    assert not any(c.startswith("DP") for c in sim.commands)
    assert d.motor_busy is False


def test_zero_axis_zero_skips_the_move():
    sim = SimController()
    d = _drv(sim, dict(CFG, axis_zero={"A": 0.0}))
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.none]
    assert "PRA=0" not in sim.commands
    assert "DPA=0" in sim.commands


def test_two_axes_run_in_parallel_and_fail_independently():
    sim = SimController(axes="AB", outcomes={"HM": [10, 3]})
    cfg = dict(
        CFG,
        axis_id={"x": "A", "y": "B"},
        count_to_mm={"A": 0.001, "B": 0.001},
        axis_zero={"A": 0.0, "B": 0.0},
    )
    d = _drv(sim, cfg)
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.none, ErrorCodes.motor]
    assert not any(c.startswith("DP") for c in sim.commands)


def test_missing_axis_zero_refuses_without_moving():
    sim = SimController()
    cfg = dict(CFG)
    cfg.pop("axis_zero")
    d = _drv(sim, cfg)
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.not_available]
    assert _moves(sim) == []


def test_busy_driver_returns_in_progress():
    sim = SimController()
    d = _drv(sim)
    d.motor_busy = True
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.in_progress]
    assert _moves(sim) == []


def test_disabled_controller_returns_error():
    sim = SimController()
    cfg = dict(CFG)
    cfg.pop("galil_ip_str")
    d = _drv(sim, cfg)
    assert asyncio.run(d.setaxisref_switches()) == "error"


class FailsAfterZero(SimController):
    """Accepts the whole sequence, then answers ``?`` to every read after DP."""

    def command(self, cmd):
        if cmd.startswith("MG ") and any(c.startswith("DP") for c in self.commands):
            self.commands.append(cmd)
            raise RuntimeError("question mark returned by controller")
        return super().command(cmd)


def test_a_failed_read_back_after_zeroing_is_not_a_motor_error(_no_retry_sleep):
    sim = FailsAfterZero()
    d = _drv(sim)
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.none]
    assert out["zeroed"] == ["A"]
    assert out["error"].startswith("read-back:")
    assert out["switches_after"] is None
    assert d.motor_busy is False


def test_a_rejected_zero_reports_which_axes_were_already_zeroed():
    class RejectsDPB(SimController):
        def command(self, cmd):
            if cmd == "DPB=0":
                self.commands.append(cmd)
                raise RuntimeError("question mark returned by controller")
            return super().command(cmd)

    sim = RejectsDPB(axes="AB")
    cfg = dict(
        CFG,
        axis_id={"x": "A", "y": "B"},
        count_to_mm={"A": 0.001, "B": 0.001},
        axis_zero={"A": 5.0, "B": 5.0},
    )
    d = _drv(sim, cfg)
    out = asyncio.run(d.setaxisref_switches())
    assert out["err_code"] == [ErrorCodes.motor, ErrorCodes.motor]
    assert out["zeroed"] == ["A"]
    assert "DPA=0" in sim.commands and "STB" in sim.commands


@pytest.mark.parametrize(
    "kwargs",
    [
        {"slow_speed": 0},
        {"slow_speed": 0.5},
        {"slow_speed": -5},
        {"backoff_mm": 0.0},
        {"backoff_mm": -2.0},
    ],
)
def test_non_positive_slow_speed_or_backoff_is_refused_without_moving(kwargs):
    sim = SimController()
    d = _drv(sim)
    out = asyncio.run(d.setaxisref_switches(**kwargs))
    assert out["err_code"] == [ErrorCodes.cmd_error]
    assert _moves(sim) == []
    assert d.motor_busy is False


def test_the_limit_seek_deadline_follows_axis_travel_mm():
    """A seek that never reaches the limit times out after the travel time.

    10 um of travel at 10000 counts/s is about a millisecond; the flat
    ``timeout`` is ten minutes, so the run only finishes in time if the
    deadline comes from ``axis_travel_mm``.
    """
    sim = SimController(busy_polls=10**9)
    d = _drv(sim, dict(CFG, timeout=600, timeout_margin=0, axis_travel_mm={"x": 0.01}))

    async def run():
        return await asyncio.wait_for(d.setaxisref_switches(), timeout=5)

    out = asyncio.run(run())
    assert out["err_code"] == [ErrorCodes.timeout]
    assert out["phases"][-1]["phase"] == "seek reverse limit"
    assert not any(c.startswith("DP") for c in sim.commands)


def test_a_status_read_retry_does_not_block_the_event_loop(monkeypatch):
    monkeypatch.setattr(galil_motion_native, "_MG_RETRY_S", 0.05)
    sim = FlakyReads("MG _BGA", fails=2, busy_polls=1)
    d = _drv(sim)
    ticks = []

    async def ticker():
        while True:
            ticks.append(1)
            await asyncio.sleep(0.005)

    async def run():
        t = asyncio.create_task(ticker())
        out = await d.setaxisref_switches()
        t.cancel()
        return out

    out = asyncio.run(run())
    assert out["err_code"] == [ErrorCodes.none]
    # Two 50 ms retry waits: a blocking sleep would leave the ticker at ~1.
    assert len(ticks) >= 10


def test_a_cancelled_request_halts_the_axes():
    sim = SimController(busy_polls=10**9)
    d = _drv(sim, dict(CFG, timeout=600))

    async def run():
        task = asyncio.create_task(d.setaxisref_switches())
        while not any(c.startswith("BG") for c in sim.commands):
            await asyncio.sleep(0)
        await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert sim.commands[-1] == "STA"
    assert not any(c.startswith("DP") for c in sim.commands)
    assert d.motor_busy is False
