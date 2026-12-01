"""Evaluation subsets are verbatim copies of acceptance-dataset lines (no label can differ)."""

from pathlib import Path

from claimsense_eval.loader import load_dataset

DATASETS = Path(__file__).resolve().parents[1] / "evals" / "datasets"


def test_subsets_are_verbatim_lines_of_the_acceptance_dataset():
    full = set((DATASETS / "acceptance_150.jsonl").read_text().splitlines())
    subsets = sorted((DATASETS / "subsets").glob("*.jsonl"))
    assert subsets
    for subset in subsets:
        lines = subset.read_text().splitlines()
        assert lines and set(lines) <= full and len(lines) == len(set(lines)), subset.name
        load_dataset(subset)                                   # schema-valid on its own
