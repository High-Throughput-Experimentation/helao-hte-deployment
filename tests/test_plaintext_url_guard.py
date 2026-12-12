"""No new plaintext helao-to-helao URL builders in the hte deployment (TLS phase 2)."""

from pathlib import Path
from typing import Final

from helao.core.tests.test_plaintext_url_guard import sweep_plaintext_urls

ROOT: Final[Path] = Path(__file__).resolve().parents[1]
PREFIX: Final[str] = f"helao/deploy/{ROOT.name}/"

#: relative path (from ROOT) -> (allowed count, reason)
ALLOWED: Final[dict[str, tuple[int, str]]] = {
    "servers/cam/axiscam_driver.py": (
        1,
        "device link: Axis camera on the instrument network (spec non-goal)",
    ),
    "servers/pdu/driver.py": (
        1,
        "device link: NetBooter PDU on the instrument network (spec non-goal)",
    ),
    "servers/xafs/driver.py": (
        1,
        "XAFS sidecar, bound to 127.0.0.1 (spec non-goal: loopback-only)",
    ),
}


def _targets() -> list[Path]:
    return sorted(
        p
        for p in ROOT.rglob("*.py")
        if not any(
            x in ("tests", "__pycache__") or x.startswith(".")
            for x in p.relative_to(ROOT).parts
        )
    )


def test_no_unlisted_plaintext_url():
    counts: dict[str, list[tuple[int, str]]] = {}
    for rel, line, text in sweep_plaintext_urls(_targets()):
        counts.setdefault(rel.removeprefix(PREFIX), []).append((line, text))
    problems = [
        f"{key}: {len(sites)} plaintext URL site(s), allowed {ALLOWED.get(key, (0, ''))[0]}: {sites}"
        for key, sites in counts.items()
        if len(sites) != ALLOWED.get(key, (0, ""))[0]
    ]
    problems += [
        f"{key}: listed but has no site" for key in ALLOWED if key not in counts
    ]
    assert not problems, "\n".join(problems)


def test_every_allowed_entry_has_a_reason():
    for key, (count, reason) in ALLOWED.items():
        assert count > 0 and reason.strip(), key


def test_sweep_reaches_known_files():
    rels = {p.relative_to(ROOT).as_posix() for p in _targets()}
    assert "servers/sample/bokeh/sample_vis.py" in rels
    assert not any(r.split("/")[0] == "tests" for r in rels)
