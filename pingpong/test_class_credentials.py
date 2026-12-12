import base64
import importlib
import json
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import httpx
from elevenlabs.core.api_error import ApiError as ElevenLabsApiError
from elevenlabs.errors import (
    UnprocessableEntityError as ElevenLabsUnprocessableEntityError,
)
from elevenlabs.realtime_tts import text_chunker
from elevenlabs.types.http_validation_error import HttpValidationError
import pytest
from sqlalchemy import func, select

from pingpong import models, schemas
from pingpong import elevenlabs as elevenlabs_module
from pingpong import gemini as gemini_module
from pingpong.class_credentials import (
    _CLASS_CREDENTIAL_VALIDATORS,
    ClassCredentialValidationSSLError,
    ClassCredentialValidationUnavailableError,
    expected_provider_for_purpose,
    provider_matches_purpose,
    validate_class_credential,
)
from .testutil import with_authz, with_user, with_institution

server_module = importlib.import_module("pingpong.server")


def test_class_credential_purpose_helpers_raise_clear_error_for_unsupported_purpose():
    unsupported_purpose = cast(schemas.ClassCredentialPurpose, object())

    with pytest.raises(
        ValueError,
        match="Unsupported class credential purpose:",
    ):
        expected_provider_for_purpose(unsupported_purpose)

    with pytest.raises(
        ValueError,
        match="Unsupported class credential purpose:",
    ):
        provider_matches_purpose(
            schemas.ClassCredentialProvider.GEMINI,
            unsupported_purpose,
        )


async def _create_class(db, institution_id: int, class_id: int) -> models.Class:
    async with db.async_session() as session:
        class_ = models.Class(
            id=class_id,
            name=f"Class {class_id}",
            term="Fall 2026",
            institution_id=institution_id,
        )
        session.add(class_)
        await session.commit()
        await session.refresh(class_)
        return class_


