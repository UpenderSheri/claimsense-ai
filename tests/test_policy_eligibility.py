from services.policy_eligibility import check_policy_period


def test_incident_inside_policy_period():
    result = check_policy_period(
        incident_date="2024-02-14",
        policy_start="2023-04-25",
        policy_end="2024-04-25",
    )

    assert result["policy_period_eligible"] is True


def test_incident_on_policy_expiration_date():
    result = check_policy_period(
        incident_date="2024-04-25",
        policy_start="2023-04-25",
        policy_end="2024-04-25",
    )

    assert result["policy_period_eligible"] is True


def test_incident_after_policy_expiration():
    result = check_policy_period(
        incident_date="2024-01-31",
        policy_start="2023-01-28",
        policy_end="2024-01-28",
    )

    assert result["policy_period_eligible"] is False