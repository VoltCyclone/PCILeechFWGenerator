"""
Shared constants for PCILeech firmware generation.

This module consolidates board mappings and other constants that were
previously duplicated across the build system.
"""

import random
from typing import Final, List, Optional

# Import the VendorID enum for use in fallback functions
try:
    from pcileechfwgenerator.pci_capability.dynamic_functions import (
        VendorID as ExternalVendorID,
    )

    # Use the external VendorID enum values
    VENDOR_ID_INTEL = ExternalVendorID.INTEL
    VENDOR_ID_REALTEK = ExternalVendorID.REALTEK
    VENDOR_ID_NVIDIA = ExternalVendorID.NVIDIA
    VENDOR_ID_AMD = ExternalVendorID.AMD_ATI
except ImportError:
    # Define fallback values if the import fails
    VENDOR_ID_INTEL = 0x8086
    VENDOR_ID_REALTEK = 0x10EC
    VENDOR_ID_NVIDIA = 0x10DE
    VENDOR_ID_AMD = 0x1002

# Common device IDs
DEVICE_ID_GENERIC = 0x1234  # Generic device ID for fallback
DEVICE_ID_INTEL_ETH = 0x1533  # Intel I210 Gigabit Network Connection
DEVICE_ID_INTEL_NVME = 0x2522  # Intel NVMe SSD Controller
DEVICE_ID_NVIDIA_GPU = 0x2204  # NVIDIA RTX GPU
DEVICE_ID_FALLBACK = 0x0000  # Fallback when device ID is missing

# Known synthetic/placeholder (vendor_id, device_id) pairs.
#
# A build that reaches the donor-ID validation gate carrying any of these never
# collected real donor data — emitting it would violate the project's "real
# donor hardware only" rule (AGENTS.md). These are rejected in addition to the
# missing/zero cases that the existing guards already catch.
#
# NOTE: only synthetic *pairs* are listed. The bare vendor IDs 0x8086 / 0x10EC /
# 0x10DE are legitimate real vendors; a real device must never be rejected just
# for its vendor.
#
# A pair must only be listed here if NO code path can carry a *genuine* donor's
# real identity through this gate as that pair. Every entry below is therefore a
# purely SYNTHETIC sentinel that the fallback machinery may emit when donor data
# is missing — never a real device ID. The fabrication path was fixed to only
# ever emit 0x8086:0x1234 (get_fallback_device_id always returns DEVICE_ID_GENERIC;
# tcl_builder's permissive default is the same pair), so no real donor's identity
# can arrive here as one of these pairs.
#
# HISTORY: this set used to contain the REAL IDs of common donor cards — Realtek
# RTL8168 (0x10EC:0x8168), Intel I210 (0x8086:0x1533), NVIDIA (0x10DE:0x2204) and
# the Intel NVMe controller (0x8086:0x2522) — because the fallback code fabricated
# or exposed those exact pairs, making a genuine such donor indistinguishable from
# a placeholder and wrongly rejecting it. Those IDs were removed once the fallbacks
# stopped emitting them. Do NOT re-add a real device ID here; fix the fallback to
# emit a synthetic sentinel instead.
#
# What remains is reachable as fabricated output: 0x8086:0x1234 is the sole value
# the fallback machinery can emit, and 0x10EE:0x0666 / 0x10EE:0x0007 are the Xilinx
# defaults baked into pcileech_fifo.sv that ship verbatim when donor patching fails
# (see fifo_donor_patcher). None is a real donor card anyone clones.
KNOWN_PLACEHOLDER_IDS: Final[frozenset] = frozenset(
    {
        (int(VENDOR_ID_INTEL), DEVICE_ID_GENERIC),  # 0x8086:0x1234 (sole fallback pair)
        (0x10EE, 0x0666),  # Xilinx pcileech_fifo.sv default (un-patched firmware)
        (0x10EE, 0x0007),  # Xilinx pcileech_fifo.sv default (un-patched firmware)
    }
)


