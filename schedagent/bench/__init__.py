"""可复现的基准 workload。"""

from .runner import BENCHES, run_bench, score_of

__all__ = ["BENCHES", "run_bench", "score_of"]
