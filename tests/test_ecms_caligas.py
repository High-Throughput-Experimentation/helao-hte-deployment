"""ECMS calibration experiments record the calibration cylinder as a GasSample.

The FE analysis reads the cylinder composition from the load action's
samples_in, and the calibration anchor rule there needs the wait to stay last.
"""

import pytest

from helao.deploy.hte.experiments import ECMS_exp as E
from helao.deploy.hte.sequences import ECMS_seq as S
from helao.helpers.premodels import Experiment


def _actions(fn, **kw):
    exp = Experiment(experiment_name=fn.__name__, experiment_params={})
    return [a.model_dump(mode="json") for a in fn(exp, **kw)]


@pytest.mark.parametrize("fn", [E.ECMS_sub_cali, E.ECMS_sub_cali_second])
def test_no_sample_adds_no_action(fn):
    names = [a["action_name"] for a in _actions(fn, Califlowrate_sccm=1.0)]
    assert "archive_custom_load" not in names
    assert names[-1] == "wait"


@pytest.mark.parametrize("fn", [E.ECMS_sub_cali, E.ECMS_sub_cali_second])
def test_sample_loaded_before_wait(fn):
    acts = _actions(fn, Califlowrate_sccm=1.0, caligas_sample_no=7)
    names = [a["action_name"] for a in acts]
    assert names[-1] == "wait"
    i = names.index("archive_custom_load")
    assert names[i + 1] == "archive_custom_unload"
    load = acts[i]["action_params"]
    assert load["custom"] == "caligas"
    assert load["load_sample_in"]["sample_no"] == 7
    assert load["load_sample_in"]["sample_type"] == "gas"
    # plain unload: empties the position for the next calibration, keeps the gas
    assert acts[i + 1]["action_params"] == {"custom": "caligas"}


@pytest.mark.parametrize(
    "seq",
    [
        "ECMS_MS_calibration",
        "ECMS_MS_calibration_recirculation",
        "ECMS_MS_calibration_second",
    ],
)
def test_sequence_passes_sample_no(seq):
    fn = getattr(S, seq)
    exps = fn(caligas_sample_no=7)
    cali = [e for e in exps if e.experiment_name.startswith("ECMS_sub_cali")]
    assert cali, "no calibration experiments"
    assert all(e.experiment_params["caligas_sample_no"] == 7 for e in cali)
    default = [e for e in fn() if e.experiment_name.startswith("ECMS_sub_cali")]
    assert all(e.experiment_params["caligas_sample_no"] == 0 for e in default)
