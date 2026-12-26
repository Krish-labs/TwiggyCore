import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import InternalError

from backend.app.core.db_urls import is_disposable_test_database_name
from backend.app.core.security import token_hash
from backend.app.models import (
    AuthToken,
    User,
    UserProfile,
    UserProfileAllergenInput,
    UserProfileAllergenMatch,
)
from backend.app.services.profiles import require_resolved_allergens


@pytest.mark.postgres
def test_postgres_test_connection_identity(postgres_test_engine):
    with postgres_test_engine.connect() as connection:
        database, _port = connection.execute(
            text("SELECT current_database(), inet_server_port()")
        ).one()
    assert is_disposable_test_database_name(database)


@pytest.mark.postgres
def test_external_transaction_rolls_back_application_commit(postgres_test_engine, postgres_session):
    """A session commit releases only its savepoint, not the fixture transaction."""
    user_id = uuid.uuid4()
    postgres_session.add(User(id=user_id, account_status="active"))
    postgres_session.commit()
    postgres_session.info["rollback_probe"] = user_id

    with postgres_test_engine.connect() as observer:
        count = observer.execute(
            text("SELECT count(*) FROM users WHERE id = :user_id"), {"user_id": user_id}
        ).scalar_one()

    assert count == 0


def registration_payload(email):
    return {
        "email": email,
        "password": "test-registration-password-123",
        "address": "10 Integration Lane",
        "diet": "veg",
        "allergens": [],
        "city": "Pune",
        "budget": 500,
    }


@pytest.mark.postgres
def test_registration_persists_user_profile_and_argon2_hash(postgres_client, postgres_session):
    email = f"pg-{uuid.uuid4()}@example.invalid"
    password = "test-registration-password-123"
    payload = registration_payload(email)
    payload["allergens"] = ["milk", "nuts", "mystery", "milk"]
    response = postgres_client.post("/api/v1/auth/register", json=payload)
    assert response.status_code == 201
    assert set(response.json()) == {"id", "email"}
    user_id = uuid.UUID(response.json()["id"])
    user = postgres_session.get(User, user_id)
    assert user.email == email
    assert user.password_hash.startswith("$argon2id$")
    assert password not in user.password_hash
    profile = postgres_session.get(UserProfile, user_id)
    assert profile is not None and profile.default_budget_paise == 50_000
    assert [item.raw_value for item in profile.allergen_inputs] == [
        "milk",
        "nuts",
        "mystery",
        "milk",
    ]
    assert [item.input_ordinal for item in profile.allergen_inputs] == [0, 1, 2, 3]
    assert {m.canonical_allergen for m in profile.allergen_inputs[1].matches} == {
        "peanut",
        "tree_nut",
    }
    assert profile.allergen_inputs[2].resolution_status == "unresolved"
    assert not profile.allergen_inputs[2].matches


@pytest.mark.postgres
def test_normalized_duplicate_email_is_rejected(postgres_client, postgres_session):
    email = f"pg-duplicate-{uuid.uuid4()}@example.invalid"
    first = postgres_client.post("/api/v1/auth/register", json=registration_payload(email))
    assert first.status_code == 201
    duplicate = postgres_client.post(
        "/api/v1/auth/register", json=registration_payload(f"  {email.upper()}  ")
    )
    assert duplicate.status_code == 409
    assert postgres_session.query(User).filter_by(email=email).count() == 1
    first_user_id = uuid.UUID(first.json()["id"])
    assert postgres_session.query(UserProfile).filter_by(user_id=first_user_id).count() == 1


@pytest.mark.postgres
def test_login_rejects_invalid_credentials_generically_and_persists_only_hash(
    postgres_client, postgres_session
):
    email = f"login-{uuid.uuid4()}@example.invalid"
    password = registration_payload(email)["password"]
    assert (
        postgres_client.post("/api/v1/auth/register", json=registration_payload(email)).status_code
        == 201
    )
    good = postgres_client.post("/api/v1/auth/login", json={"email": email, "password": password})
    wrong = postgres_client.post(
        "/api/v1/auth/login", json={"email": email, "password": "incorrect-password"}
    )
    missing = postgres_client.post(
        "/api/v1/auth/login",
        json={"email": f"absent-{uuid.uuid4()}@example.invalid", "password": password},
    )
    assert good.status_code == 200 and set(good.json()) == {"token"}
    assert wrong.status_code == missing.status_code == 401
    assert wrong.json() == missing.json()
    raw = good.json()["token"]
    assert len(raw) >= 64
    record = postgres_session.query(AuthToken).filter_by(token_hash=token_hash(raw)).one()
    assert raw != record.token_hash
    assert (
        postgres_client.get("/api/v1/me", headers={"Authorization": f"Bearer {raw}"}).status_code
        == 200
    )
    assert postgres_client.get("/api/v1/me").status_code == 401
    assert (
        postgres_client.get("/api/v1/me", headers={"Authorization": "Bearer malformed"}).status_code
        == 401
    )
    assert (
        postgres_client.get(
            "/api/v1/me",
            headers={"Authorization": "Bearer well-formed-but-unknown-token-123456"},
        ).status_code
        == 401
    )


