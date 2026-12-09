"""Template failures must keep the template name through the generation wrap."""

import pytest
from pcileechfwgenerator.device_clone.pcileech_generator import _generation_root_cause
from pcileechfwgenerator.exceptions import PCILeechGenerationError, TemplateRenderError
from pcileechfwgenerator.templating.template_renderer import TemplateRenderer


def _syntax_error(tmp_path):
    (tmp_path / "broken.sv.j2").write_text("line one\n{{ a & b }}\n")
    renderer = TemplateRenderer(template_dir=tmp_path)
    with pytest.raises(TemplateRenderError) as info:
        renderer.render_template("broken.sv.j2", {"a": 1, "b": 2})
    return info.value


def test_syntax_error_names_template_and_line(tmp_path):
    error = _syntax_error(tmp_path)
    assert "broken.sv.j2:2" in str(error)
    assert "unexpected char '&'" in str(error)


def test_generation_error_keeps_template_name(tmp_path):
    try:
        raise RuntimeError("wrapped") from _syntax_error(tmp_path)
    except RuntimeError as outer:
        message = str(
            PCILeechGenerationError(
                "Firmware generation failed", root_cause=_generation_root_cause(outer)
            )
        )
    assert "broken.sv.j2:2" in message


def test_non_template_error_uses_root_cause():
    try:
        try:
            raise ValueError("deepest")
        except ValueError as inner:
            raise RuntimeError("outer") from inner
    except RuntimeError as outer:
        assert _generation_root_cause(outer) == "deepest"