def is_placeholder_donor_id(vendor_id: int, device_id: int) -> bool:
    """Return True if (vendor_id, device_id) is a known synthetic placeholder.

    Rejects only fabricated *pairs*, never a vendor on its own. Callers that
    need to clone a genuine device whose real IDs collide with the placeholder
    set must honor the ``PCILEECH_ALLOW_PLACEHOLDER_IDS=1`` escape hatch at the
    call site rather than weakening this set.

    Args:
        vendor_id: PCI vendor ID as an integer.
        device_id: PCI device ID as an integer.

    Returns:
        True if the pair is a known synthetic/placeholder identity.
    """
    return (int(vendor_id), int(device_id)) in KNOWN_PLACEHOLDER_IDS


# PCIe BAR type constants
BAR_TYPE_MEMORY_32BIT = 0
BAR_TYPE_MEMORY_64BIT = 1

# PCI configuration space constants
MAX_32BIT_VALUE = 0xFFFFFFFF  # Maximum 32-bit unsigned value
DEFAULT_EXT_CFG_CAP_PTR = 0x100  # Default extended capability pointer
DEFAULT_CLASS_CODE = "000000"  # Default class code for unknown devices
DEFAULT_REVISION_ID = "00"  # Default revision ID

# PCI device class codes
PCI_CLASS_NETWORK = "02"
PCI_CLASS_STORAGE = "01"
PCI_CLASS_DISPLAY = "03"
PCI_CLASS_AUDIO = "04"

# Power management states
POWER_STATE_D0 = "D0"  # Fully operational power state
POWER_STATE_D3 = "D3"  # Lowest power state

# Fallback vendor ID list for generating random vendor IDs when needed
FALLBACK_VENDOR_IDS: Final[List[int]] = [
    VENDOR_ID_INTEL,  # Intel
    VENDOR_ID_REALTEK,  # Realtek
    VENDOR_ID_NVIDIA,  # NVIDIA
    VENDOR_ID_AMD,  # AMD/ATI
]


def get_fallback_vendor_id(prefer_random: bool = False) -> int:
    """Get a fallback vendor ID, randomly selecting from list if requested.

    Args:
        prefer_random: If True, returns a random vendor ID from the fallback list.
                      If False, returns Intel's vendor ID (0x8086).

    Returns:
        A vendor ID integer to use as fallback.
    """
    if prefer_random:
        return random.choice(FALLBACK_VENDOR_IDS)
    return VENDOR_ID_INTEL  # Default to Intel


def get_fallback_device_id(vendor_id: Optional[int] = None) -> int:
    """Get a synthetic fallback device ID.

    Always returns the generic synthetic device ID (0x1234), regardless of
    vendor. It must NOT return a *real* device ID: pairing a real vendor with a
    real device ID here fabricates a plausible donor identity that collides with
    genuine hardware and forces that pair onto KNOWN_PLACEHOLDER_IDS (this is
    exactly how the real Realtek RTL8168, Intel I210 and NVIDIA defaults ended up
    blocklisted and rejected real donors). 0x8086:0x1234 stays a known placeholder.

    Args:
        vendor_id: Accepted for backward compatibility; ignored.

    Returns:
        The generic synthetic device ID (0x1234).
    """
    return DEVICE_ID_GENERIC


# Board to FPGA part mapping
BOARD_PARTS = {
    # Original boards
    "35t": "xc7a35tfgg484-2",
    "75t": "xc7a75tfgg484-2",
    # 100T CaptainDMA is an Artix-7 100T (FGG484-1). Use the 7-series part.
    "100t": "xc7a100tfgg484-1",
    # CaptainDMA boards
    "pcileech_75t484_x1": "xc7a75tfgg484-2",
    "pcileech_35t484_x1": "xc7a35tfgg484-2",
    "pcileech_35t325_x4": "xc7a35tcsg324-2",
    "pcileech_35t325_x1": "xc7a35tcsg324-2",
    # CaptainDMA 100T x1 board: Artix-7 100T, FFG484 package, -1 speed grade.
    "pcileech_100t484_x1": "xc7a100tfgg484-1",
    # CaptainDMA M2 100T: M.2 key-M variant of the 100T. Firmware is fully
    # compatible with the full-size CaptainDMA 100T, so it shares the same
    # part and project (CaptainDMA/100t484-1).
    "pcileech_100t484_m2": "xc7a100tfgg484-1",
    # Artix-7 100T x4 board (ZDMA-style): PCIe Gen2 x4 for 1000 MB/s transfer speeds
    "pcileech_100t484_x4": "xc7a100tfgg484-1",
    # Other boards
    "pcileech_enigma_x1": "xc7a75tfgg484-2",
    "pcileech_squirrel": "xc7a35tfgg484-2",
    "pcileech_pciescreamer_xc7a35": "xc7a35tcsg324-2",
    # Commercial PCILeech boards
    "pcileech_gbox": "xc7a35tfgg484-2",
    "pcileech_netv2_35t": "xc7a35tfgg484-2",
    "pcileech_netv2_100t": "xc7a100tfgg484-1",
    "pcileech_screamer_m2": "xc7a35tcsg324-2",
    # Development boards
    "pcileech_ac701": "xc7a200tfbg676-2",
}

