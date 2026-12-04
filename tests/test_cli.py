import subprocess
import sys


def test_generate_help_runs() -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "shopfloor.generate", "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--seed" in proc.stdout
    assert "--out" in proc.stdout
