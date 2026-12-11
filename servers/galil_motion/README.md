# galil_motion

Action server for Galil-controlled motion stages (`galil_motion.py`, backed by `NativeGalilMotion` in `galil_motion_native.py`): axis moves and queries, plate-alignment and coordinate transforms, and an optional Bokeh plate aligner (`galil_aligner_host.py`).

## Vendor software

Install by hand (not pip/conda), on Windows or Linux:

1. The Galil gclib C library: the vendor installer on Windows, the Galil package
   repository on Linux (https://www.galil.com/sw/pub/all/doc/gclib/html/).
2. One gclib Python wrapper. Both install as `import gclib`, so an env holds one,
   and the server's `gclib_api` param must match it:
   - `gclib_api: "1"` (default): wrapper 1.0.1, the `gclib.py()` API, from the
     gclib installation's Python wrapper (gclib 2.4.1 Python docs). From the
     helao env on Windows:
     `python "C:\Program Files (x86)\Galil\gclib\source\wrappers\python\setup.py" install`.
     On Linux, run the same `setup.py install` from the `wrappers/python` folder
     of the gclib installation. Alternative (`setup.py install` is deprecated
     in current setuptools): `python -m pip install "<gclib install>/source/wrappers/python"`.
   - `gclib_api: "2"`: wrapper 2.x, the `gclib.Controller` API (Python >= 3.12):
     `pip install --upgrade --index-url https://www.galil.com/sw/pub/python gclib`
     (docs: https://www.galil.com/sw/pub/python/doc/index.html).
     Not yet verified at a station (reply trimming, gcaps bypass, unsolicited
     output without `-s ALL`): before using `"2"` in production, run
     `helao/deploy/hte/tests/smoke/golden_capture_galil.py` and
     `golden_capture_galil_io.py` with `"1"` and with `"2"` and diff the captures.

A mismatch fails at connect with a message naming `gclib_api`.

## Params

Host-level keys every server accepts: see docs/config-schema.md ("Group conventions for `params:`").

### `galil_motion` (`fast:`)

Read by `galil_motion.py` (the server), `NativeGalilMotion` (the driver, constructed with `config=server_params`), `GalilAlignerHost`, and the Bokeh aligner layout.

| key | req | type | default | meaning / allowed values | read at |
|---|---|---|---|---|---|
| `galil_ip_str` | yes in practice | str | `None` | Controller IP. When empty or absent, `connect` leaves the driver `uninitialized` and the motion endpoints are not registered. Opened as `"<ip> --direct -s ALL"`. | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:178` |
| `axis_id` | yes in practice | dict[str, str] | `{}` | Map of HELAO axis name to Galil axis letter, for example `{x: B, y: A}` or `{x: C, y: B, z: A, Rz: D}`. When empty, no motion endpoints are registered. | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:119`, `helao/deploy/hte/servers/galil_motion/galil_motion.py:126` |
| `count_to_mm` | no | dict[str, float] | `{}` | Millimetres per encoder count, keyed by Galil axis letter. A missing letter reads as 0 in `query_axis_position`, as `None` in the counts query, and raises `KeyError` in a move. | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:334`, `:392`, `:643`, `:661` |
| `axis_zero` | no (required by `setmotionref` and `HISPEC2_set_motion_ref`) | dict[str, float] | none (KeyError in `setmotionref`; `not_available` in `HISPEC2_set_motion_ref`) | Zero position in mm, keyed by Galil axis letter. Read only by the two referencing sequences. | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:838`, `:1053` |
| `limit_tripped_level` | no | int | `0` | The `_LF`/`_LR` reading that means a limit switch is tripped (Galil's active-low default). Read only by `HISPEC2_set_motion_ref` and its switch report. | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:882` |
| `timeout` | no | number (s) | `1800` | Hard ceiling on a move's settle wait. A move's own deadline is `min(estimated move time + timeout_margin, timeout)` (see Notes). | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:133` |
| `timeout_margin` | no | number (s) | `30` | Seconds added to the estimated move time to get the move's deadline. | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:134` |
| `axis_travel_mm` | no | dict[str, float] | `{}` | Full travel in mm keyed by HELAO axis name. Gives a `homing` move (and an absolute move whose start position is unknown) a time estimate, `travel_mm / count_to_mm / speed`; without it such a move waits for the full `timeout`. | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:540` |
| `max_speed_count_sec` | no | int | `25000` | Maximum speed in counts per second; move speeds are clamped to it. | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:135` |
| `def_speed_count_sec` | no | int | `10000` | Default speed in counts per second. | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:138` |
| `M_instr` | no | 4x4 list of numbers | identity matrix | Instrument transform used when no instrument calibration file is found. Logs a warning when neither exists. | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:257`, `:260` |
| `z_height_mm` | no | dict[str, float] | `{}` | Named z heights in mm. Each key becomes a `z_position` choice of the `z_move` action; the server adds a `NA` key (no-op). Only read when `axis_id` is non-empty. | `helao/deploy/hte/servers/galil_motion/galil_motion.py:594` |
| `enable_aligner` | no | bool | `False` | Start the Bokeh plate aligner (`/Aligner`) when the controller connected. | `helao/deploy/hte/servers/galil_motion/galil_motion.py:110` |
| `bokeh_port` | no | int or null | `port + 1000` of the server block | Port of the aligner Bokeh server. Null counts as unset. | `helao/hexagon/preflight.py:109` (used by `galil_aligner_host.py:163`) |
| `cutoff` | no | number | `6` | Aligner layout cutoff value, wrapped in `np.array`. | `helao/deploy/hte/layouts/aligner.py:129` |
| `gclib_api` | no | str `"1"` or `"2"` (YAML int `1`/`2` accepted) | `"1"` | Which gclib Python wrapper API the env holds (see Vendor software). Any other value raises `ValueError` at driver construction. | `helao/deploy/hte/servers/galil_motion/galil_channels.py:25` |
| `connect_attempts` | no | int | `5` | How many times the driver's connect (open plus init queries) is tried at startup. `galil_io` and `galil_motion` on one controller open it together at launch, and the second can fail its first try. | `helao/deploy/hte/servers/galil_motion/galil_channels.py:59` |
| `connect_retry_wait_s` | no | float | `2.0` | Base wait between connect attempts; attempt *n* waits *n* x this (2, 4, 6, 8 s by default). | `helao/deploy/hte/servers/galil_motion/galil_channels.py:59` |

Example:
```yaml
params:
  galil_ip_str: 192.168.x.x
  gclib_api: "1"
  enable_aligner: true
  bokeh_port: 5003
  axis_id:
    x: B
    y: A
  count_to_mm:
    A: 0.00015625
    B: 0.00015625
  axis_zero:
    A: 127.8
    B: 76.7
  def_speed_count_sec: 10000
  max_speed_count_sec: 25000
  timeout: 600
  M_instr:
    - [1, 0, 0, 0]
    - [0, 1, 0, 0]
    - [0, 0, 1, 0]
    - [0, 0, 0, 1]
```

## Outputs

Actions here write through the framework default data connection: one JSON object per queued message, file `<action_abbr>-<orch_submit_order>.<action_order>.<action_retry>.<action_split>__<n>.jsonl` plus `.meta.json` header (`helao/hexagon/adapters/native/data_file.py:172`, `:288`). Columns are the keys of the first message queued (`helao/hexagon/adapters/native/data_stream.py:338-349`). Motion endpoints are registered only when `axis_id` is configured and the controller connected (`helao/deploy/hte/servers/galil_motion/galil_motion.py:126`); an action without an `action_abbr` below uses the framework default.

### Move result row: `move`, `easymove`, `easymove_to_solid`, `z_move` (actions)

Each calls `NativeGalilMotion.motor_move`, which reads `d_mm`, `axis`, `speed`, `mode`, `transformation` from `action_params` (`helao/deploy/hte/servers/galil_motion/galil_motion_native.py:846-878`) and returns the dict below; it is queued as one row. `action_abbr`: `move` (`helao/deploy/hte/servers/galil_motion/galil_motion.py:294`), `move` for `easymove` (`:318`), `z_move` (`:609`); `easymove_to_solid` has none. Data file `<action_abbr>-*.jsonl` (+ `.meta.json`), one row; each field is a list with one entry per moved axis (`galil_motion_native.py:785-791`); a move that times out still writes its row, with `timeout` in `err_code` (see below):

| field | type | structure | unit | meaning | written at |
|---|---|---|---|---|---|
| `moved_axis` | str \| null | list[str \| null] | none | Galil axis letter moved; `null` for an axis that was refused | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:785`, `:707` |
| `speed` | int \| null | list[int \| null] | counts/s | speed used, after default and clamp | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:786`, `:708` |
| `accepted_rel_dist` | null | list[null] | none | always `null` | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:787`, `:709` |
| `supplied_rel_dist` | float | list[float] | mm (counts under a counts move) | the requested distance of that axis; an axis not in `axis_id` is dropped together with its distance and logged as a WARNING | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:788`, `:710` |
| `err_dist` | float \| null | list[float \| null] | mm | rounding remainder of the mm to counts conversion (`0.0` for counts moves) | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:789`, `:711` |
| `err_code` | str | list[str] | none | `ErrorCodes` value per axis: `none`, `numerical`, `motor` (also a speed of 0 or below, refused before any command, `galil_motion_native.py:699-702`), `timeout`, or, when every axis reported `stopped`, the final `query_axis_moving` code for an axis whose move code was `none` (`galil_motion_native.py:765-775`; so it is `none` in practice; the one other value is `not_available` for every axis when the controller was disabled mid-move, where the query returns a scalar, `:417`. An axis missing from the `SC` reply reports `invalid` (`:435-436`), never settles, and is marked `timeout` as below); `estop` for every axis if E-stopped (`:779`). A move whose axes are not all `stopped` by its deadline (`min(estimate + timeout_margin, timeout)`, see Notes) is halted (`ST`) and logged as an ERROR (`motion timeout: axes ... not stopped after <deadline> s`); every axis whose code is still `none` and that was not seen `stopped` (including an `invalid` one) gets `timeout`; an axis seen `stopped`, or one that already failed (`numerical`, `motor`), keeps its code (`galil_motion_native.py:749-763`). The row is written and the action returns normally, so its `error_code` is `timeout` (non-`none`) and an orchestrator E-STOPs | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:790`, `:712` |
| `counts` | int \| null | list[int \| null] | counts | counts commanded to `PR`/`PA` | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:791`, `:713` |

A move refused before any axis runs (`in_progress` at `:508-516` and `:870-878`, `estop` at `:625-633`; the `not_available` branch at `:596-604` is the counts-mode refusal and cannot be reached through `motor_move`, which always passes `units="mm"`, `:846-868`) returns the same keys with every value `null` except `err_code`, which is then a scalar `str` instead of a list. The per-axis `null` entries come from the `numerical` (`helao/deploy/hte/servers/galil_motion/galil_motion_native.py:671-679`) and `motor` (`:720-726`) failure branches.

Action results (in `-act.json`): `easymove_to_solid` and `z_move` rewrite the inputs before moving:

| key | in | type | structure | meaning | set at |
|---|---|---|---|---|---|
| `d_mm` | `action_params` | float | list[float] | `easymove_to_solid`: the sample's plate XY; `z_move`: `[z_value]` from the `z_height_mm` config | `helao/deploy/hte/servers/galil_motion/galil_motion.py:349-354`, `:617-623` |
| `axis` | `action_params` | str | list[str] | `["x", "y"]` for `easymove_to_solid`, `["z"]` for `z_move` | `helao/deploy/hte/servers/galil_motion/galil_motion.py:349-354`, `:617-623` |
| `mode` | `action_params` | str | scalar | `absolute` | `helao/deploy/hte/servers/galil_motion/galil_motion.py:349-354`, `:617-623` |
| `transformation` | `action_params` | str | scalar | `platexy` for `easymove_to_solid` only; `z_move` leaves the caller's value | `helao/deploy/hte/servers/galil_motion/galil_motion.py:349-354` |

`easymove_to_solid` queues no row and sets `error_code` `not_available` when the sample has no platemap XY (`:345-347`); `z_move` with `z_position` `NA` writes no row (`:616`, `:630-631`); any other key is looked up in `z_height_mm`, and one that is missing yields `d_mm=["NA"]` and a move attempt (`:614-628`), which the `Zpos` enum validation normally prevents.

### Axis state rows: `query_positions`, `query_position`, `query_moving`, `axis_off`, `axis_on`, `stop`

`action_abbr` is `query_position` for `query_positions` (`helao/deploy/hte/servers/galil_motion/galil_motion.py:378`) and `query_position` (`:396`), `query_moving` (`:413`), `axis_off` (`:434`), `axis_on` (`:451`), `stop` (`:566`). Data file `<action_abbr>-*.jsonl` (+ `.meta.json`), one row. `query_positions`/`query_position` queue the position dict; `query_moving` the moving dict; `axis_off`, `axis_on` and `stop` queue the moving dict merged with the position dict (`galil_motion_native.py:445-487`).

| field | type | structure | unit | meaning | written at |
|---|---|---|---|---|---|
| `ax` | str \| null | list[str \| null] | none | axis name per queried axis; `null` when the axis is not in `axis_id` | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:355` |
| `position` | float \| null | list[float \| null] | mm | position of that axis (`count_to_mm` applied); `null` for an unknown axis; empty lists when the controller is not enabled (`:325`) | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:355` |
| `motor_status` | str | list[str] | none | `moving`, `stopped` or `invalid`; `query_moving`, `axis_off`, `axis_on`, `stop` only | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:440` |
| `err_code` | str | list[str] | none | `none`, `unspecified` or `not_available` per axis (a scalar `not_available` when the controller is disabled, `:417`); same set of rows as `motor_status` | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:440` |

No action results.

### `setmotionref` (action)

Homes the axes and queues one row `{"setref": <final move dict | "error">}` (`helao/deploy/hte/servers/galil_motion/galil_motion.py:140-150`; `galil_motion_native.py:823-872`); `action_abbr` `setmotionref`. `setref` is `str` (`"error"`, `:831`) when the controller is disabled, else the move result dict of the last move; the `else` branch at `:872` also returns `"error"`. If any of the four moves (fast home, back-off, slow home, move to `axis_zero`) returns a non-`none` `err_code` (`timeout`, `estop`, `motor`, ...), the sequence stops there, no `DP` re-zero is sent, and that move's result is returned (`:866`), so the zero is never fixed at an arbitrary position. The action's `error_code` is `get_main_error(setref["err_code"])` for a dict and `not_available` for `"error"` (`galil_motion.py:143-148`), so a failed reference E-STOPs. No action results.

| field | type | structure | unit | meaning | written at |
|---|---|---|---|---|---|
| `setref` | dict \| str | dict | none | the final move dict, with the fields `moved_axis`, `speed`, `accepted_rel_dist`, `supplied_rel_dist`, `err_dist`, `err_code`, `counts` described in the move table above, or the string `error` | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:866`, `:870`, `:831`, `:872` |

### `HISPEC2_set_motion_ref` (action)

Switch-checked referencing (`helao/deploy/hte/servers/galil_motion/galil_motion.py:153-182`; `galil_motion_native.py:998-1226`); `action_abbr` `setmotionref`. Parameters: `approach_limit` (`reverse` | `forward`, default `reverse`), `backoff_mm` (default 2.0), `slow_home_speed_count_sec` (default 1000). Each linear axis jogs onto the approach limit switch (skipped if already on it), runs a fast `HM` that must end with stop code 10, backs off toward the approach limit (must end with stop code 1), runs a slow `HM` (stop code 10), moves by `axis_zero` and is zeroed with `DP<axis>=0`. Motion completion is read from `_BG`, not `SC`. Any rejected command, timeout, e-stop or unexpected stop code (for example a homing move that ends on a limit switch) ends the sequence before `DP`. A `slow_home_speed_count_sec` below 1 or a non-positive `backoff_mm` is refused before any motion. The limit seek times out after `axis_travel_mm` at the default speed plus `timeout_margin` (`_axis_time`, `_move_deadline`), or after `timeout` when `axis_travel_mm` has no entry for the axis; both `HM` phases keep `timeout`, because Galil runs their final stages at `HV` speed, which the travel estimate does not cover. Queues one row `{"setref": <dict | "error">}` (`galil_motion.py:180`); the action's `error_code` is `get_main_error(setref["err_code"])`, or `not_available` for `"error"` (`galil_motion.py:175-179`). No action results.

| field | type | structure | unit | meaning | written at |
|---|---|---|---|---|---|
| `setref` | dict \| str | dict | none | the result dict below, or the string `error` when the controller is disabled | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:1035`, `:1038` |
| `setref.axis` | list[str] | list | none | HELAO names of the referenced linear axes (`Rx`/`Ry`/`Rz` excluded) | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:1038` |
| `setref.approach` | str | scalar | none | `reverse` or `forward` | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:1038` |
| `setref.err_code` | list[ErrorCodes] | list, one per axis | none | `none` on success; `motor` (rejected command or unexpected stop code), `timeout`, `estop`, `in_progress` (driver busy), `not_available` (missing `count_to_mm`/`axis_zero`) or `cmd_error` (`slow_home_speed_count_sec` below 1 or `backoff_mm` not positive); `motor` on every axis when a controller command raised mid-sequence (see `setref.error`) | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:1055`, `:1065`, `:1068`, `:1071`, `:1096`, `:1098` |
| `setref.phases` | list[dict] | list | none | one record per phase run: `phase` (name), `commands` (axis letter -> command list), `outcome` (`done` / `timeout` / `estop`, absent when no axis started), `axes` (axis letter -> switch state below, or `{"error": msg}` for a rejected command); the final `zero` record has only `phase` and `commands` | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:962-963`, `:978`, `:1224` |
| `setref.switches_before`, `setref.switches_after` | dict | axis letter -> switch state | none | switch state per axis before the first move and after the sequence; `null` when the sequence was refused before it started; `switches_before` also when the first switch read raised, `switches_after` whenever a controller command raised mid-sequence or the read-back failed | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:1133`, `:1102` |
| `setref.zeroed` | list[str] | list | none | Galil axis letters whose `DP<axis>=0` was accepted, in order; empty unless the sequence reached the zero, so a non-empty list on an error means those axes were already re-zeroed | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:1045`, `:1223` |
| `setref.error` | str | scalar | none | present only on a failure: the exception text when a controller command raised mid-sequence (the axes are then halted with `ST`), or `read-back: <exception>` when only the switch/position read after a finished sequence failed (`err_code` is then unchanged) | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:1095`, `:1109` |
| switch state `forward_limit`, `reverse_limit` | bool | scalar | none | True when `_LF`/`_LR` reads `limit_tripped_level` | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:915-916` |
| switch state `home` | int | scalar | none | raw `_HM` home input level; its meaning depends on the controller's `CN` setting | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:917` |
| switch state `moving` | bool | scalar | none | `_BG` == 1 (a motion profile, including every `HM` phase, is running) | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:918` |
| switch state `stop_code`, `stop_reason` | int, str | scalar | none | Galil `_SC` stop code and its description (2/3 = forward/reverse limit, 10 = homed) | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:919-920` |

### `reset` (action)

Queues `{"reset": <str>}` (`helao/deploy/hte/servers/galil_motion/galil_motion.py:586-588`), `action_abbr` `reset`; `reset` is the controller's reply to `RS`, or `""` when disabled (`galil_motion_native.py:489-493`). No action results.

### `disconnect` (action)

Queues `{"connection": <str>}` (`helao/deploy/hte/servers/galil_motion/galil_motion.py:369`), `action_abbr` `disconnect`; the value is `motor_offline` or `Unexpected GalilChannelError: <message>` (`galil_motion_native.py:880-886`). No action results.

### Plate-alignment and transform actions

| action | abbr | row (data file `<abbr>-*.jsonl`) | row field type | action results | written at |
|---|---|---|---|---|---|
| `load_plate_alignment` | default | `{"matrix": <3x3>}` | `matrix`: `int | float`, `list[list[int | float]]` (the default and identity matrices are integer, `galil_motion_native.py:120`, `galil_motion.py:162`), the matrix now in force (the identity when the supplied shape differs) | none | `helao/deploy/hte/servers/galil_motion/galil_motion.py:169` |
| `reset_plate_alignment` | default | none | none | none | `helao/deploy/hte/servers/galil_motion/galil_motion.py:154-157` |
| `toMotorXY` | `tomotorxy` | `{"motorxy": ...}` | `float`, `list[float]` of length 3 `[x, y, 1.0]` (homogeneous coordinate; `helao/hexagon/domain/motion_transform.py:81-93`); the `platexy` param is one `"x,y"` string | none | `helao/deploy/hte/servers/galil_motion/galil_motion.py:233-239` |
| `toPlateXY` | `toplatexy` | `{"platexy": ...}` | `float`, `list[float]` of length 3 `[x, y, 1.0]` (`motion_transform.py:99-109`); the `motorxy` param is one `"x,y"` string | none | `helao/deploy/hte/servers/galil_motion/galil_motion.py:251-257` |
| `MxytoMPlate` | `mxytomplate` | `{"mplate": ...}` | `mplate`: `float \| null`, `list[list[float]]` (3x3): the plate matrix `Minstr^-1 · Mxy` from the JSON-string `Mxy` (`helao/hexagon/domain/motion_transform.py`, `get_Mplate_Msystem`); `null` when `Minstr` is singular. `Mxy` absent raises `ValueError("Mxy required")` (HTTP 500, no row) | none | `helao/deploy/hte/servers/galil_motion/galil_motion.py:270-272` |

`load_plate_alignment`, `reset_plate_alignment` and the aligner also persist the plate matrix, see Files below.

### Platemap lookup actions: `solid_get_platemap`, `solid_get_samples_xy`, `solid_get_builtin_specref`, `solid_get_nearest_specref`

Each queues one row; data file `<action_abbr>-*.jsonl` (+ `.meta.json`). Values come from the unified sample database or this server's config, so their element types are `unknown (dynamic)`.

| action | row fields | action results (in `-act.json`) | written at |
|---|---|---|---|
| `solid_get_platemap` | `platemap`: unknown (dynamic), `list` of platemap rows for `plate_id` | none | `helao/deploy/hte/servers/galil_motion/galil_motion.py:470`; value `galil_motion_native.py:915-918` |
| `solid_get_samples_xy` | `platexy`: unknown (dynamic), `list` of `[x, y]` pairs | `_platexy` (`list`, first `[x, y]` pair, entries may be `null`) | `helao/deploy/hte/servers/galil_motion/galil_motion.py:494`; `_platexy` `:493`; value `galil_motion_native.py:920-927` |
| `solid_get_builtin_specref` | `_refxy`: unknown (dynamic), the config `world_cfg[ref_position_name]` entry | `_refxy`, same value | `helao/deploy/hte/servers/galil_motion/galil_motion.py:512`; `_refxy` `:511` |
| `solid_get_nearest_specref` | `_refno`: `float`, `_refxy`: `list[float]` | `_refno` (`float`, a numpy float64 element of `refnos`), `_refxy` (`list[float]`), same values | `helao/deploy/hte/servers/galil_motion/galil_motion.py:559`; keys `:558` |

### `run_aligner` (action) and `stop_aligner`

`run_aligner` opens the action with file type `aligner_helao__file` and hands it to the Bokeh aligner (`helao/deploy/hte/servers/galil_motion/galil_motion.py:206-207`; `galil_aligner_host.py:199-206`). The action stays active until the operator submits or stops in the aligner UI; the aligner (`helao/deploy/hte/layouts/aligner.py:1225-1273`) then writes one row and one file and finishes the action. `stop_aligner` writes no data files or action results (`galil_motion.py:214-222`).

Data file `<action_abbr>-*.jsonl` (+ `.meta.json`), one row (`helao/deploy/hte/layouts/aligner.py:1260-1270`):

| field | type | structure | unit | meaning | written at |
|---|---|---|---|---|---|
| `Transfermatrix` | int \| float | list[list[int \| float]] | none | the new 3x3 plate-to-motor matrix | `helao/deploy/hte/layouts/aligner.py:1264` |
| `oldTransfermatrix` | int \| float | list[list[int \| float]] | none | the matrix in force when the aligner started | `helao/deploy/hte/layouts/aligner.py:1265` |
| `err_code` | str | scalar per row | none | `f"{errorcode}"`: `none` (submit, and "skip step", which writes the initial matrix, `helao/deploy/hte/layouts/aligner.py:1105`) or `stop` (stop). Rows written on Python >= 3.12 before `ErrorCodes.__str__` was fixed (`helao/core/error.py:8`) carry `ErrorCodes.none` / `ErrorCodes.stop`; readers must accept both spellings | `helao/deploy/hte/layouts/aligner.py:1266` |

The row is queued only while the aligner holds an active action (`helao/deploy/hte/layouts/aligner.py:1238`).

### Files

| file | format | name pattern | meaning | written at |
|---|---|---|---|---|
| plate calibration (action output) | JSON, the 3x3 matrix as nested lists; file type `plate_calib` | `<host>_plate_<plateid_or_pmpath>_calib.json` in the action output directory | matrix applied at the end of `run_aligner` | `helao/deploy/hte/layouts/aligner.py:1252-1257` |
| plate calibration (DB copy) | JSON, nested lists | `<db_root>/plate_calib/<host>_plate_<plateid_or_pmpath>_calib.json` | same matrix, written under the sample-DB root | `helao/deploy/hte/layouts/aligner.py:1242-1247`; writer `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:895-896` |
| last plate calibration | JSON, nested lists | `<states_root>/<host>_last_plate_calib.json` | matrix last installed by `load_plate_alignment`, `reset_plate_alignment` or the aligner; reloaded at startup | `helao/deploy/hte/servers/galil_motion/galil_motion_native.py:225-229`, `:895-896` |

`<host>` is the lower-cased host name. `/move_axis`, `/stop_motion`, `/get_axis_positions` and the other private endpoints return values to the caller only and write nothing (`galil_motion.py:654-861`).

## Notes

- `GalilCommandChannel` tests use `tests/fake_gclib.py`, so no gclib install is needed to run them.
- A move that times out halts the axes (`ST`), marks each axis not seen `stopped` with `err_code` `timeout`, and returns normally (`helao/deploy/hte/servers/galil_motion/galil_motion_native.py:749-763`); the action's `error_code` is `timeout`, so an orchestrator E-STOPs. The driver releases its busy and blocked flags, so the next move is accepted.
- Move deadline (`_move_deadline`, `galil_motion_native.py:96`; per-axis estimate `_axis_time`, `:554`; applied at `:758`): per commanded axis `t = |delta_counts| / speed` seconds (relative: `counts`; absolute: `counts` minus the pre-move position converted with `count_to_mm`; `homing`, or absolute with no known start: `axis_travel_mm` worth of counts, else unknown). The deadline is `min(max(t) + timeout_margin, timeout)`; any unknown axis makes it `timeout`. No acceleration is modelled. Each move logs its estimate and deadline once at INFO.
