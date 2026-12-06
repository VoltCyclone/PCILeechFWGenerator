# PCILeech Firmware Generator

[![CI](https://github.com/voltcyclone/PCILeechFWGenerator/actions/workflows/consolidated-ci.yml/badge.svg?branch=main)](https://github.com/voltcyclone/PCILeechFWGenerator/actions/workflows/consolidated-ci.yml)
[![Security](https://github.com/voltcyclone/PCILeechFWGenerator/actions/workflows/security.yml/badge.svg?branch=main)](https://github.com/voltcyclone/PCILeechFWGenerator/actions/workflows/security.yml)
[![codecov](https://codecov.io/gh/voltcyclone/PCILeechFWGenerator/graph/badge.svg?token=JVX3C1WL86)](https://codecov.io/gh/voltcyclone/PCILeechFWGenerator)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://github.com/voltcyclone/PCILeechFWGenerator)
[![Latest Release](https://img.shields.io/github/v/release/voltcyclone/PCILeechFWGenerator?include_prereleases)](https://github.com/voltcyclone/PCILeechFWGenerator/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE.txt)
[![Discord](https://img.shields.io/badge/Discord-Support-5865F2?logo=discord&logoColor=white)](https://discord.gg/dwQfMNsb7W)

Generate PCIe DMA firmware from real donor hardware. The tool reads a donor card's configuration over VFIO and builds a PCILeech FPGA bitstream that presents as that card.

**Full documentation: <https://pcileechfwgenerator.voltcyclone.info>**

> [!WARNING]
> You need a real donor card. Firmware is built from the identifiers of an actual device, and placeholder values are rejected. Using your own donor keeps your firmware unique.

## How it works

A build runs in three stages:

1. **Collect (host, root):** reads the donor's config space, BARs, capability chain and MSI-X table over VFIO, and learns register behavior by tracing the native driver with `mmiotrace`.
2. **Generate (host or container):** renders SystemVerilog, TCL and COE files from the collected data.
3. **Synthesize (host, Vivado):** builds the bitstream. Timing, clock coverage, DRC and CDC checks must pass before a bitstream is written. Skip this stage with `--templates-only`.

See [Host-Container Pipeline](https://pcileechfwgenerator.voltcyclone.info/host-container-pipeline) and [Build Gates](https://pcileechfwgenerator.voltcyclone.info/build-gates) for details.

## Requirements

- Linux with VFIO and IOMMU enabled (Ubuntu 22.04+ or Debian 12+). macOS, Windows and WSL2 are not supported.
- Python 3.11 or newer
- A donor PCIe card (an inexpensive NIC, sound or capture card works)
- A PCILeech FPGA board, such as `pcileech_35t325_x1`, `pcileech_75t484_x1` or `pcileech_100t484_x1`
- Xilinx Vivado 2022.2 or newer to build bitstreams. The free edition covers 7-series boards.
- Optional: Podman, to run the generate stage in a container

## Install

Install into a virtual environment. Installing into the system Python fails with `externally-managed-environment` on current distros.

```bash
python3 -m venv ~/.pcileech-venv
source ~/.pcileech-venv/bin/activate
pip install "pcileechfwgenerator[tui]"
pcileech version
```

VFIO needs root. Add an alias that runs the venv's Python under sudo (`-E` keeps settings such as `PCILEECH_TELEMETRY`), and load the VFIO modules:

```bash
echo "alias pcileech-sudo='sudo -E ~/.pcileech-venv/bin/python3 -m pcileechfwgenerator.pcileech_main'" >> ~/.bashrc
source ~/.bashrc
sudo modprobe vfio vfio-pci
```

IOMMU setup and per-distro notes are in the [Installation Guide](https://pcileechfwgenerator.voltcyclone.info/installation).

## Usage

```bash
# Check that the donor is ready for VFIO
pcileech-sudo check --device 0000:03:00.0

# Interactive TUI (recommended for a first build)
pcileech-sudo tui

# Full build from the command line
pcileech-sudo build --bdf 0000:03:00.0 --board pcileech_35t325_x1

# Flash the result over USB (needs λConcept usbloader; you pick the programmer)
pcileech-sudo flash pcileech_datastore/output/pcileech_35t325_x1/output/<top>.bit
```

Common build options:

| Option | Effect |
| --- | --- |
| `--host-collect-only` | Collect donor data, then stop |
| `--templates-only` | Generate files but skip Vivado |
| `--local` | Generate locally instead of in a container |
| `--datastore DIR` | Where collected data and output go (default `pcileech_datastore`) |
| `--vivado-path PATH` | Use a specific Vivado install, for example `/tools/Xilinx/2025.1/Vivado` |
| `--no-mmio-learning` | Skip driver tracing during collection |
| `--writable-bar-fallback` | Serve writable RAM for a BAR with no learned register model. This is not donor behavior; the default is read-only |
| `--ft601-legacy-phy` | Use the older FT601 PHY (CaptainDMA 100T only) |

Vivado runs without a time limit by default. Set `PCILEECH_VIVADO_TIMEOUT` to a positive number of seconds to enforce a limit.

Run `pcileech build --help` for the full list. The [Quick Start](https://pcileechfwgenerator.voltcyclone.info/quick-start) and [Build Walkthrough](https://pcileechfwgenerator.voltcyclone.info/build-walkthrough) cover a first build step by step.

### Output

```
pcileech_datastore/
├── device_context.json    # collected donor data
├── msix_data.json         # collected MSI-X data
└── output/                # generated sources, build_all.tcl, and the .bit after synthesis
```

### Offline captures

You can collect a donor once and generate firmware later without it connected, on the same machine:

```bash
pcileech-sudo capture collect --bdf 0000:03:00.0 --output ./captures/donor
pcileech build --from-capture ./captures/donor --board pcileech_75t484_x1 --templates-only
```

> [!WARNING]
> Builds from a saved capture are unverified: nothing checks that the capture still matches hardware you have. Each one prints a warning and asks you to accept the risk (or needs `--accept-offline-risk` in scripts). Captures only work on the machine that collected them and contain your donor's real identity, so don't share them.

See [Offline Captures](https://pcileechfwgenerator.voltcyclone.info/offline-captures) for validation, import and limits.

### What the firmware supports

The firmware serves a full 4 KB config-space shadow (including extended capabilities) and the donor's MSI-X table from its own BAR. It does not generate interrupts, and registers the capture can't explain are not emulated. Board coverage and limits are in [MSI-X and Requester Support](https://pcileechfwgenerator.voltcyclone.info/msix-and-requester) and [Config Space Shadow](https://pcileechfwgenerator.voltcyclone.info/config-space-shadow).

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `externally-managed-environment` | Install into a venv, as shown above |
| `No module named 'textual'` | `pip install "pcileechfwgenerator[tui]"` |
| Permission denied, or VFIO errors | Run through `pcileech-sudo`, and run `sudo modprobe vfio vfio-pci` |
| "No boards available" in a source checkout | `git submodule update --init --recursive` |
| TUI refuses an older saved profile | Open the profile, reset the settings it lists to their defaults, and save |

For anything else, run `pcileech-sudo check --device <BDF>` (add `--fix --interactive` to step through suggested fixes), then see the [Troubleshooting Guide](https://pcileechfwgenerator.voltcyclone.info/troubleshooting) or ask on [Discord](https://discord.gg/dwQfMNsb7W). Bug reports go in [GitHub Issues](https://github.com/VoltCyclone/PCILeechFWGenerator/issues/new/choose). From a source checkout you can attach the output of `help_ticket.sh`, but review it first: it includes your hostname and the full `lspci` device list.

### Anonymous build and error reports

Reporting is on by default. The tool sends an anonymous report when a run fails and prints a report ID you can quote on Discord or in an issue. Pass `--no-report-errors` or set `PCILEECH_TELEMETRY=0` to disable reporting. Set `PCILEECH_TELEMETRY=preview` to see exactly what would be sent without sending it. `DO_NOT_TRACK=1` always disables reporting.

An error report contains the error type, a scrubbed message and stack frames (`module:function:line`), plus environment facts: tool, Python, distro and kernel versions, the command, board and build options, whether VFIO and IOMMU are set up, and paths reduced to shapes such as `~/<dir>/PCILeechFWGenerator`. Vivado failures can include the failed step or gate, scrubbed tool messages and metrics from the current build reports. Reports exclude `lspci` output, raw logs and literal paths. Device and vendor IDs, BDFs, serials, MAC and IP addresses, hostnames and usernames are scrubbed. Scrubbing is pattern-based, so check the preview if your errors are unusual.

Successful builds also send a short report with the board, version, final stage, duration bucket, and available Vivado timing and utilization. An anonymous, randomly generated install ID links reports from the same install.

Builds also check for newer releases. Set `PCILEECH_DISABLE_UPDATE_CHECK=1` to turn that off.

## Safety

- Keep generated firmware and captures private. They contain real device identifiers.
- Build on dedicated hardware, never on a production system.
- After collection, rebind the donor to its original driver (the TUI and CLI offer this).

## Contributing

To work from source, clone with submodules and install the dev extras:

```bash
git clone --recurse-submodules https://github.com/voltcyclone/PCILeechFWGenerator.git
cd PCILeechFWGenerator
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
sudo -E .venv/bin/python3 pcileech.py tui
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for tests, code style and pull requests.

## Acknowledgments

- The PCILeech community, for feedback and contributions
- @Simonrak, for the writemask implementation

## License and legal notice

MIT, see [LICENSE.txt](LICENSE.txt).

> [!IMPORTANT]
> This tool is for educational research and legitimate PCIe development. Use generated firmware only with hardware you own, against systems you own or are explicitly authorized to test. You are responsible for complying with applicable laws. Report vulnerabilities as described in [SECURITY.md](SECURITY.md).
