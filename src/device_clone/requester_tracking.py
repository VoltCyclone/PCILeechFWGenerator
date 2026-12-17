"""Required requester policy and the plan resolved from live Vivado readbacks."""

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

StartupBoard = Literal["pcileech_100t484_x1", "pcileech_75t484_x1"]

_DRP_STARTUP_SHA256 = "6d6810cdfecf75de41538d7c7a3d31bccb84488e8046e03d2a166a1e37751e2a"
_PCIE_A7_SHA256 = "8c0658f69e264d27ec94f6dfa36bf8dcd59c595df05ae90fcbba3b1a94293346"

# The controller model covers pcileech_pcie_drp_startup.sv. pcie_a7 and the
# top are pinned for how that controller is wired: its DRP ports, plan
# parameters and the endpoint reset gate. A board change to any of them must
# be re-checked before the pins move. The 75T board is a copy of the 100T
# (voltcyclone-fpga CaptainDMA/75t484_x1/check_100t_sync.py): its top differs
# only in the module name.
QUALIFIED_STARTUP_SOURCES: dict[str, dict[str, str]] = {
    "pcileech_100t484_x1": {
        "pcileech_pcie_drp_startup.sv": _DRP_STARTUP_SHA256,
        "pcileech_pcie_a7.sv": _PCIE_A7_SHA256,
        "pcileech_100t484_x1_top.sv": (
            "e875a06059400b458c645804f6bbe0cb558c4ab7c1bb60fcbf1390fd800fded5"
        ),
    },
    "pcileech_75t484_x1": {
        "pcileech_pcie_drp_startup.sv": _DRP_STARTUP_SHA256,
        "pcileech_pcie_a7.sv": _PCIE_A7_SHA256,
        "pcileech_75t484_x1_top.sv": (
            "ee759d293a904539b89991d65f633271349f76b6a471cad464911469c4fd2e6e"
        ),
    },
}
# The startup controller was qualified on the pcie_7x core that Vivado 2026.1
# generates (pcie_7x 3.3 core revision 27). Older releases ship older revisions
# with different XDC CDC/DRC waivers, so they stay unqualified; newer releases
# are allowed. The build checks both the Vivado version and the core revision.
MIN_STARTUP_VIVADO = "2026.1"
MIN_STARTUP_PCIE_7X_REVISION = 27
# The exact target each board's qualification is bound to.
STARTUP_TARGETS: dict[str, dict[str, str]] = {
    "pcileech_100t484_x1": {
        "qualification_id": "captaindma100t-gen1-abcd-drp64-v1",
        "part": "xc7a100tfgg484-1",
        "top": "pcileech_100t484_x1_top",
    },
    "pcileech_75t484_x1": {
        "qualification_id": "captaindma75t-gen1-abcd-drp64-v1",
        "part": "xc7a75tfgg484-2",
        "top": "pcileech_75t484_x1_top",
    },
}
QUALIFIED_STARTUP_MODEL_SHA256 = {
    "proof-summary.json": (
        "5a52c57b27c2701088f9944d29e18ce8d66b348c3d3182fb68ee483227dd7138"
    ),
    "abcd-endpoint-model-hashes.json": (
        "374410b87e1683483e4b481041a44d87be45069b4079f266bdf0c0860debd6f0"
    ),
    # Same model run with AER_Enabled=true.
    "abcd-aer-results.json": (
        "c1d0eec92f878ded73b2baf3f069df7d7ea1d38c3679a7a7279f270801d84ae0"
    ),
    "abcd-aer-positive.log": (
        "7203dca35ace37995d0c48c5ff0c256be516124d0cf9855f0d9863d00447b424"
    ),
}
# Per board: the controller model evidence above, plus for the 75T the same
# ABCD model campaign rerun on xc7a75tfgg484-2 with Vivado 2026.1. Its
# generated endpoint model sources are byte-identical to the 100T's, and the
# controller results match (0x3D05 -> 0x3F05, repeat resets 0x3F05, DevCap2
# 0x1F, dropped-write negative control rejected).
QUALIFIED_STARTUP_MODELS: dict[str, dict[str, str]] = {
    "pcileech_100t484_x1": dict(QUALIFIED_STARTUP_MODEL_SHA256),
    "pcileech_75t484_x1": {
        **QUALIFIED_STARTUP_MODEL_SHA256,
        "75t-proof-summary.json": (
            "254f9221d65f49c5481360722b14f668cfa686035794bbea1d31b72cbcfd91f7"
        ),
    },
}


