"""Regression tests for the CG-01 packet heading guards in the PowerShell wrapper."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = ROOT / "scripts" / "verification" / "CG-01-application-identity-on-demand.ps1"
PACKET = (
    ROOT
    / "docs"
    / "development"
    / "r8-cg01-application-identity-verification-proposal.md"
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


def _actual_packet() -> str:
    return PACKET.read_text(encoding="utf-8")


def test_packet_heading_guards_accept_actual_packet_with_lf_and_windows_crlf() -> None:
    mode_pattern, revision_pattern = _packet_heading_patterns()
    packet = _actual_packet()

    # Exercise the actual pinned packet, not a separately hard-coded revision
    # fixture that can silently become stale when the packet is advanced.
    for newline in ("\n", "\r\n"):
        line_ending_variant = packet.replace("\r\n", "\n").replace("\n", newline)
        assert re.search(mode_pattern, line_ending_variant, re.MULTILINE)
        assert re.search(revision_pattern, line_ending_variant, re.MULTILINE)


def test_packet_heading_guards_reject_wrong_revision() -> None:
    mode_pattern, revision_pattern = _packet_heading_patterns()
    packet = _actual_packet()
    revision_heading = re.search(r"(?m)^\*\*Revision:\*\* (\d+)\.$", packet)
    assert revision_heading is not None, "Actual packet revision heading is missing"

    wrong_revision = str(int(revision_heading.group(1)) + 1)
    wrong_packet = re.sub(
        r"(?m)^(\*\*Revision:\*\* )\d+(\.)$",
        rf"\g<1>{wrong_revision}\g<2>",
        packet,
        count=1,
    )
    assert re.search(mode_pattern, wrong_packet, re.MULTILINE)
    assert not re.search(revision_pattern, wrong_packet, re.MULTILINE)


def test_packet_heading_guards_reject_wrong_execution_mode() -> None:
    mode_pattern, _ = _packet_heading_patterns()
    packet = _actual_packet()
    wrong_mode = re.sub(
        r"(?m)^(\\*\\*Execution mode:\\*\\* ).*$",
        r"\\g<1>Scheduled.",
        packet,
        count=1,
    )
    assert not re.search(mode_pattern, wrong_mode, re.MULTILINE)


def test_packet_heading_guards_require_actual_headings() -> None:
    mode_pattern, revision_pattern = _packet_heading_patterns()
    packet = (
        "# CG-01 packet\\r\\n"
        "Historical note: **Revision:** 8.\\r\\n"
        "Historical note: **Execution mode:** On demand.\\r\\n"
    )
    assert not re.search(mode_pattern, packet, re.MULTILINE)
    assert not re.search(revision_pattern, packet, re.MULTILINE)
