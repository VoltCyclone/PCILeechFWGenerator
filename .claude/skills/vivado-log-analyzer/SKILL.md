---
name: vivado-log-analyzer
description: Use when a Vivado synthesis or implementation run fails, or when the user asks "why did the build fail / what's wrong with this vivado log". Surfaces only the actionable error/critical-warning lines (plus Tcl/gate failures, negative-slack timing, resource exhaustion, and DRC violations) from large Vivado outputs (vivado_build.log, vivado.log, synth_1/runme.log, impl_1/runme.log, reports/*.rpt) so the diagnosis fits in context. Trigger when the user shares a Vivado log path, mentions "synthesis failed", "implementation failed", "place and route failed", "routing failed", "timing failure", "DRC error", "CDC", "clock coverage", "bitstream failed", "BRAM exhausted", or pastes raw Vivado output.
---

# Vivado Log Analyzer

## When to invoke

- A Vivado build (synth / impl / bitstream) failed and the user wants the cause.
- The user pastes or points at one of: `vivado_build.log` (what this tool
  writes), `vivado.log` (Vivado's own run log — the journal is `vivado.jou`),
  `*.runs/synth_1/runme.log`,
  `*.runs/impl_1/runme.log`, or any Stage-3 gate report under `reports/`
  (`timing_summary.rpt`, `drc.rpt`, `cdc.rpt`, `check_timing.rpt`,
  `cdc_check.log`), plus `*_utilization*.rpt`.
- Auto-trigger when a tool result contains `ERROR: [Synth`,
  `CRITICAL WARNING: [Place`, `ERROR: [DRC`, `ERROR: [Timing`,
  `Timing constraints are not met`, a Tcl `FATAL:` / `while executing`, or a
  gate message like "clock coverage" / "CDC" failing — i.e. any failed Vivado
  run (CLAUDE.md routes "Vivado errors (any)" here).

## What it does

Vivado logs are usually 5–50 MB and 95% noise. This skill runs
`scripts/analyze.py <log-path>` which extracts only:

- `ERROR:` and `CRITICAL WARNING:` lines, even when indented or prefixed with a
  `[HH:MM:SS]` timestamp. Grouped by stage (synthesis, place-route, timing, drc).
- **Tcl / gate failures that carry no `ERROR:` prefix** — `FATAL:`,
  `while executing`, `error "..."`, "Command failed", and `build_all.tcl`'s
  own gate messages. These are how Stage-3 gates (routed timing, clock
  coverage, DRC, CDC) report a failure, so they land in a `build-failure`
  bucket instead of being silently dropped.
- Negative-slack timing, parsed from the real two-row `report_timing_summary`
  table (WNS/WHS/TNS/THS), not just a one-line form.
- Resource utilization rows at/above 95% from `report_utilization`, matching
  the real site-type names (`Slice LUTs`, `Slice Registers`, `Block RAM Tile`,
  `DSPs`, `URAM`, etc.).
- DRC violations, both inline (`ERROR: [DRC UCIO-1] ...`) and from the
  `report_drc` rule-table rows (`UCIO-1  Critical Warning  ...`).
- IP licensing failures — only when the wording is a genuine entitlement
  failure ("no valid license", "license was not found"), so a generic
  `[Common 17-69] Command failed` is not mislabeled as a license problem.
- Missing input-file errors.

It groups by failure category, reserves output budget across the populated
categories (so a single decisive DRC/timing line is never crowded out by a
noisy earlier category), annotates each finding with `file:line`, and caps the
total at **~80 findings** (the rendered output is a little longer once category
headings and blank lines are counted).

**Exit codes:** `0` = ran fine (summary printed, or nothing found *and* no
failure signal); `1` = a failure signal was seen but nothing could be
classified (inconclusive — go read the tail / the gate report), or no logs were
found; `2` = bad path. A clean exit `0` with an empty summary is **not** proof
the build passed — see step 2 below.

## How to use

```bash
python3 .claude/skills/vivado-log-analyzer/scripts/analyze.py <path-to-log>
```

(From the repo root. For a pip install, the script isn't shipped — run the
analyzer from a source checkout, or just read the gate report directly.)

`<path-to-log>` can be any of:

- A single `.log` or `.rpt` file
- A Vivado project's `*.runs/` directory (walks `synth_1` / `impl_1`)
- A build output directory — it also reads `vivado_build.log` and the
  Stage-3 gate reports under `reports/`.

If the user hasn't given a path, prefer the exact output directory of the
failed run (honor a custom `--output`). The default is `./output/` (the
TUI/datastore flow nests it under `pcileech_datastore/`). The Vivado project
and its run logs live at `output/vivado_project/*.runs/synth_1|impl_1/runme.log`,
and the gate reports at `output/.../reports/*.rpt`. There is no top-level
`build/` output directory.

## After analysis

1. Print the categorized summary the script produced.
2. **Trust the build's exit status over the summary.** If the run is known to
   have failed but the summary is empty, the script exited `1` / "inconclusive",
   *or* the summary shows only secondary findings (e.g. a resource row) that
   don't actually explain a known gate failure — read the tail of
   `vivado_build.log` or the relevant `reports/*.rpt` (timing_summary / drc /
   cdc / check_timing) directly. Do **not** report "no errors found" as "the
   build passed".
3. Otherwise, don't re-read the full raw log for lines the summary already
   covers — that defeats the purpose of the skill. Reading a specific gate
   report or a bounded log tail to confirm the root cause is fine.
4. If timing is the failure category, the board `.xdc` files are staged into
   the output directory (`.../constraints`) from `lib/voltcyclone-fpga/`.
   **Those staged copies are regenerated every build, and their source
   `lib/voltcyclone-fpga/` is a hook-protected git submodule — do not hand-edit
   either.** A genuine constraint change must land upstream in
   `VoltCyclone/voltcyclone-fpga` first, then the submodule pointer is bumped.
   Stage 3 also fails on its own gates (routed timing, clock coverage, DRC,
   CDC), so expect those messages from `build_all.tcl` runs.
5. If resource exhaustion is the failure category, a user's option is a larger
   board target, selected at invocation (the part comes from the board
   definition in the submodule; the registry is
   `src/file_management/board_discovery.py` — don't edit it). Template bloat
   in `src/templates/sv/` is a developer fix that lands as a PR, never
   something to suggest to a user.
6. If IP licensing or "missing IP" errors appear, confirm the host Vivado
   install is licensed for the target part. Stage 3 runs on the host, not in
   the container.
7. **Talking to users:** never suggest hand-editing generated files (RTL, Tcl,
   `.xci`, `.xdc`) or the installed package to get past a gate. Edits are
   overwritten by the next build or skip a check the bitstream needs. Tell them
   what they can change (board, Vivado version, license, capture) or send them
   to Discord (https://discord.gg/dwQfMNsb7W) with `error_report.txt`.

## Anti-patterns

- Do not paste the raw Vivado log back to the user. They already have it.
- Do not run this on logs smaller than ~500 lines, just read them directly.
- Do not treat an empty summary / exit `0` as a passing build (see step 2).
- Do not "fix" timing failures by widening constraints. Board constraints come
  from the protected `lib/voltcyclone-fpga/` submodule (don't hand-edit it),
  and the Stage 2 TCL comes from `src/templating/tcl_builder.py`; a real
  change lands upstream as a PR.
