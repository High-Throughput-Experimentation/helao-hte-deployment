"""Aligner widget callbacks must reach the server loop from Bokeh's executor.

Bokeh 3.10 applies document patches (button clicks included) in executor
threads. ``asyncio.gather`` there raises "no current event loop" and drops the
coroutine, so every aligner button silently did nothing.
"""

import asyncio
from functools import partial
from types import SimpleNamespace

from helao.deploy.hte.layouts.aligner import Aligner


def test_click_from_executor_thread_runs_coroutine_on_loop():
    async def main():
        loop = asyncio.get_running_loop()
        ran = asyncio.Event()

        async def motor_getxy():
            assert asyncio.get_running_loop() is loop
            ran.set()

        fake = SimpleNamespace(loop=loop, motor_getxy=motor_getxy)
        fake._spawn = partial(Aligner._spawn, fake)
        await loop.run_in_executor(None, Aligner.clicked_readmotorpos, fake)
        await asyncio.wait_for(ran.wait(), 2)

    asyncio.run(main())
