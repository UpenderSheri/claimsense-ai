# Evaluation data

Design: [docs/evaluation_framework_design.md](../docs/evaluation_framework_design.md)
(ADR-019). Runner: the `claimsense_eval` package.

| Path | Content |
|---|---|
| `schema/eval_case.schema.json` | JSON Schema of one case, generated from `claimsense_eval/schema.py` (a test keeps them in sync) |
| `datasets/instructor_w1_w2.jsonl`, `datasets/manifest.json` | The 22 Appendix B cases (labels verbatim) and the SHA-256 manifest |
| `datasets/acceptance_150.jsonl`, `datasets/acceptance_150_summary.md` | The 150-case acceptance dataset (22 instructor + 128 synthetic, labels PROPOSED) and its reviewable summary |
| `fixtures/synthetic_v1.json` | SYNTHETIC fixtures for the 128 project-derived cases |
| `builders/build_acceptance_v1.py`, `builders/summarize_acceptance.py` | Rebuild the 128 synthetic cases, fixtures and manifest; regenerate the summary (a test checks the builder reproduces the committed dataset) |
| `fixtures/w1_reconstructed.json` | RECONSTRUCTED SYNTHETIC fixtures for SYN-W1-A02, A05 and F05 (not instructor records) |
| `config/pricing.json` | OpenAI standard prices, dated and sourced (verified 2026-11-27) |
| `config/evaluation.json` | Budget ceiling, per-claim cost estimate, repeats needed for final acceptance (3) |
| `eval_cases.json` | Legacy Milestone 1 case (old vocabulary); not read by the runner |

Rules:
- Instructor labels (SoW Appendix B) are copied verbatim; the loader rejects
  any change, including W1-F01.
- Synthetic labels cite the documented requirements they are derived from,
  never this implementation. Project approval and instructor/client approval
  are recorded separately.
- Scripted (mocked) agent outputs belong to the `validator` suite and never
  count as acceptance evidence.
- Instructor PDFs are not committed; fixtures carry synthetic OCR text only.

Run (no OpenAI calls in these modes):

```bash
python -m claimsense_eval --dataset evals/datasets/<file>.jsonl --mode deterministic
python -m claimsense_eval --dataset evals/datasets/<file>.jsonl --mode mocked
# Live (calls OpenAI, costs money; only with approval):
python -m claimsense_eval --dataset evals/datasets/<file>.jsonl --mode live --allow-live
```

Reports go to `reports/` (git-ignored). Only a clean, committed, live run can
produce a gate verdict; other runs are labelled "NOT A LIVE MODEL EVALUATION".
