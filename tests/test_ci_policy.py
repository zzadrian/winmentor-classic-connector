import re
from pathlib import Path


def test_ci_pins_actions_and_uses_locked_dependencies():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/check.yml").read_text()
    references = re.findall(r"uses:\s+(\S+)", workflow)
    assert references
    assert all(
        re.fullmatch(r"[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+@[a-f0-9]{40}", ref) for ref in references
    )
    assert "uv sync --locked --extra dev --no-install-project" in workflow
    assert "uv pip install --offline --no-deps --no-build-isolation -e ." in workflow
    assert "python -m build --no-isolation" in workflow
    assert "pip install -e" not in workflow
