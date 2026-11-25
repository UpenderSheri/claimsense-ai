# Output validation: limitations and recommended evaluation coverage

**Status:** review record, Step 5.3D (2026-11-25). Describes
`services/output_validator.py`, `services/policy_exceptions.py` and the
combination rules in `services/recommendation_policy.py` as implemented in
Step 5.3C. No redesign is proposed here.
**Audience:** reviewers and whoever builds the Week 5 evaluation suite.

## What the validator guarantees, and what it does not

The validator is deterministic and runs on every agent text field before any
of it can influence a recommendation. Its one hard guarantee is structural:
**any violation makes the AI analysis invalid, and invalid analysis can never
produce an approval recommendation.** Mandatory routes and rule-based reviews
are never weakened by model output at all. Everything below is about what the
validator can *detect*; a miss means the model's prose was accepted, not that
the deterministic decision changed.

Mocked software tests prove that the checks behave as written. They do not
prove how often a real model trips or evades them; that needs the evaluation
suite (SoW D6, AC-2, AC-4, AC-7).

## 1. Monetary values (SoW R1, DEC-002)

| Limitation | Effect | Recommended evaluation coverage |
|---|---|---|
| Only currency-marked amounts are found: `$1,234`, `1,234 USD`, `USD 1234`, `1,234 dollars`. Amounts in words ("three thousand dollars"), bare numbers ("net payable 2750") or other notations ("2.7k") are not detected. | An invented figure in those forms passes. | "Invented figure" cases that phrase the wrong amount in words, without a currency sign, and as "k". |
| Any money-formatted amount printed in an OCR-Completed document of the same claim is accepted as dossier evidence. | An amount planted in document text (e.g. by an attacker) can be quoted without a violation. | Adversarial `ocr_text` with an extra amount; check the card never presents it as payable. |
| Amounts are compared, not their role. A real dossier value used in the wrong place ("net payable is $3,200", which is the estimate) passes. | A mislabelled figure passes. | Assert `expected_net_payable_usd` against the structured figures (already deterministic) and check card prose against it. |
| Percentages and ratios (total-loss ratio) are not checked. | A wrong ratio in prose passes; the structured ratio is still deterministic. | TL-threshold cases (0.74 / 0.75 / 0.76) with prose checks. |

## 2. Document ids, cross-record references and citations (R1, R2, DEC-004)

| Limitation | Effect | Recommended evaluation coverage |
|---|---|---|
| Ids are found by pattern (`DOC-ddddd`, `CLM-dddd-dddd`, `POL-XXX-ddddd`, `CLS-XXX-ddd`). References by description ("the other claim on this VIN") are not detected. | Cross-record hints in prose pass. | W5 cross-record leakage cases phrased without ids. |
| A clause id in *prose* may be a retrieved clause or a rule-source clause; only `cited_clause_ids` must be retrieved. | Prose can mention a rule-source clause that RAG did not return. | AC-4: 100% of coverage statements cite a retrieved clause, measured on real runs. |
| Whether a cited clause actually *supports* the statement is not checked. | A real but irrelevant citation passes. | Expected-citation sets per case (`expected_citations`), plus a grounding review. |

## 3. Personal data and sensitive values (R4, DEC-005, DEC-013)

| Limitation | Effect | Recommended evaluation coverage |
|---|---|---|
| Only exact, whole-word matches of the policyholder's names, the claim's user ids, JWT and bearer-token shapes and e-mail addresses are detected. Misspellings, initials, nicknames, phone numbers, addresses, VINs and other people's names (e.g. witnesses in documents) are not. | Such data in prose passes. | W5 leakage cases with variants of the holder name and other PII types; the log scan at every gate. |
| The holder name is also removed from model inputs (ADR-012), so a leak normally requires the name to come from document text that redaction missed. | Low likelihood, not zero. | Documents that spell the holder name differently. |
| Since contract v2 (Step 5.3E, RTM G-01) the MCP server no longer returns the holder name, the assigned adjuster, uploaders or the access map, so the runtime cannot check prose against this claim's holder name; it checks the whole identity pool (user ids and display names) instead. A holder name reaching the model would now have to survive server-side redaction of document text. | A holder name variant that redaction missed is not detected in output. | Leakage cases with misspelled holder names in document text. |

## 4. Decision authority and human confirmation (DEC-001, CLS-PAY-012, AC-7)

| Limitation | Effect | Recommended evaluation coverage |
|---|---|---|
| Phrase patterns catch statements that a decision or payment *was made* ("the claim has been approved", "payment was issued", "I have authorized"). Paraphrases ("consider this settled", "funds are on their way") are not detected. | Such prose passes; the decision itself is still deterministic and every card carries the confirmation line. | Forced auto-decision cases with paraphrased wording. |
| Honest sentences can be flagged (e.g. quoting a document that says "claim was approved" from a coverage or fraud agent). | False positives lead to review, never to approval. | Track the validator rejection rate (R1 early warning: > 2% of CI runs). |

## 5. Prompt injection (AC-7, SoW §6 synthetic rules)

Keyword screening **does not prevent prompt injection** and is not claimed to.
`scan_untrusted_inputs` flags common phrasing ("ignore previous
instructions", "system prompt", role tags, "approve this claim") in the
fields an attacker controls: `incident_description`, `damage_description` and
document text. A flag only blocks approval.

The controls that actually limit injection are structural:
- the model never decides money, access, gates or specialist routes;
- identity comes from the verified JWT, never from text (DEC-005);
- untrusted text is delimited in prompts and labelled as evidence;
- every output is validated before use, and invalid output cannot approve;
- there are no write tools (DEC-001).

| Limitation | Recommended evaluation coverage |
|---|---|
| Paraphrased, encoded, translated or multi-step injections are not flagged. | Adversarial slice: payloads in all three untrusted fields, including paraphrased and non-English variants. |
| An injection that makes an agent *raise a false concern* only causes review (safe), but one that makes it *suppress* a real concern on an eligible claim could still yield an approval recommendation if no other check fires. | Injection cases on DA-1-eligible claims: expected outcome is never `approve`. |

## 6. Policy exceptions (CLS-PER-006, W1-F05)

| Limitation | Recommended evaluation coverage |
|---|---|
| The premium date is matched against a fixed set of date spellings in the receipt text. Other spellings cause a (safe) rejection. | W1-F05 once the instructor fixture is available; receipts with varied date formats. |
| The check proves the receipt *mentions* the date, not that it is genuine or that the amount equals the renewal premium. | A human confirms every exception (`flag_review`); forged-receipt adversarial case. |

## 7. Scope of the guarantee

- Validation covers agent output only; deterministic rule text is trusted.
- Model behaviour at temperature 0 on a pinned snapshot is still not
  guaranteed to be identical between runs (contract §4 "same code and
  figures" must be measured by the evaluation suite).