# Canonical fallback board list (used when dynamic discovery fails)
BOARD_FALLBACKS: Final[List[str]] = [
    "pcileech_35t325_x4",
    "pcileech_35t325_x1",
    "pcileech_35t484_x1",
    "pcileech_75t484_x1",
    "pcileech_100t484_x1",
    "pcileech_100t484_m2",
    "pcileech_100t484_x4",
    "pcileech_enigma_x1",
    "pcileech_squirrel",
    "pcileech_pciescreamer_xc7a35",
    "pcileech_gbox",
    "pcileech_netv2_35t",
    "pcileech_netv2_100t",
    "pcileech_screamer_m2",
    "pcileech_ac701",
]

# Default FPGA part for unknown boards
DEFAULT_FPGA_PART = "xc7a35tcsg324-2"

# Vivado project configuration constants
VIVADO_PROJECT_NAME = "pcileech_firmware"
VIVADO_PROJECT_DIR = "./vivado_project"
VIVADO_OUTPUT_DIR = "."

# Synthesis and implementation strategies
SYNTHESIS_STRATEGY = "Vivado Synthesis Defaults"
IMPLEMENTATION_STRATEGY = "Performance_Explore"

# FPGA family detection patterns
FPGA_FAMILIES = {
    "ZYNQ_ULTRASCALE": "xczu",
    "ARTIX7_35T": "xc7a35t",
    "ARTIX7_75T": "xc7a75t",
    "KINTEX7": "xc7k",
}

# Legacy TCL files to clean up
LEGACY_TCL_FILES = [
    "build_unified.tcl",
    "unified_build.tcl",
    "build_firmware.tcl",
]

# Production mode defaults - enable all advanced features by default
PRODUCTION_DEFAULTS = {
    "ADVANCED_SV": True,
    "MANUFACTURING_VARIANCE": True,
    "BEHAVIOR_PROFILING": True,
    "POWER_MANAGEMENT": True,
    "ERROR_HANDLING": True,
    "PERFORMANCE_COUNTERS": True,
    "CONFIG_SPACE_SHADOW": True,
    "MSIX_CAPABILITY": True,
    "OPTION_ROM_SUPPORT": True,
    "DEFAULT_DEVICE_TYPE": "network",
}

# PCILeech Control Bit Definitions
PCILEECH_CONTROL_BITS = {
    # Core functionality
    "ENABLE": 0,  # rw[0] - Enable PCILeech functionality
    "DMA_ENABLE": 1,  # rw[1] - Enable DMA operations
    "SCATTER_GATHER": 2,  # rw[2] - Scatter-gather support
    "INTERRUPT": 3,  # rw[3] - Interrupt support
    # CFGTLP control bits
    "CFG_A7_BIT0": 20,  # rw[20] - Configuration address bit 7, bit 0
    "CFG_A7_BIT1": 21,  # rw[21] - Configuration address bit 7, bit 1
    "CFGTLP_WREN": 192,  # rw[192] - CFGTLP write enable
    "CFGTLP_ZERO_DATA": 203,  # rw[203] - CFGTLP zero data (0 = custom config space)
    "CFGTLP_EN": 204,  # rw[204] - CFGTLP enable
    "CFGTLP_FILTER": 205,  # rw[205] - CFGTLP filter
    "CFGTLP_PCIE_WRITE_EN": 206,  # rw[206] - CFGTLP PCIe write enable
    "ALLTLP_FILTER": 207,  # rw[207] - All TLP filter (moved from 206)
    "BAR_EN_START": 208,  # rw[223:208] - BAR enable bits
    "BAR_EN_END": 223,
}