@pytest.mark.postgres
def test_logout_revokes_only_current_token_and_other_user_token_survives(
    postgres_client, postgres_session
):
    users = []
    tokens = []
    for index in range(2):
        email = f"logout-{index}-{uuid.uuid4()}@example.invalid"
        assert (
            postgres_client.post(
                "/api/v1/auth/register", json=registration_payload(email)
            ).status_code
            == 201
        )
        users.append(postgres_session.query(User).filter_by(email=email).one())
        for _ in range(2 if index == 0 else 1):
            response = postgres_client.post(
                "/api/v1/auth/login",
                json={"email": email, "password": registration_payload(email)["password"]},
            )
            tokens.append(response.json()["token"])
    first, second, other = tokens
    assert (
        postgres_client.post(
            "/api/v1/auth/logout", headers={"Authorization": f"Bearer {first}"}
        ).status_code
        == 204
    )
    assert (
        postgres_client.get("/api/v1/me", headers={"Authorization": f"Bearer {first}"}).status_code
        == 401
    )
    assert postgres_client.get("/api/v1/me", headers={"Authorization": f"Bearer {second}"}).json()[
        "id"
    ] == str(users[0].id)
    assert postgres_client.get("/api/v1/me", headers={"Authorization": f"Bearer {other}"}).json()[
        "id"
    ] == str(users[1].id)


@pytest.mark.postgres
def test_expired_and_disabled_account_tokens_are_rejected(postgres_client, postgres_session):
    email = f"expiry-{uuid.uuid4()}@example.invalid"
    assert (
        postgres_client.post("/api/v1/auth/register", json=registration_payload(email)).status_code
        == 201
    )
    response = postgres_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": registration_payload(email)["password"]},
    )
    token = response.json()["token"]
    record = postgres_session.query(AuthToken).filter_by(token_hash=token_hash(token)).one()
    record.created_at = datetime.now(UTC) - timedelta(hours=2)
    record.expires_at = datetime.now(UTC) - timedelta(hours=1)
    postgres_session.commit()
    assert (
        postgres_client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code
        == 401
    )

    email_disabled = f"disabled-{uuid.uuid4()}@example.invalid"
    assert (
        postgres_client.post(
            "/api/v1/auth/register", json=registration_payload(email_disabled)
        ).status_code
        == 201
    )
    disabled_user = postgres_session.query(User).filter_by(email=email_disabled).one()
    disabled_login = postgres_client.post(
        "/api/v1/auth/login",
        json={
            "email": email_disabled,
            "password": registration_payload(email_disabled)["password"],
        },
    )
    disabled_token = disabled_login.json()["token"]
    disabled_user.account_status = "disabled"
    postgres_session.commit()
    assert (
        postgres_client.get(
            "/api/v1/me", headers={"Authorization": f"Bearer {disabled_token}"}
        ).status_code
        == 401
    )


