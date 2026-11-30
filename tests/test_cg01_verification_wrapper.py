"""Regression tests for the CG-01 packet heading guards in the PowerShell wrapper."""

from pathlib import Path
import re

WRAPPER = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "verification"
    / "CG-01-application-identity-on-demand.ps1"
)


def _packet_heading_patterns() -> tuple[str, str]:
    source = WRAPPER.read_text(encoding="utf-8")
    mode = re.search(
        r"\$packetText -notmatch '([^']*Execution mode:[^']*)'",
        source,
    )
    revision = re.search(
        r"\$packetText -notmatch '([^']*Revision:[^']*)'",
        source,
    )
    assert mode is not None, "Execution-mode packet guard is missing"
    assert revision is not None, "Revision packet guard is missing"
    return mode.group(1), revision.group(1)


def test_packet_heading_guards_accept_lf_and_windows_crlf() -> None:
    mode_pattern, revision_pattern = _packet_heading_patterns()
    for newline in ("\n", "\r\n"):
        packet = (
            "# CG-01 packet"
            + newline
            + "**Status:** Revision 7 — no execution is authorized."
            + newline
            + "**Revision:** 7."
            + newline
            + "**Execution mode:** On demand."
            + newline
        )
        assert re.search(mode_pattern, packet, re.MULTILINE)
        assert re.search(revision_pattern, packet, re.MULTILINE)


def test_packet_heading_guards_reject_wrong_revision() -> None:
    mode_pattern, revision_pattern = _packet_heading_patterns()
    packet = (
        "# CG-01 packet\r\n"
        "**Revision:** 6.\r\n"
        "**Execution mode:** On demand.\r\n"
    )
    assert re.search(mode_pattern, packet, re.MULTILINE)
    assert not re.search(revision_pattern, packet, re.MULTILINE)


def test_packet_heading_guards_require_actual_headings() -> None:
    mode_pattern, revision_pattern = _packet_heading_patterns()
    packet = (
        "# CG-01 packet\r\n"
        "Historical note: **Revision:** 7.\r\n"
        "Historical note: **Execution mode:** On demand.\r\n"
    )
    assert not re.search(mode_pattern, packet, re.MULTILINE)
    assert not re.search(revision_pattern, packet, re.MULTILINE)
