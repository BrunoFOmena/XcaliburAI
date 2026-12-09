"""Grounded numbers: the "× 10" notation and zeros against tiny values (#118)."""

import pytest

from xcalibur.agents.grounding import numbers_in_text, ungrounded_numbers

BRANCH = {"total_branch_length": 7.2075e-07}


@pytest.mark.parametrize(
    "text",
    [
        "7.2 × 10⁻⁷",
        "7,2 x 10^-7",
        "7.2·10^-7",
        "7.2*10^-7",
        "7,2 X 10^−7",  # the minus sign (U+2212)
        "7.2075 × 10⁻⁷",
        "72 × 10⁻⁸",
    ],
)
def test_times_ten_notation_is_one_number(text):
    assert numbers_in_text(f"total length {text} subst./site") == [text]
    assert ungrounded_numbers(f"O comprimento total é {text}.", [BRANCH]) == []


@pytest.mark.parametrize("text", ["7.3 × 10⁻⁷", "8 x 10^-7", "1 × 10⁻⁹", "7.2 × 10⁻⁶"])
def test_wrong_times_ten_values_are_still_caught(text):
    assert ungrounded_numbers(f"Total length {text}.", [BRANCH]) == [text]


def test_times_ten_with_a_positive_exponent():
    data = {"sites": 23180}
    assert ungrounded_numbers("2.3 × 10⁴ sites (2,3 x 10^+4)", [data]) == []
    assert ungrounded_numbers("2.4 × 10⁴ sites", [data]) == ["2.4 × 10⁴"]


def test_a_product_without_exponent_is_two_numbers():
    assert numbers_in_text("a 3 x 10 grid") == ["3", "10"]


@pytest.mark.parametrize(
    "text", ["7.2075e-07", "7,2075e-7", "7.2e-7", "0,00000072"]
)
def test_e_notation_still_matches(text):
    """The cases checked in the re-audit of #111 (#52) keep passing."""
    assert ungrounded_numbers(f"Total length {text}.", [BRANCH]) == []


@pytest.mark.parametrize("text", ["7.3e-7", "8e-7", "1e-9"])
def test_e_notation_still_catches_wrong_values(text):
    assert ungrounded_numbers(f"Total length {text}.", [BRANCH]) == [text]


@pytest.mark.parametrize("text", ["0", "0.0", "0,000", "zero"])
def test_a_zero_does_not_stand_for_a_tiny_value(text):
    assert ungrounded_numbers(f"O comprimento total é {text}.", [BRANCH]) == [text]


@pytest.mark.parametrize(
    "text, value, grounded",
    [
        ("0", 0, True),
        ("0", 0.0, True),
        ("0", 0.3, True),  # rounds to 0 at the precision shown
        ("0", 0.01, True),  # a hundredth of the last place shown
        ("0", 0.004, False),
        ("0.0", 0.04, True),
        ("0.0", 0.0004, False),
        ("0", -0.2, True),
        ("0", 0.6, False),  # does not round to 0
    ],
)
def test_zero_rule(text, value, grounded):
    assert (ungrounded_numbers(f"x = {text}", [{"x": value}]) == []) is grounded


def test_counts_and_percentages_of_zero_still_match_a_zero():
    data = {"samples_failed": 0, "missing_percent": 0.0, "variants": 12}
    assert ungrounded_numbers("0 amostras falharam e 0% de dados faltantes.", [data]) == []
    assert ungrounded_numbers("Nenhuma amostra falhou (zero).", [data]) == []


def test_values_near_1e_9_are_not_matched_by_an_absolute_slack():
    assert ungrounded_numbers("x = 1e-9", [{"x": 0}]) == ["1e-9"]
    assert ungrounded_numbers("x = 3e-10", [{"x": 3.4e-10}]) == []
    assert ungrounded_numbers("x = 3e-10", [{"x": 1.2e-9}]) == ["3e-10"]


@pytest.mark.parametrize(
    "text, value",
    [
        ("78.2", 78.15), ("78.1", 78.15), ("0.3", 0.25),
        ("9684.3464", 9684.34635), ("46399.125", 46399.1245), ("1234567.9", 1234567.85),
        ("3.141593", 3.1415925),
    ],
)
def test_rounding_ties_still_match_at_any_scale(text, value):
    """Found in the audit of #118: a slack relative to the half place broke these ties."""
    assert ungrounded_numbers(text, [{"a": value}]) == []


def test_a_huge_exponent_is_never_grounded_and_does_not_crash():
    assert ungrounded_numbers("1e400 and 1 x 10^400", [{"a": 1.0}]) == ["1e400", "1 x 10^400"]


def test_a_fractional_exponent_is_reported_whole_and_untraced():
    assert numbers_in_text("1.5 x 10^-7.5 and 1e-7.5") == ["1.5 x 10^-7.5", "1e-7.5"]
    assert ungrounded_numbers("p = 1e-7.5", [{"a": 5, "b": 1e-7}]) == ["1e-7.5"]


def test_lists_of_exponents_keep_their_first_value_checked():
    assert ungrounded_numbers("[1e-5,2e-5]", [{"a": 9}]) == ["1e-5"]
    assert ungrounded_numbers("7.2e-7,8e-7", [{"a": 7.2e-7, "b": 8e-7}]) == []


@pytest.mark.parametrize("infinite", [float("inf"), float("-inf"), float("nan")])
def test_a_non_finite_result_grounds_nothing(infinite):
    """Found in the re-audit of #118: ulp(inf) is inf, which matched every number."""
    assert ungrounded_numbers("42.7 e 9684.3", [{"a": infinite}]) == ["42.7", "9684.3"]
    assert ungrounded_numbers("42.7", [{"a": infinite, "b": 42.71}]) == []


def test_a_zero_in_prose_needs_a_zero_in_the_results():
    """Side effect of the zero rule: "between 0 and 1" against tiny values only."""
    assert ungrounded_numbers("valores entre 0 e 1", [{"len": 7.2e-7, "n": 1}]) == ["0"]
    assert ungrounded_numbers("valores entre 0 e 1", [{"len": 0.0, "n": 1}]) == []


def test_the_user_message_still_grounds_a_zero():
    assert ungrounded_numbers("Com limiar 0, nada muda.", ["e com limiar 0?", BRANCH]) == []
