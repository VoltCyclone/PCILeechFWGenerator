"""The requester expects what the PCIe IP really advertises.

A donor's completion-timeout ranges of 0000b ("none") or a reserved encoding,
or Completion Timeout Disable without the qualified DRP startup path, can't be
represented on the 7-series IP. The IP override leaves the IP at its default
and records a fidelity gap; the requester policy has to follow the IP, or Stage
2 crashes on the range and the Vivado readback rejects the disable bit.
"""

import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from pcileechfwgenerator.vivado_handling.pcie_ip_donor_override import (
    DonorPCIeIPConfig,
    _format_extra_config_lines,
    _strip_unrepresentable_cpl_timeout,
)
from pcileechfwgenerator.vivado_handling.requester_plan import (
    REQUESTER_SOURCE,
    render_requester_plan_tcl,
    requester_policy_from_result,
)

BOARDS = Path(__file__).resolve().parents[1] / "lib" / "voltcyclone-fpga" / "CaptainDMA"


def _stage_ip(root: Path, board: str = "75t484_x1") -> None:
    (root / "ip").mkdir()
    shutil.copy(BOARDS / board / "ip" / "pcie_7x_0.xci", root / "ip" / "pcie_7x_0.xci")


def _result(ranges, disable=True, tags=False) -> dict:
    return {
        "template_context": {
            "device_config": {
                "cpl_timeout_ranges": ranges,
                "cpl_timeout_disable_sup": disable,
            },
            "pcie_extended_tag_supported": tags,
        }
    }


def _policy(root: Path, ranges, **kwargs):
    return requester_policy_from_result(
        root, _result(ranges, **kwargs), sources=[REQUESTER_SOURCE]
    )


@pytest.mark.parametrize("board", ["75t484_x1", "100t484-1"])
@pytest.mark.parametrize("ranges", ["none", "C", "D", "reserved:0101"])
def test_unrepresentable_ranges_follow_the_staged_ip(tmp_path, board, ranges):
    _stage_ip(tmp_path, board)
    policy = _policy(tmp_path, ranges)
    assert policy.cpl_timeout_ranges == "B"  # both boards ship Range_B
    assert policy.cpl_timeout_disable_supported is False
    assert policy.startup_qualification is None
    tcl = render_requester_plan_tcl(policy)
    assert "set expected_range Range_B\n" in tcl
    assert "set expected_disable 0\n" in tcl


def test_unrepresentable_ranges_without_a_staged_ip_say_why(tmp_path):
    with pytest.raises(ValueError, match="staged PCIe IP's Cpl_Timeout_Range"):
        _policy(tmp_path, "none")


@pytest.mark.parametrize("ranges", ["XYZ", None])
def test_malformed_or_missing_ranges_are_still_rejected(tmp_path, ranges):
    _stage_ip(tmp_path)
    with pytest.raises(ValidationError):
        _policy(tmp_path, ranges)


@pytest.mark.parametrize(
    "ranges,tags",
    [("BC", False), ("A", False), ("ABCD", True)],
)
def test_unqualified_disable_expects_what_the_ip_advertises(tmp_path, ranges, tags):
    policy = _policy(tmp_path, ranges, tags=tags)
    assert policy.cpl_timeout_ranges == ranges  # representable: still the donor's
    assert policy.cpl_timeout_disable_supported is False
    assert "set expected_disable 0\n" in render_requester_plan_tcl(policy)


def test_qualified_profile_without_qualified_sources_falls_back(tmp_path):
    # ABCD + Disable + no Extended Tag, but nothing staged to qualify against.
    policy = _policy(tmp_path, "ABCD")
    assert policy.startup_qualification is None
    assert policy.cpl_timeout_disable_supported is False


def test_donor_without_disable_is_unchanged(tmp_path):
    policy = _policy(tmp_path, "AB", disable=False)
    assert (policy.cpl_timeout_ranges, policy.cpl_timeout_disable_supported) == (
        "AB",
        False,
    )


def test_ip_override_and_requester_agree_for_a_none_donor(tmp_path):
    _stage_ip(tmp_path)
    policy = _policy(tmp_path, "none")
    extra = DonorPCIeIPConfig(
        cpl_timeout_ranges="none",
        cpl_timeout_disable_supported=True,
        extended_tag_supported=False,
    )
    stripped = _strip_unrepresentable_cpl_timeout(extra, policy)
    assert stripped.cpl_timeout_ranges is None
    assert stripped.cpl_timeout_disable_supported is None
    # The override leaves both at the IP default, which the policy expects.
    assert not any("Cpl_Timeout" in line for line in _format_extra_config_lines(stripped))
