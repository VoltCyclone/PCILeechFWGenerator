#!/usr/bin/env python3
"""
VivadoRunner: Simplified Vivado Integration

A streamlined class that handles Vivado execution with minimal overhead,
designed to replace the complex container-based approach.
"""

import json
import logging
import os
import shlex
import stat
import typing
from pathlib import Path
from typing import Any, Dict, Optional

from pcileechfwgenerator.exceptions import BitstreamOutputError, BuildPublishError
from pcileechfwgenerator.log_config import get_logger
from pcileechfwgenerator.string_utils import (
    log_error_safe,
    log_info_safe,
    log_warning_safe,
    safe_format,
)
from pcileechfwgenerator.telemetry import scrub_message

from .build_evidence import (
    PORTABLE_BEGIN_RUN,
    PORTABLE_INPUT_CHECK,
    PORTABLE_PUBLISH_RESULT,
    bitstream_candidates,
    record_build_success,
    verify_build_manifest,
)
from .ip_lock_resolver import repair_ip_artifacts
from .pcileech_build_integration import validate_vivado_jobs
from .vivado_diagnostics import (
    MESSAGE_ID,
    VivadoDiagnostics,
    build_vivado_diagnostics,
)

if typing.TYPE_CHECKING:
    from .build_evidence import BuildInputManifest


class VivadoIntegrationError(Exception):
    """Exception raised when Vivado integration fails."""