@pytest.mark.postgres
def test_eval_token_exact_shape_fresh_identity_and_validation(postgres_client, postgres_session):
    payload = {"diet": "veg", "allergens": [], "city": "Pune", "budget": 500}
    first = postgres_client.post("/api/eval/token", json=payload)
    second = postgres_client.post("/api/eval/token", json=payload)
    assert first.status_code == second.status_code == 200
    assert set(first.json()) == {"token"}
    first_raw, second_raw = first.json()["token"], second.json()["token"]
    first_record = (
        postgres_session.query(AuthToken).filter_by(token_hash=token_hash(first_raw)).one()
    )
    second_record = (
        postgres_session.query(AuthToken).filter_by(token_hash=token_hash(second_raw)).one()
    )
    assert first_record.user_id != second_record.user_id
    assert postgres_client.get(
        "/api/v1/me", headers={"Authorization": f"Bearer {first_raw}"}
    ).json()["id"] == str(first_record.user_id)
    profile = postgres_session.get(UserProfile, first_record.user_id)
    assert profile.default_budget_paise == 50_000
    unknown = postgres_client.post(
        "/api/eval/token", json={**payload, "allergens": ["unknown-seed"]}
    )
    unknown_hash = token_hash(unknown.json()["token"])
    unknown_record = postgres_session.query(AuthToken).filter_by(token_hash=unknown_hash).one()
    unknown_profile = postgres_session.get(UserProfile, unknown_record.user_id)
    assert unknown_profile.allergen_inputs[0].resolution_status == "unresolved"
    assert (
        postgres_client.post("/api/eval/token", json={**payload, "diet": "bad"}).status_code == 422
    )
    assert (
        postgres_client.post("/api/eval/token", json={**payload, "city": "Nowhere"}).status_code
        == 422
    )
    assert (
        postgres_client.post("/api/eval/token", json={**payload, "budget": True}).status_code == 422
    )
    assert (
        postgres_client.post("/api/eval/token", json={**payload, "allergens": [None]}).status_code
        == 422
    )


@pytest.mark.postgres
def test_registration_profile_failure_rolls_back_user(postgres_client, postgres_session):
    email = f"pg-rollback-{uuid.uuid4()}@example.invalid"
    trigger_suffix = uuid.uuid4().hex
    function_name = f"fail_profile_{trigger_suffix}"
    trigger_name = f"fail_profile_trigger_{trigger_suffix}"
    postgres_session.execute(
        text(
            f"CREATE FUNCTION {function_name}() RETURNS trigger LANGUAGE plpgsql "
            "AS $$ BEGIN RAISE EXCEPTION 'forced profile failure'; END; $$"
        )
    )
    postgres_session.execute(
        text(
            f"CREATE TRIGGER {trigger_name} BEFORE INSERT ON user_profiles "
            f"FOR EACH ROW EXECUTE FUNCTION {function_name}()"
        )
    )
    postgres_session.commit()
    try:
        with pytest.raises(Exception):
            postgres_client.post("/api/v1/auth/register", json=registration_payload(email))
        assert postgres_session.query(User).filter_by(email=email).count() == 0
        assert (
            postgres_session.query(UserProfile)
            .join(User, UserProfile.user_id == User.id)
            .filter(User.email == email)
            .count()
            == 0
        )
    finally:
        postgres_session.execute(text(f"DROP TRIGGER IF EXISTS {trigger_name} ON user_profiles"))
        postgres_session.execute(text(f"DROP FUNCTION IF EXISTS {function_name}()"))
        postgres_session.commit()


@pytest.mark.postgres
def test_eval_token_failure_at_token_insert_rolls_back_creation(postgres_client, postgres_session):
    marker = f"eval-failure-{uuid.uuid4()}"
    suffix = uuid.uuid4().hex
    function_name = f"fail_eval_token_{suffix}"
    trigger_name = f"fail_eval_token_trigger_{suffix}"
    postgres_session.execute(
        text(
            f"CREATE FUNCTION {function_name}() RETURNS trigger LANGUAGE plpgsql AS $$ "
            "BEGIN IF EXISTS (SELECT 1 FROM user_profile_allergen_inputs "
            f"WHERE user_id=NEW.user_id AND raw_value='{marker}') THEN "
            "RAISE EXCEPTION 'TWIGGY_EVAL_TOKEN_TEST_FAILURE:%', NEW.user_id; END IF; "
            "RETURN NEW; END; $$"
        )
    )
    postgres_session.execute(
        text(
            f"CREATE TRIGGER {trigger_name} BEFORE INSERT ON auth_tokens "
            f"FOR EACH ROW EXECUTE FUNCTION {function_name}()"
        )
    )
    postgres_session.commit()
    try:
        with pytest.raises(InternalError) as failure:
            postgres_client.post(
                "/api/eval/token",
                json={"diet": "veg", "allergens": [marker], "city": "Pune", "budget": 500},
            )
        message = failure.value.orig.diag.message_primary
        prefix = "TWIGGY_EVAL_TOKEN_TEST_FAILURE:"
        assert message.startswith(prefix)
        failed_user_id = uuid.UUID(message.removeprefix(prefix))
        assert postgres_session.get(User, failed_user_id) is None
        assert postgres_session.get(UserProfile, failed_user_id) is None
        assert (
            postgres_session.query(UserProfileAllergenInput)
            .filter_by(user_id=failed_user_id)
            .count()
            == 0
        )
        assert (
            postgres_session.query(UserProfileAllergenMatch)
            .join(
                UserProfileAllergenInput,
                UserProfileAllergenMatch.input_id == UserProfileAllergenInput.id,
            )
            .filter(UserProfileAllergenInput.user_id == failed_user_id)
            .count()
            == 0
        )
        assert (
            postgres_session.scalar(select(AuthToken.id).where(AuthToken.user_id == failed_user_id))
            is None
        )
    finally:
        postgres_session.execute(text(f"DROP TRIGGER IF EXISTS {trigger_name} ON auth_tokens"))
        postgres_session.execute(text(f"DROP FUNCTION IF EXISTS {function_name}()"))
        postgres_session.commit()
    assert (
        postgres_session.execute(
            text("SELECT to_regprocedure(:name)"), {"name": f"{function_name}()"}
        ).scalar_one()
        is None
    )
    assert (
        postgres_session.execute(
            text("SELECT count(*) FROM pg_trigger WHERE tgname=:name"), {"name": trigger_name}
        ).scalar_one()
        == 0
    )