class RequesterStartupQualification(BaseModel):
    """Shipped evidence for the controller mechanism, not full-board proof."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    qualification_id: Literal[
        "captaindma100t-gen1-abcd-drp64-v1", "captaindma75t-gen1-abcd-drp64-v1"
    ]
    scope: Literal["controller_model_only"]
    board: StartupBoard
    source_sha256: dict[str, str]
    model_evidence_sha256: dict[str, str]

    @model_validator(mode="after")
    def _known_evidence(self) -> "RequesterStartupQualification":
        if self.qualification_id != STARTUP_TARGETS[self.board]["qualification_id"]:
            raise ValueError("Requester startup qualification is for another board")
        if self.source_sha256 != QUALIFIED_STARTUP_SOURCES[self.board]:
            raise ValueError("Requester startup source hashes are not qualified")
        if self.model_evidence_sha256 != QUALIFIED_STARTUP_MODELS[self.board]:
            raise ValueError("Requester startup model evidence is not qualified")
        return self


def startup_qualification_for(board: str) -> RequesterStartupQualification:
    """Return the shipped qualification record for a startup-qualified board."""
    return RequesterStartupQualification(
        qualification_id=STARTUP_TARGETS[board]["qualification_id"],
        scope="controller_model_only",
        board=board,  # type: ignore[arg-type]  # validated as StartupBoard
        source_sha256=dict(QUALIFIED_STARTUP_SOURCES[board]),
        model_evidence_sha256=dict(QUALIFIED_STARTUP_MODELS[board]),
    )


class RequesterTrackingPolicy(BaseModel):
    """Donor inputs plus explicit build policies; no inferred donor values.

    Where the 7-series IP can't represent a donor completion-timeout
    capability (ranges 0000b or reserved; Disable Supported without the
    qualified startup path), the field holds what the IP advertises instead,
    matching the fidelity gap the IP override records. Vivado reads it back.
    """

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    cpl_timeout_ranges: Literal["A", "B", "AB", "BC", "ABC", "BCD", "ABCD"]
    cpl_timeout_disable_supported: StrictBool
    extended_tag_supported: StrictBool
    drp_ready_timeout_cycles: int = Field(ge=16, le=65535)
    startup_qualification: Optional[RequesterStartupQualification] = None

    @model_validator(mode="after")
    def _qualified_shape(self) -> "RequesterTrackingPolicy":
        if self.startup_qualification is not None and (
            self.cpl_timeout_ranges != "ABCD"
            or not self.cpl_timeout_disable_supported
            or self.extended_tag_supported
            or self.drp_ready_timeout_cycles != 64
        ):
            raise ValueError("Requester policy is outside startup qualification scope")
        return self


class RequesterTrackingPlan(RequesterTrackingPolicy):
    """A complete plan, after reading the actual IP used for this build."""

    clk_pcie_hz: Literal[62500000, 125000000, 250000000]
    trim_tlp_digest: StrictBool
    # EOF ECRC error handling is not integrated in the current RX path.
    ecrc_check_enabled: Literal[False]
    flow_control_interface_enabled: Literal[True]
    ip_initial_cpl_timeout_disable_supported: StrictBool
    startup_verified: Literal[False]

    @model_validator(mode="after")
    def _initial_state(self) -> "RequesterTrackingPlan":
        if self.startup_qualification is not None and (
            self.clk_pcie_hz != 62500000 or self.trim_tlp_digest
        ):
            raise ValueError("Resolved requester IP is outside qualification scope")
        if (
            self.ip_initial_cpl_timeout_disable_supported
            != self.cpl_timeout_disable_supported
            and self.startup_qualification is None
        ):
            raise ValueError("Unqualified requester IP-initial capability mismatch")
        return self
