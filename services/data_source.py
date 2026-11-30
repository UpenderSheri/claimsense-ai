"""Controlled evaluation data source (Step 5.4B).

By default the API and the MCP server read the instructor dataset
(`data/instructor/claimsense_data.json`). The evaluation runner may point
them at a merged dataset (instructor records + SYNTHETIC fixtures) and a
directory of synthetic OCR text, through environment variables.

The override fails closed:
- it is honoured only when CLAIMSENSE_EVAL_MODE=1; a data override set
  without evaluation mode raises instead of being silently ignored;
- it is refused on AWS Lambda, so a deployed server can never serve
  fixture data.
"""

import os
from pathlib import Path

EVAL_MODE_ENV = "CLAIMSENSE_EVAL_MODE"
DATA_FILE_ENV = "CLAIMSENSE_DATA_FILE"
DOCUMENT_TEXT_DIR_ENV = "CLAIMSENSE_DOCUMENT_TEXT_DIR"
EVAL_ENV_KEYS = (EVAL_MODE_ENV, DATA_FILE_ENV, DOCUMENT_TEXT_DIR_ENV)


class DataSourceError(RuntimeError):
    """An evaluation data override was requested where it is not allowed."""


def _override(env_name: str) -> Path | None:
    value = os.environ.get(env_name)
    if not value:
        return None
    if os.environ.get(EVAL_MODE_ENV) != "1":
        raise DataSourceError(f"{env_name} is only allowed with {EVAL_MODE_ENV}=1")
    if os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
        raise DataSourceError("Evaluation data overrides are not allowed on AWS Lambda")
    return Path(value)


def data_file(default: Path) -> Path:
    """The dataset to read: the evaluation override, or `default`."""
    return _override(DATA_FILE_ENV) or default


def document_text_dir() -> Path | None:
    """Directory of synthetic OCR text (<claim_id>/<document_id>.txt), or None."""
    return _override(DOCUMENT_TEXT_DIR_ENV)