@pytest.mark.postgres
def test_authentication_logs_and_errors_redact_credentials(postgres_client, caplog):
    email = f"redaction-{uuid.uuid4()}@example.invalid"
    password = f"plain-password-{uuid.uuid4()}"
    register_response = postgres_client.post(
        "/api/v1/auth/register", json={**registration_payload(email), "password": password}
    )
    success = postgres_client.post(
        "/api/v1/auth/login", json={"email": email, "password": password}
    )
    raw_token = success.json()["token"]
    raw_hash = token_hash(raw_token)
    failed = postgres_client.post(
        "/api/v1/auth/login", json={"email": email, "password": f"wrong-{password}"}
    )
    unknown = postgres_client.post(
        "/api/v1/auth/login",
        json={"email": f"missing-{uuid.uuid4()}@example.invalid", "password": password},
    )

    assert register_response.status_code == 201
    assert success.status_code == 200 and success.json() == {"token": raw_token}
    assert failed.status_code == unknown.status_code == 401
    assert failed.json() == unknown.json()
    assert password not in register_response.text
    assert password not in failed.text and password not in unknown.text
    assert raw_token not in failed.text and raw_token not in unknown.text
    assert raw_hash not in register_response.text + success.text + failed.text + unknown.text

    markers = (password, raw_token, raw_hash)
    capture_probe = "twiggy_auth_logger_capture_probe"
    caplog.set_level(logging.INFO, logger="backend.app.api.routes")
    logging.getLogger("backend.app.api.routes").info(capture_probe)
    assert any(
        record.name == "backend.app.api.routes" and capture_probe in record.getMessage()
        for record in caplog.records
    )
    for record in caplog.records:
        assert not any(marker in record.getMessage() for marker in markers)
        for value in vars(record).values():
            if isinstance(value, str):
                assert not any(marker in value for marker in markers)


@pytest.mark.postgres
def test_allergen_normalization_persists_inputs_and_matches(postgres_client, postgres_session):
    email = f"allergens-{uuid.uuid4()}@example.invalid"
    raw_values = [
        "  DAIRY  ",
        "milk",
        " Gluten ",
        "SOY",
        "Peanut",
        "tree_nut",
        "eggs",
        "shellfish",
        "nuts",
        "Unknown Powder",
        "milk",
    ]
    response = postgres_client.post(
        "/api/v1/auth/register",
        json={**registration_payload(email), "allergens": raw_values},
    )
    assert response.status_code == 201
    user_id = uuid.UUID(response.json()["id"])

    inputs = postgres_session.scalars(
        select(UserProfileAllergenInput)
        .where(UserProfileAllergenInput.user_id == user_id)
        .order_by(UserProfileAllergenInput.input_ordinal)
    ).all()
    assert [row.raw_value for row in inputs] == raw_values
    assert [row.input_ordinal for row in inputs] == list(range(len(raw_values)))
    assert [row.normalized_value for row in inputs] == [
        "dairy",
        "milk",
        "gluten",
        "soy",
        "peanut",
        "tree_nut",
        "eggs",
        "shellfish",
        "nuts",
        "unknown_powder",
        "milk",
    ]
    expected = [
        {"dairy"},
        {"dairy"},
        {"gluten"},
        {"soy"},
        {"peanut"},
        {"tree_nut"},
        {"egg"},
        {"shellfish"},
        {"peanut", "tree_nut"},
        set(),
        {"dairy"},
    ]
    for row, canonical in zip(inputs, expected, strict=True):
        matches = set(
            postgres_session.scalars(
                select(UserProfileAllergenMatch.canonical_allergen).where(
                    UserProfileAllergenMatch.input_id == row.id
                )
            )
        )
        assert matches == canonical
        assert row.resolution_status == ("resolved" if canonical else "unresolved")
    assert inputs[1].id != inputs[10].id


