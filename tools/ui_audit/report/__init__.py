"""Run Bundle diffing, trend tracking, and HTML report generation."""
from .diff import compare_runs
from .html_report import write_diff_report, write_run_report
from .trends import append_trend, load_trend_history, summarize_for_trend, write_trend_report

__all__ = [
    "compare_runs",
    "write_run_report",
    "write_diff_report",
    "append_trend",
    "load_trend_history",
    "summarize_for_trend",
    "write_trend_report",
]
