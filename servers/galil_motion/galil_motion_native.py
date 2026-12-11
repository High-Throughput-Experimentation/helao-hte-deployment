"""Native Galil motion driver over the command-channel port (P3a galil-3, native-1).

Unlike a delegating wrapper over the legacy ``Galil``, ``NativeGalilMotion`` OWNS
the motion logic: it issues
Galil command strings through a
:class:`~helao.deploy.hte.servers.galil_motion.galil_command_channel_port.GalilCommandChannel` and does
the coordinate/parse math itself, reusing the slice-1 ``TransformXY`` and slice-2
``JsonFileCalibrationStore``. Because the only vendor seam is the channel, the
command generation + TP/PA/SC parsing are unit-testable on Linux with a fake
channel; only the real gclib I/O is at-station.

native-1 implemented connect/lifecycle, the simple command verbs
(stop/motor_off/motor_on/reset_controller/estop) and the position/status
queries. native-2 added ``_motor_move`` (coordinate-transform move
orchestration: motor/plate/instr frames × relative/absolute/homing, speed
clamp, ``SP``/``PR|PA|HM``/``BG`` sequence, settle-poll) and ``setaxisref``
(homing). native-3 completes the full galil-server surface so this can be the
sole ``app.driver``: it is now a ``HelaoDriver`` (with ``stop``/``reset``) and
adds the public ``motor_move(active)``, ``motor_disconnect``, calibration-matrix
management (``save``/``update``/``reset_plate_transfermatrix``) and the
``solid_get_platemap``/``solid_get_samples_xy`` platemap lookups. All faithfully
ported from the legacy driver. gclib I/O + at-station validation are the gate.
"""

import asyncio
import json
import os
import time
from socket import gethostname
from typing import TYPE_CHECKING, Any, Optional

import numpy as np

from helao.core.drivers.helao_driver import (
    DriverResponse,
    DriverResponseType,
    DriverStatus,
    HelaoDriver,
)

if TYPE_CHECKING:
    from helao.hexagon.ports.hardware import DriverHostPort
from helao.core.error import ErrorCodes
from helao.core.models.sample import SolidSample
from helao.deploy.hte.servers.galil_motion.enum import (
    LimitSide,
    MoveModes,
    TransformationModes,
)
from helao.helpers import helao_logging as logging
from helao.hexagon.adapters.shared.calibration_store import JsonFileCalibrationStore
from helao.hexagon.domain.motion_transform import (
    TransformXY,
    plan_move_target,
    wants_counts,
)
from helao.deploy.hte.servers.galil_motion.galil_command_channel_port import (
    GalilChannelError,
    GalilCommandChannel,
)

__all__ = ["NativeGalilMotion"]

LOGGER = logging.make_logger(__file__) if logging.LOGGER is None else logging.LOGGER

_AXIS_LETTERS = "ABCDEFGH"
# Per-axis init register writes, verbatim from the legacy connect() sequence.
_AXIS_INIT = [("MT", 2), ("CE", 4), ("TW", 32000), ("SD", 256000)]

# Galil stop codes (_SC) read by setaxisref_switches.
_SC_DONE = 1
_SC_FWD_LIMIT = 2
_SC_REV_LIMIT = 3
_SC_HOMED = 10
_STOP_CODES = {
    0: "is still running",
    1: "stopped at its commanded position",
    2: "stopped on the forward limit switch",
    3: "stopped on the reverse limit switch",
    4: "stopped by a stop command (ST)",
    6: "stopped by the abort input",
    7: "stopped by an abort command",
    8: "stopped by off-on-error",
    9: "stopped after finding an edge (FE)",
    10: "stopped after homing (HM) or finding the index (FI)",
}
_SWITCH_REF_POLL_S = 0.25
# A status read (``MG _XXA``) is tried this many times before it counts as
# failed. The HISPEC2 DMC4143 has answered occasional valid reads with ``?``
# (TP, MG _SCA, MG _BGA, 2026-12-11); a read changes nothing on the
# controller, so trying it again is safe.
_MG_ATTEMPTS = 3
_MG_RETRY_S = 0.05


def _move_deadline(t_axes: list, margin: float, ceiling: float):
    """Return ``(estimate, deadline)`` in seconds for one move.

    ``t_axes`` holds each commanded axis's estimated time; ``None`` marks an axis
    whose time cannot be estimated (homing without ``axis_travel_mm``, or an
    absolute move with no known start), which sends the deadline to ``ceiling``.
    Otherwise ``deadline = min(max(t_axes) + margin, ceiling)``.
    """
    if any(t is None for t in t_axes):
        return None, ceiling
    estimate = max(t_axes, default=0)
    return estimate, min(estimate + margin, ceiling)


