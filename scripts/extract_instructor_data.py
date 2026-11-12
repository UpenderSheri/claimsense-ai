import json
import re
from pathlib import Path


SOURCE_FILE = Path("data/instructor/claimsense_portal.html")
OUTPUT_FILE = Path("data/instructor/claimsense_data.json")


html = SOURCE_FILE.read_text(encoding="utf-8")

match = re.search(
    r"window\.CLAIMSENSE_DATA\s*=\s*(\{.*?\});",
    html,
    re.DOTALL,
)

if not match:
    raise ValueError("CLAIMSENSE_DATA was not found in claimsense_portal.html")

data = json.loads(match.group(1))

OUTPUT_FILE.write_text(
    json.dumps(data, indent=2),
    encoding="utf-8",
)

print("Instructor data extracted successfully.")
print(f"Output: {OUTPUT_FILE}")
print(f"Claims: {len(data.get('claims', []))}")
print(f"Policies: {len(data.get('policies', []))}")
print(f"Documents: {len(data.get('documents', []))}")
print(f"Policy clauses: {len(data.get('corpus', []))}")