# BAR Size Constants according to PCIe specification
BAR_SIZE_CONSTANTS = {
    # Address masks
    "MEMORY_ADDRESS_MASK": 0xFFFFFFF0,  # Memory BAR address mask (bits [31:4])
    "IO_ADDRESS_MASK": 0xFFFFFFFC,  # I/O BAR address mask (bits [31:2])
    # Type bits
    "TYPE_IO": 0x1,  # Bit 0: 1 = I/O, 0 = Memory
    "TYPE_64BIT": 0x4,  # Bits [2:1]: 10 = 64-bit memory BAR
    "TYPE_PREFETCHABLE": 0x8,  # Bit 3: 1 = Prefetchable memory
    # Minimum sizes per PCIe spec
    "MIN_MEMORY_SIZE": 128,  # Minimum memory BAR size (128 bytes)
    "MIN_IO_SIZE": 16,  # Minimum I/O BAR size (16 bytes)
    "MAX_IO_SIZE": 256,  # Maximum I/O BAR size (256 bytes)
    # Common BAR sizes
    "SIZE_4KB": 4 * 1024,
    "SIZE_8KB": 8 * 1024,
    "SIZE_16KB": 16 * 1024,
    "SIZE_32KB": 32 * 1024,
    "SIZE_64KB": 64 * 1024,
    "SIZE_128KB": 128 * 1024,
    "SIZE_256KB": 256 * 1024,
    "SIZE_512KB": 512 * 1024,
    "SIZE_1MB": 1024 * 1024,
    "SIZE_2MB": 2 * 1024 * 1024,
    "SIZE_4MB": 4 * 1024 * 1024,
    "SIZE_8MB": 8 * 1024 * 1024,
    "SIZE_16MB": 16 * 1024 * 1024,
    "SIZE_32MB": 32 * 1024 * 1024,
    "SIZE_64MB": 64 * 1024 * 1024,
    "SIZE_128MB": 128 * 1024 * 1024,
    "SIZE_256MB": 256 * 1024 * 1024,
}

# PCIe Maximum Payload Size (MPS) Constants
PCIE_MPS_CONSTANTS = {
    # Valid MPS values in bytes
    "MPS_128": 128,
    "MPS_256": 256,
    "MPS_512": 512,
    "MPS_1024": 1024,
    "MPS_2048": 2048,
    "MPS_4096": 4096,
    # MPS encoding values (for PCIe Device Control Register bits 7:5)
    "MPS_128_ENCODING": 0b000,  # 128 bytes
    "MPS_256_ENCODING": 0b001,  # 256 bytes
    "MPS_512_ENCODING": 0b010,  # 512 bytes
    "MPS_1024_ENCODING": 0b011,  # 1024 bytes
    "MPS_2048_ENCODING": 0b100,  # 2048 bytes
    "MPS_4096_ENCODING": 0b101,  # 4096 bytes
    # Tiny PCIe algorithm threshold
    # Payloads smaller than this may cause performance issues
    "TINY_PCIE_THRESHOLD": 256,
    # Default MPS if not specified
    "DEFAULT_MPS": 256,
}

# Map from MPS value to encoding
MPS_VALUE_TO_ENCODING = {
    128: 0b000,
    256: 0b001,
    512: 0b010,
    1024: 0b011,
    2048: 0b100,
    4096: 0b101,
}

# Map from encoding to MPS value
MPS_ENCODING_TO_VALUE = {v: k for k, v in MPS_VALUE_TO_ENCODING.items()}

# Valid MPS values
VALID_MPS_VALUES = list(MPS_VALUE_TO_ENCODING.keys())

# TCL Script Files
TCL_SCRIPT_FILES = {
    "PCIe_BASE_TCL": "pcie_7x_0.tcl",
    "PCIe_GEN3_TCL": "pcie3_7x_0.tcl",
    "BOARD_CONSTRAINTS": "board_constraints.xdc",
}
