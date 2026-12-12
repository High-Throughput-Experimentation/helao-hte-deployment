"""No new plaintext helao-to-helao URL builders in the hte deployment (TLS phase 2)."""

from collections import Counter
from pathlib import Path
from typing import Final

from helao.core.tests.test_plaintext_url_guard import sweep_plaintext_urls

ROOT: Final[Path] = Path(__file__).resolve().parents[1]
PREFIX: Final[str] = f"helao/deploy/{ROOT.name}/"

#: (path relative to ROOT, snippet from sweep_plaintext_urls) -> (allowed count, reason)
ALLOWED: Final[dict[tuple[str, str], tuple[int, str]]] = {
    (
        "servers/cam/axiscam_driver.py",
        "f\"http://{self.config_dict['axis_ip']}/jpg/1/image.jpg\"",
    ): (1, "device link: Axis camera on the instrument network (spec non-goal)"),
    ("servers/pdu/driver.py", "f'http://{hostname}/cmd.cgi?'"): (
        1,
        "device link: NetBooter PDU on the instrument network (spec non-goal)",
    ),
    (
        "servers/xafs/driver.py",
        "f\"http://{c.get('sidecar_host', '127.0.0.1')}:{self.port}\"",
    ): (1, "XAFS sidecar, bound to 127.0.0.1 (spec non-goal: loopback-only)"),
}


#: tests/ subtrees that hold operator-run scripts (not pytest tests), swept too.
SWEPT_TEST_DIRS: Final[tuple[str, ...]] = ("smoke", "browser_parity")


def _targets() -> list[Path]:
    return sorted(
        p
        for p in ROOT.rglob("*.py")
        if not any(
            x == "__pycache__" or x.startswith(".") for x in p.relative_to(ROOT).parts
        )
        and (
            p.relative_to(ROOT).parts[0] != "tests"
            or p.relative_to(ROOT).parts[1] in SWEPT_TEST_DIRS
        )
    )


def test_no_unlisted_plaintext_url():
    found: Counter[tuple[str, str]] = Counter()
    sites: dict[tuple[str, str], list[int]] = {}
    for rel, line, text in sweep_plaintext_urls(_targets()):
        key = (rel.removeprefix(PREFIX), text)
        found[key] += 1
        sites.setdefault(key, []).append(line)
    problems = [
        f"{key}: {found.get(key, 0)} plaintext URL site(s) at lines {sites.get(key, [])}, "
        f"allowed {ALLOWED.get(key, (0, ''))[0]}"
        for key in sorted(set(found) | set(ALLOWED))
        if found.get(key, 0) != ALLOWED.get(key, (0, ""))[0]
    ]
    assert not problems, "\n".join(problems)


def test_every_allowed_entry_has_a_reason():
    for key, (count, reason) in ALLOWED.items():
        assert count > 0 and reason.strip(), key


def test_sweep_reaches_known_files():
    rels = {p.relative_to(ROOT).as_posix() for p in _targets()}
    assert "servers/sample/bokeh/sample_vis.py" in rels
    assert "tests/smoke/golden_capture.py" in rels
    assert "tests/browser_parity/check_aligner.py" in rels
    assert not any(
        r.startswith("tests/") and r.split("/")[1] not in SWEPT_TEST_DIRS for r in rels
    )
