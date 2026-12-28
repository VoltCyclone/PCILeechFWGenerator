# Note: Kernel module (donor_dump) should be built on target system, not in container
# The module requires kernel headers matching the host kernel version
# Build instructions are available in src/donor_dump/Makefile

# ---------- build stage for VFIO constants ----------
FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd AS build

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 LC_ALL=C.UTF-8 TZ=UTC \
    PIP_BREAK_SYSTEM_PACKAGES=1

# ── base build deps ──────────────────────────────────────────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
        python3 python3-pip build-essential \
        linux-headers-generic \
        pciutils kmod ca-certificates git && \
    rm -rf /var/lib/apt/lists/*

WORKDIR /src

# ── Fetch voltcyclone-fpga at the pinned submodule commit ────────────────────
# Board files must match the release being built, not upstream's current tip.
# `pcileech build` passes the pin automatically; for a manual build use:
#   podman build --build-arg VOLTCYCLONE_FPGA_REF=$(git rev-parse HEAD:lib/voltcyclone-fpga) .
ARG VOLTCYCLONE_FPGA_REPO=https://github.com/VoltCyclone/voltcyclone-fpga.git
ARG VOLTCYCLONE_FPGA_REF
RUN set -eu; \
    if ! printf '%s' "${VOLTCYCLONE_FPGA_REF:-}" | grep -Eqx '[0-9a-f]{40}'; then \
        echo "ERROR: VOLTCYCLONE_FPGA_REF must be the full 40-char commit SHA from" >&2; \
        echo "       git rev-parse HEAD:lib/voltcyclone-fpga" >&2; \
        exit 1; \
    fi; \
    git init -q lib/voltcyclone-fpga; \
    cd lib/voltcyclone-fpga; \
    git remote add origin "$VOLTCYCLONE_FPGA_REPO"; \
    for attempt in 1 2 3; do \
        GIT_TERMINAL_PROMPT=0 git fetch -q --depth 1 origin "$VOLTCYCLONE_FPGA_REF" && break; \
        [ "$attempt" -lt 3 ] || { echo "ERROR: could not fetch $VOLTCYCLONE_FPGA_REF" >&2; exit 1; }; \
        echo "fetch failed (attempt $attempt), retrying" >&2; sleep $((attempt * 5)); \
    done; \
    git -c advice.detachedHead=false checkout -q FETCH_HEAD; \
    actual="$(git rev-parse HEAD)"; \
    [ "$actual" = "$VOLTCYCLONE_FPGA_REF" ] || { echo "ERROR: checked out $actual, expected $VOLTCYCLONE_FPGA_REF" >&2; exit 1; }; \
    [ -n "$(ls -A)" ] || { echo "ERROR: voltcyclone-fpga checkout is empty" >&2; exit 1; }; \
    rm -rf .git; \
    echo "✓ voltcyclone-fpga at $VOLTCYCLONE_FPGA_REF"

# ── VFIO constants patching ───────────────────────────────────────────────────
COPY vfio_helper.c patch_vfio_constants.py build_vfio_constants.sh ./
COPY src/cli/vfio_constants.py ./src/cli/
RUN mkdir -p src/cli && \
    chmod +x build_vfio_constants.sh && \
    (./build_vfio_constants.sh && cp src/cli/vfio_constants.py vfio_constants_patched.py) || \
    (echo "⚠ VFIO constants build failed, using original" && cp src/cli/vfio_constants.py vfio_constants_patched.py) && \
    echo "Content of patched file:" && head -20 vfio_constants_patched.py | grep -A 10 "Ioctl numbers" || echo "No ioctl numbers section found"

# ---------- runtime ----------
FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd AS runtime

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 LC_ALL=C.UTF-8 TZ=UTC \
    PCILEECH_PRODUCTION_MODE=true \
    PCILEECH_ALLOW_MOCK_DATA=false \
    PCILEECH_CONTAINER_MODE=true

RUN apt-get update && \
    apt-get install -y --no-install-recommends \
        python3 python3-venv pciutils bsdextrautils kmod ca-certificates git sudo \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# Create non-root user with limited sudo for VFIO module loading only
RUN useradd -m -r appuser && \
    echo "appuser ALL=(ALL) NOPASSWD: /sbin/modprobe vfio*, /sbin/modprobe -- vfio*" >> /etc/sudoers && \
    echo "Defaults !requiretty" >> /etc/sudoers

WORKDIR /app

# Ubuntu's system Python is externally managed (PEP 668), so pip refuses to
# install into it. Use a venv and put it first on PATH; `python3` everywhere
# below (entrypoint, healthcheck, podman --entrypoint) resolves to it.
ENV VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH
RUN python3 -m venv /opt/venv

# Copy requirements and install Python dependencies
COPY requirements.txt requirements-tui.txt ./
RUN pip install --no-cache-dir -r requirements.txt -r requirements-tui.txt

# Copy application files
COPY src ./src
COPY configs ./configs
COPY pcileech.py .
COPY pyproject.toml setup.cfg MANIFEST.in README.md ./

# pyproject maps pcileechfwgenerator.voltcyclone_fpga to lib/voltcyclone-fpga,
# so the board files must be in place before the package is installed.
COPY --from=build /src/lib/voltcyclone-fpga ./lib/voltcyclone-fpga

# Install the package itself so `from pcileechfwgenerator.xxx` imports work
# Note: Use regular install (not editable) since source is copied, not mounted
# SETUPTOOLS_SCM_PRETEND_VERSION is required because .git is not copied into the container,
# and setuptools-scm needs it to infer version. We also upgrade setuptools so that
# setuptools-scm>=8 (pulled by pip) is compatible (requires setuptools>=61).
RUN pip install --no-cache-dir --upgrade setuptools && \
    SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0 pip install --no-cache-dir . && \
    python3 -c "import pcileechfwgenerator; print('✓ pcileechfwgenerator installed successfully')" && \
    python3 -c "from pcileechfwgenerator.string_utils import safe_format; print('✓ string_utils imports work')" && \
    python3 -c "import pcileechfwgenerator.templating.template_renderer, pcileechfwgenerator.tui.dialogs.base; print('✓ templating and TUI imports work')"

# Copy the patched VFIO constants from build stage
COPY --from=build /src/vfio_constants_patched.py ./src/cli/vfio_constants.py

# Ensure __init__.py files exist in directories that don't have them
# IMPORTANT: Do NOT overwrite existing __init__.py files that have actual content
RUN for dir in $(find ./src -type d); do \
        if [ ! -f "$dir/__init__.py" ]; then \
            touch "$dir/__init__.py"; \
        fi; \
    done

# Copy and setup entrypoint
COPY entrypoint.sh /usr/local/bin/entrypoint
RUN chmod 755 /usr/local/bin/entrypoint

# Set up environment and permissions
# NOTE: Only /app should be in PYTHONPATH - the pcileechfwgenerator package is installed
# Adding /app/src causes module import conflicts with the installed package
ENV PYTHONPATH=/app
RUN mkdir -p /app/output && chown appuser /app/output

# Health check to verify essential dependencies
HEALTHCHECK --interval=30s --timeout=10s --start-period=5s --retries=3 \
    CMD python3 -c "import psutil, pydantic, sys; sys.exit(0)" || exit 1

USER appuser
ENTRYPOINT ["entrypoint"]
