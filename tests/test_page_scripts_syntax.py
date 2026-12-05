"""Every JavaScript function kept in a Python string parses.

A Python escape inside a normal string (\\" in "input[type=\\"checkbox\\"]") turned force_click_element's
script into a syntax error that went unnoticed for months: the agent only saw "JavaScript evaluation
failed". Skipped without Node.js.
"""

import ast
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "src"


def _page_scripts() -> list[tuple[str, int, str]]:
    """(file, line, script) for every string constant that is an arrow function."""
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value.lstrip()
                if text.startswith("(") and "=>" in text[:80] and "{" in text:
                    found.append((str(path.relative_to(ROOT)), node.lineno, text))
    return found


def test_the_scan_finds_the_agents_scripts() -> None:
    files = {f for f, _, _ in _page_scripts()}
    assert "applicant/adapters/agent_adapter.py" in files
    assert len(_page_scripts()) >= 10


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
@pytest.mark.parametrize("where,line,script", _page_scripts(), ids=lambda v: str(v)[:40])
def test_the_script_parses(where: str, line: int, script: str, tmp_path: Path) -> None:
    file = tmp_path / "script.js"
    file.write_text(f"const f = {script};\n", encoding="utf-8")
    result = subprocess.run(["node", "--check", str(file)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, f"{where}:{line}: {result.stderr.strip().splitlines()[-1:]}"
