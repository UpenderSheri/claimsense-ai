"""Privacy-safe citation diagnostics (Step 5.7B.4E, ADR-024).

Classifies the clause ids an agent cited against this run's retrieval and the
deterministic rule sources. Only ids of the APPROVED policy corpus are ever
recorded; anything else (an invented or malformed id, or free text) is only
COUNTED. Diagnostics never change a decision or a validation result.

Categories:
  retrieved_only            retrieved in this run, not a rule source (citable)
  retrieved_and_rule_source retrieved and also a rule source (citable)
  rule_source_only          a deterministic rule source that was NOT retrieved (not citable)
  corpus_other              another corpus clause, neither retrieved nor a rule source (not citable)
  unknown_count             ids that are not in the approved corpus (count only)
"""

import json
from functools import lru_cache
from pathlib import Path

from services.data_source import data_file

CORPUS_FILE = Path("data/instructor/claimsense_data.json")
CATEGORIES = ("retrieved_only", "retrieved_and_rule_source", "rule_source_only", "corpus_other")


@lru_cache(maxsize=1)
def corpus_clause_ids() -> frozenset:
    """The approved policy corpus (the 12 instructor clauses)."""
    try:
        data = json.loads(data_file(CORPUS_FILE).read_text(encoding="utf-8"))
        return frozenset(c["id"] for c in data.get("corpus", []) if isinstance(c.get("id"), str))
    except (OSError, ValueError, KeyError, TypeError):
        return frozenset()


def classify_citations(cited, retrieved, rule_sources, corpus=None) -> dict:
    corpus = corpus_clause_ids() if corpus is None else frozenset(corpus)
    retrieved, rule_sources = set(retrieved or ()), set(rule_sources or ())
    result = {category: [] for category in CATEGORIES}
    result["unknown_count"] = 0
    for clause_id in dict.fromkeys(cited or ()):
        if not isinstance(clause_id, str) or clause_id not in corpus:
            result["unknown_count"] += 1
        elif clause_id in retrieved and clause_id in rule_sources:
            result["retrieved_and_rule_source"].append(clause_id)
        elif clause_id in retrieved:
            result["retrieved_only"].append(clause_id)
        elif clause_id in rule_sources:
            result["rule_source_only"].append(clause_id)
        else:
            result["corpus_other"].append(clause_id)
    result["cited_count"] = len(list(dict.fromkeys(cited or ())))
    return result
