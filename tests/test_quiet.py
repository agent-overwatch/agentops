import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_quiet_line_names_status_gate_cost_and_result():
    import run_worker

    assert run_worker.quiet_line("done", True, 0.123456, "logs/x.result.md") == \
        "done gate=PASS cost=$0.1235 result=logs/x.result.md"
    assert run_worker.quiet_line("failed", False, 0, "logs/x.result.md") == \
        "failed gate=FAIL cost=$0.0000 result=logs/x.result.md"
