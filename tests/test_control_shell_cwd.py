import sys

from alfredo.shell import run_cmd


def test_run_cmd_honors_cwd(tmp_path):
    out = run_cmd([sys.executable, "-c", "import os; print(os.getcwd())"],
                  cwd=str(tmp_path))
    assert out.strip() == str(tmp_path)