def _masked(api_key: str) -> str:
    if len(api_key) <= 12:
        return "*" * len(api_key)
    return f"{api_key[:8]}{'*' * 20}{api_key[-4:]}"


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(grants=[("user:123", "admin", "class:1")])
async def test_list_class_credentials_requires_view_permission(
    api, db, institution, valid_user_token
):
    await _create_class(db, institution.id, 1)

    response = api.get(
        "/api/v1/class/1/credentials",
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "Missing required role"}


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(grants=[("user:123", "admin", "class:1")])
async def test_create_class_credential_grants_view_permission(
    api, db, institution, valid_user_token, monkeypatch
):
    await _create_class(db, institution.id, 1)
    monkeypatch.setattr(
        server_module, "validate_class_credential", AsyncMock(return_value=True)
    )

    api_key = "example-api-key-0000"
    response = api.post(
        "/api/v1/class/1/credentials",
        json={
            "api_key": api_key,
            "provider": "elevenlabs",
            "purpose": "lecture_video_narration_tts",
        },
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "credential": {
            "purpose": "lecture_video_narration_tts",
            "credential": {
                "redacted_api_key": _masked(api_key),
                "provider": "elevenlabs",
                "endpoint": None,
                "api_version": None,
                "available_as_default": False,
            },
        }
    }

    list_response = api.get(
        "/api/v1/class/1/credentials",
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert list_response.status_code == 200
    assert list_response.json() == {
        "credentials": [
            {
                "purpose": "lecture_video_narration_tts",
                "credential": {
                    "redacted_api_key": _masked(api_key),
                    "provider": "elevenlabs",
                    "endpoint": None,
                    "api_version": None,
                    "available_as_default": False,
                },
            },
            {
                "purpose": "lecture_video_manifest_generation",
                "credential": None,
            },
        ]
    }


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(grants=[("user:123", "admin", "class:1")])
async def test_create_class_credential_rejects_provider_purpose_mismatch(
    api, db, institution, valid_user_token
):
    await _create_class(db, institution.id, 1)

    response = api.post(
        "/api/v1/class/1/credentials",
        json={
            "api_key": "test-key",
            "provider": "elevenlabs",
            "purpose": "lecture_video_manifest_generation",
        },
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 400
    assert (
        response.json()["detail"]
        == "lecture_video_manifest_generation only supports the gemini provider."
    )


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(grants=[("user:123", "admin", "class:1")])
async def test_create_class_credential_rejects_invalid_key(
    api, db, institution, valid_user_token, monkeypatch
):
    await _create_class(db, institution.id, 1)
    monkeypatch.setattr(
        server_module, "validate_class_credential", AsyncMock(return_value=False)
    )

    response = api.post(
        "/api/v1/class/1/credentials",
        json={
            "api_key": "bad-key",
            "provider": "gemini",
            "purpose": "lecture_video_manifest_generation",
        },
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 400
    assert response.json() == {"detail": "Invalid API key provided. Please try again."}


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(grants=[("user:123", "admin", "class:1")])
async def test_create_class_credential_returns_503_when_provider_validation_is_unavailable(
    api, db, institution, valid_user_token, monkeypatch
):
    await _create_class(db, institution.id, 1)
    monkeypatch.setattr(
        server_module,
        "validate_class_credential",
        AsyncMock(
            side_effect=ClassCredentialValidationUnavailableError(
                provider="gemini",
                message="Provider temporarily unavailable.",
            )
        ),
    )

    response = api.post(
        "/api/v1/class/1/credentials",
        json={
            "api_key": "temporary-failure-key",
            "provider": "gemini",
            "purpose": "lecture_video_manifest_generation",
        },
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 503
    assert response.json() == {
        "detail": (
            "Unable to validate the API key right now because the provider is unavailable. "
            "Please try again later."
        )
    }


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(grants=[("user:123", "admin", "class:1")])
async def test_create_class_credential_returns_503_when_provider_validation_has_ssl_error(
    api, db, institution, valid_user_token, monkeypatch
):
    await _create_class(db, institution.id, 1)
    monkeypatch.setattr(
        server_module,
        "validate_class_credential",
        AsyncMock(
            side_effect=ClassCredentialValidationSSLError(
                provider="gemini",
                message="SSL failure.",
            )
        ),
    )

    response = api.post(
        "/api/v1/class/1/credentials",
        json={
            "api_key": "temporary-failure-key",
            "provider": "gemini",
            "purpose": "lecture_video_manifest_generation",
        },
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 503


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(grants=[("user:123", "admin", "class:1")])
async def test_create_class_credential_is_immutable_after_first_save(
    api, db, institution, valid_user_token, monkeypatch
):
    await _create_class(db, institution.id, 1)
    monkeypatch.setattr(
        server_module, "validate_class_credential", AsyncMock(return_value=True)
    )

    first_response = api.post(
        "/api/v1/class/1/credentials",
        json={
            "api_key": "gemini-key-0001",
            "provider": "gemini",
            "purpose": "lecture_video_manifest_generation",
        },
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )
    second_response = api.post(
        "/api/v1/class/1/credentials",
        json={
            "api_key": "gemini-key-0002",
            "provider": "gemini",
            "purpose": "lecture_video_manifest_generation",
        },
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert first_response.status_code == 200
    assert second_response.status_code == 400
    assert second_response.json() == {
        "detail": "Credential already exists for this purpose and cannot be changed."
    }


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(grants=[("user:123", "admin", "class:1")])
async def test_create_class_credential_returns_400_when_model_create_raises_conflict_error(
    api, db, institution, valid_user_token, monkeypatch
):
    await _create_class(db, institution.id, 1)
    monkeypatch.setattr(
        server_module, "validate_class_credential", AsyncMock(return_value=True)
    )

    async def _raise_conflict_error(*args, **kwargs):
        raise models.ClassCredentialAlreadyExistsError(
            "Credential already exists for this purpose and cannot be changed."
        )

    monkeypatch.setattr(models.ClassCredential, "create", _raise_conflict_error)

    response = api.post(
        "/api/v1/class/1/credentials",
        json={
            "api_key": "gemini-key-0002",
            "provider": "gemini",
            "purpose": "lecture_video_manifest_generation",
        },
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": "Credential already exists for this purpose and cannot be changed."
    }


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(
    grants=[
        ("user:123", "admin", "class:1"),
        ("user:123", "admin", "class:2"),
    ]
)
async def test_create_class_credential_reuses_api_key_rows_across_classes(
    api, db, institution, valid_user_token, monkeypatch
):
    await _create_class(db, institution.id, 1)
    await _create_class(db, institution.id, 2)
    monkeypatch.setattr(
        server_module, "validate_class_credential", AsyncMock(return_value=True)
    )

    payload = {
        "api_key": "gemini-shared-key-1234",
        "provider": "gemini",
        "purpose": "lecture_video_manifest_generation",
    }
    response_a = api.post(
        "/api/v1/class/1/credentials",
        json=payload,
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )
    response_b = api.post(
        "/api/v1/class/2/credentials",
        json=payload,
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response_a.status_code == 200
    assert response_b.status_code == 200

    async with db.async_session() as session:
        api_key_count = await session.scalar(
            select(func.count()).select_from(models.APIKey)
        )
        credential_count = await session.scalar(
            select(func.count()).select_from(models.ClassCredential)
        )

    assert api_key_count == 1
    assert credential_count == 2


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(grants=[("user:123", "admin", "class:1")])
async def test_create_class_credential_uses_body_purpose(
    api, db, institution, valid_user_token, monkeypatch
):
    await _create_class(db, institution.id, 1)
    monkeypatch.setattr(
        server_module, "validate_class_credential", AsyncMock(return_value=True)
    )

    response = api.post(
        "/api/v1/class/1/credentials",
        json={
            "api_key": "test-key",
            "provider": "gemini",
            "purpose": "lecture_video_manifest_generation",
        },
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 200
    assert (
        response.json()["credential"]["purpose"] == "lecture_video_manifest_generation"
    )


def test_mask_api_key_value_fully_masks_short_values():
    assert schemas.mask_api_key_value("short") == "*****"
    assert schemas.mask_api_key_value("test-key-000") == "************"
    assert (
        schemas.mask_api_key_value("example-api-key-0000")
        == "example-********************0000"
    )


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(
    grants=[
        ("user:123", "admin", "class:1"),
        ("user:123", "can_view_api_key", "class:1"),
    ]
)
async def test_class_api_key_responses_are_redacted_even_when_returning_models(
    api, db, institution, valid_user_token, monkeypatch
):
    await _create_class(db, institution.id, 1)
    monkeypatch.setattr(
        server_module,
        "validate_api_key",
        AsyncMock(return_value=schemas.APIKeyValidationResponse(valid=True)),
    )

    api_key = "example-api-key-0000"
    update_response = api.put(
        "/api/v1/class/1/api_key",
        json={
            "api_key": api_key,
            "provider": "openai",
        },
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert update_response.status_code == 200
    assert update_response.json() == {
        "api_key": {
            "redacted_api_key": _masked(api_key),
            "provider": "openai",
            "endpoint": None,
            "api_version": None,
            "available_as_default": False,
        }
    }

    duplicate_update_response = api.put(
        "/api/v1/class/1/api_key",
        json={
            "api_key": api_key,
            "provider": "openai",
        },
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert duplicate_update_response.status_code == 200
    assert duplicate_update_response.json() == {
        "api_key": {
            "redacted_api_key": _masked(api_key),
            "provider": "openai",
            "endpoint": None,
            "api_version": None,
            "available_as_default": False,
        }
    }

    get_response = api.get(
        "/api/v1/class/1/api_key",
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert get_response.status_code == 200
    assert get_response.json() == {
        "ai_provider": "openai",
        "has_gemini_credential": False,
        "has_elevenlabs_credential": False,
        "lecture_video_elevenlabs_only_mode": False,
        "api_key": {
            "redacted_api_key": _masked(api_key),
            "provider": "openai",
            "endpoint": None,
            "api_version": None,
            "available_as_default": None,
        },
        "credentials": [
            {
                "purpose": "lecture_video_narration_tts",
                "credential": None,
            },
            {
                "purpose": "lecture_video_manifest_generation",
                "credential": None,
            },
        ],
    }


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(
    grants=[
        ("user:123", "admin", "class:1"),
        ("user:123", "admin", "institution:11"),
    ]
)
async def test_update_class_api_key_allows_default_key_for_class_institution_admin(
    api, db, institution, valid_user_token
):
    await _create_class(db, institution.id, 1)

    async with db.async_session() as session:
        api_key = models.APIKey(
            api_key="default-openai-key",
            provider="openai",
            available_as_default=True,
        )
        session.add(api_key)
        await session.commit()
        await session.refresh(api_key)

    response = api.put(
        "/api/v1/class/1/api_key",
        json={"api_key_id": api_key.id},
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "api_key": {
            "redacted_api_key": _masked("default-openai-key"),
            "provider": "openai",
            "endpoint": None,
            "api_version": None,
            "available_as_default": True,
        }
    }


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(
    grants=[
        ("user:123", "admin", "class:1"),
        ("user:123", "admin", "institution:99"),
    ]
)
async def test_update_class_api_key_rejects_default_key_for_other_institution_admin(
    api, db, institution, valid_user_token
):
    await _create_class(db, institution.id, 1)

    async with db.async_session() as session:
        api_key = models.APIKey(
            api_key="default-openai-key",
            provider="openai",
            available_as_default=True,
        )
        session.add(api_key)
        await session.commit()
        await session.refresh(api_key)

    response = api.put(
        "/api/v1/class/1/api_key",
        json={"api_key_id": api_key.id},
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "API key not found"}


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(
    grants=[
        ("user:123", "admin", "class:1"),
        ("user:123", "admin", "root:0"),
    ]
)
async def test_create_class_credential_allows_default_key_for_root_admin(
    api, db, institution, valid_user_token
):
    await _create_class(db, institution.id, 1)

    async with db.async_session() as session:
        api_key = models.APIKey(
            api_key="default-gemini-key",
            provider="gemini",
            available_as_default=True,
        )
        session.add(api_key)
        await session.commit()
        await session.refresh(api_key)

    response = api.post(
        "/api/v1/class/1/credentials",
        json={
            "api_key_id": api_key.id,
            "purpose": "lecture_video_manifest_generation",
        },
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "credential": {
            "purpose": "lecture_video_manifest_generation",
            "credential": {
                "redacted_api_key": _masked("default-gemini-key"),
                "provider": "gemini",
                "endpoint": None,
                "api_version": None,
                "available_as_default": True,
            },
        }
    }


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(
    grants=[
        ("user:123", "admin", "class:1"),
        ("user:123", "admin", "institution:99"),
    ]
)
async def test_create_class_credential_rejects_default_key_for_other_institution_admin(
    api, db, institution, valid_user_token
):
    await _create_class(db, institution.id, 1)

    async with db.async_session() as session:
        api_key = models.APIKey(
            api_key="default-gemini-key",
            provider="gemini",
            available_as_default=True,
        )
        session.add(api_key)
        await session.commit()
        await session.refresh(api_key)

    response = api.post(
        "/api/v1/class/1/credentials",
        json={
            "api_key_id": api_key.id,
            "purpose": "lecture_video_manifest_generation",
        },
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "API key not found"}


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(grants=[("user:123", "can_edit_info", "class:1")])
async def test_get_class_api_key_returns_summary_without_key_material_for_can_edit_info(
    api, db, institution, valid_user_token
):
    await _create_class(db, institution.id, 1)

    async with db.async_session() as session:
        await models.Class.update_api_key(
            session,
            1,
            "class-openai-key",
            provider="openai",
            endpoint=None,
            api_version=None,
            region=None,
            available_as_default=False,
        )
        await models.ClassCredential.create(
            session,
            1,
            schemas.ClassCredentialPurpose.LECTURE_VIDEO_MANIFEST_GENERATION,
            "gemini-key-1234",
            schemas.ClassCredentialProvider.GEMINI,
        )
        await session.commit()

    response = api.get(
        "/api/v1/class/1/api_key",
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "ai_provider": "openai",
        "has_gemini_credential": True,
        "has_elevenlabs_credential": False,
        "lecture_video_elevenlabs_only_mode": False,
        "api_key": None,
        "credentials": None,
    }


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(grants=[("user:123", "can_view", "class:1")])
async def test_api_key_check_returns_has_api_key_and_lecture_video_enabled(
    api, db, institution, valid_user_token
):
    await _create_class(db, institution.id, 1)

    first_response = api.get(
        "/api/v1/class/1/api_key/check",
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )
    assert first_response.status_code == 200
    assert first_response.json() == {
        "has_api_key": False,
        "has_lecture_video_providers": False,
    }

    async with db.async_session() as session:
        await models.Class.update_api_key(
            session,
            1,
            "class-openai-key",
            provider="openai",
            endpoint=None,
            api_version=None,
            region=None,
            available_as_default=False,
        )
        await models.ClassCredential.create(
            session,
            1,
            schemas.ClassCredentialPurpose.LECTURE_VIDEO_MANIFEST_GENERATION,
            "gemini-key-1234",
            schemas.ClassCredentialProvider.GEMINI,
        )
        await session.commit()

    second_response = api.get(
        "/api/v1/class/1/api_key/check",
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )
    assert second_response.status_code == 200
    assert second_response.json() == {
        "has_api_key": True,
        "has_lecture_video_providers": False,
    }

    async with db.async_session() as session:
        await models.ClassCredential.create(
            session,
            1,
            schemas.ClassCredentialPurpose.LECTURE_VIDEO_NARRATION_TTS,
            "elevenlabs-key-1234",
            schemas.ClassCredentialProvider.ELEVENLABS,
        )
        await session.commit()

    third_response = api.get(
        "/api/v1/class/1/api_key/check",
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )
    assert third_response.status_code == 200
    assert third_response.json() == {
        "has_api_key": True,
        "has_lecture_video_providers": True,
    }


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(grants=[("user:123", "can_view", "class:1")])
async def test_api_key_check_allows_lecture_video_with_only_elevenlabs_when_flag_enabled(
    api, db, institution, valid_user_token, monkeypatch
):
    await _create_class(db, institution.id, 1)
    monkeypatch.setattr(
        server_module.config.feature_flags,
        "lecture_video_elevenlabs_only_mode",
        True,
    )

    async with db.async_session() as session:
        await models.ClassCredential.create(
            session,
            1,
            schemas.ClassCredentialPurpose.LECTURE_VIDEO_NARRATION_TTS,
            "elevenlabs-key-1234",
            schemas.ClassCredentialProvider.ELEVENLABS,
        )
        await session.commit()

    response = api.get(
        "/api/v1/class/1/api_key/check",
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 200
    assert response.json() == {
        "has_api_key": False,
        "has_lecture_video_providers": True,
    }


@with_user(123)
@with_institution(11, "Test Institution")
@with_authz(grants=[("user:123", "can_view_api_key", "class:1")])
async def test_get_class_api_key_includes_manage_group_gemini_endpoint_flag(
    api, db, institution, valid_user_token, monkeypatch
):
    await _create_class(db, institution.id, 1)
    monkeypatch.setattr(
        server_module.config.feature_flags,
        "lecture_video_elevenlabs_only_mode",
        True,
    )

    response = api.get(
        "/api/v1/class/1/api_key",
        headers={"Authorization": f"Bearer {valid_user_token}"},
    )

    assert response.status_code == 200
    assert response.json()["lecture_video_elevenlabs_only_mode"] is True


async def test_api_key_create_or_update_promotes_available_as_default_on_conflict(db):
    async with db.async_session() as session:
        created = await models.APIKey.create_or_update(
            session=session,
            api_key="shared-gemini-key",
            provider="gemini",
            available_as_default=False,
        )
        await session.commit()

        updated = await models.APIKey.create_or_update(
            session=session,
            api_key="shared-gemini-key",
            provider="gemini",
            available_as_default=True,
        )
        await session.commit()
        await session.refresh(updated)

    assert created.id == updated.id
    assert updated.available_as_default is True


async def test_api_key_create_or_update_preserves_available_as_default_on_false_upsert(
    db,
):
    async with db.async_session() as session:
        created = await models.APIKey.create_or_update(
            session=session,
            api_key="shared-gemini-key",
            provider="gemini",
            available_as_default=True,
        )
        await session.commit()

        updated = await models.APIKey.create_or_update(
            session=session,
            api_key="shared-gemini-key",
            provider="gemini",
            available_as_default=False,
        )
        await session.commit()
        await session.refresh(updated)

    assert created.id == updated.id
    assert updated.available_as_default is True


async def test_api_key_create_or_update_preserves_region_when_upsert_region_is_none(db):
    async with db.async_session() as session:
        created = await models.APIKey.create_or_update(
            session=session,
            api_key="shared-azure-key",
            provider="azure_openai",
            region="eastus",
        )
        await session.commit()

        updated = await models.APIKey.create_or_update(
            session=session,
            api_key="shared-azure-key",
            provider="azure_openai",
        )
        await session.commit()
        await session.refresh(updated)

    assert created.id == updated.id
    assert updated.region == "eastus"


async def test_update_class_api_key_by_id_rejects_non_default_key(db):
    async with db.async_session() as session:
        class_ = models.Class(
            name="Billing key class",
            term="Fall 2026",
        )
        api_key = models.APIKey(
            api_key="non-default-openai-key",
            provider="openai",
            available_as_default=False,
        )
        session.add_all([class_, api_key])
        await session.commit()
        await session.refresh(class_)
        await session.refresh(api_key)

        updated = await models.Class.update_api_key_by_id(
            session=session,
            id_=class_.id,
            api_key_id=api_key.id,
        )
        await session.commit()
        refreshed_class = await models.Class.get_by_id(session, class_.id)

    assert updated is None
    assert refreshed_class is not None
    assert refreshed_class.api_key_id is None


async def test_create_class_credential_from_api_key_id_rejects_non_default_key(db):
    async with db.async_session() as session:
        class_ = models.Class(
            name="Credential key class",
            term="Fall 2026",
        )
        api_key = models.APIKey(
            api_key="non-default-gemini-key",
            provider="gemini",
            available_as_default=False,
        )
        session.add_all([class_, api_key])
        await session.commit()
        await session.refresh(class_)
        await session.refresh(api_key)

        credential = await models.ClassCredential.create_from_api_key_id(
            session=session,
            class_id=class_.id,
            purpose=schemas.ClassCredentialPurpose.LECTURE_VIDEO_MANIFEST_GENERATION,
            api_key_id=api_key.id,
        )
        await session.commit()
        credentials = await session.scalars(
            select(models.ClassCredential).where(
                models.ClassCredential.class_id == class_.id
            )
        )

    assert credential is None
    assert credentials.all() == []


async def test_class_credential_create_raises_on_duplicate_insert(db):
    async with db.async_session() as session:
        class_ = models.Class(
            name="Credential race class",
            term="Fall 2026",
        )
        session.add(class_)
        await session.commit()
        await session.refresh(class_)

        created = await models.ClassCredential.create(
            session=session,
            class_id=class_.id,
            purpose=schemas.ClassCredentialPurpose.LECTURE_VIDEO_MANIFEST_GENERATION,
            api_key="duplicate-gemini-key",
            provider=schemas.ClassCredentialProvider.GEMINI,
        )
        await session.commit()

        with pytest.raises(
            models.ClassCredentialAlreadyExistsError,
            match="Credential already exists for this purpose and cannot be changed.",
        ):
            await models.ClassCredential.create(
                session=session,
                class_id=class_.id,
                purpose=schemas.ClassCredentialPurpose.LECTURE_VIDEO_MANIFEST_GENERATION,
                api_key="duplicate-gemini-key-2",
                provider=schemas.ClassCredentialProvider.GEMINI,
            )
        await session.commit()

        credential_count = await session.scalar(
            select(func.count()).select_from(models.ClassCredential)
        )
        api_key_count = await session.scalar(
            select(func.count()).select_from(models.APIKey)
        )
        await session.refresh(created)
        created_api_key = await created.awaitable_attrs.api_key_obj
        assert created_api_key.api_key == "duplicate-gemini-key"
    assert credential_count == 1
    assert api_key_count == 1


async def test_validate_class_credential_for_gemini_closes_async_and_sync_clients(
    monkeypatch,
):
    events: list[tuple[str, object | None]] = []

    class FakeModels:
        async def list(self, *, config):
            events.append(("list", config))

    class FakeAsyncClient:
        def __init__(self):
            self.models = FakeModels()

        async def __aenter__(self):
            events.append(("aenter", None))
            return self

        async def __aexit__(self, exc_type, exc_value, traceback):
            events.append(("aexit", None))

    class FakeClient:
        def __init__(self, *, api_key):
            events.append(("init", api_key))
            self.aio = FakeAsyncClient()

    monkeypatch.setattr(gemini_module.genai, "Client", FakeClient)

    result = await validate_class_credential(
        api_key="gemini-key",
        provider=schemas.ClassCredentialProvider.GEMINI,
    )

    assert result is True
    assert events == [
        ("init", "gemini-key"),
        ("aenter", None),
        ("list", {"page_size": 1}),
        ("aexit", None),
    ]


def test_get_gemini_client_caches_by_api_key(monkeypatch):
    events: list[tuple[str, str]] = []

    class FakeClient:
        def __init__(self, *, api_key):
            events.append(("init", api_key))
            self.api_key = api_key

    gemini_module.get_gemini_client.cache_clear()
    monkeypatch.setattr(gemini_module.genai, "Client", FakeClient)
    try:
        first = gemini_module.get_gemini_client("gemini-key")
        second = gemini_module.get_gemini_client("gemini-key")
        third = gemini_module.get_gemini_client("other-gemini-key")
    finally:
        gemini_module.get_gemini_client.cache_clear()

    assert first is second
    assert third is not first
    assert events == [
        ("init", "gemini-key"),
        ("init", "other-gemini-key"),
    ]


def test_class_credential_validators_cover_all_providers():
    assert set(_CLASS_CREDENTIAL_VALIDATORS) == set(schemas.ClassCredentialProvider)


@pytest.mark.parametrize("status_code", [401, 403])
async def test_validate_class_credential_for_gemini_returns_false_for_auth_client_errors(
    monkeypatch, status_code
):
    class FakeModels:
        async def list(self, *, config):
            raise gemini_module.genai.errors.ClientError(
                status_code,
                {"error": {"status": "PERMISSION_DENIED", "message": "bad auth"}},
            )

    class FakeAsyncClient:
        def __init__(self):
            self.models = FakeModels()

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc_value, traceback):
            return None

    class FakeClient:
        def __init__(self, *, api_key):
            self.aio = FakeAsyncClient()

    monkeypatch.setattr(gemini_module.genai, "Client", FakeClient)

    result = await validate_class_credential(
        api_key="gemini-key",
        provider=schemas.ClassCredentialProvider.GEMINI,
    )

    assert result is False


async def test_validate_class_credential_for_gemini_raises_unavailable_for_non_auth_client_errors(
    monkeypatch,
):
    class FakeModels:
        async def list(self, *, config):
            raise gemini_module.genai.errors.ClientError(
                429,
                {
                    "error": {
                        "status": "RESOURCE_EXHAUSTED",
                        "message": "quota exceeded",
                    }
                },
            )

    class FakeAsyncClient:
        def __init__(self):
            self.models = FakeModels()

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc_value, traceback):
            return None

    class FakeClient:
        def __init__(self, *, api_key):
            self.aio = FakeAsyncClient()

    monkeypatch.setattr(gemini_module.genai, "Client", FakeClient)

    with pytest.raises(
        ClassCredentialValidationUnavailableError,
        match=r"Unable to validate the Gemini API key right now\.",
    ):
        await validate_class_credential(
            api_key="gemini-key",
            provider=schemas.ClassCredentialProvider.GEMINI,
        )


async def test_synthesize_elevenlabs_voice_sample_maps_generic_voice_not_found_api_error(
    monkeypatch,
):
    def fake_convert(
        *,
        voice_id,
        text,
        model_id,
        output_format,
        voice_settings,
        request_options=None,
    ):
        raise ElevenLabsApiError(
            status_code=404,
            body={
                "detail": {
                    "type": "not_found",
                    "code": "voice_not_found",
                    "message": f"A voice with voice_id '{voice_id}' was not found.",
                    "status": "voice_not_found",
                }
            },
        )

    class FakeClient:
        def __init__(self, *, api_key):
            self.text_to_speech = SimpleNamespace(convert=fake_convert)

    monkeypatch.setattr(elevenlabs_module, "AsyncElevenLabs", FakeClient)

    with pytest.raises(
        elevenlabs_module.ClassCredentialVoiceValidationError,
        match=r"Invalid voice ID provided. Please choose a different voice\.",
    ):
        await elevenlabs_module.synthesize_elevenlabs_voice_sample(
            api_key="elevenlabs-key",
            voice_id="4hMvr6P1cLNnRExeqE1d",
        )


async def test_synthesize_elevenlabs_speech_maps_invalid_voice_id_api_error(
    monkeypatch,
):
    def fake_convert(
        *,
        voice_id,
        text,
        model_id,
        output_format,
        voice_settings,
        request_options=None,
    ):
        raise ElevenLabsApiError(
            status_code=400,
            body={
                "detail": {
                    "type": "validation_error",
                    "code": "invalid_voice_id",
                    "message": "The voice ID format is invalid.",
                    "param": "voice_id",
                }
            },
        )

    class FakeClient:
        def __init__(self, *, api_key):
            self.text_to_speech = SimpleNamespace(convert=fake_convert)

    monkeypatch.setattr(elevenlabs_module, "AsyncElevenLabs", FakeClient)

    with pytest.raises(
        elevenlabs_module.ClassCredentialVoiceValidationError,
        match=r"Invalid voice ID provided. Please choose a different voice\.",
    ):
        await elevenlabs_module.synthesize_elevenlabs_speech(
            api_key="elevenlabs-key",
            voice_id="bad-voice",
            text="Narration text",
        )


async def test_synthesize_elevenlabs_speech_maps_non_voice_unprocessable_entity_to_unavailable(
    monkeypatch,
):
    def fake_convert(
        *,
        voice_id,
        text,
        model_id,
        output_format,
        voice_settings,
        request_options=None,
    ):
        raise ElevenLabsUnprocessableEntityError(
            body=HttpValidationError(
                detail=[
                    {
                        "loc": ["body", "text"],
                        "msg": "The provided text exceeds the maximum allowed length.",
                        "type": "value_error",
                    }
                ]
            )
        )

    class FakeClient:
        def __init__(self, *, api_key):
            self.text_to_speech = SimpleNamespace(convert=fake_convert)

    monkeypatch.setattr(elevenlabs_module, "AsyncElevenLabs", FakeClient)

    with pytest.raises(
        ClassCredentialValidationUnavailableError,
        match="Unable to generate the ElevenLabs audio right now.",
    ) as exc_info:
        await elevenlabs_module.synthesize_elevenlabs_speech(
            api_key="elevenlabs-key",
            voice_id="voice-123",
            text="Narration text",
        )

    assert exc_info.value.provider == schemas.ClassCredentialProvider.ELEVENLABS


@pytest.mark.parametrize(
    "model_id", ["eleven_flash_v2_5", "eleven_v4", "eleven_v4_turbo"]
)
async def test_synthesize_elevenlabs_voice_sample_requests_direct_ogg_opus(
    monkeypatch, model_id
):
    seen: dict[str, object] = {}

    async def fake_collect_audio_chunks(_audio_stream) -> bytes:
        return b"ogg-audio"

    def fake_convert(
        *,
        voice_id,
        text,
        model_id,
        output_format,
        voice_settings,
        request_options=None,
    ):
        seen["voice_id"] = voice_id
        seen["text"] = text
        seen["model_id"] = model_id
        seen["output_format"] = output_format
        seen["voice_settings"] = voice_settings
        seen["request_options"] = request_options
        return object()

    class FakeClient:
        def __init__(self, *, api_key):
            seen["api_key"] = api_key
            self.text_to_speech = SimpleNamespace(convert=fake_convert)

    monkeypatch.setattr(elevenlabs_module, "AsyncElevenLabs", FakeClient)
    monkeypatch.setattr(
        elevenlabs_module, "_collect_audio_chunks", fake_collect_audio_chunks
    )

    (
        sample_text,
        content_type,
        audio,
    ) = await elevenlabs_module.synthesize_elevenlabs_voice_sample(
        api_key="elevenlabs-key",
        voice_id="voice-123",
        model_id=model_id,
    )

    assert seen == {
        "api_key": "elevenlabs-key",
        "voice_id": "voice-123",
        "text": elevenlabs_module.ELEVENLABS_VOICE_VALIDATION_SAMPLE_TEXT,
        "model_id": model_id,
        "output_format": "opus_48000_32",
        "voice_settings": elevenlabs_module.VoiceSettings(
            stability=0.5,
            use_speaker_boost=True,
            similarity_boost=0.8,
            style=0.0,
            speed=1.0,
        ),
        "request_options": {"timeout_in_seconds": 15},
    }
    assert sample_text == elevenlabs_module.ELEVENLABS_VOICE_VALIDATION_SAMPLE_TEXT
    assert content_type == "audio/ogg"
    assert audio == b"ogg-audio"


async def test_synthesize_elevenlabs_voice_sample_forwards_custom_settings(monkeypatch):
    seen: dict[str, object] = {}

    async def fake_collect_audio_chunks(_audio_stream) -> bytes:
        return b"ogg-audio"

    def fake_convert(
        *,
        voice_id,
        text,
        model_id,
        output_format,
        voice_settings,
        request_options=None,
    ):
        seen["voice_settings"] = voice_settings
        return object()

    class FakeClient:
        def __init__(self, *, api_key):
            self.text_to_speech = SimpleNamespace(convert=fake_convert)

    monkeypatch.setattr(elevenlabs_module, "AsyncElevenLabs", FakeClient)
    monkeypatch.setattr(
        elevenlabs_module, "_collect_audio_chunks", fake_collect_audio_chunks
    )

    await elevenlabs_module.synthesize_elevenlabs_voice_sample(
        api_key="elevenlabs-key",
        voice_id="voice-123",
        voice_settings={
            "stability": 0.9,
            "use_speaker_boost": False,
            "similarity_boost": 0.4,
            "style": 0.2,
            "speed": 1.1,
        },
    )

    assert seen["voice_settings"] == elevenlabs_module.VoiceSettings(
        stability=0.9,
        use_speaker_boost=False,
        similarity_boost=0.4,
        style=0.2,
        speed=1.1,
    )


@pytest.mark.asyncio
async def test_synthesize_elevenlabs_voice_sample_maps_httpx_timeout_to_unavailable(
    monkeypatch,
):
    def fake_convert(
        *,
        voice_id,
        text,
        model_id,
        output_format,
        voice_settings,
        request_options=None,
    ):
        assert request_options == {"timeout_in_seconds": 15}
        raise httpx.ReadTimeout("timed out")

    class FakeClient:
        def __init__(self, *, api_key):
            self.text_to_speech = SimpleNamespace(convert=fake_convert)

    monkeypatch.setattr(elevenlabs_module, "AsyncElevenLabs", FakeClient)

    with pytest.raises(
        ClassCredentialValidationUnavailableError,
        match="Unable to validate the ElevenLabs voice right now.",
    ) as exc_info:
        await elevenlabs_module.synthesize_elevenlabs_voice_sample(
            api_key="elevenlabs-key",
            voice_id="voice-123",
        )

    assert exc_info.value.provider == schemas.ClassCredentialProvider.ELEVENLABS


@pytest.mark.asyncio
async def test_synthesize_elevenlabs_speech_omits_request_options_without_timeout(
    monkeypatch,
):
    seen: dict[str, object] = {}

    async def fake_collect_audio_chunks(_audio_stream) -> bytes:
        return b"ogg-audio"

    def fake_convert(
        *,
        voice_id,
        text,
        model_id,
        output_format,
        voice_settings,
        request_options=None,
    ):
        seen["voice_id"] = voice_id
        seen["text"] = text
        seen["model_id"] = model_id
        seen["output_format"] = output_format
        seen["voice_settings"] = voice_settings
        seen["request_options"] = request_options
        return object()

    class FakeClient:
        def __init__(self, *, api_key):
            seen["api_key"] = api_key
            self.text_to_speech = SimpleNamespace(convert=fake_convert)

    monkeypatch.setattr(elevenlabs_module, "AsyncElevenLabs", FakeClient)
    monkeypatch.setattr(
        elevenlabs_module, "_collect_audio_chunks", fake_collect_audio_chunks
    )

    content_type, audio = await elevenlabs_module.synthesize_elevenlabs_speech(
        api_key="elevenlabs-key",
        voice_id="voice-123",
        text="Narration text",
    )

    assert seen == {
        "api_key": "elevenlabs-key",
        "voice_id": "voice-123",
        "text": "Narration text",
        "model_id": "eleven_flash_v2_5",
        "output_format": "opus_48000_32",
        "voice_settings": elevenlabs_module.VoiceSettings(
            stability=0.5,
            use_speaker_boost=True,
            similarity_boost=0.8,
            style=0.0,
            speed=1.0,
        ),
        "request_options": None,
    }
    assert content_type == "audio/ogg"
    assert audio == b"ogg-audio"


async def test_synthesize_elevenlabs_speech_with_timings_uses_source_alignment(
    monkeypatch,
):
    seen: dict[str, object] = {}

    async def fake_convert_with_timestamps(
        *,
        voice_id,
        text,
        model_id,
        output_format,
        voice_settings,
        request_options=None,
    ):
        seen["voice_id"] = voice_id
        seen["text"] = text
        seen["model_id"] = model_id
        seen["output_format"] = output_format
        seen["voice_settings"] = voice_settings
        seen["request_options"] = request_options
        return SimpleNamespace(
            audio_base_64=base64.b64encode(b"ogg-audio").decode("ascii"),
            alignment=SimpleNamespace(
                characters=list("Hello world"),
                character_start_times_seconds=[
                    -0.01,
                    0.02,
                    0.04,
                    0.06,
                    0.08,
                    0.10,
                    0.20,
                    0.22,
                    0.24,
                    0.26,
                    0.28,
                ],
                character_end_times_seconds=[
                    0.02,
                    0.04,
                    0.06,
                    0.08,
                    0.10,
                    0.20,
                    0.22,
                    0.24,
                    0.26,
                    0.28,
                    0.30,
                ],
            ),
            normalized_alignment=SimpleNamespace(
                characters=list("ignored"),
                character_start_times_seconds=[0, 1, 2, 3, 4, 5, 6],
                character_end_times_seconds=[1, 2, 3, 4, 5, 6, 7],
            ),
        )

    class FakeClient:
        def __init__(self, *, api_key):
            seen["api_key"] = api_key
            self.text_to_speech = SimpleNamespace(
                convert_with_timestamps=fake_convert_with_timestamps
            )

    monkeypatch.setattr(elevenlabs_module, "AsyncElevenLabs", FakeClient)

    result = await elevenlabs_module.synthesize_elevenlabs_speech_with_timings(
        api_key="elevenlabs-key",
        voice_id="voice-123",
        text="Hello world",
        timeout_seconds=30,
    )

    assert seen == {
        "api_key": "elevenlabs-key",
        "voice_id": "voice-123",
        "text": "Hello world",
        "model_id": "eleven_flash_v2_5",
        "output_format": "opus_48000_32",
        "voice_settings": elevenlabs_module.VoiceSettings(
            stability=0.5,
            use_speaker_boost=True,
            similarity_boost=0.8,
            style=0.0,
            speed=1.0,
        ),
        "request_options": {"timeout_in_seconds": 30},
    }
    assert result.content_type == "audio/ogg"
    assert result.audio == b"ogg-audio"
    assert result.words == (
        elevenlabs_module.ElevenLabsSpeechWordTiming(
            word="Hello", start_ms=0, end_ms=100
        ),
        elevenlabs_module.ElevenLabsSpeechWordTiming(
            word="world", start_ms=200, end_ms=300
        ),
    )


async def test_synthesize_elevenlabs_voice_sample_maps_empty_api_key_to_unavailable():
    with pytest.raises(
        ClassCredentialValidationUnavailableError,
        match="Unable to validate the ElevenLabs voice right now.",
    ) as exc_info:
        await elevenlabs_module.synthesize_elevenlabs_voice_sample(
            api_key="",
            voice_id="voice-123",
        )

    assert exc_info.value.provider == schemas.ClassCredentialProvider.ELEVENLABS


async def test_validate_elevenlabs_api_key_returns_false_for_empty_api_key():
    assert await elevenlabs_module.validate_elevenlabs_api_key("") is False


def test_strip_markdown_for_tts_removes_common_markdown_formatting():
    assert (
        elevenlabs_module.strip_markdown_for_tts(
            "# Title\n"
            "> quoted\n"
            "- **Bold** item with [link](https://example.com)\n"
            "Inline `code` and ![diagram](https://example.com/image.png)\n"
            "~~struck~~ text"
        )
        == "Title\nquoted\nBold item with link\nInline code and diagram\nstruck text"
    )


def test_strip_markdown_for_tts_removes_latex_math_delimiters():
    assert (
        elevenlabs_module.strip_markdown_for_tts(
            "One has $a$, the other has $c$. Also $$\n10a + 5c\n$$.",
            strip_latex_delimiters=True,
        )
        == "One has a, the other has c. Also 10a + 5c."
    )


def test_strip_markdown_for_tts_preserves_currency_by_default():
    assert (
        elevenlabs_module.strip_markdown_for_tts("It costs $5.99 for the $10 bundle.")
        == "It costs $5.99 for the $10 bundle."
    )


def test_streaming_markdown_sanitizer_sanitizes_markdown_across_streamed_deltas():
    sanitizer = elevenlabs_module.StreamingMarkdownSanitizer()

    assert sanitizer.add("Here is **bold** and [a") == ["Here is bold and "]

    flushed = sanitizer.add(" link](https://example.com).")

    assert flushed == ["a link."]


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            "Claim [hks.harvard.edu](https://hks.harvard.edu/research) supports this.",
            "Claim supports this.",
        ),
        (
            "See [Harvard research](https://hks.harvard.edu/research).",
            "See Harvard research.",
        ),
        ("See <https://hks.harvard.edu/research> for details.", "See for details."),
        ("See https://hks.harvard.edu/research for details.", "See for details."),
        ("See hks.harvard.edu for details.", "See for details."),
        ("See www.example.com for details.", "See for details."),
        ("Use `os.path` here.", "Use os.path here."),
        ("Read [hks.harvard.edu](https://hks.harvard.edu/research).", "Read ."),
        (
            "It costs $5.99 and x.y stays the same.",
            "It costs $5.99 and x.y stays the same.",
        ),
    ],
)
def test_streaming_tts_omits_urls_at_every_delta_boundary(text, expected):
    # A domain or scheme must not leak when its characters arrive separately.
    for split in range(len(text) + 1):
        sanitizer = elevenlabs_module.StreamingMarkdownSanitizer(strip_urls=True)
        chunks = sanitizer.add(text[:split]) + sanitizer.add(text[split:])
        spoken = "".join(chunks) + (sanitizer.flush() or "")
        assert " ".join(spoken.split()) == expected
    sanitizer = elevenlabs_module.StreamingMarkdownSanitizer(strip_urls=True)
    chunks = [chunk for char in text for chunk in sanitizer.add(char)]
    assert " ".join(("".join(chunks) + (sanitizer.flush() or "")).split()) == expected


def test_url_sanitizer_flushes_complete_speech_before_silent_diagram():
    sanitizer = elevenlabs_module.StreamingMarkdownSanitizer(strip_urls=True)
    assert sanitizer.add("Here is the diagram.") == ["Here is the "]
    assert sanitizer.drain_ready(text_boundary=True) == ["diagram."]
    assert sanitizer.add(" See [Harvard") == [" See "]
    assert sanitizer.drain_ready(text_boundary=True) == []
    spoken = "".join(sanitizer.add(" research](https://hks.harvard.edu) next."))
    spoken += sanitizer.flush() or ""
    assert spoken == "Harvard research next."


def test_streaming_markdown_sanitizer_streams_plain_prose_immediately():
    sanitizer = elevenlabs_module.StreamingMarkdownSanitizer()

    assert sanitizer.add("Hello, world.") == ["Hello, world."]


def test_streaming_markdown_sanitizer_preserves_word_boundary_whitespace():
    sanitizer = elevenlabs_module.StreamingMarkdownSanitizer()

    assert sanitizer.add("Good") == ["Good"]
    assert sanitizer.add(" morning") == [" morning"]
    assert sanitizer.add("!") == ["!"]


def test_streaming_markdown_sanitizer_strips_fenced_code_blocks_before_tts():
    sanitizer = elevenlabs_module.StreamingMarkdownSanitizer()

    assert sanitizer.add("Example:\n```python\nprint('hello')\n") == ["Example:\n"]

    flushed = sanitizer.add("```.")

    assert flushed == ["print('hello')."]


def test_streaming_markdown_sanitizer_flushes_incomplete_markdown_best_effort():
    sanitizer = elevenlabs_module.StreamingMarkdownSanitizer()

    assert sanitizer.add("Here is [an unfinished link") == ["Here is "]

    assert sanitizer.flush() == "an unfinished link"


def test_streaming_markdown_sanitizer_drain_ready_preserves_incomplete_markdown():
    sanitizer = elevenlabs_module.StreamingMarkdownSanitizer()

    assert sanitizer.add("See [diagram ") == ["See "]
    assert sanitizer.add("Diagram now.") == []
    assert sanitizer.drain_ready() == []
    assert sanitizer.add(" details](https://example.com) done.") == [
        "diagram Diagram now. details done."
    ]


def test_streaming_markdown_sanitizer_can_strip_latex_delimiters():
    sanitizer = elevenlabs_module.StreamingMarkdownSanitizer(
        strip_latex_delimiters=True
    )

    assert sanitizer.add("One has $a$.") == ["One has a."]


def test_streaming_tts_chunker_buffers_partial_words_until_boundary():
    chunker = elevenlabs_module.StreamingTTSChunker()

    assert chunker.add("phon") == []
    assert chunker.add("etic") == []
    assert chunker.add(" words") == ["phonetic "]
    assert chunker.flush() == "words "


def test_streaming_tts_chunker_attaches_leading_punctuation_to_buffer():
    chunker = elevenlabs_module.StreamingTTSChunker()

    assert chunker.add("Hello") == []
    assert chunker.add(", world") == ["Hello, "]
    assert chunker.flush() == " world "


def test_streaming_tts_chunker_emits_single_delta_with_safe_boundary():
    chunker = elevenlabs_module.StreamingTTSChunker()

    assert chunker.add("Hello, world.") == []
    assert chunker.flush() == "Hello, world. "


def test_streaming_tts_chunker_waits_for_next_delta_or_flush_after_internal_boundary():
    chunker = elevenlabs_module.StreamingTTSChunker()

    assert chunker.add("This is phon") == []
    assert chunker.add("etic. Next") == []
    assert chunker.flush() == "This is phonetic. Next "


def test_streaming_tts_chunker_matches_elevenlabs_text_chunker():
    cases = [
        ["Sure", " \u2014", " it", "\u2019s"],
        ["algebra", "ic", " expressions"],
        ["correctly.\n\n", "The"],
        ["this", ":", " you"],
        ["terms", ",", " which"],
        ["mistake", " \u2014", " turning"],
        ["isn", "\u2019t", " valid", "."],
        ["JSON", "{", "like"],
        ["JSON", "}", "done"],
    ]

    for chunks in cases:
        chunker = elevenlabs_module.StreamingTTSChunker()
        emitted = []
        for chunk in chunks:
            emitted.extend(chunker.add(chunk))
        final_chunk = chunker.flush()
        if final_chunk is not None:
            emitted.append(final_chunk)

        assert emitted == list(text_chunker(iter(chunks)))


@pytest.mark.parametrize("model_id", ["eleven_flash_v2_5", "eleven_multilingual_v2"])
async def test_elevenlabs_streaming_tts_sends_realtime_generation_payloads(
    monkeypatch, model_id
):
    sessions = []

    class FakeWebSocket:
        closed = False

        def __init__(self):
            self.sent_json = []

        async def send_json(self, payload):
            self.sent_json.append(payload)

        async def close(self):
            self.closed = True

    class FakeSession:
        def __init__(self, *, headers):
            self.headers = headers
            self.closed = False
            self.websocket = FakeWebSocket()
            self.url = None
            self.timeout = None
            sessions.append(self)

        async def ws_connect(self, url, timeout):
            self.url = url
            self.timeout = timeout
            return self.websocket

        async def close(self):
            self.closed = True

    monkeypatch.setattr(elevenlabs_module.aiohttp, "ClientSession", FakeSession)

    tts = elevenlabs_module.ElevenLabsStreamingTTS(
        "elevenlabs-key",
        "voice-id",
        model_id=model_id,
    )

    await tts.connect()
    await tts.send_text("Hello ", try_trigger_generation=True)
    await tts.send_text("world ", flush=True)

    session = sessions[0]
    assert session.headers == {"xi-api-key": "elevenlabs-key"}
    assert f"model_id={model_id}" in session.url
    assert "/v1/text-to-speech/voice-id/stream-input" in session.url
    assert "output_format=pcm_24000" in session.url
    assert session.websocket.sent_json == [
        {
            "text": " ",
            "try_trigger_generation": True,
            "voice_settings": {
                "stability": 0.5,
                "use_speaker_boost": True,
                "similarity_boost": 0.8,
                "style": 0.0,
                "speed": 1.0,
            },
            "generation_config": {
                "chunk_length_schedule": [50],
            },
        },
        {
            "text": "Hello ",
            "try_trigger_generation": True,
        },
        {
            "text": "world ",
            "flush": True,
        },
    ]


async def test_elevenlabs_streaming_tts_sends_custom_voice_settings(monkeypatch):
    sessions = []

    class FakeWebSocket:
        def __init__(self):
            self.sent_json = []

        async def send_json(self, payload):
            self.sent_json.append(payload)

    class FakeSession:
        def __init__(self, *, headers):
            self.websocket = FakeWebSocket()
            sessions.append(self)

        async def ws_connect(self, url, timeout):
            return self.websocket

        async def close(self):
            pass

    monkeypatch.setattr(elevenlabs_module.aiohttp, "ClientSession", FakeSession)

    tts = elevenlabs_module.ElevenLabsStreamingTTS(
        "elevenlabs-key",
        "voice-id",
        voice_settings={
            "stability": 0.9,
            "use_speaker_boost": False,
            "similarity_boost": 0.4,
            "style": 0.2,
            "speed": 1.1,
        },
    )

    await tts.connect()

    assert sessions[0].websocket.sent_json[0]["voice_settings"] == {
        "stability": 0.9,
        "use_speaker_boost": False,
        "similarity_boost": 0.4,
        "style": 0.2,
        "speed": 1.1,
    }


@pytest.mark.parametrize(
    "model_id",
    ["eleven_v3", "eleven_v3_conversational", "eleven_v4", "eleven_v4_turbo"],
)
async def test_elevenlabs_expressive_models_use_text_to_dialogue_protocol(
    monkeypatch, model_id
):
    sessions = []

    class FakeWebSocket:
        def __init__(self):
            self.sent_json = []

        async def send_json(self, payload):
            self.sent_json.append(payload)

    class FakeSession:
        def __init__(self, *, headers):
            self.websocket = FakeWebSocket()
            self.url = ""
            sessions.append(self)

        async def ws_connect(self, url, timeout):
            self.url = url
            return self.websocket

        async def close(self):
            pass

    monkeypatch.setattr(elevenlabs_module.aiohttp, "ClientSession", FakeSession)

    tts = elevenlabs_module.ElevenLabsStreamingTTS(
        "elevenlabs-key",
        "voice-id",
        model_id=model_id,
        voice_settings={"stability": 0.5},
    )
    await tts.connect()
    await tts.send_text("Hello there ", try_trigger_generation=True)
    await tts.send_text("friend.", flush=True)
    await tts.close_input()

    assert "/v1/text-to-dialogue/stream-input" in sessions[0].url
    assert f"model_id={model_id}" in sessions[0].url
    assert sessions[0].websocket.sent_json == [
        {"voices": ["voice-id"], "voice_settings": {"stability": 0.5}},
        {"inputs": [{"text": "Hello there ", "voice_id": "voice-id"}]},
        {
            "inputs": [{"text": "friend.", "voice_id": "voice-id"}],
            "flush": True,
        },
        {"close_socket": True},
    ]


async def test_validate_elevenlabs_api_key_maps_client_construction_errors_to_unavailable(
    monkeypatch,
):
    class FakeClient:
        def __init__(self, *, api_key):
            raise RuntimeError(f"boom: {api_key}")

    monkeypatch.setattr(elevenlabs_module, "AsyncElevenLabs", FakeClient)

    with pytest.raises(
        ClassCredentialValidationUnavailableError,
        match="Unable to validate the ElevenLabs API key right now.",
    ) as exc_info:
        await elevenlabs_module.validate_elevenlabs_api_key("elevenlabs-key")

    assert exc_info.value.provider == schemas.ClassCredentialProvider.ELEVENLABS


def test_get_elevenlabs_client_creates_new_client_for_each_call(monkeypatch):
    created: list[str] = []

    class FakeClient:
        def __init__(self, *, api_key):
            created.append(api_key)

    monkeypatch.setattr(elevenlabs_module, "AsyncElevenLabs", FakeClient)

    first = elevenlabs_module.get_elevenlabs_client("elevenlabs-key")
    second = elevenlabs_module.get_elevenlabs_client("elevenlabs-key")
    third = elevenlabs_module.get_elevenlabs_client("other-elevenlabs-key")

    assert first is not second
    assert first is not third
    assert created == ["elevenlabs-key", "elevenlabs-key", "other-elevenlabs-key"]


@pytest.mark.parametrize(
    "model_id", [model.value for model in schemas.ElevenLabsTTSModel]
)
@pytest.mark.parametrize("with_timings", [False, True])
async def test_elevenlabs_model_synthesis_payload(monkeypatch, model_id, with_timings):
    requests = []

    async def handle(request):
        requests.append(json.loads(request.content))
        if with_timings:
            return httpx.Response(
                200,
                json={
                    "audio_base64": base64.b64encode(b"audio").decode(),
                    "alignment": {
                        "characters": list(requests[-1]["text"]),
                        "character_start_times_seconds": [
                            i * 0.1 for i in range(len(requests[-1]["text"]))
                        ],
                        "character_end_times_seconds": [
                            (i + 1) * 0.1 for i in range(len(requests[-1]["text"]))
                        ],
                    },
                    "normalized_alignment": None,
                },
            )
        return httpx.Response(200, content=b"audio")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http_client:
        client = elevenlabs_module.AsyncElevenLabs(
            api_key="test", httpx_client=http_client
        )
        monkeypatch.setattr(
            elevenlabs_module, "get_elevenlabs_client", lambda _: client
        )
        text = "The /lɛd/ pipe." if model_id == "eleven_v3" else "The led pipe."
        kwargs = {"model_id": model_id}
        if with_timings:
            await elevenlabs_module.synthesize_elevenlabs_speech_with_timings(
                "test", "voice", text, language_code="en", **kwargs
            )
        else:
            await elevenlabs_module.synthesize_elevenlabs_speech(
                "test", "voice", text, **kwargs
            )

    assert len(requests) == 1
    assert requests[0]["model_id"] == model_id
    assert requests[0]["text"] == text
    if with_timings and model_id != "eleven_multilingual_v2":
        assert requests[0]["language_code"] == "en"
    else:
        assert "language_code" not in requests[0]
