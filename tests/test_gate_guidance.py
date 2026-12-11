"""Failure advice tells users their options or where to get help, never to edit."""

import re

import pytest

from pcileechfwgenerator.vivado_handling import vivado_error_reporter as reporter
from pcileechfwgenerator.vivado_handling.vivado_error_reporter import (
    SUPPORT_URL,
    VivadoErrorParser,
    VivadoErrorReporter,
    VivadoErrorType,
)

# Advice that sends a user into generated RTL, constraints, IP or Tcl.
NUDGES = re.compile(
    r"XDC|add (?:pipeline )?registers|regenerate (?:the )?PCIe IP|clock constraints"
    r"|check .*(?:logic|definitions|signal)|comment out|edit (?:the )?build",
    re.I,
)


def _all_advice() -> list[str]:
    parser = VivadoErrorParser()
    fixes = [
        parser._get_pcileech_specific_fix("msg", "pcileech_tlps128_x.sv", kind)
        for kind in VivadoErrorType
    ]
    lines = VivadoErrorReporter()._generate_recommendations(
        [reporter.VivadoError(kind, reporter.ErrorSeverity.ERROR, "x") for kind in VivadoErrorType]
    )
    return [f for f in fixes if f] + lines + list(reporter._GATE_GUIDANCE.values())


def test_no_advice_tells_users_to_edit_the_design():
    offenders = [text for text in _all_advice() if NUDGES.search(text)]
    assert offenders == []


def test_every_gate_has_guidance():
    assert set(reporter._GATE_PATTERNS) <= set(reporter._GATE_GUIDANCE)


@pytest.mark.parametrize("gate", sorted(reporter._GATE_GUIDANCE))
def test_gate_guidance_offers_an_option_or_support(gate):
    text = reporter._GATE_GUIDANCE[gate]
    assert SUPPORT_URL in text or "Vivado version" in text


def test_gate_failure_line_carries_its_guidance():
    parser = VivadoErrorParser()
    error = parser._parse_error_line(
        "Requester capability readback disagrees with donor", 1
    )
    assert error is not None
    assert error.suggested_fix == reporter._GATE_GUIDANCE["requester"]


def test_recommendations_end_with_support():
    lines = VivadoErrorReporter()._generate_recommendations(
        [reporter.VivadoError(VivadoErrorType.TIMING_ERROR, reporter.ErrorSeverity.ERROR, "x")]
    )
    text = "\n".join(lines)
    assert "Need help?" in text
    assert SUPPORT_URL in text
    assert "Don't edit the generated files" in text
