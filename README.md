# PCILeech Firmware Generator

PCILeech Firmware Generator builds PCILeech FPGA firmware that presents as a real PCIe card you own. It reads the donor card's configuration over VFIO, generates the SystemVerilog and TCL for your board, and runs Vivado to produce a bitstream.

[![CI](https://github.com/voltcyclone/PCILeechFWGenerator/actions/workflows/consolidated-ci.yml/badge.svg?branch=main)](https://github.com/voltcyclone/PCILeechFWGenerator/actions/workflows/consolidated-ci.yml)
[![Security](https://github.com/voltcyclone/PCILeechFWGenerator/actions/workflows/security.yml/badge.svg?branch=main)](https://github.com/voltcyclone/PCILeechFWGenerator/actions/workflows/security.yml)
[![codecov](https://codecov.io/gh/voltcyclone/PCILeechFWGenerator/graph/badge.svg?token=JVX3C1WL86)](https://codecov.io/gh/voltcyclone/PCILeechFWGenerator)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://github.com/voltcyclone/PCILeechFWGenerator)
[![Latest Release](https://img.shields.io/github/v/release/voltcyclone/PCILeechFWGenerator?include_prereleases)](https://github.com/voltcyclone/PCILeechFWGenerator/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE.txt)
[![Discord](https://img.shields.io/badge/Discord-Support-5865F2?logo=discord&logoColor=white)](https://discord.gg/dwQfMNsb7W)

> [!WARNING]
> You need a real donor card. Firmware is built from the identifiers of an actual device, and placeholder values are rejected.

### Quick links

- [Documentation](https://pcileechfwgenerator.voltcyclone.info)
- [Supported boards](#supported-boards)
- [Install](#install)
- [Build your first firmware](#build-your-first-firmware)
- [Troubleshooting](#troubleshooting)
- [Discord](https://discord.gg/dwQfMNsb7W)

## How it works

A build has three stages:

1. **Collect** (host, root): reads the donor's config space, BARs, capability chain and MSI-X table, and learns register behavior by tracing the native driver with `mmiotrace`.
2. **Generate** (host or Podman container): renders SystemVerilog, TCL and COE files from the collected data.
3. **Synthesize** (host, Vivado): builds the bitstream. Timing, clock coverage, DRC and CDC checks must pass before it is written.

`--host-collect-only` stops after stage 1 and `--templates-only` stops after stage 2. For more info see [Host-Container Pipeline](https://pcileechfwgenerator.voltcyclone.info/host-container-pipeline) and [Build Gates](https://pcileechfwgenerator.voltcyclone.info/build-gates).

## Requirements

- Linux with VFIO and IOMMU enabled (Ubuntu 22.04+ or Debian 12+). macOS, Windows and WSL2 are not supported.
- Python 3.11 or newer
- A donor PCIe card (an inexpensive NIC, sound card or capture card works)
- A PCILeech FPGA board from the [list below](#supported-boards)
- Xilinx Vivado, only for stage 3. Vivado 2026.1 and newer need a license even for the free tier (generate a free one from AMD, or use 2025.2, which runs without one). On the CaptainDMA 75T and 100T boards, some donors (all four completion-timeout ranges, Completion Timeout Disable, and no Extended Tag Field) build with a startup controller that needs Vivado 2026.1 or newer. The build says so before it starts if your Vivado is older.
- Optional: Podman, to run the generate stage in a container

## Supported boards

Pass the board ID to `--board`. The TUI shows the same list by product name.

| Board | `--board` ID | FPGA | PCIe |
| --- | --- | --- | --- |
| CaptainDMA 75T | `pcileech_75t484_x1` | Artix-7 75T | x1 |
| CaptainDMA 100T | `pcileech_100t484_x1` | Artix-7 100T | x1 |
| CaptainDMA M2 100T | `pcileech_100t484_m2` | Artix-7 100T | x1 |
| CaptainDMA M2 (x1 firmware) | `pcileech_35t325_x1` | Artix-7 35T | x1 |
| CaptainDMA M2 (x4 firmware) | `pcileech_35t325_x4` | Artix-7 35T | x4 |
| CaptainDMA 4.1th | `pcileech_35t484_x1` | Artix-7 35T | x1 |
| Enigma X1 | `pcileech_enigma_x1` | Artix-7 75T | x1 |
| Screamer PCIe Squirrel | `pcileech_squirrel` | Artix-7 35T | x1 |
| ZDMA | `pcileech_100t484_x4` | Artix-7 100T | x4 |
| GBOX | `pcileech_gbox` | Artix-7 35T | x4 |

> [!NOTE]
> Full builds produce a bitstream for `pcileech_75t484_x1` and
> `pcileech_100t484_x1`, the boards whose clock-domain crossings are
> qualified. For any other board, `pcileech build` stops at startup, before
> Vivado runs; add `--templates-only` to generate its RTL without Vivado.

<details>
<summary><b>Legacy and development boards</b></summary>

| Board | `--board` ID | FPGA | PCIe |
| --- | --- | --- | --- |
| ScreamerM2 | `pcileech_screamer_m2` | Artix-7 35T | x4 |
| PCIeScreamer | `pcileech_pciescreamer_xc7a35` | Artix-7 35T | x1 |
| NeTV2 (35T) | `pcileech_netv2_35t` | Artix-7 35T | x4 |
| NeTV2 (100T) | `pcileech_netv2_100t` | Artix-7 100T | x4 |
| AC701/FT601 | `pcileech_ac701` | Artix-7 200T | x4 |

</details>

Not sure which one you have? Board photos and vendor notes are in [voltcyclone-fpga](https://github.com/VoltCyclone/voltcyclone-fpga). To add a new board, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Install

Install into a virtual environment. Installing into the system Python fails with `externally-managed-environment` on current distros.

```bash
python3 -m venv ~/.pcileech-venv
source ~/.pcileech-venv/bin/activate
pip install "pcileechfwgenerator[tui]"
pcileech version
```

VFIO needs root. Add an alias that runs the venv's Python under sudo, then load the VFIO modules:

```bash
echo "alias pcileech-sudo='sudo -E ~/.pcileech-venv/bin/python3 -m pcileechfwgenerator.pcileech_main'" >> ~/.bashrc
source ~/.bashrc
sudo modprobe vfio vfio-pci
```

> [!TIP]
> `sudo -E` keeps your environment, so settings such as `PCILEECH_TELEMETRY` still apply. A plain `sudo pcileech` runs the wrong Python.

**Update notices.** The CLI and TUI can show a cached newer release and how to upgrade.
The cache refreshes in the background at most daily, and failed commands can show a notice in piped logs.
Use `--skip-version-check`, set `PCILEECH_DISABLE_UPDATE_CHECK` to any nonempty value, or set `DO_NOT_TRACK=1` to opt out.
Update checks are also disabled when `CI` is set or the command runs in a container.

IOMMU setup and per-distro notes are in the [Installation Guide](https://pcileechfwgenerator.voltcyclone.info/installation).

## Build your first firmware

**1. Check that the donor is ready.** Find its address with `lspci`, then:

```bash
pcileech-sudo check --device 0000:03:00.0
```

**2. Build.** The TUI walks you through it and is the easiest way to start:

```bash
pcileech-sudo tui
```

Or run the whole build from the command line:

```bash
pcileech-sudo build --bdf 0000:03:00.0 --board pcileech_75t484_x1
```

**3. Flash.** `pcileech flash` uses λConcept `usbloader`, which must be in your `PATH`. Boards with their own flashing tool (CaptainDMA uses the CH347 tool) can flash the `.bit` from the output folder instead.

```bash
pcileech-sudo flash pcileech_datastore/output/pcileech_75t484_x1/output/<top>.bit
```

The [Build Walkthrough](https://pcileechfwgenerator.voltcyclone.info/build-walkthrough) covers each step in more detail.

<details>
<summary><b>Common build options</b></summary>

| Option | Effect |
| --- | --- |
| `--host-collect-only` | Collect donor data, then stop |
| `--templates-only` | Generate files but skip Vivado |
| `--local` | Generate locally instead of in a container |
| `--datastore DIR` | Where collected data and output go (default `pcileech_datastore`) |
| `--vivado-path PATH` | Use a specific Vivado install, for example `/tools/Xilinx/2025.2/Vivado` |
| `--no-mmio-learning` | Skip driver tracing during collection |
| `--writable-bar-fallback` | Serve writable RAM for a BAR with no learned register model. This is not donor behavior. The default is read-only. |
| `--register-bar N` | Clone donor memory BAR `N` as the register BAR. The default is the largest one, but BARs of 4 GiB or more (GPU memory) are passed over when there is another. |
| `--ft601-legacy-phy` | Use the older FT601 PHY (CaptainDMA 100T and 75T only) |

Vivado runs without a time limit by default. Pass `--vivado-timeout SECONDS` or set `PCILEECH_VIVADO_TIMEOUT` to enforce one. Run `pcileech build --help` for the full list.

</details>

<details>
<summary><b>Where the output goes</b></summary>

```text
pcileech_datastore/
├── device_context.json    # collected donor data
├── msix_data.json         # collected MSI-X data
└── output/                # generated sources, build_all.tcl, and the .bit after synthesis
```

</details>

<details>
<summary><b>Building later without the donor (offline captures)</b></summary>

Collect a donor once, then generate firmware later on the same machine without it connected:

```bash
pcileech-sudo capture collect --bdf 0000:03:00.0 --output ./captures/donor
pcileech build --from-capture ./captures/donor --board pcileech_75t484_x1 --templates-only
```

> [!WARNING]
> Builds from a saved capture are unverified: nothing checks that the capture still matches hardware you have. Each build prints a warning and asks you to accept the risk (scripts pass `--accept-offline-risk`). Captures only work on the machine that collected them and contain your donor's real identity, so don't share them.

See [Offline Captures](https://pcileechfwgenerator.voltcyclone.info/offline-captures) for validation, import and limits.

</details>

<details>
<summary><b>What the firmware emulates</b></summary>

The firmware serves a full 4 KB config-space shadow (including extended capabilities) and the donor's MSI-X table from its own BAR. It does not generate interrupts, and registers the capture can't explain are not emulated.

Board coverage and limits are in [MSI-X and Requester Support](https://pcileechfwgenerator.voltcyclone.info/msix-and-requester) and [Config Space Shadow](https://pcileechfwgenerator.voltcyclone.info/config-space-shadow).

</details>

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `externally-managed-environment` | Install into a venv, as shown in [Install](#install) |
| `No module named 'textual'` | `pip install "pcileechfwgenerator[tui]"` |
| Permission denied, or VFIO errors | Run through `pcileech-sudo`, and run `sudo modprobe vfio vfio-pci` |
| Vivado says no valid license was found | Generate a free license for 2026.1+, or use Vivado 2025.2 |
| `Unqualified requester Vivado version` | This donor needs Vivado 2026.1 or newer. Install it and generate a free license |
| `usbloader not found in PATH` | `pcileech flash` is only for LambdaConcept boards. Flash any other board (CaptainDMA, ZDMA, ...) by loading the `.bit` in its vendor's tool. For a LambdaConcept board, install `usbloader` somewhere root's PATH can find it, such as `/usr/local/bin` |
| "No boards available" in a source checkout | `git submodule update --init --recursive` |
| TUI refuses an older saved profile | Open the profile, reset the settings it lists to their defaults, and save |

Still stuck? Run `pcileech-sudo check --device <BDF> --fix --interactive` to step through suggested fixes, then:

- Read the [Troubleshooting Guide](https://pcileechfwgenerator.voltcyclone.info/troubleshooting)
- Ask on [Discord](https://discord.gg/dwQfMNsb7W)
- File a [bug report](https://github.com/VoltCyclone/PCILeechFWGenerator/issues/new/choose). From a source checkout you can attach the output of `help_ticket.sh`, but review it first: it includes your hostname and the full `lspci` device list.

## Safety

> [!IMPORTANT]
> - Keep generated firmware and captures private. They contain real device identifiers.
> - Build on dedicated hardware, never on a production system.
> - After collection, rebind the donor to its original driver. The TUI and CLI offer to do this.

## Contributing

Clone with submodules and install the dev extras:

```bash
git clone --recurse-submodules https://github.com/voltcyclone/PCILeechFWGenerator.git
cd PCILeechFWGenerator
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
sudo -E .venv/bin/python3 pcileech.py tui
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for tests, code style and pull requests.

### Acknowledgments

- The PCILeech community, for feedback and contributions
- @Simonrak, for the writemask implementation

## License and legal notice

MIT, see [LICENSE.txt](LICENSE.txt).

> [!IMPORTANT]
> This tool is for educational research and legitimate PCIe development. Use generated firmware only with hardware you own, against systems you own or are explicitly authorized to test. You are responsible for complying with applicable laws. Report vulnerabilities as described in [SECURITY.md](SECURITY.md).
