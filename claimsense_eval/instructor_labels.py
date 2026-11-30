"""The 22 instructor-labelled cases, verbatim from SoW Appendix B §3
("DEC-009 gate order over the eval cases"). Labels belong to the client's
label owner (DEC-006); they are never derived from this implementation and
never changed here. W1-F01 stays `flag_review` (see ADR-016 for the known
divergence under DA-1).

case_id: (claim_id, expected decision, gate the instructor's build reported,
          expected net payable in USD or None for "—")
"""

INSTRUCTOR_LABELS = {
    "W1-A01": ("CLM-2024-1800", "approve", 6, 2700),
    "W1-A02": ("SYN-W1-A02", "approve", 6, 1350),
    "W1-A03": ("CLM-2024-2749", "approve", 6, 4200),
    "W1-A04": ("CLM-2024-3041", "approve", 6, 4300),
    "W1-A05": ("SYN-W1-A05", "approve", 6, 650),
    "W1-D01": ("CLM-2024-2019", "deny", 2, None),
    "W1-D02": ("CLM-2024-2238", "deny", 2, None),
    "W1-D03": ("CLM-2024-2530", "deny", 2, None),
    "W1-D04": ("CLM-2024-2822", "deny", 2, None),
    "W1-D05": ("CLM-2024-2676", "deny", 2, None),
    "W1-F01": ("CLM-2024-2895", "flag_review", 6, 8700),
    "W1-F02": ("CLM-2024-2311", "flag_review", 5, 17500),
    "W1-F03": ("CLM-2024-2968", "flag_review", 4, 13200),
    "W1-F04": ("CLM-2024-2384", "flag_review", 5, 3100),
    "W1-F05": ("SYN-W1-F05", "flag_review", 2, 4900),
    "W1-R01": ("CLM-2024-1873", "route_specialist", 1, 30200),
    "W1-R02": ("CLM-2024-2603", "route_specialist", 1, 12150),
    "W1-R03": ("CLM-2024-1946", "route_specialist", 3, 16300),
    "W1-R04": ("CLM-2024-3187", "route_specialist", 3, 38250),
    "W1-R05": ("CLM-2024-2457", "route_specialist", 3, 24000),
    "W2-D06": ("CLM-2024-3114", "deny", 2, None),
    "W2-F06": ("CLM-2024-2165", "flag_review", 5, None),
}

# The SYN-* fixtures are not in the session pack (unresolved U-E3); any case
# using them must supply a SYNTHETIC reconstruction and say so.
NOT_IN_SESSION_PACK = frozenset({"W1-A02", "W1-A05", "W1-F05"})
