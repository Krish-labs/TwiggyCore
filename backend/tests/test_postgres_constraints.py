import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from backend.app.models import (
    ApiRateLimit,
    AuthToken,
    User,
    UserProfile,
    UserProfileAllergenInput,
    UserProfileAllergenMatch,
)


def _user(session, *, email=None, status="active"):
    user = User(email=email, password_hash="test-hash" if email else None, account_status=status)
    session.add(user)
    session.flush()
    return user


def _profile(session, user_id, *, budget=50_000):
    profile = UserProfile(
        user_id=user_id,
        city="Pune",
        diet="veg",
        default_budget_paise=budget,
        latitude=18.511590,
        longitude=73.874473,
    )
    session.add(profile)
    session.flush()
    return profile


def _input(session, user_id, *, ordinal=0, status="resolved"):
    row = UserProfileAllergenInput(
        user_id=user_id,
        raw_value="dairy",
        normalized_value="dairy",
        resolution_status=status,
        input_ordinal=ordinal,
    )
    session.add(row)
    session.flush()
    return row


def _assert_constraint(session, record, constraint_name):
    with pytest.raises(IntegrityError) as failure:
        with session.begin_nested():
            session.add(record)
            session.flush()
    assert failure.value.orig.diag.constraint_name == constraint_name


@pytest.mark.postgres
def test_user_email_uniqueness_and_account_status_constraints(postgres_session):
    email = f"constraint-{uuid.uuid4()}@example.invalid"
    _user(postgres_session, email=email)
    _assert_constraint(
        postgres_session,
        User(email=email, password_hash="other-hash", account_status="active"),
        "uq_users_email",
    )
    _assert_constraint(
        postgres_session,
        User(account_status="pending"),
        "ck_users_status",
    )


@pytest.mark.postgres
def test_profile_and_allergen_foreign_key_constraints(postgres_session):
    missing_id = uuid.uuid4()
    _assert_constraint(
        postgres_session,
        UserProfile(
            user_id=missing_id,
            city="Pune",
            diet="veg",
            default_budget_paise=500,
            latitude=18.5,
            longitude=73.8,
        ),
        "user_profiles_user_id_fkey",
    )
    user = _user(postgres_session)
    _profile(postgres_session, user.id)
    _assert_constraint(
        postgres_session,
        UserProfileAllergenInput(
            user_id=uuid.uuid4(),
            raw_value="dairy",
            normalized_value="dairy",
            resolution_status="resolved",
            input_ordinal=0,
        ),
        "user_profile_allergen_inputs_user_id_fkey",
    )
    row = _input(postgres_session, user.id)
    _assert_constraint(
        postgres_session,
        UserProfileAllergenMatch(input_id=uuid.uuid4(), canonical_allergen="dairy"),
        "user_profile_allergen_matches_input_id_fkey",
    )
    assert row.id is not None


@pytest.mark.postgres
def test_allergen_check_unique_and_ordinal_constraints(postgres_session):
    user = _user(postgres_session)
    _profile(postgres_session, user.id)
    row = _input(postgres_session, user.id)
    _assert_constraint(
        postgres_session,
        UserProfileAllergenMatch(input_id=row.id, canonical_allergen="not_canonical"),
        "ck_profile_canonical_allergen",
    )
    _assert_constraint(
        postgres_session,
        UserProfileAllergenInput(
            user_id=user.id,
            raw_value="x",
            normalized_value="x",
            resolution_status="unknown",
            input_ordinal=1,
        ),
        "ck_profile_allergen_resolution",
    )
    _assert_constraint(
        postgres_session,
        UserProfileAllergenInput(
            user_id=user.id,
            raw_value="x",
            normalized_value="x",
            resolution_status="unresolved",
            input_ordinal=-1,
        ),
        "ck_profile_allergen_ordinal_nonnegative",
    )
    _assert_constraint(
        postgres_session,
        UserProfileAllergenInput(
            user_id=user.id,
            raw_value="another dairy",
            normalized_value="another_dairy",
            resolution_status="resolved",
            input_ordinal=0,
        ),
        "uq_profile_allergen_ordinal",
    )


@pytest.mark.postgres
def test_token_foreign_key_and_hash_uniqueness_constraints(postgres_session):
    expires = datetime.now(UTC) + timedelta(hours=1)
    _assert_constraint(
        postgres_session,
        AuthToken(user_id=uuid.uuid4(), token_hash="a" * 64, expires_at=expires),
        "auth_tokens_user_id_fkey",
    )
    user = _user(postgres_session)
    digest = uuid.uuid4().hex * 2
    postgres_session.add(AuthToken(user_id=user.id, token_hash=digest, expires_at=expires))
    postgres_session.flush()
    _assert_constraint(
        postgres_session,
        AuthToken(user_id=user.id, token_hash=digest, expires_at=expires),
        "auth_tokens_token_hash_key",
    )


@pytest.mark.postgres
def test_rate_limit_counter_check_and_bigint_budget_precision(postgres_session):
    _assert_constraint(
        postgres_session,
        ApiRateLimit(
            endpoint="constraint-test",
            client_key_hash=uuid.uuid4().hex * 2,
            window_start=datetime.now(UTC),
            request_count=-1,
        ),
        "ck_api_rate_limits_count",
    )
    user = _user(postgres_session)
    expected_budget = 9_223_372_036_854_775_000
    profile = _profile(postgres_session, user.id, budget=expected_budget)
    postgres_session.refresh(profile)
    assert profile.default_budget_paise == expected_budget