class NativeGalilMotion(HelaoDriver):
    """Galil motion driver implemented directly over a GalilCommandChannel.

    A ``HelaoDriver`` so the action server can construct it via
    ``driver_classes=[NativeGalilMotion]`` (ActionHost calls ``(config=...)``); the
    command channel defaults to the real gclib-backed channel when none is
    injected (tests inject a fake).
    """

    connect_on_startup = (
        True  # the host connects after _base_hook, before dyn_endpoints
    )

    def __init__(
        self,
        config: Optional[dict] = None,
        *,
        channel: Optional[GalilCommandChannel] = None,
        base_hook: Any = None,
        position_sink: Any = None,
    ):
        # Disconnected construct: no channel.open(), no gclib, no I/O here.
        super().__init__(config=config or {})
        self.config_dict = self.config
        if channel is None:
            # production default: the gclib channel named by `gclib_api`
            # (lazy gclib import, so this still constructs without gclib).
            from helao.deploy.hte.servers.galil_motion.galil_channels import (
                make_channel,
            )

            channel = make_channel(self.config_dict)
        self._channel: GalilCommandChannel = channel
        self._base_hook: "Optional[DriverHostPort]" = base_hook
        # Optional aligner position-notify queue (object with async `put`);
        # preserves the legacy query -> update_aligner feed. None = no feed.
        self._position_sink = position_sink

        self.axis_id = self.config_dict.get("axis_id", {})
        self.dflt_matrix = np.matrix([[1, 0, 0], [0, 1, 0], [0, 0, 1]])
        # aligner reads plate_transfermatrix; set to loaded/default in connect().
        self.plate_transfermatrix = self.dflt_matrix
        self.file_backup_transfermatrix: Optional[str] = None
        self.transform: Optional[TransformXY] = None
        self.galil_enabled: Optional[bool] = None
        self.motor_busy = False
        # aligner/motion compat lock (delegated by AlignerMotorContext); the
        # current _motor_move guards on motor_busy, not this.
        self.blocked = False

        # hard ceiling on the settle wait; each move's own deadline is its
        # estimated time plus the margin, capped at this (see _move_deadline)
        self.motor_timeout = self.config_dict.get("timeout", 1800)
        self.motor_timeout_margin = self.config_dict.get("timeout_margin", 30)
        self.motor_max_speed_count_sec = self.config_dict.get(
            "max_speed_count_sec", 25000
        )
        self.motor_def_speed_count_sec = self.config_dict.get(
            "def_speed_count_sec", 10000
        )
        self._speed = self.motor_def_speed_count_sec

    def set_position_sink(self, sink: Any) -> None:
        self._position_sink = sink

    def get_all_axis(self) -> list[str]:
        return [ax for ax in self.axis_id]

    def _is_estopped(self) -> bool:
        """Read the server estop flag via the base hook (legacy parity)."""
        asm = getattr(self._base_hook, "actionservermodel", None)
        return bool(getattr(asm, "estop", False))

    def _read_error_code(self) -> str:
        """Query the controller ``TC1`` (tell error code) for diagnostics.

        Galil returns a bare ``"?"`` on a rejected command; ``TC1`` yields the
        latched numeric code plus human text (e.g. ``"22 Begin not valid due to
        limit switch"``), which is otherwise discarded. Never raises — reading
        TC also clears the latched condition, which is fine inside error
        handling; returns a placeholder if the channel itself is unusable.
        """
        try:
            return self._channel.command("TC1").strip()
        except Exception:
            return "TC unavailable"

    # --- lifecycle --------------------------------------------------------
    def connect(self) -> DriverResponse:
        """Open the channel, run the axis-init sequence, and build the transform.

        Byte-identical command sequence to the legacy ``connect()``: ``PF 10.4``
        then, per configured axis letter, ``MG _MO<axl>`` -> ``SH<axl>`` if the
        motor is off, then the ``MT/CE/TW/SD`` register writes.
        """
        try:
            self._build_transform()
            galil_ip = self.config_dict.get("galil_ip_str", None)
            if not galil_ip:
                self.galil_enabled = False
                return DriverResponse(
                    response=DriverResponseType.success,
                    status=DriverStatus.uninitialized,
                )

            def _open_and_init():
                self._channel.open(f"{galil_ip} --direct -s ALL")
                self._channel.command("PF 10.4")
                for axl in self.axis_id.values():
                    q = self._channel.command(f"MG _MO{axl}")
                    if float(q) == 1:
                        self._channel.command(f"SH{axl}")
                    for ac, av in _AXIS_INIT:
                        self._channel.command(f"{ac}{axl}={av}")

            from helao.deploy.hte.servers.galil_motion.galil_channels import (
                connect_with_retry,
            )

            connect_with_retry(
                _open_and_init, self._channel, self.config_dict, "galil_motion"
            )
            self.galil_enabled = True
            return DriverResponse(
                response=DriverResponseType.success, status=DriverStatus.ok
            )
        except (GalilChannelError, Exception):
            LOGGER.error("Galil connect failed", exc_info=True)
            self.galil_enabled = False
            return DriverResponse(
                response=DriverResponseType.failed, status=DriverStatus.error
            )

    def _build_transform(self) -> None:
        """Load plate + instrument calibration and construct ``TransformXY``.

        Mirrors legacy connect(): plate matrix from
        ``<states_root>/<host>_last_plate_calib.json`` (default identity),
        instrument matrix from ``<db_root>/plate_calib/<host>_instrument_calib``
        or the config ``M_instr`` fallback.
        """
        helaodirs = getattr(self._base_hook, "helaodirs", None)
        states_root = getattr(helaodirs, "states_root", None)
        # legacy backup path used by update_plate_transfermatrix/save_transfermatrix
        self.file_backup_transfermatrix = (
            os.path.join(states_root, f"{gethostname().lower()}_last_plate_calib.json")
            if states_root is not None
            else None
        )
        store = JsonFileCalibrationStore(
            states_root=states_root,
            db_root=getattr(helaodirs, "db_root", None),
            hostname=gethostname().lower(),
        )
        plate = None
        if helaodirs is not None:
            plate = store.load_plate_calibration()
        if plate is None:
            LOGGER.warning(
                f"no plate calibration found at "
                f"{self.file_backup_transfermatrix!r}; falling back to the "
                f"identity plate transform -- motor targets may be "
                f"miscalibrated (place the plate_calib file and reconnect)"
            )
            plate = self.dflt_matrix
        else:
            store.save_plate_calibration(plate)
        self.plate_transfermatrix = plate
        LOGGER.info(f"plate_transfermatrix is: \n{self.plate_transfermatrix}")

        m_instr = None
        if helaodirs is not None:
            mplate = store.load_instrument_calibration()
            if mplate is not None:
                m_instr = self._convert_mplate_to_minstr(mplate.tolist())
        if m_instr is None:
            if "M_instr" in self.config_dict:
                LOGGER.info("Did not find refernce plate, loading Minstr from config")
            else:
                LOGGER.warning(
                    "no instrument calibration found and no config 'M_instr'; "
                    "falling back to the identity instrument transform"
                )
            m_instr = self.config_dict.get(
                "M_instr",
                [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]],
            )
        self.transform = TransformXY(m_instr, self.axis_id)
        self.transform.update_Mplatexy(Mxy=plate)
        LOGGER.info(f"Minstr is: {m_instr}")

    @staticmethod
    def _convert_mplate_to_minstr(mplate) -> list:
        """Embed a 3x3 plate matrix into a 4x4 instrument matrix (legacy parity)."""
        minstr = [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0, 0, 0, 1]]
        minstr[0][0:2] = mplate[0][0:2]
        minstr[1][0:2] = mplate[1][0:2]
        minstr[0][3] = mplate[0][2]
        minstr[1][3] = mplate[1][2]
        return minstr

    def get_status(self) -> DriverResponse:
        if not self.galil_enabled:
            return DriverResponse(
                response=DriverResponseType.success, status=DriverStatus.uninitialized
            )
        return DriverResponse(
            response=DriverResponseType.success,
            status=DriverStatus.busy if self.motor_busy else DriverStatus.ok,
        )

    def disconnect(self) -> DriverResponse:
        self.galil_enabled = False
        self._channel.close()
        return DriverResponse(
            response=DriverResponseType.success, status=DriverStatus.ok
        )

    def shutdown(self) -> set:
        self.galil_enabled = False
        self._channel.close()
        return {"shutdown"}

    async def stop(self) -> DriverResponse:
        """HelaoDriver ABC: abort motion on every axis (device stays enabled)."""
        try:
            await self.stop_axis(self.get_all_axis())
            return DriverResponse(
                response=DriverResponseType.success, status=DriverStatus.ok
            )
        except Exception:
            return DriverResponse(
                response=DriverResponseType.failed, status=DriverStatus.error
            )

    def reset(self) -> DriverResponse:
        """HelaoDriver ABC: force-close and reopen the connection."""
        self.disconnect()
        return self.connect()

    # --- queries (pure parse over the channel) ----------------------------
    async def query_axis_position(self, axis, *args, **kwargs) -> dict:
        """Query absolute positions in motor mm (legacy TP->PA->scale/map)."""
        if not self.galil_enabled:
            return {"ax": [], "position": []}
        if not isinstance(axis, list):
            axis = [axis]
        q_tp = self._channel.command("TP")
        cmd = "PA " + ",".join("?" for _ in range(len(q_tp.split(","))))
        q = self._channel.command(cmd)
        axlett = _AXIS_LETTERS[0 : len(q.split(","))]
        inv_axis_id = {d: v for v, d in self.axis_id.items()}
        ax_abc_to_xyz = {l: inv_axis_id[l] for l in axlett if l in inv_axis_id}
        count_to_mm = self.config_dict.get("count_to_mm", {})
        pos = {
            axl: float(r) * count_to_mm.get(axl, 0)
            for axl, r in zip(axlett, q.split(", "))
        }
        axpos = {ax_abc_to_xyz.get(k, None): p for k, p in pos.items()}
        ret_ax: list = []
        ret_position: list = []
        for ax in axis:
            if ax in axpos:
                ret_ax.append(ax)
                ret_position.append(axpos[ax])
            else:
                ret_ax.append(None)
                ret_position.append(None)
        await self._notify(
            {
                "ax": list(axpos.keys()),
                "position": list(axpos.values()),
            }
        )
        return {"ax": ret_ax, "position": ret_position}

    async def query_axis_position_counts(self, axis, *args, **kwargs) -> dict:
        """Query positions keeping the raw ``TP`` counts alongside the mm value.

        Same ``TP``/``PA`` exchange as :meth:`query_axis_position`, but the
        controller's integer is *retained* instead of being multiplied away:
        **one device sample, two renderings**. Never take a second sample to
        produce the other unit -- two round trips at two instants cannot
        describe one coordinate on a moving axis.

        mm is ``None``, never ``0.0``, for an axis with no ``count_to_mm``
        entry. Zero is a legitimate motor coordinate, so a missing scale
        rendered as ``0.0 mm`` is a confident lie.
        :meth:`query_axis_position` keeps its ``.get(axl, 0)`` default
        deliberately -- its return shape backs frozen action routes -- so the
        honest default lives here, in the new code, only.

        Side-effect free: unlike the other queries this one does not feed the
        aligner position sink. It exists for on-demand engineering reads, and
        the aligner's feed stays driven by the action-path queries.

        Returns:
            Dict ``{"ax": [...], "position": [...], "counts": [...]}`` with one
            entry per requested axis (``None`` in every list for an axis the
            controller did not report).
        """
        if not self.galil_enabled:
            return {"ax": [], "position": [], "counts": []}
        if not isinstance(axis, list):
            axis = [axis]
        q_tp = self._channel.command("TP")
        cmd = "PA " + ",".join("?" for _ in range(len(q_tp.split(","))))
        q = self._channel.command(cmd)
        axlett = _AXIS_LETTERS[0 : len(q.split(","))]
        inv_axis_id = {d: v for v, d in self.axis_id.items()}
        ax_abc_to_xyz = {l: inv_axis_id[l] for l in axlett if l in inv_axis_id}
        count_to_mm = self.config_dict.get("count_to_mm", {})
        raw = {axl: int(round(float(r))) for axl, r in zip(axlett, q.split(", "))}
        axcounts = {ax_abc_to_xyz.get(k, None): c for k, c in raw.items()}
        axpos = {}
        for axl, c in raw.items():
            # P8: `.get(axl)` -> None for a missing scale, NOT `.get(axl, 0)`.
            scale = count_to_mm.get(axl)
            axpos[ax_abc_to_xyz.get(axl, None)] = None if scale is None else c * scale
        ret_ax: list = []
        ret_position: list = []
        ret_counts: list = []
        for ax in axis:
            if ax in axcounts:
                ret_ax.append(ax)
                ret_position.append(axpos[ax])
                ret_counts.append(axcounts[ax])
            else:
                ret_ax.append(None)
                ret_position.append(None)
                ret_counts.append(None)
        return {"ax": ret_ax, "position": ret_position, "counts": ret_counts}

    async def query_axis_moving(self, axis, *args, **kwargs) -> dict:
        """Classify each axis moving/stopped from the ``SC`` stop-code register."""
        if not self.galil_enabled:
            return {"motor_status": [], "err_code": ErrorCodes.not_available}
        q = self._channel.command("SC")
        axlett = _AXIS_LETTERS[0 : len(q.split(","))]
        if not isinstance(axis, list):
            axis = [axis]
        ret_status: list = []
        ret_err_code: list = []
        qdict = dict(zip(axlett, q.split(", ")))
        for ax in axis:
            if ax in self.axis_id:
                axl = self.axis_id.get(ax, None)
                if axl in qdict:
                    r = qdict[axl]
                    # legacy: 0 -> "moving", 1 -> "stopped", else -> "stopped";
                    # err_code none in all three branches.
                    ret_status.append("moving" if int(r) == 0 else "stopped")
                    ret_err_code.append(ErrorCodes.none)
                else:
                    ret_status.append("invalid")
                    ret_err_code.append(ErrorCodes.unspecified)
            else:
                ret_status.append("invalid")
                ret_err_code.append(ErrorCodes.not_available)
        msg = {"motor_status": ret_status, "err_code": ret_err_code}
        await self._notify(msg)
        return msg

    # --- simple command verbs ---------------------------------------------
    async def stop_axis(self, axis) -> dict:
        """Halt the listed axes (``ST``) without disabling motors."""
        if self.galil_enabled:
            if not isinstance(axis, list):
                axis = [axis]
            for ax in axis:
                if ax in self.axis_id:
                    self._channel.command(f"ST{self.axis_id[ax]}")
        ret = await self.query_axis_moving(axis=axis)
        ret.update(await self.query_axis_position(axis=axis))
        return ret

    async def motor_off(self, axis, *args, **kwargs) -> dict:
        """Stop + de-energize (``ST`` then ``MO``) the listed motors."""
        if self.galil_enabled:
            if not isinstance(axis, list):
                axis = [axis]
            for ax in axis:
                if ax not in self.axis_id:
                    continue
                axl = self.axis_id[ax]
                for cmd in (f"ST{axl}", f"MO{axl}"):
                    self._channel.command(cmd)
        ret = await self.query_axis_moving(axis=axis)
        ret.update(await self.query_axis_position(axis=axis))
        return ret

    async def motor_on(self, axis, *args, **kwargs) -> dict:
        """Re-enable (``SH``) the listed motors if currently off."""
        if self.galil_enabled:
            if not isinstance(axis, list):
                axis = [axis]
            for ax in axis:
                if ax not in self.axis_id:
                    continue
                axl = self.axis_id[ax]
                q = self._channel.command(f"MG _MO{axl}")
                if float(q) == 1:
                    for cmd in (f"ST{axl}", f"SH{axl}"):
                        self._channel.command(cmd)
        ret = await self.query_axis_moving(axis=axis)
        ret.update(await self.query_axis_position(axis=axis))
        return ret

    async def reset_controller(self):
        """Send the Galil ``RS`` reset command (device-level emergency reset)."""
        if self.galil_enabled:
            return self._channel.command("RS")
        return ""

    async def estop(self, switch: bool, *args, **kwargs) -> bool:
        """Engage the motion e-stop: stop + de-energize every axis."""
        if switch:
            await self.stop_axis(self.get_all_axis())
            await self.motor_off(self.get_all_axis())
        return switch

    # --- coordinate-transform move orchestration (native-2) ---------------
    async def _motor_move(
        self, d_mm, axis, speed, mode, transformation, units="mm"
    ) -> dict:
        """Busy-guarded wrapper: ``motor_busy`` is always cleared, even on error."""
        if self.motor_busy or not self.galil_enabled:
            return {
                "moved_axis": None,
                "speed": None,
                "accepted_rel_dist": None,
                "supplied_rel_dist": None,
                "err_dist": None,
                "err_code": ErrorCodes.in_progress,
                "counts": None,
            }
        self.motor_busy = True
        try:
            return await self._motor_move_unguarded(
                d_mm, axis, speed, mode, transformation, units
            )
        finally:
            self.motor_busy = False

    def _axis_time(self, ax, axl, mode, counts, speed, pre_mm) -> Optional[float]:
        """Estimated seconds for one commanded axis, ``None`` if unknowable.

        Relative: ``|counts| / speed``. Absolute: ``|counts - start| / speed``
        with the pre-move mm position converted by ``count_to_mm``. Homing, or an
        absolute move with no known start: the configured ``axis_travel_mm``
        worth of counts, else ``None``. No acceleration modelling.
        """
        if not speed or speed <= 0:
            return None
        scale = self.config_dict.get("count_to_mm", {}).get(axl)
        if mode == MoveModes.relative:
            return abs(counts) / speed
        if mode == MoveModes.absolute and scale and pre_mm.get(ax) is not None:
            return abs(counts - pre_mm[ax] / scale) / speed
        travel = self.config_dict.get("axis_travel_mm", {}).get(ax)
        if travel is not None and scale:
            return abs(travel / scale) / speed
        return None

    async def _motor_move_unguarded(
        self, d_mm, axis, speed, mode, transformation, units="mm"
    ) -> dict:
        """Transform coordinates, issue the per-axis move sequence, settle-poll.

        Faithful port of the legacy ``Galil._motor_move``: converts ``d_mm`` from
        the requested frame (motor/plate/instrument) to motor-axis counts via
        ``count_to_mm``, clamps speed, emits ``SP``/``PR|PA|HM``/``BG`` per axis,
        then polls ``query_axis_moving`` until every axis stops or the timeout
        fires. Same return dict + ErrorCodes semantics.

        ``units`` selects the domain of the supplied values and defaults to mm,
        so every existing caller is unaffected:

        - ``"mm"`` -- the historical path, byte-identical: value / count_to_mm,
          floored, with the floored remainder reported as ``err_dist``.
        - ``"counts"`` -- the supplied value **is** the controller count. It is
          handed to ``PR``/``PA`` with no division and no scale lookup at all,
          so it reaches the stage exactly as typed and works on an axis with no
          configured ``count_to_mm``. ``err_dist`` is 0.0 because nothing was
          rounded away by a conversion. (``d_mm`` keeps its name for call-site
          compatibility; under ``units="counts"`` it carries counts.)

        A counts move is only defined in the ``motorxy`` frame: the plate and
        instrument transforms are mm arithmetic, so feeding them counts would
        silently garble the target. That combination is refused outright rather
        than converted.
        """
        # galil_enabled is True past the guard -> connect() ran -> transform set.
        assert self.transform is not None
        tf = self.transform

        if not isinstance(axis, list):
            axis = [axis]
        if not isinstance(d_mm, list):
            d_mm = [d_mm]

        stopping = False
        mode = MoveModes(mode)
        transformation = TransformationModes(transformation)
        counts_mode = wants_counts(units)

        if counts_mode and transformation != TransformationModes.motorxy:
            # The platexy/instrxy branches below do mm arithmetic on d_mm; a
            # count fed through them would come out as a plausible-looking and
            # entirely wrong target. Refuse instead of converting.
            self.motor_busy = False
            LOGGER.error(
                f"counts moves are only defined in the motorxy frame, "
                f"got transformation={transformation}; refusing the move"
            )
            return {
                "moved_axis": None,
                "speed": None,
                "accepted_rel_dist": None,
                "supplied_rel_dist": None,
                "err_dist": None,
                "err_code": ErrorCodes.not_available,
                "counts": None,
            }

        tmpmotorpos = await self.query_axis_position(axis=self.get_all_axis())
        axis, d_mm, rebased = plan_move_target(
            tf, tmpmotorpos, axis, d_mm, mode, transformation
        )
        if rebased:
            mode = MoveModes.absolute

        ret_moved_axis: list = []
        ret_speed: list = []
        ret_accepted_rel_dist: list = []
        ret_supplied_rel_dist: list = []
        ret_err_dist: list = []
        ret_err_code: list = []
        ret_counts: list = []
        t_axes: list = []
        pre_mm = dict(zip(tmpmotorpos["ax"], tmpmotorpos["position"]))

        if self._is_estopped():
            self.motor_busy = False
            return {
                "moved_axis": None,
                "speed": None,
                "accepted_rel_dist": None,
                "supplied_rel_dist": None,
                "err_dist": None,
                "err_code": ErrorCodes.estop,
                "counts": None,
            }

        # drop not-configured axes together with their distances
        for ax in axis:
            if ax not in self.axis_id:
                LOGGER.warning(f"axis '{ax}' is not configured; dropped from the move")
        pairs = [(d, ax) for d, ax in zip(d_mm, axis) if ax in self.axis_id]
        d_mm = [d for d, _ in pairs]
        axis = [ax for _, ax in pairs]

        count_to_mm = self.config_dict.get("count_to_mm", {})
        for d, ax in zip(d_mm, axis):
            if len(ret_moved_axis) > 0:
                stopping = False
            axl = self.axis_id[ax]

            try:
                if counts_mode:
                    # No division and no count_to_mm lookup: the caller's value
                    # IS the count, so it reaches PR/PA exactly as supplied.
                    counts = int(np.floor(float(d)))
                    if counts != d:
                        LOGGER.warning(
                            f"counts move on axis '{axl}' supplied a "
                            f"non-integral count {d!r}; floored to {counts}"
                        )
                    error_distance = 0.0
                else:
                    float_counts = d / count_to_mm[axl]
                    counts = int(np.floor(float_counts))
                    error_distance = count_to_mm[axl] * (float_counts - counts)
                if speed is None:
                    speed = self.motor_def_speed_count_sec
                else:
                    speed = int(np.floor(speed))
                if speed > self.motor_max_speed_count_sec:
                    speed = self.motor_max_speed_count_sec
                self._speed = speed
            except Exception:
                ret_moved_axis.append(None)
                ret_speed.append(None)
                ret_accepted_rel_dist.append(None)
                ret_supplied_rel_dist.append(d)
                ret_err_dist.append(None)
                ret_err_code.append(ErrorCodes.numerical)
                ret_counts.append(None)
                continue

            try:
                if stopping:
                    cmd_seq = [
                        f"ST{axl}",
                        f"MO{axl}",
                        f"SH{axl}",
                        f"SP{axl}={speed}",
                    ]
                else:
                    cmd_seq = [f"SP{axl}={speed}"]
                if mode == MoveModes.relative:
                    cmd_seq.append(f"PR{axl}={counts}")
                elif mode == MoveModes.homing:
                    cmd_seq.append(f"HM{axl}")
                elif mode == MoveModes.absolute:
                    cmd_seq.append(f"PA{axl}={counts}")
                else:
                    raise ValueError(f"invalid move mode {mode}")
                if speed <= 0:
                    # no SP/BG goes out: a zero speed would never move and
                    # would otherwise wait out the whole ceiling
                    raise ValueError(f"speed must be positive, got {speed}")
                cmd_seq.append(f"BG{axl}")
                t_axes.append(self._axis_time(ax, axl, mode, counts, speed, pre_mm))
                for cmd in cmd_seq:
                    self._channel.command(cmd)
                ret_moved_axis.append(axl)
                ret_speed.append(speed)
                ret_accepted_rel_dist.append(None)
                ret_supplied_rel_dist.append(d)
                ret_err_dist.append(error_distance)
                ret_err_code.append(ErrorCodes.none)
                ret_counts.append(counts)
            except Exception:
                LOGGER.error(
                    f"motor error on axis '{axl}' (cmd_seq={cmd_seq}); "
                    f"controller TC1={self._read_error_code()}",
                    exc_info=True,
                )
                ret_moved_axis.append(None)
                ret_speed.append(None)
                ret_accepted_rel_dist.append(None)
                ret_supplied_rel_dist.append(d)
                ret_err_dist.append(None)
                ret_err_code.append(ErrorCodes.motor)
                ret_counts.append(None)
                continue

        estimate, deadline = _move_deadline(
            t_axes, self.motor_timeout_margin, self.motor_timeout
        )
        LOGGER.info(f"move time estimate {estimate} s, deadline {deadline:.1f} s")

        qmove: dict = {"motor_status": [], "err_code": []}
        if not self._is_estopped():
            tstart = time.time()
            settled = False
            while (time.time() - tstart < deadline) and not self._is_estopped():
                qmove = await self.query_axis_moving(axis=axis)
                await asyncio.sleep(0.5)
                if all(status == "stopped" for status in qmove["motor_status"]):
                    settled = True
                    break
            if not self._is_estopped():
                if not settled:
                    # shared motion-timeout rule: halt, then mark every axis
                    # not seen stopped `timeout` and return, so the action's
                    # error_code is non-none and the orchestrator E-STOPs
                    await self.stop_axis(axis)
                    LOGGER.error(
                        f"motion timeout: axes {axis} not stopped after "
                        f"{deadline:.1f} s"
                    )
                    status = qmove["motor_status"]
                    ret_err_code = [
                        (
                            code
                            if code != ErrorCodes.none
                            or (i < len(status) and status[i] == "stopped")
                            else ErrorCodes.timeout
                        )
                        for i, code in enumerate(ret_err_code)
                    ]
                else:
                    q_codes = qmove["err_code"]
                    if not isinstance(q_codes, list):  # disabled mid-move: scalar
                        q_codes = [q_codes] * len(ret_err_code)
                    ret_err_code = [
                        (
                            q_codes[i]
                            if code == ErrorCodes.none and i < len(q_codes)
                            else code
                        )
                        for i, code in enumerate(ret_err_code)
                    ]
            else:
                ret_err_code = [ErrorCodes.estop for _ in ret_err_code]
        else:
            ret_err_code = [ErrorCodes.estop for _ in ret_err_code]

        _ = await self.query_axis_position(axis=axis)

        self.motor_busy = False
        return {
            "moved_axis": ret_moved_axis,
            "speed": ret_speed,
            "accepted_rel_dist": ret_accepted_rel_dist,
            "supplied_rel_dist": ret_supplied_rel_dist,
            "err_dist": ret_err_dist,
            "err_code": ret_err_code,
            "counts": ret_counts,
        }

    async def setaxisref(self):
        """Home the linear axes, refine home, then zero absolute coords (``DP``).

        Faithful port of legacy ``setaxisref``: skips Rx/Ry/Rz; fast home ->
        2mm back-off -> slow home -> move to configured ``axis_zero`` -> ``DP``
        zero. Returns the final move result, or ``"error"`` if disabled.
        """
        if not self.galil_enabled:
            return "error"

        axis = self.get_all_axis()
        for rot in ("Rx", "Ry", "Rz"):
            if rot in axis:
                axis.remove(rot)

        if axis is not None:
            steps = [
                ([0 for _ in axis], self.motor_max_speed_count_sec, MoveModes.homing),
                ([2 for _ in axis], self.motor_max_speed_count_sec, MoveModes.relative),
                ([0 for _ in axis], 1000, MoveModes.homing),
                (
                    [self.config_dict["axis_zero"][self.axis_id[ax]] for ax in axis],
                    None,
                    MoveModes.relative,
                ),
            ]
            for d_mm, speed, mode in steps:
                res = await self._motor_move(
                    d_mm=d_mm,
                    axis=axis,
                    speed=speed,
                    mode=mode,
                    transformation=TransformationModes.motorxy,
                )
                codes = res["err_code"]
                if any(
                    c != ErrorCodes.none
                    for c in (codes if isinstance(codes, list) else [codes])
                ):
                    # a failed step (timeout, estop, motor...) must not be
                    # followed by the DP re-zero: that would fix the zero at an
                    # arbitrary position. Return it so the action E-STOPs.
                    LOGGER.error(f"setaxisref aborted before DP: err_code {codes}")
                    return res
            q = self._channel.command("TP")
            cmd = "DP " + ",".join("0" for _ in range(len(q.split(","))))
            self._channel.command(cmd)
            return res
        else:
            return "error"

    # --- switch-checked referencing ---------------------------------------
    async def _mg(self, operand: str) -> float:
        """Read one numeric controller operand (``MG _XXA``).

        A rejected or unparsable reply is retried up to ``_MG_ATTEMPTS``
        times. ``TC1`` is read and logged after each failure, because a bare
        ``?`` says nothing about its cause.

        Raises:
            GalilChannelError: When every attempt fails; the message carries
                the last ``TC1`` reading.
        """
        for attempt in range(1, _MG_ATTEMPTS + 1):
            try:
                return float(self._channel.command(f"MG {operand}"))
            except Exception as exc:
                tc = self._read_error_code()
                if attempt == _MG_ATTEMPTS:
                    raise GalilChannelError(
                        f"MG {operand} failed {attempt} times, last TC1={tc!r}: {exc}"
                    ) from exc
                LOGGER.warning(
                    f"MG {operand} attempt {attempt} failed (TC1={tc!r}): {exc}; retrying"
                )
                await asyncio.sleep(_MG_RETRY_S)
        raise AssertionError("unreachable")

    async def query_axis_switches(self, axls: list) -> dict:
        """Limit/home switch inputs, motion flag and stop code per axis letter.

        ``forward_limit``/``reverse_limit`` are True when the switch is tripped,
        i.e. ``_LF``/``_LR`` reads ``limit_tripped_level`` (config, default 0,
        Galil's active-low convention). ``home`` is the raw ``_HM`` input level;
        its meaning depends on the controller's ``CN`` setting. ``moving`` is
        ``_BG``, which stays 1 through every phase of an ``HM`` sequence.
        """
        tripped = self.config_dict.get("limit_tripped_level", 0)
        out = {}
        for axl in axls:
            sc = int(await self._mg(f"_SC{axl}"))
            out[axl] = {
                "forward_limit": int(await self._mg(f"_LF{axl}")) == tripped,
                "reverse_limit": int(await self._mg(f"_LR{axl}")) == tripped,
                "home": int(await self._mg(f"_HM{axl}")),
                "moving": int(await self._mg(f"_BG{axl}")) == 1,
                "stop_code": sc,
                "stop_reason": _STOP_CODES.get(sc, "unknown stop code"),
            }
        return out

    async def _await_motion_done(self, axls: list, deadline_s: float) -> str:
        """Poll ``_BG`` until every axis is idle: ``done``, ``estop`` or ``timeout``.

        A timeout halts the axes (``ST``) before returning.
        """
        tstart = time.time()
        while True:
            if self._is_estopped():
                return "estop"
            moving = [int(await self._mg(f"_BG{axl}")) for axl in axls]
            if not any(moving):
                return "done"
            if time.time() - tstart > deadline_s:
                for axl in axls:
                    self._channel.command(f"ST{axl}")
                return "timeout"
            await asyncio.sleep(_SWITCH_REF_POLL_S)

    async def _run_ref_phase(
        self,
        phase: str,
        cmds: dict,
        expect_sc: set,
        deadline_s: float,
        log: list,
    ) -> dict:
        """Send one referencing phase and check each axis's stop code.

        Args:
            phase: Name recorded in ``log`` and in error messages.
            cmds: Galil axis letter -> command sequence ending in ``BG``.
            expect_sc: Stop codes that count as success for this phase.
            deadline_s: Seconds to wait for motion to finish.
            log: Phase records are appended here.

        Returns:
            Axis letter -> ``ErrorCodes``; any non-none code aborts the sequence.
        """
        codes = {axl: ErrorCodes.none for axl in cmds}
        record: dict = {"phase": phase, "commands": cmds, "axes": {}}
        log.append(record)
        started = []
        for axl, seq in cmds.items():
            try:
                for cmd in seq:
                    self._channel.command(cmd)
                started.append(axl)
            except Exception:
                tc = self._read_error_code()
                msg = f"{phase}: axis {axl} rejected {seq} (controller TC1={tc})"
                LOGGER.error(msg, exc_info=True)
                record["axes"][axl] = {"error": msg}
                codes[axl] = ErrorCodes.motor
        if started:
            outcome = await self._await_motion_done(started, deadline_s)
            record["outcome"] = outcome
            if outcome != "done":
                code = ErrorCodes.estop if outcome == "estop" else ErrorCodes.timeout
                LOGGER.error(f"{phase}: motion {outcome} on axes {started}")
                for axl in started:
                    codes[axl] = code
                return codes
        states = await self.query_axis_switches(list(cmds))
        for axl in started:
            state = states[axl]
            record["axes"][axl] = state
            if state["stop_code"] not in expect_sc:
                LOGGER.error(
                    f"{phase}: axis {axl} {state['stop_reason']} "
                    f"(SC {state['stop_code']}, expected one of {sorted(expect_sc)}); "
                    f"switches {state}"
                )
                codes[axl] = ErrorCodes.motor
        return codes

    async def setaxisref_switches(
        self,
        approach: LimitSide = LimitSide.reverse,
        backoff_mm: float = 2.0,
        slow_speed: int = 1000,
    ):
        """Reference the linear axes against the limit and home switches.

        For every linear axis, in parallel:

        1. Jog onto the ``approach`` limit switch (skipped if already on it), so
           homing always starts from the same side of the home switch.
        2. Fast ``HM``; it must end with stop code 10 (homed). Ending on a limit
           switch means the home switch was not found between the limits.
        3. Back off ``backoff_mm`` toward the approach limit; must not reach it.
        4. Slow ``HM`` at ``slow_speed``; must end with stop code 10.
        5. Move by the configured ``axis_zero`` and zero the position (``DP``).

        Completion is read from ``_BG``, not the stop code, so a pause between
        ``HM`` phases is not mistaken for the end of the move. Any failed phase
        stops the sequence before ``DP``, leaving the previous zero in place.
        The limit seek times out after the configured ``axis_travel_mm`` at the
        default speed plus ``timeout_margin``, else after ``timeout``; every
        other phase keeps its previous deadline.

        Returns:
            ``"error"`` when the controller is disabled, otherwise a dict with
            per-axis ``err_code``, the phase log, the switch states before and
            after, and ``zeroed``, the axes whose ``DP`` was accepted. A
            ``slow_speed`` below 1 or non-positive ``backoff_mm`` is refused with
            ``cmd_error`` before any motion. If a controller command raises
            mid-sequence, the axes are halted (``ST``), every ``err_code`` is
            ``motor`` and ``error`` holds the exception text; ``zeroed`` then
            says whether any axis was already re-zeroed. A failure reading the
            switches after a finished sequence only sets ``error``.
        """
        if not self.galil_enabled:
            return "error"
        axis = [ax for ax in self.get_all_axis() if ax not in ("Rx", "Ry", "Rz")]
        axls = [self.axis_id[ax] for ax in axis]
        result: dict = {
            "axis": axis,
            "approach": LimitSide(approach).value,
            "err_code": [ErrorCodes.none for _ in axis],
            "phases": [],
            "switches_before": None,
            "switches_after": None,
            "zeroed": [],
        }
        missing = [
            f"{key}.{axl}"
            for axl in axls
            for key in ("count_to_mm", "axis_zero")
            if axl not in self.config_dict.get(key, {})
        ]
        if missing:
            LOGGER.error(f"switch-checked referencing needs config keys {missing}")
            result["err_code"] = [ErrorCodes.not_available for _ in axis]
            return result
        if not (int(slow_speed) > 0 and backoff_mm > 0):
            # A zero slow speed (``SP`` takes an int) never moves and waits out
            # the whole timeout; a non-positive back-off starts the slow HM
            # from the wrong side.
            LOGGER.error(
                "switch-checked referencing needs slow_speed >= 1 and backoff_mm > 0,"
                f" got slow_speed={slow_speed}, backoff_mm={backoff_mm}"
            )
            result["err_code"] = [ErrorCodes.cmd_error for _ in axis]
            return result
        if self.motor_busy:
            result["err_code"] = [ErrorCodes.in_progress for _ in axis]
            return result
        if self._is_estopped():
            result["err_code"] = [ErrorCodes.estop for _ in axis]
            return result

        self.motor_busy = True

        def halt() -> None:
            for axl in axls:
                try:
                    self._channel.command(f"ST{axl}")
                except Exception:
                    LOGGER.error(f"ST{axl} after the failure was rejected too")

        try:
            try:
                codes = await self._setaxisref_switches(
                    axls, LimitSide(approach), backoff_mm, slow_speed, result
                )
            except asyncio.CancelledError:
                # A cancelled request stops polling, but a jog keeps running
                # until it reaches a limit switch: halt before unwinding.
                LOGGER.warning(
                    "switch-checked referencing cancelled; halting axes "
                    f"{axls}; axes already zeroed: {result['zeroed']}"
                )
                halt()
                raise
            except Exception as exc:
                # A controller error must still end the action: raised out of
                # the route it leaves the action active and every later request
                # queued behind it. A jog keeps running after its poll fails,
                # so halt.
                LOGGER.error(
                    "switch-checked referencing failed; axes already zeroed: "
                    f"{result['zeroed']}",
                    exc_info=True,
                )
                halt()
                result["error"] = f"{type(exc).__name__}: {exc}"
                result["err_code"] = [ErrorCodes.motor for _ in axis]
                return result
            result["err_code"] = [codes.get(axl, ErrorCodes.none) for axl in axls]
            # Read-back only: the sequence has finished (and, on success, the
            # axes are zeroed), so a failed read must not turn it into an error.
            try:
                result["switches_after"] = await self.query_axis_switches(axls)
                _ = await self.query_axis_position(axis=axis)
            except Exception as exc:
                LOGGER.warning(
                    "switch-checked referencing finished but the read-back failed",
                    exc_info=True,
                )
                result["error"] = f"read-back: {type(exc).__name__}: {exc}"
            return result
        finally:
            self.motor_busy = False

    async def _setaxisref_switches(
        self,
        axls: list,
        approach: LimitSide,
        backoff_mm: float,
        slow_speed: int,
        result: dict,
    ) -> dict:
        sign = -1 if approach == LimitSide.reverse else 1
        limit_key = f"{approach.value}_limit"
        limit_sc = _SC_REV_LIMIT if approach == LimitSide.reverse else _SC_FWD_LIMIT
        fast = self.motor_max_speed_count_sec
        default = self.motor_def_speed_count_sec
        slow = min(int(slow_speed), fast)
        count_to_mm = self.config_dict.get("count_to_mm", {})
        axis_zero = self.config_dict.get("axis_zero", {})
        log = result["phases"]

        before = await self.query_axis_switches(axls)
        result["switches_before"] = before
        LOGGER.info(f"switch-checked referencing, switches before: {before}")

        def failed(codes: dict) -> bool:
            return any(c != ErrorCodes.none for c in codes.values())

        def short_deadline(counts: dict, speed: int) -> float:
            longest = max((abs(c) for c in counts.values()), default=0) / speed
            return min(longest + self.motor_timeout_margin, self.motor_timeout)

        seek = {
            axl: [f"JG{axl}={sign * default}", f"BG{axl}"]
            for axl in axls
            if not before[axl][limit_key]
        }
        if seek:
            # A jog stops only at the limit switch, so bound it by the full
            # configured travel (flat ``timeout`` when ``axis_travel_mm`` is
            # unset). The HM phases keep ``timeout``: Galil runs their final
            # stages at ``HV`` speed, which a travel estimate does not cover.
            ax_of = {axl: ax for ax, axl in self.axis_id.items()}
            t_axes = [
                self._axis_time(ax_of.get(axl), axl, MoveModes.homing, 0, default, {})
                for axl in seek
            ]
            _, seek_deadline = _move_deadline(
                t_axes, self.motor_timeout_margin, self.motor_timeout
            )
            codes = await self._run_ref_phase(
                f"seek {approach.value} limit",
                seek,
                {limit_sc},
                seek_deadline,
                log,
            )
            if failed(codes):
                return codes

        fast_home = {axl: [f"SP{axl}={fast}", f"HM{axl}", f"BG{axl}"] for axl in axls}
        codes = await self._run_ref_phase(
            "fast home", fast_home, {_SC_HOMED}, self.motor_timeout, log
        )
        if failed(codes):
            return codes

        backoff_counts = {
            axl: sign * int(round(backoff_mm / count_to_mm[axl])) for axl in axls
        }
        backoff = {
            axl: [f"SP{axl}={fast}", f"PR{axl}={c}", f"BG{axl}"]
            for axl, c in backoff_counts.items()
        }
        codes = await self._run_ref_phase(
            "back off",
            backoff,
            {_SC_DONE},
            short_deadline(backoff_counts, fast),
            log,
        )
        if failed(codes):
            return codes

        slow_home = {axl: [f"SP{axl}={slow}", f"HM{axl}", f"BG{axl}"] for axl in axls}
        codes = await self._run_ref_phase(
            "slow home", slow_home, {_SC_HOMED}, self.motor_timeout, log
        )
        if failed(codes):
            return codes

        zero_counts = {
            axl: int(np.floor(axis_zero[axl] / count_to_mm[axl])) for axl in axls
        }
        to_zero = {
            axl: [f"SP{axl}={default}", f"PR{axl}={c}", f"BG{axl}"]
            for axl, c in zero_counts.items()
            if c != 0
        }
        if to_zero:
            codes = await self._run_ref_phase(
                "move to axis_zero",
                to_zero,
                {_SC_DONE},
                short_deadline(zero_counts, default),
                log,
            )
            if failed(codes):
                return codes

        for axl in axls:
            self._channel.command(f"DP{axl}=0")
            result["zeroed"].append(axl)
        log.append({"phase": "zero", "commands": {axl: [f"DP{axl}=0"] for axl in axls}})
        LOGGER.info(f"switch-checked referencing done; zeroed axes {axls}")
        return {axl: ErrorCodes.none for axl in axls}

    # --- public server-facing verbs ---------------------------------------
    async def motor_move(self, active) -> dict:
        """Public move entry: extract params from ``active`` and run ``_motor_move``.

        Guards concurrent moves with ``self.blocked`` (legacy parity).
        """
        d_mm = active.action.action_params.get("d_mm", [])
        axis = active.action.action_params.get("axis", [])
        speed = active.action.action_params.get("speed", None)
        mode = active.action.action_params.get("mode", MoveModes.absolute)
        transformation = active.action.action_params.get(
            "transformation", TransformationModes.motorxy
        )
        if not self.blocked and self.galil_enabled:
            self.blocked = True
            try:
                return await self._motor_move(
                    d_mm=d_mm,
                    axis=axis,
                    speed=speed,
                    mode=mode,
                    transformation=transformation,
                )
            finally:
                self.blocked = False
        return {
            "moved_axis": None,
            "speed": None,
            "accepted_rel_dist": None,
            "supplied_rel_dist": None,
            "err_dist": None,
            "err_code": ErrorCodes.in_progress,
            "counts": None,
        }

    async def motor_disconnect(self) -> dict:
        """Close the channel and report the outcome (legacy motor_disconnect)."""
        try:
            self._channel.close()
        except GalilChannelError as exc:
            return {"connection": f"Unexpected GalilChannelError: {exc}"}
        return {"connection": "motor_offline"}

    # --- calibration matrix management ------------------------------------
    def save_transfermatrix(self, file) -> None:
        """Write ``plate_transfermatrix`` to ``file`` as JSON (None = no-op)."""
        if file is not None:
            filedir, _ = os.path.split(file)
            if filedir and not os.path.exists(filedir):
                os.makedirs(filedir, exist_ok=True)
            with open(file, "w", encoding="utf-8") as f:
                f.write(json.dumps(self.plate_transfermatrix.tolist()))

    def update_plate_transfermatrix(self, newtransfermatrix):
        """Replace the plate matrix, propagate to the transform, persist to disk."""
        if newtransfermatrix.shape != self.dflt_matrix.shape:
            matrix = self.dflt_matrix
        else:
            matrix = newtransfermatrix
        self.plate_transfermatrix = matrix
        if self.transform is not None:
            self.transform.update_Mplatexy(Mxy=self.plate_transfermatrix)
        self.save_transfermatrix(file=self.file_backup_transfermatrix)
        return self.plate_transfermatrix

    def reset_plate_transfermatrix(self):
        """Restore the plate transform matrix to the identity default."""
        self.update_plate_transfermatrix(newtransfermatrix=self.dflt_matrix)

    # --- platemap lookups (server owns unified_db; passed in) -------------
    async def solid_get_platemap(self, unified_db, plate_id=None, **kwargs) -> dict:
        return {
            "platemap": await unified_db.get_platemap([SolidSample(plate_id=plate_id)])
        }

    async def solid_get_samples_xy(
        self, unified_db, plate_id=None, sample_no=None, **kwargs
    ) -> dict:
        return {
            "platexy": await unified_db.get_samples_xy(
                [SolidSample(plate_id=plate_id, sample_no=sample_no)]
            )
        }

    # --- helpers ----------------------------------------------------------
    async def _notify(self, msg: dict) -> None:
        if self._position_sink is not None:
            await self._position_sink.put(msg)