@pytest.mark.postgres
def test_empty_allergen_list_and_malformed_profiles(postgres_client, postgres_session):
    empty_email = f"empty-allergens-{uuid.uuid4()}@example.invalid"
    response = postgres_client.post(
        "/api/v1/auth/register",
        json={**registration_payload(empty_email), "allergens": []},
    )
    assert response.status_code == 201
    empty_user_id = uuid.UUID(response.json()["id"])
    assert (
        postgres_session.scalar(
            select(UserProfileAllergenInput.id).where(
                UserProfileAllergenInput.user_id == empty_user_id
            )
        )
        is None
    )

    for invalid in (None, "dairy", [None], ["  "], [1]):
        email = f"invalid-allergens-{uuid.uuid4()}@example.invalid"
        result = postgres_client.post(
            "/api/v1/auth/register",
            json={**registration_payload(email), "allergens": invalid},
        )
        assert result.status_code == 422
        assert postgres_session.scalar(select(User.id).where(User.email == email)) is None


@pytest.mark.postgres
def test_profile_readiness_fails_closed_for_unresolved_or_inconsistent_allergens(
    postgres_session,
):
    user_id = uuid.uuid4()
    user = User(id=user_id, account_status="active")
    user.profile = UserProfile(
        city="Pune",
        diet="veg",
        default_budget_paise=50_000,
        latitude=18.511590,
        longitude=73.874473,
    )
    postgres_session.add(user)
    postgres_session.flush()

    unresolved = UserProfileAllergenInput(
        user_id=user_id,
        raw_value="mystery",
        normalized_value="mystery",
        resolution_status="unresolved",
        input_ordinal=0,
    )
    postgres_session.add(unresolved)
    postgres_session.flush()
    with pytest.raises(ValueError, match="unresolved profile allergen"):
        require_resolved_allergens(postgres_session, user_id)

    unresolved.resolution_status = "resolved"
    postgres_session.flush()
    with pytest.raises(ValueError, match="inconsistent allergen profile"):
        require_resolved_allergens(postgres_session, user_id)

    postgres_session.add(
        UserProfileAllergenMatch(input_id=unresolved.id, canonical_allergen="dairy")
    )
    unresolved.resolution_status = "unresolved"
    postgres_session.flush()
    postgres_session.expire(unresolved, ["matches"])
    with pytest.raises(ValueError, match="inconsistent allergen profile"):
        require_resolved_allergens(postgres_session, user_id)

    postgres_session.delete(unresolved)
    postgres_session.flush()
    require_resolved_allergens(postgres_session, user_id)


@pytest.mark.postgres
def test_me_returns_profile_with_unresolved_allergens_while_readiness_fails_closed(
    postgres_client, postgres_session
):
    email = f"unresolved-me-{uuid.uuid4()}@example.invalid"
    payload = registration_payload(email)
    payload["allergens"] = ["milk", "mystery", "nuts"]
    register_res = postgres_client.post("/api/v1/auth/register", json=payload)
    assert register_res.status_code == 201
    user_id = uuid.UUID(register_res.json()["id"])
    login_res = postgres_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": payload["password"]},
    )
    assert login_res.status_code == 200
    token = login_res.json()["token"]

    me_res = postgres_client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert me_res.status_code == 200
    body = me_res.json()
    assert body["id"] == str(user_id)
    assert body["email"] == email
    assert body["allergens"] == [
        {"raw_value": "milk", "resolution_status": "resolved", "canonical": ["dairy"]},
        {"raw_value": "mystery", "resolution_status": "unresolved", "canonical": []},
        {"raw_value": "nuts", "resolution_status": "resolved", "canonical": ["peanut", "tree_nut"]},
    ]
    with pytest.raises(ValueError, match="unresolved profile allergen"):
        require_resolved_allergens(postgres_session, user_id)

    eval_res = postgres_client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["unknown-seed"], "city": "Pune", "budget": 500},
    )
    assert eval_res.status_code == 200
    eval_token = eval_res.json()["token"]
    eval_me = postgres_client.get("/api/v1/me", headers={"Authorization": f"Bearer {eval_token}"})
    assert eval_me.status_code == 200
    assert eval_me.json()["allergens"] == [
        {"raw_value": "unknown-seed", "resolution_status": "unresolved", "canonical": []}
    ]
    eval_record = (
        postgres_session.query(AuthToken).filter_by(token_hash=token_hash(eval_token)).one()
    )
    with pytest.raises(ValueError, match="unresolved profile allergen"):
        require_resolved_allergens(postgres_session, eval_record.user_id)


