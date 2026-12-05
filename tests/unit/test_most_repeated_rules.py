import pytest

from app.schemas.most_repeated import MostRepeatedRules
from app.services.access_service import UserAccess
from app.services.most_repeated_service import access_for, distinct_sittings, sitting_name

RULES = MostRepeatedRules(free_courses=2, pro_courses=5, free_per_course=3, pro_per_course=10, addon_price_birr=150)


@pytest.mark.parametrize(
    "user,tier,courses,per_course",
    [
        (None, "free", 2, 3),
        (UserAccess(), "free", 2, 3),
        (UserAccess(most_repeated_unlocked=True), "free", 2, 3),          # add-on alone never opens anything
        (UserAccess(is_pro=True), "pro", 5, 10),
        (UserAccess(is_pro=True, most_repeated_unlocked=True), "all", None, None),
        (UserAccess(is_full_access=True), "all", None, None),             # admin full access opens everything
    ],
)
def test_access_tiers(user, tier, courses, per_course):
    access = access_for(user, RULES)
    assert (access.tier, access.courses, access.per_course) == (tier, courses, per_course)


def test_course_open_counts_from_zero():
    assert [access_for(None, RULES).course_open(p) for p in range(4)] == [True, True, False, False]
    assert access_for(UserAccess(is_pro=True), RULES).course_open(4)
    assert not access_for(UserAccess(is_pro=True), RULES).course_open(5)
    assert access_for(UserAccess(is_full_access=True), RULES).course_open(10_000)


def test_is_open_counts_from_zero():
    free = access_for(None, RULES)
    assert [free.is_open(p) for p in range(5)] == [True, True, True, False, False]
    assert access_for(UserAccess(is_full_access=True), RULES).is_open(999)


def test_unlock_offers():
    free = access_for(None, RULES).view(RULES)
    assert free.unlock.next == "pro" and free.unlock.addon_price_birr == 150 and free.unlock.pro_per_course == 10
    assert free.unlock.pro_courses == 5 and free.courses == 2
    pro = access_for(UserAccess(is_pro=True), RULES).view(RULES)
    assert pro.unlock.next == "addon" and pro.unlock.pro_price_birr is None
    assert access_for(UserAccess(is_full_access=True), RULES).view(RULES).unlock is None


@pytest.mark.parametrize(
    "year,semester,expected",
    [(2015, "hamle", "2015 Hamle"), (2015, "Hamle Afternoon", "2015 Hamle"), (2015, "sen e", "2015 Sene"),
     (2018, "Sene Session 2", "2018 Sene"), (2016, "", "2016"), (2016, None, "2016"), (2017, "tir", "2017 Tir")],
)
def test_sitting_names_are_cleaned(year, semester, expected):
    assert sitting_name(year, semester) == expected


def test_year_only_sitting_is_not_counted_twice():
    assert distinct_sittings({"2016", "2016 Sene", "2017 Tir"}) == ["2016 Sene", "2017 Tir"]
    assert distinct_sittings({"2016", "2017 Tir"}) == ["2016", "2017 Tir"]


def test_rules_reject_bad_values():
    with pytest.raises(ValueError):
        MostRepeatedRules(free_per_course=-1)
    with pytest.raises(ValueError):
        MostRepeatedRules(addon_price_birr=1_000_000)


@pytest.mark.parametrize(
    "user,expected",
    [
        ({"is_pro": False}, "Upgrade to PRO"),                                   # add-on is for PRO students only
        ({"is_pro": True}, None),
        ({"is_pro": True, "most_repeated_unlocked": True}, "already open"),
        ({"is_pro": False, "is_full_access": True}, "already open"),
    ],
)
def test_who_can_buy_the_addon(user, expected):
    from app.api.payments import _eligibility_error
    error = _eligibility_error(user, "most_repeated", RULES)
    assert error is None if expected is None else expected in error


def test_addon_cannot_be_bought_when_switched_off():
    from app.api.payments import _eligibility_error
    off = MostRepeatedRules(enabled=False)
    assert "not available" in _eligibility_error({"is_pro": True}, "most_repeated", off)
