"""Scan ClaimSense AI logs for sensitive data (Milestone 4, SoW risk register:
"log scan at W4 and W5" for holder-name or JWT patterns).

Strictly read-only: log files are only opened for reading; nothing is
deleted, truncated, rewritten or cleaned.

Sensitive values are NEVER printed. A Finding stores only the file, line
number, category and the related claim/policy id - not the matched text.
Unexpected errors are reported by exception type only.

Usage (from the project root):
    python scripts/scan_logs.py                     # logs/access_audit.jsonl, logs/claim_audit.jsonl
    python scripts/scan_logs.py app.log export.json # specific files (e.g. saved request logs)
    python scripts/scan_logs.py --known-secrets-file my_passwords.txt

Exit codes: 0 clean, 1 sensitive data found, 2 usage or runtime error.
"""

import argparse
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = PROJECT_ROOT / "data" / "instructor" / "claimsense_data.json"
DEFAULT_LOGS = [
    PROJECT_ROOT / "logs" / "access_audit.jsonl",
    PROJECT_ROOT / "logs" / "claim_audit.jsonl",
]
JWT_SECRET_ENV = "CLAIMSENSE_JWT_SECRET"
DESCRIPTION_PREFIX_CHARS = 40
MIN_SECRET_LENGTH = 4


@dataclass(frozen=True)
class Rule:
    category: str
    pattern: re.Pattern
    ref: str | None = None  # claim or policy id the value belongs to


@dataclass(frozen=True)
class Finding:
    """Where sensitive data was found. Deliberately has no field for the value."""
    path: str
    line_number: int
    category: str
    ref: str | None = None


PATTERN_RULES = [
    Rule("jwt", re.compile(r"eyJ[A-Za-z0-9_-]{2,}\.[A-Za-z0-9_-]{2,}\.[A-Za-z0-9_-]*")),
    Rule("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)),
    Rule("argon2_hash", re.compile(r"\$argon2(?:id|i|d)\$")),
    Rule("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")),
]


def _word(value: str) -> re.Pattern:
    return re.compile(rf"\b{re.escape(value)}\b", re.IGNORECASE)


def _literal(value: str) -> re.Pattern:
    return re.compile(re.escape(value))


def load_rules(data: dict, extra_secrets: list[str] = ()) -> list[Rule]:
    """Build detection rules from the instructor data and known secrets."""
    rules = list(PATTERN_RULES)
    policies = {p["policy_id"]: p for p in data.get("policies", [])}

    for claim in data.get("claims", []):
        claim_id = claim["claim_id"]
        policy = policies.get(claim.get("policy_id"), {})

        names = {claim.get("holder"), policy.get("holder_first"), policy.get("holder_last")}
        names |= set((claim.get("holder") or "").split())
        for name in {n.strip() for n in names if n and n.strip()}:
            rules.append(Rule("holder_name", _word(name), claim_id))

        if claim.get("vehicle_vin"):
            rules.append(Rule("vin", _word(claim["vehicle_vin"]), claim_id))

        for field in ("incident_description", "damage_description"):
            text = (claim.get(field) or "").strip()
            if text:
                prefix = text[:DESCRIPTION_PREFIX_CHARS]
                rules.append(Rule("claim_content", re.compile(re.escape(prefix), re.IGNORECASE), claim_id))

    # Policies not referenced by any claim still carry holder names and VINs.
    claimed = {c.get("policy_id") for c in data.get("claims", [])}
    for policy_id, policy in policies.items():
        if policy_id in claimed:
            continue
        for name in (policy.get("holder_first"), policy.get("holder_last")):
            if name and name.strip():
                rules.append(Rule("holder_name", _word(name.strip()), policy_id))
        if policy.get("vehicle_vin"):
            rules.append(Rule("vin", _word(policy["vehicle_vin"]), policy_id))

    jwt_secret = os.environ.get(JWT_SECRET_ENV, "")
    if len(jwt_secret) >= MIN_SECRET_LENGTH:
        rules.append(Rule("jwt_secret", _literal(jwt_secret)))

    for secret in extra_secrets:
        if len(secret) >= MIN_SECRET_LENGTH:
            rules.append(Rule("known_secret", _literal(secret)))

    return rules


def _json_strings(value):
    """Yield every string inside a parsed JSON value (keys and values)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _json_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _json_strings(item)


def _searchable_texts(line: str) -> list[str]:
    """The raw line, plus its decoded strings if it is JSON.

    JSON logs escape non-ASCII characters and quotes (e.g. \\u2014), so a
    value can be present but not match the raw text.
    """
    texts = [line]
    try:
        texts.append("\n".join(_json_strings(json.loads(line))))
    except ValueError:
        pass
    return texts


def scan_lines(lines, rules: list[Rule], path: str) -> list[Finding]:
    """Return one Finding per (line, category, ref) match."""
    findings = []
    for line_number, line in enumerate(lines, start=1):
        texts = _searchable_texts(line)
        seen = set()
        for rule in rules:
            key = (rule.category, rule.ref)
            if key not in seen and any(rule.pattern.search(text) for text in texts):
                seen.add(key)
                findings.append(Finding(path, line_number, rule.category, rule.ref))
    return findings


def scan_file(path: Path, rules: list[Rule]) -> list[Finding]:
    # Read-only: "r" mode, never written.
    with open(path, "r", encoding="utf-8", errors="replace") as file:
        return scan_lines(file, rules, str(path))


def read_known_secrets(path: Path) -> list[str]:
    with open(path, "r", encoding="utf-8") as file:
        return [line.strip() for line in file if line.strip()]


def _display(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(path)


def run(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Scan ClaimSense logs for sensitive data.")
    parser.add_argument("logs", nargs="*", help="Log files to scan (default: project audit logs).")
    parser.add_argument(
        "--known-secrets-file",
        help="File with one known secret per line (e.g. demo passwords). Values are never printed.",
    )
    args = parser.parse_args(argv)

    if args.logs:
        paths = [Path(p) for p in args.logs]
        missing = [p for p in paths if not p.is_file()]
        if missing:
            for path in missing:
                print(f"Log file not found: {_display(path)}", file=sys.stderr)
            return 2
    else:
        paths = []
        for path in DEFAULT_LOGS:
            if path.is_file():
                paths.append(path)
            else:
                print(f"Skipped (not found): {_display(path)}", file=sys.stderr)

    extra = read_known_secrets(Path(args.known_secrets_file)) if args.known_secrets_file else []
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    rules = load_rules(data, extra)

    findings = []
    for path in paths:
        findings.extend(scan_file(path, rules))

    for f in findings:
        ref = f" ({f.ref})" if f.ref else ""
        print(f"{_display(Path(f.path))}:{f.line_number}  {f.category}{ref}")

    print(f"\nScanned {len(paths)} file(s). Values are never printed.")
    if not findings:
        print("No sensitive data found.")
        return 0

    lines_by_category = Counter({(f.path, f.line_number, f.category) for f in findings})
    per_file = Counter((path, category) for path, _, category in lines_by_category)
    print(f"{len(findings)} finding(s). Affected lines by file and category:")
    for (path, category), count in sorted(per_file.items()):
        print(f"  {_display(Path(path))}  {category}: {count} line(s)")
    return 1


def main(argv=None) -> int:
    """Entry point. Errors are reported by type only, so no value can leak."""
    try:
        return run(argv)
    except SystemExit as exit_:  # argparse usage errors
        return exit_.code if isinstance(exit_.code, int) else 2
    except Exception as error:  # noqa: BLE001
        print(f"Log scan failed: {type(error).__name__} (details withheld).", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