@pytest.mark.postgres
def test_me_fails_closed_for_inconsistent_allergen_rows(postgres_client, postgres_session):
    email = f"inconsistent-me-{uuid.uuid4()}@example.invalid"
    payload = registration_payload(email)
    payload["allergens"] = ["mystery"]
    register_res = postgres_client.post("/api/v1/auth/register", json=payload)
    assert register_res.status_code == 201
    user_id = uuid.UUID(register_res.json()["id"])
    token = postgres_client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": payload["password"]},
    ).json()["token"]

    row = postgres_session.query(UserProfileAllergenInput).filter_by(user_id=user_id).one()
    row.resolution_status = "resolved"
    postgres_session.flush()
    assert (
        postgres_client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code
        == 500
    )

    postgres_session.add(UserProfileAllergenMatch(input_id=row.id, canonical_allergen="dairy"))
    row.resolution_status = "unresolved"
    postgres_session.flush()
    postgres_session.expire(row, ["matches"])
    assert (
        postgres_client.get("/api/v1/me", headers={"Authorization": f"Bearer {token}"}).status_code
        == 500
    )


@pytest.mark.postgres
def test_login_normalizes_email_blocks_disabled_account_and_logout_rejects_revoked_token(
    postgres_client, postgres_session
):
    email = f"auth-edge-{uuid.uuid4()}@example.invalid"
    payload = registration_payload(email)
    assert postgres_client.post("/api/v1/auth/register", json=payload).status_code == 201

    login_res = postgres_client.post(
        "/api/v1/auth/login",
        json={"email": f"  {email.upper()}  ", "password": payload["password"]},
    )
    assert login_res.status_code == 200
    token = login_res.json()["token"]

    assert (
        postgres_client.post(
            "/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"}
        ).status_code
        == 204
    )
    record = postgres_session.query(AuthToken).filter_by(token_hash=token_hash(token)).one()
    assert record.revoked_at is not None
    assert (
        postgres_client.post(
            "/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"}
        ).status_code
        == 401
    )
    assert postgres_client.post("/api/v1/auth/logout").status_code == 401

    user = postgres_session.query(User).filter_by(email=email).one()
    user.account_status = "disabled"
    postgres_session.commit()
    disabled_login = postgres_client.post(
        "/api/v1/auth/login", json={"email": email, "password": payload["password"]}
    )
    assert disabled_login.status_code == 401
    assert disabled_login.json() == {"detail": "Invalid email or password"}


@pytest.mark.postgres
def test_http_endpoints_enforce_rate_limits_and_ignore_forwarded_for(postgres_client, monkeypatch):
    from backend.app.core.config import settings

    monkeypatch.setattr(settings, "eval_rate_limit", 2)
    monkeypatch.setattr(settings, "auth_rate_limit", 2)

    eval_payload = {"diet": "veg", "allergens": [], "city": "Pune", "budget": 500}
    assert (
        postgres_client.post(
            "/api/eval/token", json=eval_payload, headers={"X-Forwarded-For": "203.0.113.1"}
        ).status_code
        == 200
    )
    assert (
        postgres_client.post(
            "/api/eval/token", json=eval_payload, headers={"X-Forwarded-For": "203.0.113.2"}
        ).status_code
        == 200
    )
    assert (
        postgres_client.post(
            "/api/eval/token", json=eval_payload, headers={"X-Forwarded-For": "203.0.113.3"}
        ).status_code
        == 429
    )

    email = f"rl-{uuid.uuid4()}@example.invalid"
    assert (
        postgres_client.post(
            "/api/v1/auth/register",
            json=registration_payload(email),
            headers={"X-Forwarded-For": "203.0.113.1"},
        ).status_code
        == 201
    )
    assert (
        postgres_client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "wrong-password"},
            headers={"X-Forwarded-For": "203.0.113.2"},
        ).status_code
        == 401
    )
    assert (
        postgres_client.post(
            "/api/v1/auth/login",
            json={"email": email, "password": "wrong-password"},
            headers={"X-Forwarded-For": "203.0.113.3"},
        ).status_code
        == 429
    )
