import subprocess
import sys
from pathlib import Path


def test_optional_dependency_guards_collect_cleanly():
    root = Path(__file__).resolve().parents[2]
    assert not (root / "pytest.ini").exists()
    result = subprocess.run(
        [
            sys.executable, "-m", "pytest", "--collect-only", "-q",
            "calibration/test_measurement_contract.py",
            "calibration/tests/test_camp_report.py",
            "calibration/tests/test_production_safety.py",
            "tests/test_pose_analyzer.py",
            "tests/test_regression.py",
        ],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert "ERROR" not in result.stdout, result.stdout
    assert result.returncode in (0, 5), result.stdout