class VivadoRunner:
    """
    Handles everything Vivado SIMPLY

    Attributes:
        board: current target device
        output_dir: dir for generated vivado project
        vivado_path: root path to xilinx vivado installation
            (all paths derived from here)
        logger: attach a logger
    """

    def __init__(
        self,
        board: str,
        output_dir: Path,
        vivado_path: str,
        logger: Optional[logging.Logger] = None,
        device_config: Optional[Dict[str, Any]] = None,
        prefix: str = "VIVADO",
        vivado_jobs: Optional[int] = None,
        vivado_timeout: Optional[int] = None,
    ):
        """Initialize VivadoRunner with simplified configuration.

        Args:
            board: Target board name (e.g., "pcileech_35t325_x1")
            output_dir: Directory for generated Vivado project
            vivado_path: Root path to Xilinx Vivado installation
            logger: Optional logger instance
            device_config: Optional device configuration dictionary
            vivado_jobs: Selected launch_runs job count; None keeps the
                generated script's default
            vivado_timeout: Seconds before Vivado is stopped; None means no
                limit unless PCILEECH_VIVADO_TIMEOUT sets one
        """
        self.logger: logging.Logger = logger or get_logger(self.__class__.__name__)
        self.board: str = board
        self.output_dir: Path = Path(output_dir)
        self.vivado_path: str = vivado_path
        self.device_config: Optional[Dict[str, Any]] = device_config
        self.vivado_timeout: Optional[int] = vivado_timeout
        self.vivado_jobs: Optional[int] = (
            None if vivado_jobs is None else validate_vivado_jobs(vivado_jobs)
        )

        # Derive paths from vivado_path
        self.vivado_executable: str = f"{self.vivado_path}/bin/vivado"
        self.vivado_bin_dir: str = f"{self.vivado_path}/bin"

        # Extract version from path (simple heuristic)
        self.vivado_version: str = self._extract_version_from_path(vivado_path)
        self.prefix: str = prefix
        self.diagnostics: VivadoDiagnostics | None = None

    def _extract_version_from_path(self, path: str) -> str:
        """Extract Vivado version from installation path."""
        # Look for version pattern like /tools/Xilinx/2025.1/Vivado
        import re

        version_match = re.search(r"(\d{4}\.\d+)", path)
        if version_match:
            return version_match.group(1)
        return "unknown"

    def _is_running_in_container(self) -> bool:
        """Check if we're running inside a container."""
        # Check for common container indicators
        container_indicators = [
            "/.dockerenv",
            "/run/.containerenv",
        ]

        for indicator in container_indicators:
            if Path(indicator).exists():
                return True

        # Check /proc/1/environ for container markers
        try:
            with open("/proc/1/environ", "rb") as f:
                environ = f.read().decode("utf-8", errors="ignore")
                if "container=podman" in environ or "container=docker" in environ:
                    return True
        except (OSError, IOError):
            pass

        return False

    def _run_vivado_on_host(self) -> None:
        """Export the same validated project for execution beside the artifacts."""
        from .pcileech_build_integration import integrate_pcileech_build

        try:
            build_script = integrate_pcileech_build(
                self.board,
                self.output_dir,
                device_config=self.device_config,
                vivado_jobs=self.vivado_jobs,
            )
            relative_script = (
                Path(build_script).resolve().relative_to(self.output_dir.resolve())
            )
            verify_build_manifest(Path(build_script))
            executable = str(
                Path(os.environ.get("HOST_VIVADO_PATH", self.vivado_path))
                / "bin"
                / "vivado"
            )
            host_script = self.output_dir / "run_vivado_on_host.sh"
            host_script.write_text(
                "#!/bin/sh\nset -eu\n"
                'cd -- "$(dirname -- "$0")"\n'
                f"python3 -c {shlex.quote(PORTABLE_BEGIN_RUN)} "
                f"{shlex.quote(str(relative_script.parent / 'build_inputs.json'))}\n"
                f"python3 -c {shlex.quote(PORTABLE_INPUT_CHECK)} "
                f"{shlex.quote(str(relative_script.parent / 'build_inputs.json'))}\n"
                f"{shlex.quote(executable)} -mode batch -source "
                f"{shlex.quote(str(relative_script))}\n"
                f"python3 -c {shlex.quote(PORTABLE_PUBLISH_RESULT)} "
                f"{shlex.quote(str(relative_script.parent / 'build_inputs.json'))}\n"
            )
            host_script.chmod(0o700)
        except Exception as exc:
            raise VivadoIntegrationError(
                f"Cannot prepare the host build from generated artifacts: {exc}"
            ) from exc
        raise VivadoIntegrationError(
            f"Container detected. Run the exported script on the host: {host_script}"
        )

    def run(self) -> None:
        """
        Hand-off to Vivado in batch mode using the generated scripts.
        If running in container, drop out to host for Vivado execution.

        Raises:
            VivadoIntegrationError: If Vivado integration fails
        """
        self.diagnostics = None
        # Ensure IP artifacts are writable/unlocked before Vivado touches them
        self._prepare_ip_artifacts()

        # Check if we're running in a container
        if self._is_running_in_container():
            log_info_safe(
                self.logger,
                "Container detected - dropping out to host for Vivado execution",
                prefix=self.prefix,
            )
            self._run_vivado_on_host()
            return

        log_info_safe(
            self.logger,
            safe_format(
                "Starting Vivado build for board: {board}",
                board=self.board,
            ),
            prefix=self.prefix,
        )
        log_info_safe(
            self.logger,
            safe_format(
                "Output directory: {dir}",
                dir=str(self.output_dir),
            ),
            prefix=self.prefix,
        )

        # Import these functions dynamically to avoid circular dependencies
        try:
            from .pcileech_build_integration import integrate_pcileech_build
            from .vivado_error_reporter import run_vivado_with_error_reporting
        except ImportError as e:
            raise VivadoIntegrationError("Vivado handling modules not available") from e

        try:
            # All donor builds use the same validated project constructor.
            build_script = integrate_pcileech_build(
                self.board,
                self.output_dir,
                device_config=self.device_config,
                vivado_jobs=self.vivado_jobs,
            )
            log_info_safe(
                self.logger,
                safe_format(
                    "Using integrated build script: {path}",
                    path=str(build_script),
                ),
                prefix=self.prefix,
            )
            build_tcl = build_script
        except Exception as e:
            raise VivadoIntegrationError(
                f"Cannot prepare the generated build artifacts: {e}. "
                "Refusing to fall back to a different source set."
            ) from e

        manifest = verify_build_manifest(Path(build_tcl))
        # After integrate_pcileech_build archived earlier results, before launch.
        self._preflight_startup_vivado_version(Path(build_tcl).parent, manifest)
        result = run_vivado_with_error_reporting(
            build_tcl,
            self.output_dir,
            self.vivado_executable,
            vivado_timeout=self.vivado_timeout,
        )

        launch_error = getattr(result, "launch_error", None)
        if isinstance(launch_error, str):
            # Nothing ran, so there is no log to diagnose. Say why instead of
            # reporting "rc=None at unknown: 0 errors".
            raise VivadoIntegrationError(
                f"Vivado could not be started: {launch_error}. "
                "Point --vivado-path at the Vivado install folder (the one "
                "containing bin/vivado), or source Vivado's settings64.sh "
                "before running."
            )
        if result.exit_code != 0:
            try:
                diagnostics = build_vivado_diagnostics(
                    result,
                    self.output_dir,
                    build_dir=Path(build_tcl).parent,
                    board=manifest.board,
                    part=manifest.part,
                    jobs=self.vivado_jobs,
                )
                message = diagnostics.failure_message()
            except Exception:
                diagnostics = VivadoDiagnostics(
                    exit_code=result.exit_code,
                    timed_out=result.timed_out,
                    monitor_error=getattr(result, "monitor_error", None),
                    part=manifest.part,
                    jobs=self.vivado_jobs,
                )
                message = diagnostics.failure_message()
            error = VivadoIntegrationError(message)
            error.vivado_diagnostics = diagnostics
            raise error

        self._require_one_bitstream(result, manifest, Path(build_tcl).parent)
        try:
            record_build_success(Path(build_tcl))
        except BuildPublishError as error:
            self._report_unpublished_build(error)
            raise
        try:
            from ..telemetry import is_enabled

            if is_enabled():
                self.diagnostics = build_vivado_diagnostics(
                    result,
                    self.output_dir,
                    build_dir=Path(build_tcl).parent,
                    board=manifest.board,
                    part=manifest.part,
                    jobs=self.vivado_jobs,
                )
        except Exception:  # noqa: BLE001 - best effort after recording the bitstream
            pass
        log_info_safe(
            self.logger,
            "Vivado implementation finished successfully ✓",
            prefix=self.prefix,
        )

    def _require_one_bitstream(self, result, manifest, build_dir: Path) -> None:
        """Name the cause when Vivado exits 0 without exactly one image.

        Post-build verification enforces the same rule and still runs after
        this; this check only replaces its generic refusal with the reason.
        """
        published = build_dir / "output"
        try:
            images = bitstream_candidates(build_dir)
        except OSError as exc:
            raise self._unreadable_bitstream_error(published, exc, ()) from None
        image_stat = None
        if len(images) == 1:
            try:
                image_stat = images[0].stat()
            except FileNotFoundError:
                # Moved or deleted since the listing: report it as missing.
                images = ()
            except OSError as exc:
                raise self._unreadable_bitstream_error(images[0], exc, images) from None
        if image_stat and stat.S_ISREG(image_stat.st_mode) and image_stat.st_size:
            return
        if not images:
            raise self._missing_bitstream_error(result, manifest, build_dir)
        if len(images) > 1:
            for image in images:
                log_error_safe(
                    self.logger,
                    "Bitstream in the build's output directory: {path}",
                    prefix=self.prefix,
                    path=str(image),
                )
            log_error_safe(
                self.logger,
                "Expected exactly one bitstream from this run in {path}. Earlier "
                "runs are moved to previous-output-* before Vivado starts, so "
                "these leftovers were written there by something else during "
                "the run, such as another build using the same output "
                "directory. Move the extra images out, or build into a "
                "separate output directory, then rebuild. Do not flash any of "
                "them.",
                prefix=self.prefix,
                path=str(published),
            )
            raise BitstreamOutputError(
                safe_format(
                    "Found {count} bitstreams in output/ after Vivado exited; "
                    "expected exactly one from this run. The output directory "
                    "has leftover images from another build",
                    count=len(images),
                ),
                problem="multiple",
                bitstreams=images,
            )
        log_error_safe(
            self.logger,
            "Vivado left an empty or unreadable bitstream at {path}. Do not "
            "flash it; see {log} for the cause and rebuild.",
            prefix=self.prefix,
            path=str(images[0]),
            log=str(self.output_dir / "vivado_build.log"),
        )
        raise BitstreamOutputError(
            "Vivado exited with status 0 but the bitstream in output/ is empty "
            "or not a regular file",
            problem="empty",
            bitstreams=images,
        )

    def _unreadable_bitstream_error(
        self, path: Path, exc: OSError, images: tuple
    ) -> BitstreamOutputError:
        """Say the image or its folder cannot be read, rather than missing."""
        log_error_safe(
            self.logger,
            "Cannot inspect {path}: {error}. Check its permissions and the "
            "disk, then rebuild.",
            prefix=self.prefix,
            path=str(path),
            error=str(exc),
        )
        return BitstreamOutputError(
            safe_format(
                "Vivado exited with status 0 but the bitstream in output/ "
                "cannot be inspected: {reason}",
                reason=exc.strerror or type(exc).__name__,
            ),
            problem="unreadable",
            bitstreams=images,
        )

    def _missing_bitstream_error(
        self, result, manifest, build_dir: Path
    ) -> BitstreamOutputError:
        """Report the gate or first Vivado error behind a missing bitstream."""
        try:
            # Only this process's stdout: vivado_build.log and the run logs
            # may come from another build sharing output/, and blaming its
            # step or gate here would be wrong.
            diagnostics = build_vivado_diagnostics(
                result,
                self.output_dir,
                build_dir=build_dir,
                board=manifest.board,
                part=manifest.part,
                jobs=self.vivado_jobs,
                failed=True,
                own_output=True,
            )
        except Exception:  # noqa: BLE001 - report the missing image regardless
            diagnostics = VivadoDiagnostics(
                exit_code=getattr(result, "exit_code", None),
                timed_out=getattr(result, "timed_out", False) is True,
                part=manifest.part,
                jobs=self.vivado_jobs,
            )
        # This process's own stdout, so a log shared with another run cannot
        # supply it. Any ERROR lines in a run that got this far were non-fatal.
        if getattr(result, "reported_bitstream_copy", False) is True:
            cause = (
                "Vivado reported copying one there, so something moved or "
                "deleted it after the build, such as another build using the "
                "same output directory"
            )
        elif diagnostics.gate:
            cause = safe_format(
                "the {gate} gate stopped the build: {message}",
                gate=diagnostics.gate,
                message=scrub_message(diagnostics.gate_message or ""),
            )
        elif diagnostics.errors:
            first = diagnostics.errors[0]
            cause = safe_format(
                "it stopped at {step} after {count} error(s); first: {code}{message}",
                step=diagnostics.last_step,
                count=diagnostics.error_count,
                code=(
                    f"[{first.id}] "
                    if first.id and MESSAGE_ID.fullmatch(first.id)
                    else ""
                ),
                message=scrub_message(first.message),
            )
        else:
            # Shared logs are left out above, so the cause is not known here.
            cause = safe_format(
                "this run printed no error and no bitstream-copy message "
                "(last step: {step}), so the cause is unknown",
                step=diagnostics.last_step,
            )
        message = safe_format(
            "Vivado exited with status {code} and no bitstream is in "
            "output/: {cause}",
            code=diagnostics.exit_code,
            cause=cause,
        )[:400]
        log_error_safe(
            self.logger,
            "{message}. See {log} for the full Vivado output.",
            prefix=self.prefix,
            message=message,
            log=str(self.output_dir / "vivado_build.log"),
        )
        error = BitstreamOutputError(message, problem="missing")
        error.vivado_diagnostics = diagnostics
        return error

    def _preflight_startup_vivado_version(
        self, build_dir: Path, manifest: "BuildInputManifest"
    ) -> None:
        """Refuse a known-older Vivado for a startup-qualified donor up front.

        Advisory: the Tcl guard inside Vivado stays authoritative. Only this
        build's manifest decides whether the policy applies, and only the
        executable's own reported version can refuse; an unknown version, or
        one guessed from the install path, is left to the Tcl guard.
        """
        from .requester_plan import POLICY_JSON
        from .requester_qualification import (
            parse_vivado_version,
            startup_vivado_version_error,
        )
        from .vivado_utils import get_vivado_version

        if not any(item.path == POLICY_JSON for item in manifest.artifacts):
            return
        try:
            policy = json.loads((build_dir / POLICY_JSON).read_text("utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(policy, dict) or not policy.get("startup_qualification"):
            return
        # Probe the executable the launcher runs, from where it runs it: it
        # passes the path unchanged with cwd=output_dir.resolve(), and a
        # relative path resolves against that cwd.
        try:
            version = get_vivado_version(
                self.vivado_executable, cwd=Path(self.output_dir).resolve()
            )
        except Exception:  # noqa: BLE001 - an unreadable probe is "unknown"
            version = "unknown"
        error = startup_vivado_version_error(version)
        if error is not None:
            log_error_safe(self.logger, error, prefix=self.prefix)
            refusal = VivadoIntegrationError(error)
            # What the Tcl guard's failure would report, minus an exit code:
            # Vivado never ran.
            refusal.vivado_diagnostics = VivadoDiagnostics(
                last_step="gate",
                gate="requester",
                gate_message=error,
                part=manifest.part,
                jobs=self.vivado_jobs,
            )
            raise refusal
        if parse_vivado_version(version) is not None:
            return
        if startup_vivado_version_error(self.vivado_version) is not None:
            log_warning_safe(
                self.logger,
                safe_format(
                    "Could not read the Vivado version from the executable; "
                    "its install path suggests {version}. If so, the build "
                    "will stop: this donor needs Vivado 2026.1 or newer.",
                    version=self.vivado_version,
                ),
                prefix=self.prefix,
            )

    def _report_unpublished_build(self, error: BuildPublishError) -> None:
        """Say what Vivado left behind and why it is not a qualified result."""
        log_error_safe(
            self.logger,
            "Vivado finished, but post-build verification failed: {reason}",
            prefix=self.prefix,
            reason=error.reason,
        )
        if not error.bitstreams:
            log_error_safe(
                self.logger,
                "No bitstream was found in the build's output directory",
                prefix=self.prefix,
            )
            return
        for image in error.bitstreams:
            log_warning_safe(
                self.logger,
                "Unqualified bitstream left at {path}. No build_result.json "
                "was written for it, so it is not a verified build of the "
                "recorded inputs. Do not flash it; fix the reason above and "
                "rebuild.",
                prefix=self.prefix,
                path=str(image),
            )

    def _prepare_ip_artifacts(self) -> None:
        """Repair stale lock files or permissions inside the output tree."""
        try:
            repair_ip_artifacts(
                self.output_dir,
                logger=self.logger,
                prefix=self.prefix,
            )
        except Exception as exc:  # pragma: no cover - best effort safeguard
            log_warning_safe(
                self.logger,
                safe_format(
                    "Failed to preflight IP artifacts: {err}",
                    err=str(exc),
                ),
                prefix=self.prefix,
            )

    def get_vivado_info(self) -> Dict[str, str]:
        """Get information about the Vivado installation.

        Returns:
            Dictionary with Vivado installation details
        """
        return {
            "executable": self.vivado_executable,
            "bin_dir": self.vivado_bin_dir,
            "version": self.vivado_version,
            "installation_path": self.vivado_path,
        }


def create_vivado_runner(
    board: str,
    output_dir: Path,
    vivado_path: str,
    device_config: Optional[Dict[str, Any]] = None,
    logger: Optional[logging.Logger] = None,
    vivado_jobs: Optional[int] = None,
) -> "VivadoRunner":
    """Factory function to create a VivadoRunner instance."""
    return VivadoRunner(
        board=board,
        output_dir=output_dir,
        vivado_path=vivado_path,
        device_config=device_config,
        logger=logger,
        vivado_jobs=vivado_jobs,
    )
