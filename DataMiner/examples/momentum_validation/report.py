"""Render report.md for a phase-A run directory from its summary.json.

    python report.py ~/miner-data/momentum/runs/train-<config_hash>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from dataminer.momentum._runner import render_report, report_sections


def write_report(run_dir: Path) -> Path:
    summary = json.loads((run_dir / 'summary.json').read_text())
    path = run_dir / 'report.md'
    path.write_text(render_report(summary['meta'], report_sections(summary), summary['veto']))
    return path


if __name__ == '__main__':
    print(write_report(Path(sys.argv[1]).expanduser()))
