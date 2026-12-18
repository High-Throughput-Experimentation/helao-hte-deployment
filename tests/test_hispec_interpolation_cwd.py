"""The HISPEC sawtooth fit writes nothing into the process's working directory.

It wrote interpolation.json there: a server's cwd, shared by every concurrent
run, read by no code.
"""

import numpy as np
import pandas as pd

from helao.deploy.hte.processors.libs.hispec_calibrate_downsample_parquet import (
    generate_interpolation_function,
    sawtooth2,
)


def test_the_fit_writes_nothing_into_the_working_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    t = np.linspace(0, 19.99, 2000)
    cv = pd.DataFrame(
        {
            "t_s": t,
            "Ewe_V": sawtooth2(t, 0.5, 10.0, 0.0, 0.2),
            "cycle": (t // 10).astype(int),
        }
    )
    fit = generate_interpolation_function(cv, starting_amp=0.5)
    assert len(fit) == 4 and np.isfinite(fit).all()
    assert list(tmp_path.iterdir()) == []
