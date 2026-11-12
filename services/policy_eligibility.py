from datetime import date


def check_policy_period(
    incident_date: str,
    policy_start: str,
    policy_end: str,
) -> dict:
    """
    Deterministically determine whether an incident occurred
    within the policy period.
    """

    incident = date.fromisoformat(incident_date)
    start = date.fromisoformat(policy_start)
    end = date.fromisoformat(policy_end)

    eligible = start <= incident <= end

    return {
        "incident_date": incident_date,
        "policy_start": policy_start,
        "policy_end": policy_end,
        "policy_period_eligible": eligible,
    }