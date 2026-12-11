"""Requester gate failures name the capability that disagreed."""

import json

import pytest

from pcileechfwgenerator import telemetry
from pcileechfwgenerator.device_clone.requester_tracking import (
    RequesterTrackingPolicy,
    startup_qualification_for,
)
from pcileechfwgenerator.vivado_handling import build_evidence
from pcileechfwgenerator.vivado_handling.requester_plan import (
    render_requester_plan_tcl,
)
from pcileechfwgenerator.vivado_handling.vivado_error_reporter import (
    classify_gate,
)

DISABLE = (
    "Requester capability readback disagrees with donor: Completion Timeout "
    "Disable Supported is $disable in the IP, $expected_disable in the donor"
)
TAGS = (
    "Requester capability readback disagrees with donor: Extended Tag Field "
    "is $tags in the IP, $expected_tags in the donor"
)


def _policy(**changes) -> RequesterTrackingPolicy:
    fields = dict(
        cpl_timeout_ranges="ABCD",
        cpl_timeout_disable_supported=True,
        extended_tag_supported=False,
        drp_ready_timeout_cycles=64,
    )
    return RequesterTrackingPolicy(**(fields | changes))


@pytest.mark.parametrize("qualified", [False, True])
def test_each_capability_has_its_own_readback_error(qualified):
    changes = (
        {"startup_qualification": startup_qualification_for("pcileech_75t484_x1")}
        if qualified
        else {}
    )
    tcl = render_requester_plan_tcl(_policy(**changes))
    assert f'error "{DISABLE}"' in tcl
    assert f'error "{TAGS}"' in tcl
    # The disable check no longer also tests tags, and vice versa.
    assert "|| $tags != $expected_tags" not in tcl


@pytest.mark.parametrize(
    "message",
    [
        DISABLE.replace("$disable", "0").replace("$expected_disable", "1"),
        TAGS.replace("$tags", "0").replace("$expected_tags", "1"),
        "Unqualified requester capability state transition: Completion Timeout "
        "Disable Supported went 0 -> 1, startup qualification absent",
    ],
)
def test_detail_survives_scrubbing_and_classifies_as_requester(message):
    assert telemetry.scrub_message(message) == message
    if message.startswith("Requester"):
        assert classify_gate(message) == "requester"


def test_post_build_transition_error_names_values():
    script = build_evidence.PORTABLE_PUBLISH_RESULT
    assert (
        "Unqualified requester capability state transition: Completion"
        in script
    )
    compile(script, "<record>", "exec")
