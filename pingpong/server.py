import asyncio
import json
import logging
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from datetime import date, datetime, timedelta
from math import ceil
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Annotated, Any, Literal, NoReturn, Union, cast

import humanize
import jwt
import openai
import uuid_utils as uuid
from aiohttp import ClientResponseError
from email_validator import EmailSyntaxError, validate_email
from fastapi import (
    BackgroundTasks,
    Body,
    Depends,
    FastAPI,
    Form,
    HTTPException,
    Response,
    UploadFile,
)
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from openai.types.beta.assistant_create_params import ToolResources
from openai.types.beta.threads import MessageContentPartParam
from openai.types.beta.threads.annotation import Annotation
from openai.types.beta.threads.file_citation_annotation import (
    FileCitation,
    FileCitationAnnotation,
)
from openai.types.beta.threads.file_path_annotation import FilePath, FilePathAnnotation
from openai.types.beta.threads.image_file import ImageFile
from openai.types.beta.threads.image_file_content_block import ImageFileContentBlock
from openai.types.beta.threads.message import Attachment
from openai.types.responses.response_function_web_search import (
    ActionFind,
    ActionOpenPage,
    ActionSearch,
    ActionSearchSource,
)
from openai.types.responses.response_output_text import AnnotationURLCitation
from pydantic import PositiveInt, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import delete, func, select, update

import pingpong.metrics as metrics
import pingpong.models as models
import pingpong.schemas as schemas
from pingpong import lesson_checks, moderation
from pingpong.ai_models import (
    ADMIN_ONLY_MODELS,
    AZURE_UNAVAILABLE_MODELS,
    DEFAULT_PROMPTS,
    HIDDEN_MODELS,
    KNOWN_MODELS,
    get_reasoning_effort_map,
    supports_temperature_for_reasoning,
)
from pingpong.connectors import (
    ConnectorNotRegistered,
    ConnectorValidationError,
    all_connectors,
    get_connector,
)
from pingpong.artifacts import ArtifactStoreError
from pingpong.audio_store import AudioStoreError
from pingpong.bg_tasks import safe_task
from pingpong.copy import copy_assistant as copy_assistant_to_class
from pingpong.copy import ensure_lecture_video_assistant_copy_ready
from pingpong.copy import ensure_lecture_video_copy_credentials
from pingpong.copy import copy_group
from pingpong.class_credentials import (
    ClassCredentialValidationSSLError,
    ClassCredentialValidationUnavailableError,
    ClassCredentialVoiceValidationError,
    expected_provider_for_purpose,
    provider_matches_purpose,
    validate_class_credential,
)
from pingpong.elevenlabs import (
    ELEVENLABS_MODEL_LANGUAGES,
    ELEVENLABS_VOICE_SAMPLE_TEXT_HEADER,
    synthesize_elevenlabs_voice_sample,
)
from pingpong.elevenlabs_config import (
    config_from_assistant,
    config_payload,
    profile_fingerprint,
    profile_for,
    voice_settings_for_profile,
)
from pingpong.emails import (
    parse_addresses,
    revalidate_email_addresses,
    validate_email_addresses,
)
from pingpong.invite import (
    send_lti_registration_approved,
    send_lti_registration_rejected,
)
from pingpong.followup_transform import (
    extract_followup_suggestions,
    strip_followup_snippets,
)
from pingpong.http_utils import content_disposition
from pingpong.lti.constants import NO_SSO_PROVIDER_ID, SSO_FIELD_FULL_NAME
from pingpong.lti.lti_course import (
    find_class_by_course_id,
    find_class_by_course_id_search_by_canvas_account_lti_guid,
)
from pingpong.lti.manual_registration import (
    CANVAS_PLATFORM_PRESETS,
    DEFAULT_CANVAS_PLATFORM_PRESET_ID,
    build_canvas_manual_configuration,
    build_canvas_openid_configuration,
    extract_registration_settings,
)
from pingpong.resource_binding import (
    ClassBoundFile,
    get_file_for_class,
    get_thread_for_class,
    get_assistant_for_class,
    get_assistant_share_for_class,
    get_attachment_files_for_class,
    require_resource_in_class,
)
from pingpong.realtime import browser_realtime_websocket
from pingpong.say_transform import (
    combine_manual_tts_pronunciation_text,
    transform_say_text,
)
from pingpong import audit
from pingpong.open_access import limits as open_access_limits
from pingpong.open_access import store as open_access_store
from pingpong.open_access import usage as open_access_usage
from pingpong.open_access.router import router as open_access_router
from pingpong.open_access.errors import OpenAccessError
from pingpong.open_access.settings import OpenAccessSettings
from pingpong.session import populate_request
from pingpong.stats import (
    get_runs_with_multiple_assistant_messages_stats,
    get_statistics,
    get_thread_counts_by_class,
)
from pingpong.stats import (
    get_statistics_by_institution as get_institution_statistics,
)
from pingpong.stream_utils import prefetch_stream
from pingpong.summary import send_class_summary_to_user_task
from pingpong.video_store import VideoStoreError

from . import (
    assistant_service,
    interactive_lesson_runtime,
    lecture_slide_chat,
    lecture_slide_processing,
    lecture_slide_runtime,
    lecture_slide_service,
    lecture_threads,
    lecture_video_chat,
    lecture_video_manifest_generation,
    lecture_video_processing,
    lecture_video_runtime,
    lecture_video_service,
)
from .ai import (
    GetOpenAIClientException,
    export_class_threads_anonymized,
    export_threads_multiple_classes,
    format_current_datetime_context,
    format_instructions,
    get_azure_model_deployment_name_equivalent,
    get_ci_messages_from_step,
    get_initial_thread_conversation_name,
    get_openai_client_by_class_id,
    get_openai_client_from_api_key,
    get_original_model_name_by_azure_equivalent,
    get_thread_conversation_name,
    inject_timestamp_to_instructions,
    run_response,
    run_thread,
    upgrade_assistants_model,
    validate_api_key,
)
from .ai_error import get_details_from_api_error
from .animal_hash import (
    display_name_for_thread_user,
    name,
    process_threads,
    pseudonym,
    user_names,
)
from .auth import (
    TimeException,
    authn_method_for_email,
    decode_auth_token,
    decode_streamed_message_image_proof,
    generate_auth_link,
    redirect_with_session,
)
from .authz import Relation
from .canvas import (
    CanvasAccessException,
    CanvasException,
    CanvasInvalidTokenException,
    CanvasWarning,
    LightweightCanvasClient,
    ManualCanvasClient,
    decode_canvas_token,
    get_canvas_config,
)
from .config import config
from .errors import async_sentry
from .files import (
    FILE_TYPES,
    generate_vision_image_descriptions_string,
    handle_create_file,
    handle_delete_bound_file,
    handle_delete_files,
    validate_private_file_delete_permissions,
)
from .log_utils import sanitize_for_log
from .lti.course_bridge import (
    CourseBridgeException,
    CourseBridgeWarning,
    ManualCourseBridgeClient,
)
from .merge import list_all_permissions, merge
from .now import NowFn, utcnow
from .permission import (
    ARCHIVED_DETAIL,
    And,
    Authz,
    CanCreateLectureLessons,
    ClassInstitutionAdmin,
    ClassNotArchived,
    InstitutionAdmin,
    LoggedIn,
    Or,
    can_participate_thread,
    require_assistant_interaction,
)
from .runs import get_placeholder_ci_calls
from .saml import get_saml2_attrs, get_saml2_client, get_saml2_settings
from .gemini import DEFAULT_LECTURE_GEMINI_MODEL
from .gemini_model_catalog import list_class_generation_models
from .model_catalog import (
    close_model_catalog_cache,
    ensure_model_available,
    get_model_catalog,
    reset_model_catalog_cache,
    record_model_error,
    runtime_model_cache_enabled,
)
from .login_exchange import integration as saml_login_exchange
from .login_exchange.exchange import consume_grant, session_redirect
from .state_types import AppState, StateRequest, StateWebSocket
from .template import email_template as message_template
from .time import convert_seconds
from .transcription import transcribe_thread_recording_and_email_link
from .users import (
    AddNewUsersManual,
    AddUserException,
    CheckUserPermissionException,
    check_permissions,
    delete_canvas_permissions,
)
from .vector_stores import (
    add_vector_store_files_to_db,
    append_vector_store_files,
    create_vector_store,
    delete_vector_store,
    delete_vector_store_db,
    delete_vector_store_db_returning_file_ids,
    delete_vector_store_oai,
    sync_vector_store_files,
)

logger = logging.getLogger(__name__)
responses_api_transition_logger = logging.getLogger("responses_api_transition")


def _current_datetime_context_message(
    *,
    thread_id: int,
    output_index: int,
    timezone: str | None,
) -> models.Message:
    return models.Message(
        thread_id=thread_id,
        output_index=output_index,
        message_status=schemas.MessageStatus.COMPLETED,
        role=schemas.MessageRole.DEVELOPER,
        is_hidden=True,
        content=[
            models.MessagePart(
                part_index=0,
                type=schemas.MessagePartType.INPUT_TEXT,
                text=format_current_datetime_context(timezone),
            )
        ],
    )


def allowed_assistant_message_ids(
    messages: list[models.Message],
    tool_calls: list[models.ToolCall],
    reasoning_steps: list[models.ReasoningStep],
) -> set[int]:
    """Return assistant message IDs to show for response runs.

    Consecutive assistant messages in the same run mirror the stream handler:
    before any phased assistant output is seen, adjacent assistant messages are
    deduplicated; after that, only adjacent final_answer messages are deduplicated.
    """
    allowed_ids: set[int] = {
        message.id
        for message in messages
        if message.run_id is None or message.role != schemas.MessageRole.ASSISTANT
    }
    items_by_run: dict[
        int,
        list[
            tuple[
                int,
                str,
                models.Message | models.ToolCall | models.ReasoningStep,
            ]
        ],
    ] = defaultdict(list)

    for message in messages:
        if message.run_id is None:
            continue
        items_by_run[message.run_id].append((message.output_index, "message", message))
    for tool_call in tool_calls:
        if tool_call.run_id is None:
            continue
        items_by_run[tool_call.run_id].append(
            (tool_call.output_index, "tool_call", tool_call)
        )
    for reasoning_step in reasoning_steps:
        if reasoning_step.run_id is None:
            continue
        items_by_run[reasoning_step.run_id].append(
            (reasoning_step.output_index, "reasoning", reasoning_step)
        )

    for items in items_by_run.values():
        items.sort(key=lambda item: item[0])
        previous_type: str | None = None
        previous_assistant_phase: str | None = None
        has_seen_assistant_phase = False
        for _, item_type, obj in items:
            if item_type == "message":
                message_obj = obj  # type: ignore[assignment]
                if message_obj.role == schemas.MessageRole.ASSISTANT:
                    if previous_type == "assistant_message":
                        if not has_seen_assistant_phase:
                            continue
                        if (
                            previous_assistant_phase
                            == schemas.MessagePhase.FINAL_ANSWER.value
                            and message_obj.phase
                            == schemas.MessagePhase.FINAL_ANSWER.value
                        ):
                            continue
                    allowed_ids.add(message_obj.id)
                    previous_type = "assistant_message"
                    previous_assistant_phase = message_obj.phase
                    if message_obj.phase is not None:
                        has_seen_assistant_phase = True
                else:
                    previous_type = "other_message"
                    previous_assistant_phase = None
            else:
                previous_type = item_type
                previous_assistant_phase = None

    return allowed_ids


async def _direct_institution_admin_ids(authz: Any, inst_id: int) -> list[int]:
    tuples = await authz.read_tuples("admin", f"institution:{inst_id}", user=None)
    admin_ids: list[int] = []
    for user, _, _ in tuples:
        if not user or not user.startswith("user:"):
            continue
        try:
            admin_ids.append(int(user.split(":")[1]))
        except (IndexError, ValueError):
            continue
    return admin_ids


def _lecture_video_matches_assistant(
    thread: models.Thread, assistant: models.Assistant | None
) -> bool:
    if thread.interaction_mode != schemas.InteractionMode.LECTURE_VIDEO:
        return True

    return (
        assistant is not None
        and thread.lecture_video_id is not None
        and assistant.lecture_video_id == thread.lecture_video_id
    )


def _is_lecture_lesson_mode(interaction_mode: schemas.InteractionMode | None) -> bool:
    return interaction_mode in {
        schemas.InteractionMode.LECTURE_VIDEO,
        schemas.InteractionMode.LECTURE_SLIDES,
    }


def _lecture_lesson_dual_text_enabled(thread: models.Thread) -> bool:
    return _is_lecture_lesson_mode(thread.interaction_mode)


def _lecture_lesson_followups_enabled(thread: models.Thread) -> bool:
    return _is_lecture_lesson_mode(thread.interaction_mode)


def _allows_first_message_without_prior_run(thread: models.Thread) -> bool:
    return _is_lecture_lesson_mode(thread.interaction_mode)


def _build_run_instructions(
    thread: models.Thread,
    asst: models.Assistant,
    user_id: int | None,
) -> str | None:
    """Return the effective instructions for a run or prompt inspection.

    Lecture lesson threads compute formatting fresh per run so that prompt
    segment updates (say snippets, follow-ups, LaTeX/diagrams) take effect on
    existing threads. Other modes continue to use the thread's stored
    instructions verbatim.
    """
    if _is_lecture_lesson_mode(thread.interaction_mode):
        live_chat_profile = profile_for(asst, "live_chat")
        base_instructions = thread.instructions
        if base_instructions is None:
            base_instructions = asst.instructions or ""
        return format_instructions(
            base_instructions,
            use_latex=True,
            use_mermaid=True,
            use_svg=True,
            use_image_descriptions=asst.use_image_descriptions,
            disable_prompt_randomization=asst.disable_prompt_randomization,
            thread_id=str(thread.id),
            user_id=user_id if user_id is not None else thread.external_principal_id,
            interaction_mode=thread.interaction_mode,
            tts_model_id=live_chat_profile.model.value,
        )
    return thread.instructions


def _effective_thread_instructions(
    thread: models.Thread,
    assistant: models.Assistant | None,
    user_id: int | None,
) -> str | None:
    if not assistant:
        return thread.instructions
    return _build_run_instructions(thread, assistant, user_id)


def _ensure_lecture_video_thread_version(thread: models.Thread) -> None:
    if (
        thread.interaction_mode == schemas.InteractionMode.LECTURE_VIDEO
        and thread.version != 3
    ):
        raise HTTPException(
            status_code=400,
            detail="Lecture video threads must use next generation conversations.",
        )


async def _ensure_thread_instructions_migrated(
    session: AsyncSession,
    thread: models.Thread,
    asst: models.Assistant,
    user_id: int | None,
) -> None:
    if thread.instructions is not None:
        session.add(thread)
        return
    elif _is_lecture_lesson_mode(thread.interaction_mode):
        logger.info(
            "Thread %s does not have instructions set, migrating from assistant instructions",
            thread.id,
        )
        thread.instructions = asst.instructions or ""
        session.add(thread)
        await session.flush()
        await session.refresh(thread)
        return
    else:
        logger.info(
            "Thread %s does not have instructions set, migrating from assistant instructions",
            thread.id,
        )
        thread.instructions = format_instructions(
            asst.instructions,
            asst.use_latex,
            asst.use_image_descriptions,
            use_mermaid=asst.use_mermaid,
            use_svg=asst.use_svg,
            disable_prompt_randomization=asst.disable_prompt_randomization,
            thread_id=thread.thread_id or str(thread.id),
            user_id=user_id,
        )
        session.add(thread)
        await session.flush()
        await session.refresh(thread)


def _display_text_for_thread(thread: models.Thread, text: str) -> str:
    if _lecture_lesson_followups_enabled(thread):
        text = strip_followup_snippets(text)
    if _lecture_lesson_dual_text_enabled(thread):
        text = transform_say_text(text, "display")
    return text


def _followup_suggestions_for_thread(
    thread: models.Thread, text: str | None
) -> list[str]:
    if not _lecture_lesson_followups_enabled(thread):
        return []
    return extract_followup_suggestions(text or "")


def _display_message_part_text_for_thread(
    thread: models.Thread,
    message: models.Message,
    part: models.MessagePart,
) -> str:
    if message.role != schemas.MessageRole.ASSISTANT:
        return part.text
    metadata = message.message_metadata or {}
    translation = thread.__dict__.get("lecture_slide_translation")
    if metadata.get("check_question") and translation is not None:
        text = (translation.question_texts or {}).get(
            f"question:{metadata.get('check_question_id')}"
        )
        if text:
            return text
    return _display_text_for_thread(thread, part.text)


def _append_followup_suggestions_for_thread(
    thread: models.Thread,
    message: models.Message,
    part: models.MessagePart,
    content: list[schemas.ThreadMessageContent],
) -> None:
    if message.role != schemas.MessageRole.ASSISTANT:
        return
    suggestions = _followup_suggestions_for_thread(thread, part.text)
    if not suggestions:
        return
    content.append(
        schemas.ThreadFollowupSuggestionsContentBlock(
            type="followup_suggestions",
            suggestions=suggestions,
        )
    )


async def _lecture_video_availability(
    db: Any,
    thread: models.Thread,
) -> tuple[bool, bool]:
    if (
        thread.interaction_mode != schemas.InteractionMode.LECTURE_VIDEO
        or thread.lecture_video_id is None
    ):
        return False, False

    lecture_video_availability = await db.execute(
        select(
            models.LectureVideo.voice_id,
            models.LectureVideo.caption_stored_object_id,
        ).where(models.LectureVideo.id == thread.lecture_video_id)
    )
    lecture_video_row = lecture_video_availability.one_or_none()
    if lecture_video_row is None:
        return False, False

    voice_id, caption_stored_object_id = lecture_video_row
    captions_available = caption_stored_object_id is not None
    tts_available = False
    if (voice_id or "").strip():
        credential = await models.ClassCredential.get_by_class_id_and_purpose(
            db,
            int(thread.class_id),
            schemas.ClassCredentialPurpose.LECTURE_VIDEO_NARRATION_TTS,
        )
        tts_available = bool(
            credential and credential.api_key_obj and credential.api_key_obj.api_key
        )

    return tts_available, captions_available


async def _lecture_slide_availability(
    db: AsyncSession,
    thread: models.Thread,
) -> tuple[bool, bool]:
    if (
        thread.interaction_mode != schemas.InteractionMode.LECTURE_SLIDES
        or thread.lecture_slide_deck_id is None
    ):
        return False, False

    lecture_slide_availability = await db.execute(
        select(
            models.LectureSlideDeck.voice_id,
            models.LectureSlideDeck.caption_stored_object_id,
            models.LectureSlideTranslation.id,
            models.LectureSlideTranslation.caption_stored_object_id,
        )
        .outerjoin(
            models.LectureSlideTranslation,
            (models.LectureSlideTranslation.id == thread.lecture_slide_translation_id)
            & (
                models.LectureSlideTranslation.lecture_slide_deck_id
                == thread.lecture_slide_deck_id
            ),
        )
        .where(models.LectureSlideDeck.id == thread.lecture_slide_deck_id)
    )
    lecture_slide_row = lecture_slide_availability.one_or_none()
    if lecture_slide_row is None:
        return False, False

    (
        voice_id,
        base_caption_stored_object_id,
        matched_translation_id,
        translated_caption_stored_object_id,
    ) = lecture_slide_row
    caption_stored_object_id = (
        translated_caption_stored_object_id
        if matched_translation_id is not None
        else base_caption_stored_object_id
    )
    captions_available = caption_stored_object_id is not None
    tts_available = False
    if (voice_id or "").strip():
        credential = await models.ClassCredential.get_by_class_id_and_purpose(
            db,
            int(thread.class_id),
            schemas.ClassCredentialPurpose.LECTURE_VIDEO_NARRATION_TTS,
        )
        tts_available = bool(
            credential and credential.api_key_obj and credential.api_key_obj.api_key
        )

    return tts_available, captions_available


def _lecture_slide_deck_view(
    request: Any,
    thread: models.Thread,
) -> schemas.LectureSlideDeckView | None:
    deck = thread.lecture_slide_deck
    if deck is None:
        return None

    translation = lecture_slide_runtime.usable_lecture_slide_translation(thread)
    translated_pages = (
        {page.position: page for page in translation.pages}
        if translation is not None
        else {}
    )
    continuous_narration_stored_object_id = (
        translation.continuous_narration_stored_object_id
        if translation is not None
        else deck.continuous_narration_stored_object_id
    )
    caption_stored_object_id = (
        translation.caption_stored_object_id
        if translation is not None
        else deck.caption_stored_object_id
    )
    continuous_narration_url = None
    if continuous_narration_stored_object_id is not None:
        continuous_narration_url = str(
            request.url_for(
                "get_thread_lecture_slide_continuous_narration",
                class_id=str(thread.class_id),
                thread_id=str(thread.id),
            ).include_query_params(lang=thread.lecture_language_code or "original")
        )

    captions_url = None
    if caption_stored_object_id is not None:
        captions_url = str(
            request.url_for(
                "get_thread_lecture_slide_captions",
                class_id=str(thread.class_id),
                thread_id=str(thread.id),
            )
        )

    def page_narration(
        page: models.LectureSlidePage,
    ) -> models.LectureSlideNarrationStoredObject | None:
        translated_page = translated_pages.get(page.position)
        if translated_page is not None:
            return translated_page.narration_stored_object
        if (
            page.narration is None
            or page.narration.status != schemas.LectureSlideNarrationStatus.READY
        ):
            return None
        return page.narration.stored_object

    page_narrations = {page.id: page_narration(page) for page in deck.pages}
    page_narration_durations = {
        page_id: narration.duration_ms if narration is not None else None
        for page_id, narration in page_narrations.items()
    }

    def page_narration_url(page: models.LectureSlidePage) -> str | None:
        narration = page_narrations[page.id]
        if narration is None:
            return None
        url = request.url_for(
            "get_thread_lecture_slide_page_narration",
            class_id=str(thread.class_id),
            thread_id=str(thread.id),
            page_id=str(page.id),
        )
        return f"{url}?v={narration.id}"

    return schemas.LectureSlideDeckView(
        id=deck.id,
        display_name=deck.display_name,
        total_duration_ms=(
            translation.total_duration_ms
            if translation is not None
            else deck.total_duration_ms
        ),
        continuous_narration_url=continuous_narration_url,
        captions_url=captions_url,
        pages=[
            schemas.LectureSlidePageView(
                id=page.id,
                position=page.position,
                content_kind=page.content_kind,
                video_muted=page.video_muted,
                media_has_audio=page.media_stored_object.has_audio
                if page.media_stored_object is not None
                else None,
                source_page_number=page.source_page_number,
                start_offset_ms=(
                    translated_pages[page.position].start_offset_ms
                    if page.position in translated_pages
                    else page.start_offset_ms
                ),
                end_offset_ms=(
                    translated_pages[page.position].end_offset_ms
                    if page.position in translated_pages
                    else page.end_offset_ms
                ),
                image_stored_object_id=page.image_stored_object_id,
                media_stored_object_id=page.media_stored_object_id,
                media_url=(
                    str(
                        request.url_for(
                            "get_thread_lecture_slide_page_image",
                            class_id=str(thread.class_id),
                            thread_id=str(thread.id),
                            page_id=str(page.id),
                        )
                    )
                    if page.media_stored_object_id is not None
                    else None
                ),
                media_content_type=(
                    page.media_stored_object.content_type
                    if page.media_stored_object is not None
                    else None
                ),
                media_filename=(
                    page.media_stored_object.original_filename
                    if page.media_stored_object is not None
                    else None
                ),
                media_duration_ms=(
                    page.media_stored_object.duration_ms
                    if page.media_stored_object is not None
                    else None
                ),
                media_width_px=(
                    page.media_stored_object.width_px
                    if page.media_stored_object is not None
                    else None
                ),
                media_height_px=(
                    page.media_stored_object.height_px
                    if page.media_stored_object is not None
                    else None
                ),
                narration_url=page_narration_url(page),
                narration_duration_ms=page_narration_durations[page.id],
            )
            for page in sorted(deck.pages, key=lambda item: item.position)
        ],
    )


def _raise_lecture_video_runtime_http_error(
    err: lecture_video_runtime.LectureVideoRuntimeError,
) -> NoReturn:
    if isinstance(err, lecture_video_runtime.LectureVideoNotFoundError):
        raise HTTPException(status_code=404, detail=err.detail)
    if isinstance(err, lecture_video_runtime.LectureVideoValidationError):
        raise HTTPException(status_code=422, detail=err.detail)
    if isinstance(err, lecture_video_runtime.LectureVideoConflictError):
        if err.error_code is not None:
            raise HTTPException(
                status_code=409,
                detail={"message": err.detail, "error_code": err.error_code},
            )
        raise HTTPException(status_code=409, detail=err.detail)
    raise HTTPException(status_code=500, detail=err.detail)


def _raise_lecture_slide_runtime_http_error(
    err: lecture_slide_runtime.LectureSlideRuntimeError,
) -> NoReturn:
    if isinstance(err, lecture_slide_runtime.LectureSlideNotFoundError):
        raise HTTPException(status_code=404, detail=err.detail)
    if isinstance(err, lecture_slide_runtime.LectureSlideValidationError):
        raise HTTPException(status_code=422, detail=err.detail)
    if isinstance(err, lecture_slide_runtime.LectureSlideConflictError):
        if err.error_code is not None:
            raise HTTPException(
                status_code=409,
                detail={"message": err.detail, "error_code": err.error_code},
            )
        raise HTTPException(status_code=409, detail=err.detail)
    raise HTTPException(status_code=500, detail=err.detail)


async def get_lecture_video_thread_or_404(
    db: Any, class_id: str, thread_id: str
) -> models.Thread:
    thread = await models.Thread.get_by_id_for_class_with_interaction_mode(
        db, int(class_id), int(thread_id)
    )
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    if thread.interaction_mode != schemas.InteractionMode.LECTURE_VIDEO:
        raise HTTPException(status_code=404, detail="Lecture video thread not found.")
    return thread


async def get_lecture_slide_thread_or_404(
    db: Any, class_id: str, thread_id: str
) -> models.Thread:
    thread = await models.Thread.get_by_id_for_class_with_interaction_mode(
        db, int(class_id), int(thread_id)
    )
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    if thread.interaction_mode != schemas.InteractionMode.LECTURE_SLIDES:
        raise HTTPException(status_code=404, detail="Lecture slide thread not found.")
    return thread


def request_user_id(request: StateRequest) -> int | None:
    user = request.state["session"].user
    return user.id if user is not None else None


def lesson_actor(request: StateRequest) -> interactive_lesson_runtime.LessonActor:
    if (open_access := request.state["open_access"]) is not None:
        return interactive_lesson_runtime.LessonActor(
            anonymous_session_id=open_access.anonymous_session.id
        )
    return interactive_lesson_runtime.LessonActor(user_id=request_user_id(request))


async def is_class_supervisor(request: StateRequest, class_id: str) -> bool:
    if request.state["open_access"] is not None:
        return False
    return (
        await request.state["authz"].check(
            [
                (
                    f"user:{request.state['session'].user.id}",
                    "supervisor",
                    f"class:{class_id}",
                )
            ]
        )
    )[0]


async def viewer_user_ids(request: StateRequest) -> list[int]:
    user_id = request_user_id(request)
    if request.state["open_access"] is not None or user_id is None:
        return []
    return [user_id] + await models.User.get_previous_ids_by_id(
        request.state["db"], user_id
    )


async def get_assistant_for_interaction(
    request: StateRequest,
    class_id: str,
    assistant_id: int,
    *,
    load_lecture_context: bool = False,
) -> models.Assistant:
    loader = (
        models.Assistant.get_by_id_with_lecture_video
        if load_lecture_context
        else models.Assistant.get_by_id
    )
    assistant = await get_assistant_for_class(
        request.state["db"],
        class_id,
        assistant_id,
        loader=loader,
        detail="Could not find the assistant you specified. Please try again.",
    )
    await require_assistant_interaction(
        request, assistant.id, detail="Missing required role"
    )
    return assistant


async def get_thread_for_interaction(
    request: StateRequest,
    class_id: str,
    thread_id: str,
    *,
    load_code_interpreter_files: bool = False,
    interaction_mode: schemas.InteractionMode | None = None,
    missing_detail: str = "We could not find the thread or assistant you specified. Please try again.",
) -> tuple[models.Thread, models.Assistant]:
    loader = (
        models.Thread.get_by_id_with_ci_file_ids
        if load_code_interpreter_files
        else models.Thread.get_by_id
    )
    thread = await get_thread_for_class(
        request.state["db"], class_id, thread_id, loader=loader, detail=missing_detail
    )
    if interaction_mode is not None:
        if thread.interaction_mode != interaction_mode:
            label = (
                "Lecture video"
                if interaction_mode == schemas.InteractionMode.LECTURE_VIDEO
                else "Lecture slide"
            )
            raise HTTPException(404, f"{label} thread not found.")
    assistant = (
        await models.Assistant.get_by_id(request.state["db"], thread.assistant_id)
        if thread.assistant_id is not None
        else None
    )
    assistant = require_resource_in_class(assistant, class_id, detail=missing_detail)
    await require_assistant_interaction(request, assistant.id)
    return thread, assistant


if config.development:
    v1 = FastAPI(dependencies=[Depends(audit.check_elevated_access)])
else:
    v1 = FastAPI(
        dependencies=[Depends(audit.check_elevated_access)],
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
    )


def get_now_fn(req: StateRequest) -> NowFn:
    """Get the current time function for the request."""
    app_state = cast(AppState, req.app.state)
    return app_state["now"] if "now" in app_state else utcnow


OpenAIClientType = Union[openai.AsyncClient, openai.AsyncAzureOpenAI]


async def get_openai_client_for_class(request: StateRequest) -> OpenAIClientType:
    """Get an OpenAI client for the class.

    Requires the class_id to be in the path parameters.
    """
    class_id = request.path_params["class_id"]
    try:
        return await get_openai_client_by_class_id(request.state["db"], int(class_id))
    except GetOpenAIClientException as e:
        raise HTTPException(status_code=e.code, detail=e.detail)


OpenAIClientDependency = Depends(get_openai_client_for_class)
OpenAIClient = Annotated[OpenAIClientType, OpenAIClientDependency]


# These callables are shared by the provider dependency and the handler. FastAPI
# caches their results per request, including the selected eager-loading shape.
def thread_class_dependency(
    *,
    loader: Callable[..., Awaitable[models.Thread | None]] | None = None,
    detail: str = "Thread not found",
) -> Callable[..., Awaitable[models.Thread]]:
    async def load(
        request: StateRequest, class_id: str, thread_id: str
    ) -> models.Thread:
        return await get_thread_for_class(
            request.state["db"], class_id, thread_id, loader=loader, detail=detail
        )

    return load


def assistant_class_dependency(
    *,
    loader: Callable[..., Awaitable[models.Assistant | None]] | None = None,
    detail: str = "Assistant not found.",
) -> Callable[..., Awaitable[models.Assistant]]:
    async def load(
        request: StateRequest, class_id: str, assistant_id: str
    ) -> models.Assistant:
        return await get_assistant_for_class(
            request.state["db"], class_id, assistant_id, loader=loader, detail=detail
        )

    return load


get_bound_thread = thread_class_dependency()
get_bound_thread_with_users = thread_class_dependency(
    loader=models.Thread.get_by_id_with_users
)
get_bound_voice_thread = thread_class_dependency(
    loader=models.Thread.get_by_id_with_users_voice_mode
)
get_bound_image_thread = thread_class_dependency(detail="Image not found")
get_bound_assistant = assistant_class_dependency()
get_bound_assistant_for_copy = assistant_class_dependency(
    loader=models.Assistant.get_by_id_with_copy_context, detail="Assistant not found"
)
get_bound_assistant_for_edit = assistant_class_dependency(
    loader=models.Assistant.get_by_id_with_ci_files_mcp
)


async def get_bound_run_context(
    request: StateRequest, class_id: str, thread_id: str
) -> tuple[models.Thread, models.Assistant]:
    return await get_thread_for_interaction(
        request, class_id, thread_id, load_code_interpreter_files=True
    )


async def get_bound_message_context(
    request: StateRequest, class_id: str, thread_id: str
) -> tuple[models.Thread, models.Assistant]:
    return await get_thread_for_interaction(
        request,
        class_id,
        thread_id,
        missing_detail="The assistant for this thread no longer exists.",
    )


async def get_bound_file(
    request: StateRequest, class_id: str, file_id: int
) -> ClassBoundFile:
    return await get_file_for_class(request.state["db"], class_id, file_id)


def bound_openai_client_dependency(binding: Callable[..., Awaitable[Any]]):
    async def client(
        _resource: Annotated[Any, Depends(binding)],
        openai_client: OpenAIClient,
    ) -> OpenAIClientType:
        return openai_client

    return Depends(client)


BoundThread = Annotated[models.Thread, Depends(get_bound_thread)]
BoundThreadWithUsers = Annotated[models.Thread, Depends(get_bound_thread_with_users)]
BoundVoiceThread = Annotated[models.Thread, Depends(get_bound_voice_thread)]
BoundImageThread = Annotated[models.Thread, Depends(get_bound_image_thread)]
BoundAssistant = Annotated[models.Assistant, Depends(get_bound_assistant)]
BoundAssistantForCopy = Annotated[
    models.Assistant, Depends(get_bound_assistant_for_copy)
]
BoundAssistantForEdit = Annotated[
    models.Assistant, Depends(get_bound_assistant_for_edit)
]
BoundRunContext = Annotated[
    tuple[models.Thread, models.Assistant], Depends(get_bound_run_context)
]
BoundMessageContext = Annotated[
    tuple[models.Thread, models.Assistant], Depends(get_bound_message_context)
]
BoundFile = Annotated[ClassBoundFile, Depends(get_bound_file)]

ThreadClient = Annotated[
    OpenAIClientType, bound_openai_client_dependency(get_bound_thread)
]
ThreadWithUsersClient = Annotated[
    OpenAIClientType, bound_openai_client_dependency(get_bound_thread_with_users)
]
VoiceThreadClient = Annotated[
    OpenAIClientType, bound_openai_client_dependency(get_bound_voice_thread)
]
ImageThreadClient = Annotated[
    OpenAIClientType, bound_openai_client_dependency(get_bound_image_thread)
]
AssistantClient = Annotated[
    OpenAIClientType, bound_openai_client_dependency(get_bound_assistant)
]
AssistantCopyClient = Annotated[
    OpenAIClientType, bound_openai_client_dependency(get_bound_assistant_for_copy)
]
AssistantEditClient = Annotated[
    OpenAIClientType, bound_openai_client_dependency(get_bound_assistant_for_edit)
]
RunClient = Annotated[
    OpenAIClientType, bound_openai_client_dependency(get_bound_run_context)
]
MessageClient = Annotated[
    OpenAIClientType, bound_openai_client_dependency(get_bound_message_context)
]
FileClient = Annotated[OpenAIClientType, bound_openai_client_dependency(get_bound_file)]


@v1.middleware("http")
async def audit_elevated_access(request: StateRequest, call_next):
    response = await call_next(request)
    audit.record_elevated_access(request, response.status_code)
    return response


@v1.middleware("http")
async def parse_session_token(request: StateRequest, call_next):
    """Parse the session token from the cookie and add it to the request state."""
    try:
        request = await populate_request(request)
    except OpenAccessError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    return await call_next(request)


@v1.middleware("http")
async def begin_authz_session(request: StateRequest, call_next):
    """Connect to authorization server."""
    async with config.authz.driver.get_client() as c:
        request.state["authz"] = c
        response = await call_next(request)
        await c.close()
        return response


@v1.middleware("http")
async def begin_db_session(request: StateRequest, call_next):
    """Create a database session for the request."""
    async with config.db.driver.async_session_with_args(pool_pre_ping=True)() as db:
        request.state["db"] = db
        request.state["after_db_commit"] = []
        request.state["after_db_rollback"] = []
        try:
            result = await call_next(request)
            status_code = getattr(result, "status_code", 0)
            if not status_code or status_code >= 400:
                await db.rollback()
                callbacks = request.state["after_db_rollback"]
            else:
                await db.commit()
                callbacks = request.state["after_db_commit"]
            for callback in callbacks:
                try:
                    await callback()
                except Exception:
                    logger.exception("Database lifecycle callback failed")
            return result
        except Exception as e:
            await db.rollback()
            for callback in request.state["after_db_rollback"]:
                try:
                    await callback()
                except Exception:
                    logger.exception("Database rollback callback failed")
            raise e


@v1.middleware("http")
async def log_request(request: StateRequest, call_next):
    """Log the request."""
    metrics.in_flight.inc(app=config.public_url)
    start_time = time.monotonic()
    result = None
    audit_token = audit.bind_request(request)
    try:
        result = await call_next(request)
        return result
    finally:
        metrics.in_flight.dec(app=config.public_url)
        status = result.status_code if result else 500
        duration = time.monotonic() - start_time
        metrics.api_requests.inc(
            app=config.public_url,
            route=request.url.path,
            method=request.method,
            status=status,
        )
        metrics.api_request_duration.observe(
            duration,
            app=config.public_url,
            route=request.url.path,
            method=request.method,
            status=status,
        )
        try:
            audit.access(request, request.method, status, round(duration * 1000))
            audit.route_event(request, status)
        finally:
            audit.unbind_request(audit_token)


@v1.get("/config", dependencies=[Depends(Authz("admin"))])
def get_config(request: StateRequest):
    d = config.model_dump()
    for k in d.get("auth", {}).get("secret_keys", []):
        k["key"] = "******"
    if "key" in d.get("authz", {}):
        d["authz"]["key"] = "******"
    if "password" in d.get("db", {}):
        d["db"]["password"] = "******"
    if "webhook" in d.get("support", {}):
        d["support"]["webhook"] = "******"
    for instance in d.get("lms", {}).get("lms_instances", []):
        if "client_secret" in instance:
            instance["client_secret"] = "******"
    return {"config": d, "headers": dict(request.headers)}


@v1.get(
    "/authz/audit",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.InspectAuthz,
)
async def inspect_authz(request: StateRequest, subj: str, obj: str, rel: str):
    subj_type_, _, subj_id_ = subj.partition(":")
    obj_type_, _, obj_id_ = obj.partition(":")
    try:
        result: schemas.InspectAuthzResult | None = None
        if obj_id_ and subj_id_:
            logger.info(
                "Inspecting authz for %s %s %s",
                sanitize_for_log(subj),
                sanitize_for_log(rel),
                sanitize_for_log(obj),
            )
            verdict = await request.state["authz"].test(subj, rel, obj)
            result = schemas.InspectAuthzTestResult(
                verdict=verdict,
            )
        elif subj_id_:
            ids = await request.state["authz"].list(subj, rel, obj)
            result = schemas.InspectAuthzListResult(
                list=ids,
            )
        elif obj_id_ and (subj_type_ == "user"):
            ids = await request.state["authz"].list_entities(obj, rel, subj_type_)
            result = schemas.InspectAuthzListResult(
                list=ids,
            )
        elif obj_id_ and (
            subj_type_ == "anonymous_user" or subj_type_ == "anonymous_link"
        ):
            ids = await request.state["authz"].list_entities_permissive(
                obj, rel, subj_type_
            )
            result = schemas.InspectAuthzListResultPermissive(
                list=ids,
            )
        else:
            raise HTTPException(status_code=400, detail="Bad request")
    except Exception as e:
        result = schemas.InspectAuthzErrorResult(error=str(e))

    return schemas.InspectAuthz(
        subject=schemas.AuthzEntity(
            id=int(subj_id_) if subj_id_ else None, type=subj_type_
        ),
        relation=rel,
        object=schemas.AuthzEntity(
            id=int(obj_id_) if obj_id_ else None, type=obj_type_
        ),
        result=result,
    )


@v1.get(
    "/authz/audit_all",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.InspectAuthzAllResult,
)
async def list_all_user_permissions(request: StateRequest, user_id: str):
    return {"result": await list_all_permissions(request.state["authz"], int(user_id))}


@v1.post(
    "/authz/audit",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def manage_authz(data: schemas.ManageAuthzRequest, request: StateRequest):
    await request.state["authz"].write(grant=data.grant, revoke=data.revoke)
    audit.audit("authz.change", grant=data.grant, revoke=data.revoke)
    return {"status": "ok"}


@v1.post("/login/sso/saml/acs", response_model=schemas.GenericStatus)
async def login_sso_saml_acs(provider: str, request: StateRequest):
    """SAML login assertion consumer service."""
    saml_login_exchange.validate_callback_host(request)
    try:
        sso_config = get_saml2_settings(provider)
    except ValueError:
        raise HTTPException(status_code=400, detail="SSO provider not found")
    saml_client = await get_saml2_client(sso_config, request)
    saml_client.process_response()

    errors = saml_client.get_errors()
    if errors:
        raise HTTPException(status_code=400, detail=errors)

    if not saml_client.is_authenticated():
        raise HTTPException(status_code=401, detail="SAML authentication failed")

    attrs = get_saml2_attrs(sso_config, saml_client)

    if not attrs.email:
        raise HTTPException(
            status_code=400, detail="SAML response does not contain an email address"
        )

    # Create user if missing. Update if already exists.
    user = await models.User.get_by_email_sso(
        request.state["db"],
        attrs.email,
        provider,
        attrs.identifier if attrs.identifier else None,
    )
    if not user:
        user = models.User(
            email=attrs.email,
        )

    # Update user info
    user.email = attrs.email
    if attrs.first_name:
        user.first_name = attrs.first_name
    if attrs.last_name:
        user.last_name = attrs.last_name
    if attrs.name:
        user.display_name = attrs.name
    user.state = schemas.UserState.VERIFIED

    # Save user to DB
    request.state["db"].add(user)
    await request.state["db"].flush()
    await request.state["db"].refresh(user)

    if attrs.identifier:
        # Add external login and get accounts to merge
        await models.ExternalLogin.create_or_update(
            request.state["db"],
            user.id,
            provider=provider,
            identifier=attrs.identifier,
            called_by="login_sso_saml_acs",
        )
        user_ids = await models.ExternalLogin.accounts_to_merge(
            request.state["db"], user.id, provider=provider, identifier=attrs.identifier
        )

        # Merge accounts
        for uid in user_ids:
            await merge(request.state["db"], request.state["authz"], user.id, uid)

    url = "/"
    if "RelayState" in saml_client._request_data["get_data"]:
        url = saml_client._request_data["get_data"]["RelayState"]
    elif "RelayState" in saml_client._request_data["post_data"]:
        url = saml_client._request_data["post_data"]["RelayState"]
    response = await saml_login_exchange.finish_login(
        request, user.id, url, nowfn=get_now_fn(request)
    )
    if response is not None:
        return response
    next_url = saml_client.redirect_to(url)
    return redirect_with_session(next_url, user.id, nowfn=get_now_fn(request))


@v1.post("/login/sso/exchange")
async def login_sso_exchange(request: StateRequest):
    if config.auth.login_exchange is None:
        raise HTTPException(404, "Login exchange is not configured")
    grant = await consume_grant(request)
    user = await models.User.get_by_id(request.state["db"], grant.user_id)
    if user is None:
        raise HTTPException(400, "Invalid login exchange user")
    return session_redirect(grant.destination, user.id, nowfn=get_now_fn(request))


@v1.get("/login/sso")
async def login_sso(provider: str, request: StateRequest):
    # Find the SSO method
    try:
        sso_config = get_saml2_settings(provider)
    except ValueError:
        raise HTTPException(status_code=400, detail="SSO provider not found")

    if sso_config.protocol == "saml":
        saml_client = await get_saml2_client(sso_config, request)
        dest = request.query_params.get("redirect", "/")
        relay_state = saml_login_exchange.prepare_relay_state(request, dest)
        return RedirectResponse(saml_client.login(relay_state))
    else:
        raise HTTPException(
            status_code=501, detail=f"SSO protocol {sso_config.protocol} not supported"
        )


@v1.get(
    "/user",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.User,
)
async def get_user_by_email(email: str, request: StateRequest):
    _email = email.lower().strip()
    user = await models.User.get_by_email_sso(
        request.state["db"], _email, "email", _email
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@v1.get(
    "/user/{user_id}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.User,
)
async def get_user(user_id: str, request: StateRequest):
    user = await models.User.get_by_id(request.state["db"], int(user_id))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@v1.get(
    "/user/{user_id}/email",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.ExternalLogins,
)
async def get_secondary_emails(user_id: str, request: StateRequest):
    user = await models.User.get_by_id(request.state["db"], int(user_id))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    external_logins = await models.ExternalLogin.get_secondary_emails_by_user_id(
        request.state["db"], user.id
    )
    return schemas.ExternalLogins(
        external_logins=external_logins,
        user_id=user.id,
    )


@v1.post(
    "/user/{user_id}/email",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def add_email_to_user(user_id: str, email: str, request: StateRequest):
    _new_email = email.lower().strip()
    email_verification = parse_addresses(_new_email)

    if not email_verification[0].valid:
        raise HTTPException(status_code=400, detail="Invalid new email address.")

    user = await models.User.get_by_id(request.state["db"], int(user_id))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    try:
        is_new_or_updated = await models.ExternalLogin.create_or_update(
            request.state["db"],
            user.id,
            provider="email",
            identifier=_new_email,
            called_by="add_email_to_user",
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if is_new_or_updated:
        nowfn = get_now_fn(request)
        magic_link = generate_auth_link(
            user.id,
            expiry=86_400 * 7,
            nowfn=nowfn,
        )
        message_to_new = message_template.substitute(
            {
                "title": "Your PingPong account was updated",
                "subtitle": f"Per your request, we added <a href='mailto:{_new_email}'>{_new_email}</a> as a login email to your PingPong account. You can now use it along with your primary email address (<a href='mailto:{user.email}'>{user.email}</a>) to log in.</p><p>Click the button below to log in to PingPong. No password required. It&#8217;s secure and easy.",
                "type": "login link",
                "cta": "Login to PingPong",
                "underline": "<strong>If you did not request this change, please contact us immediately at <a href='mailto:pingpong-help@hks.harvard.edu'>pingpong-help@hks.harvard.edu</a>.</strong>",
                "expires": convert_seconds(86_400 * 7),
                "link": magic_link,
                "email": _new_email,
                "legal_text": "because you requested an update to the login information of your PingPong account",
            }
        )

        message_to_current = message_template.substitute(
            {
                "title": "Your PingPong account was updated",
                "subtitle": f"Per your request, we added <a href='mailto:{_new_email}'>{_new_email}</a> as a login email to your PingPong account. You can now use it along with your primary email address (<a href='mailto:{user.email}'>{user.email}</a>) to log in.</p><p>Click the button below to log in to PingPong. No password required. It&#8217;s secure and easy.",
                "type": "login link",
                "cta": "Login to PingPong",
                "underline": "<strong>If you did not request this change, please contact us immediately at <a href='mailto:pingpong-help@hks.harvard.edu'>pingpong-help@hks.harvard.edu</a>.</strong>",
                "expires": convert_seconds(86_400 * 7),
                "link": magic_link,
                "email": user.email,
                "legal_text": "because you requested an update to the login information of your PingPong account",
            }
        )

        await config.email.sender.send(
            _new_email,
            "A login email was added to your PingPong account",
            message_to_new,
        )

        await config.email.sender.send(
            user.email,
            "A login email was added to your PingPong account",
            message_to_current,
        )

    return {"status": "ok"}


@v1.delete(
    "/user/{user_id}/email/{email}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def delete_email_from_user(user_id: str, email: str, request: StateRequest):
    user = await models.User.get_by_id(request.state["db"], int(user_id))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    try:
        await models.ExternalLogin.delete_secondary_email(
            request.state["db"], user.id, email=email
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))

    return {"status": "ok"}


@v1.post(
    "/user/merge",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def merge_users(
    old_user_id: PositiveInt, new_user_id: PositiveInt, request: StateRequest
):
    await merge(request.state["db"], request.state["authz"], new_user_id, old_user_id)
    return {"status": "ok"}


@v1.post("/login/magic", response_model=schemas.GenericStatus)
async def login_magic(body: schemas.MagicLoginRequest, request: StateRequest):
    """Provide a magic link to the auth endpoint."""
    # First figure out if this email domain is even allowed to use magic auth.
    # If not, we deny the request and point to another place they can log in.
    # Validate the email address format
    try:
        validate_email(body.email, check_deliverability=False)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid email address.")
    login_config = authn_method_for_email(config.auth.authn_methods, body.email)
    if not login_config:
        raise HTTPException(
            status_code=400, detail="No login method found for email domain"
        )
    if login_config.method == "sso":
        raise HTTPException(
            status_code=403,
            detail=f"/api/v1/login/sso?provider={login_config.provider}&redirect={body.forward}",
        )
    elif login_config.method != "magic_link":
        raise HTTPException(
            status_code=501, detail=f"Login method {login_config.method} not supported"
        )

    # Get the email from the request.
    email = body.email
    # Look up the user by email
    user = await models.User.get_by_email_sso(
        request.state["db"], email, "email", email
    )
    # Throw an error if the user does not exist.
    if not user:
        # In dev we can auto-create the user as a super-admin
        if config.auth.autopromote_on_login:
            if not config.development:
                raise RuntimeError("Cannot autopromote in non-dev mode")
            user = await models.User.get_or_create_by_email(request.state["db"], email)
            user.super_admin = True
            request.state["db"].add(user)
            await request.state["authz"].create_root_user(user.id)
        else:
            raise HTTPException(status_code=401, detail="User does not exist")

    nowfn = get_now_fn(request)
    magic_link = generate_auth_link(
        user.id, expiry=login_config.expiry, nowfn=nowfn, redirect=body.forward
    )

    message = message_template.substitute(
        {
            "title": "Welcome back!",
            "subtitle": "Click the button below to log in to PingPong. No password required. It&#8217;s secure and easy.",
            "type": "login link",
            "cta": "Login to PingPong",
            "underline": "",
            "expires": convert_seconds(login_config.expiry),
            "link": magic_link,
            "email": email,
            "legal_text": "because you requested a login link from PingPong",
        }
    )

    await config.email.sender.send(
        email,
        "Log back in to PingPong",
        message,
    )

    return {"status": "ok"}


@v1.get("/auth/canvas")
async def auth_canvas(request: StateRequest):
    """Canvas OAuth2 callback. For now, this defaults to using the Harvard instance.

    This endpoint is called by Canvas after the user has authenticated.
    We exchange the code for an access token and then redirect to the
    destination URL with the user's session token.
    """
    code = request.query_params.get("code")
    state = request.query_params.get("state")
    error = request.query_params.get("error")

    try:
        canvas_token = decode_canvas_token(state, nowfn=get_now_fn(request))
        user_id = int(canvas_token.user_id)
        class_id = int(canvas_token.class_id)
        lms_tenant = canvas_token.lms_tenant
    except Exception:
        return RedirectResponse(
            config.url("/?error_code=1"),
            status_code=303,
        )

    if error:
        class_id = int(canvas_token.class_id)
        match error:
            case (
                "invalid_request"
                | "unauthorized_client"
                | "unsupported_response_type"
                | "invalid_scope"
            ):
                return RedirectResponse(
                    config.url(f"/group/{class_id}/manage?error_code=1"),
                    status_code=303,
                )
            case "access_denied":
                return RedirectResponse(
                    config.url(f"/group/{class_id}/manage?error_code=2"),
                    status_code=303,
                )
            case "server_error" | "temporarily_unavailable":
                return RedirectResponse(
                    config.url(f"/group/{class_id}/manage?error_code=3"),
                    status_code=303,
                )
            case _:
                return RedirectResponse(
                    config.url(f"/group/{class_id}/manage?error_code=4"),
                    status_code=303,
                )
    try:
        canvas_settings = get_canvas_config(lms_tenant)
    except ValueError:
        canvas_settings = None

    if not code or not canvas_settings or user_id != request.state["session"].user.id:
        return RedirectResponse(
            config.url(f"/group/{class_id}/manage?error_code=4"),
            status_code=303,
        )

    async with LightweightCanvasClient(
        canvas_settings,
        class_id,
        request,
    ) as client:
        return await client.complete_initial_auth(code)


@v1.get("/auth")
async def auth(request: StateRequest):
    """Continue the auth flow based on a JWT in the query params.

    If the token is valid, determine the correct authn method based on the user.
    If the user is allowed to use magic link auth, they'll be authed automatically
    by this endpoint. If they have to go through SSO, they'll be redirected to the
    SSO login endpoint.

    Raises:
        HTTPException(401): If the token is invalid.
        HTTPException(500): If there is an runtime error decoding the token.
        HTTPException(404): If the user ID is not found.
        HTTPException(501): If we don't support the auth method for the user.

    Returns:
        RedirectResponse: Redirect either to the SSO login endpoint or to the destination.
    """
    dest = request.query_params.get("redirect", "/")
    stok = request.query_params.get("token")
    nowfn = get_now_fn(request)
    try:
        auth_token = decode_auth_token(stok, nowfn=nowfn)
    except jwt.exceptions.PyJWTError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except TimeException as e:
        user = await models.User.get_by_id(request.state["db"], int(e.user_id))
        forward = request.query_params.get("redirect", "/")
        if user and user.email:
            try:
                await login_magic(
                    schemas.MagicLoginRequest(email=user.email, forward=forward),
                    request,
                )
            except HTTPException as e:
                # login_magic will throw a 403 if the user needs to use SSO
                # to log in. In that case, we redirect them to the SSO login
                # page.
                if e.status_code == 403:
                    return RedirectResponse(e.detail, status_code=303)
                else:
                    return RedirectResponse(
                        f"/login?expired=true&forward={forward}", status_code=303
                    )
            return RedirectResponse("/login?new_link=true", status_code=303)
        return RedirectResponse(
            f"/login?expired=true&forward={forward}", status_code=303
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

    user = await models.User.get_by_id(request.state["db"], int(auth_token.sub))
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Figure out the appropriate continuation based on the user's authn method.
    # Currently we do find the authn method by checking the email domain against
    # our config, but in the future we might need to store this explicitly by user
    # in the database.
    login_config = authn_method_for_email(config.auth.authn_methods, user.email)

    if login_config.method == "sso":
        sso_path = f"/api/v1/login/sso?provider={login_config.provider}&redirect={dest}"
        return RedirectResponse(
            config.url(sso_path),
            status_code=303,
        )
    elif login_config.method == "magic_link":
        return redirect_with_session(dest, int(auth_token.sub), nowfn=nowfn)
    else:
        raise HTTPException(
            status_code=501, detail=f"Login method {login_config.method} not supported"
        )


@v1.get(
    "/api_keys/default",
    dependencies=[Depends(Authz("admin") | InstitutionAdmin())],
    response_model=schemas.DefaultAPIKeys,
)
async def list_default_api_keys(request: StateRequest):
    default_api_keys = await models.APIKey.get_all_default_keys(request.state["db"])
    return schemas.DefaultAPIKeys(
        default_keys=[
            schemas.DefaultAPIKey(
                id=key.id,
                redacted_key=f"{key.api_key[:8]}{'*' * 10}{key.api_key[-4:]}",
                name=key.name,
                provider=key.provider,
                endpoint=key.endpoint,
            )
            for key in default_api_keys
        ]
    )


@v1.get(
    "/institutions",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.Institutions,
)
async def list_institutions(request: StateRequest, role: str = "can_view"):
    ids = await request.state["authz"].list(
        f"user:{request.state['session'].user.id}", role, "institution"
    )
    inst = await models.Institution.get_all_by_id(request.state["db"], ids)
    return {"institutions": inst}


@v1.post(
    "/institution",
    dependencies=[Depends(Authz("can_create_institution"))],
    response_model=schemas.Institution,
)
async def create_institution(create: schemas.CreateInstitution, request: StateRequest):
    inst = await models.Institution.create(request.state["db"], create)
    await request.state["authz"].grant(
        request.state["authz"].root,
        "parent",
        f"institution:{inst.id}",
    )
    return inst


@v1.get(
    "/admin/institutions",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.Institutions,
)
async def list_institutions_with_admins(request: StateRequest):
    institutions = await models.Institution.get_all(request.state["db"])

    return {"institutions": institutions}


@v1.get(
    "/admin/institutions/{institution_id}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.InstitutionWithAdmins,
)
async def get_institution_with_admins(institution_id: int, request: StateRequest):
    institution = await models.Institution.get_by_id(
        request.state["db"], institution_id
    )
    if not institution:
        raise HTTPException(status_code=404, detail="Institution not found")

    root_admin_ids = await request.state["authz"].list_entities(
        request.state["authz"].root, "admin", "user"
    )

    inst_admin_ids = await _direct_institution_admin_ids(
        request.state["authz"], institution_id
    )
    all_ids = set(root_admin_ids) | set(inst_admin_ids)
    users_by_id: dict[int, models.User] = {}
    if all_ids:
        users = await models.User.get_all_by_id(request.state["db"], list(all_ids))
        users_by_id = {user.id: user for user in users}

    admins = [
        schemas.InstitutionAdmin.model_validate(
            users_by_id[user_id], from_attributes=True
        )
        for user_id in inst_admin_ids
        if user_id in users_by_id
    ]
    root_admins = [
        schemas.InstitutionAdmin.model_validate(
            users_by_id[user_id], from_attributes=True
        )
        for user_id in root_admin_ids
        if user_id in users_by_id
    ]

    inst_data = schemas.Institution.model_validate(
        institution, from_attributes=True
    ).model_dump()
    return schemas.InstitutionWithAdmins(
        **inst_data, admins=admins, root_admins=root_admins
    )


def _institution_default_api_key_field_rules() -> dict[str, dict[str, Any]]:
    return {
        "default_api_key_id": {
            "allowed_providers": {
                schemas.AIProvider.OPENAI.value,
                schemas.AIProvider.AZURE.value,
            },
            "invalid_provider_detail": (
                "Institution default API key must use the OpenAI or Azure provider"
            ),
        },
        "default_lv_narration_tts_api_key_id": {
            "allowed_providers": {schemas.ClassCredentialProvider.ELEVENLABS.value},
            "invalid_provider_detail": (
                "Lecture video narration default API key must use the ElevenLabs provider"
            ),
        },
        "default_lv_manifest_generation_api_key_id": {
            "allowed_providers": {schemas.ClassCredentialProvider.GEMINI.value},
            "invalid_provider_detail": (
                "Lecture video manifest generation default API key must use the Gemini provider"
            ),
        },
    }


@v1.patch(
    "/admin/institutions/{institution_id}/default_api_key",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.Institution,
)
async def set_institution_default_api_key(
    institution_id: int,
    body: schemas.SetInstitutionDefaultAPIKeyRequest,
    request: StateRequest,
):
    institution = await models.Institution.get_by_id(
        request.state["db"], institution_id
    )
    if not institution:
        raise HTTPException(status_code=404, detail="Institution not found")

    update_values: dict[str, int | None] = {}
    field_rules = _institution_default_api_key_field_rules()
    for field_name, value in body.model_dump(exclude_unset=True).items():
        if value is None:
            update_values[field_name] = None
            continue

        api_key = await models.APIKey.get_by_id(request.state["db"], value)
        if not api_key:
            raise HTTPException(status_code=404, detail="API key not found")
        if not api_key.available_as_default:
            raise HTTPException(
                status_code=400, detail="API key is not available as default"
            )
        if api_key.provider not in field_rules[field_name]["allowed_providers"]:
            raise HTTPException(
                status_code=400,
                detail=field_rules[field_name]["invalid_provider_detail"],
            )
        update_values[field_name] = api_key.id

    if update_values:
        stmt = (
            update(models.Institution)
            .where(models.Institution.id == int(institution_id))
            .values(**update_values)
        )
        await request.state["db"].execute(stmt)
    return await models.Institution.get_by_id(request.state["db"], institution_id)


@v1.post(
    "/admin/institutions/{institution_id}/copy",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.Institution,
)
async def copy_institution(
    institution_id: int, body: schemas.CopyInstitution, request: StateRequest
):
    source = await models.Institution.get_by_id(request.state["db"], institution_id)
    if not source:
        raise HTTPException(status_code=404, detail="Institution not found")

    # Gather direct admins (exclude inherited root) from source.
    admin_ids = await _direct_institution_admin_ids(
        request.state["authz"], institution_id
    )

    # Create the new institution.
    new_inst = await models.Institution.create(
        request.state["db"], schemas.CreateInstitution(name=body.name)
    )
    await request.state["db"].execute(
        update(models.Institution)
        .where(models.Institution.id == new_inst.id)
        .values(
            default_api_key_id=source.default_api_key_id,
            default_lv_narration_tts_api_key_id=source.default_lv_narration_tts_api_key_id,
            default_lv_manifest_generation_api_key_id=source.default_lv_manifest_generation_api_key_id,
        )
    )
    await request.state["authz"].grant(
        request.state["authz"].root,
        "parent",
        f"institution:{new_inst.id}",
    )

    # Copy admin grants.
    if admin_ids:
        await request.state["authz"].write_safe(
            grant=[
                (f"user:{uid}", "admin", f"institution:{new_inst.id}")
                for uid in admin_ids
            ]
        )

    return new_inst


@v1.get(
    "/institution/{institution_id}",
    dependencies=[Depends(Authz("can_view", "institution:{institution_id}"))],
    response_model=schemas.Institution,
)
async def get_institution(institution_id: str, request: StateRequest):
    return await models.Institution.get_by_id(request.state["db"], int(institution_id))


@v1.patch(
    "/institution/{institution_id}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.Institution,
)
async def update_institution(
    institution_id: int, data: schemas.UpdateInstitution, request: StateRequest
):
    institution = await models.Institution.update(
        request.state["db"], institution_id, data
    )
    if not institution:
        raise HTTPException(status_code=404, detail="Institution not found")
    return institution


@v1.post(
    "/institution/{institution_id}/admin",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.InstitutionAdminResponse,
)
async def add_institution_admin(
    institution_id: str, data: schemas.AddInstitutionAdminRequest, request: StateRequest
):
    """Add an admin to an institution.

    If a user with the given email does not exist, creates a new user with that email.
    Then grants admin permissions for the specified institution to the user.
    Returns information about whether a user was created and whether admin rights were added.
    """
    inst_id = int(institution_id)
    institution = await models.Institution.get_by_id(request.state["db"], inst_id)
    if not institution:
        raise HTTPException(status_code=404, detail="Institution not found")

    try:
        normalized_email = validate_email(
            data.email, check_deliverability=False
        ).normalized
    except EmailSyntaxError as e:
        raise HTTPException(status_code=400, detail=f"Invalid email: {str(e)}")

    user = await models.User.get_or_create_by_email(
        request.state["db"],
        normalized_email,
        initial_state=schemas.UserState.UNVERIFIED,
    )

    tuples = await request.state["authz"].read_tuples(
        "admin",
        f"institution:{inst_id}",
        user=f"user:{user.id}",
    )
    already_admin = bool(tuples)
    added_admin = False
    if not already_admin:
        await request.state["authz"].write_safe(
            grant=[(f"user:{user.id}", "admin", f"institution:{inst_id}")]
        )
        added_admin = True

    return schemas.InstitutionAdminResponse(
        institution_id=inst_id,
        user_id=user.id,
        email=user.email,
        added_admin=added_admin,
    )


@v1.delete(
    "/institution/{institution_id}/admin/{user_id}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def remove_institution_admin(
    institution_id: int, user_id: int, request: StateRequest
):
    institution = await models.Institution.get_by_id(
        request.state["db"], institution_id
    )
    if not institution:
        raise HTTPException(status_code=404, detail="Institution not found")

    await request.state["authz"].write_safe(
        revoke=[(f"user:{user_id}", "admin", f"institution:{institution_id}")]
    )
    return {"status": "ok"}


@v1.get(
    "/admin/lecture-lessons/access",
    dependencies=[Depends(Authz("admin") | InstitutionAdmin())],
    response_model=schemas.LectureLessonAccessUsers,
)
async def list_lecture_lesson_access_users(request: StateRequest):
    tuples = await request.state["authz"].read_tuples(
        "can_create_lecture_lessons", request.state["authz"].root
    )
    user_ids: set[int] = set()
    for user, _, _ in tuples:
        user_type, _, user_id = user.partition(":")
        if user_type != "user" or not user_id.isdigit():
            continue
        user_ids.add(int(user_id))

    users = await models.User.get_all_by_id(request.state["db"], list(user_ids))
    users.sort(key=lambda user: (user.email or "").casefold())
    return schemas.LectureLessonAccessUsers(
        users=[
            schemas.InstitutionAdmin.model_validate(user, from_attributes=True)
            for user in users
        ]
    )


@v1.post(
    "/admin/lecture-lessons/access",
    dependencies=[Depends(Authz("admin") | InstitutionAdmin())],
    response_model=schemas.LectureLessonAccessResponse,
)
async def add_lecture_lesson_access(
    data: schemas.AddInstitutionAdminRequest, request: StateRequest
):
    try:
        normalized_email = validate_email(
            data.email, check_deliverability=False
        ).normalized
    except EmailSyntaxError as e:
        raise HTTPException(status_code=400, detail=f"Invalid email: {str(e)}")

    user = await models.User.get_or_create_by_email(
        request.state["db"],
        normalized_email,
        initial_state=schemas.UserState.UNVERIFIED,
    )
    relation = (
        f"user:{user.id}",
        "can_create_lecture_lessons",
        request.state["authz"].root,
    )
    already_has_access = bool(
        await request.state["authz"].read_tuples(
            relation[1], relation[2], user=relation[0]
        )
    )
    if not already_has_access:
        await request.state["authz"].write_safe(grant=[relation])

    return schemas.LectureLessonAccessResponse(
        user_id=user.id,
        email=user.email,
        added_access=not already_has_access,
    )


@v1.delete(
    "/admin/lecture-lessons/access/{user_id}",
    dependencies=[Depends(Authz("admin") | InstitutionAdmin())],
    response_model=schemas.GenericStatus,
)
async def remove_lecture_lesson_access(user_id: int, request: StateRequest):
    await request.state["authz"].write_safe(
        revoke=[
            (
                f"user:{user_id}",
                "can_create_lecture_lessons",
                request.state["authz"].root,
            )
        ]
    )
    return {"status": "ok"}


@v1.get(
    "/admin/lti/registrations",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.LTIRegistrations,
)
async def list_lti_registrations(request: StateRequest):
    registrations = await models.LTIRegistration.get_all(request.state["db"])
    return {"registrations": registrations}


def _manual_lti_configuration(
    registration: models.LTIRegistration,
) -> dict[str, Any] | None:
    if registration.registration_method != schemas.LTIRegistrationMethod.MANUAL:
        return None
    try:
        configuration = json.loads(registration.registration_data or "{}")
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(configuration, dict):
        return None

    configuration.pop("deployment_id", None)
    return configuration


def _manual_lti_configuration_url(registration: models.LTIRegistration) -> str | None:
    if _manual_lti_configuration(registration) is None:
        return None
    return config.url(f"/api/v1/lti/registrations/{registration.id}/configuration.json")


@v1.get("/lti/registrations/{registration_id}/configuration.json")
async def get_public_manual_lti_configuration(
    registration_id: int, request: StateRequest
):
    registration = await models.LTIRegistration.get_by_id(
        request.state["db"], registration_id
    )
    if registration is None:
        raise HTTPException(status_code=404, detail="LTI configuration not found")
    configuration = _manual_lti_configuration(registration)
    if configuration is None:
        raise HTTPException(status_code=404, detail="LTI configuration not found")
    return JSONResponse(
        content=configuration,
        headers={"Cache-Control": "no-store"},
    )


@v1.post(
    "/admin/lti/registrations/manual",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.LTIRegistrationDetail,
)
async def create_manual_lti_registration(
    body: schemas.CreateManualLTIRegistration,
    request: StateRequest,
):
    try:
        admin_email = validate_email(
            body.admin_email, check_deliverability=False
        ).normalized
    except EmailSyntaxError as e:
        raise HTTPException(status_code=400, detail=f"Invalid email: {str(e)}")

    if not await models.Institution.all_have_default_api_key(
        request.state["db"], body.institution_ids
    ):
        raise HTTPException(
            status_code=400,
            detail="All selected institutions must have a default API key configured",
        )

    if body.provider_id != NO_SSO_PROVIDER_ID:
        provider = await models.ExternalLoginProvider.get_by_id(
            request.state["db"], body.provider_id
        )
        if provider is None:
            raise HTTPException(status_code=400, detail="Unknown SSO provider")

    sso_field_full_name = (
        None if body.sso_field is None else SSO_FIELD_FULL_NAME[body.sso_field]
    )
    manual_configuration = build_canvas_manual_configuration(
        public_url=config.public_url,
        provider_id=body.provider_id,
        sso_field_full_name=sso_field_full_name,
        show_in_course_navigation=body.show_in_course_navigation,
    )
    openid_configuration = build_canvas_openid_configuration(
        issuer=body.issuer,
        authorization_endpoint=body.auth_login_url,
        token_endpoint=body.auth_token_url,
        jwks_uri=body.key_set_url,
    )

    created_registration = await models.LTIRegistration.create(
        request.state["db"],
        {
            "issuer": body.issuer,
            "client_id": None,
            "auth_login_url": body.auth_login_url,
            "auth_token_url": body.auth_token_url,
            "key_set_url": body.key_set_url,
            "token_algorithm": schemas.LTITokenAlgorithm.RS256,
            "lms_platform": schemas.LMSPlatform.CANVAS,
            "openid_configuration": json.dumps(openid_configuration),
            "registration_data": json.dumps(manual_configuration),
            "admin_name": body.admin_name,
            "admin_email": admin_email,
            "friendly_name": body.name,
            "internal_notes": body.internal_notes,
            "enabled": False,
            "review_status": schemas.LTIRegistrationReviewStatus.PENDING,
        },
        body.institution_ids,
    )
    registration = await models.LTIRegistration.get_by_id(
        request.state["db"], created_registration.id
    )
    if registration is None:
        raise HTTPException(status_code=500, detail="Failed to create LTI registration")
    detail = schemas.LTIRegistrationDetail.model_validate(registration)
    return detail.model_copy(
        update={
            "lti_classes_count": 0,
            "manual_configuration_url": _manual_lti_configuration_url(registration),
        }
    )


@v1.get(
    "/admin/lti/registrations/manual/presets",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.CanvasPlatformPresets,
)
async def get_canvas_platform_presets():
    return {
        "default_preset_id": DEFAULT_CANVAS_PLATFORM_PRESET_ID,
        "presets": CANVAS_PLATFORM_PRESETS,
    }


@v1.get(
    "/admin/lti/registrations/{registration_id}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.LTIRegistrationDetail,
)
async def get_lti_registration(registration_id: int, request: StateRequest):
    registration = await models.LTIRegistration.get_by_id(
        request.state["db"], registration_id
    )
    if not registration:
        raise HTTPException(status_code=404, detail="LTI registration not found")

    detail = schemas.LTIRegistrationDetail.model_validate(registration)
    return detail.model_copy(
        update={
            "lti_classes_count": len(registration.lti_classes or []),
            "manual_configuration_url": _manual_lti_configuration_url(registration),
        }
    )


@v1.get(
    "/admin/lti/registrations/{registration_id}/manual-template",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.ManualLTIRegistrationTemplate,
)
async def get_manual_lti_registration_template(
    registration_id: int, request: StateRequest
):
    registration = await models.LTIRegistration.get_by_id(
        request.state["db"], registration_id
    )
    if registration is None:
        raise HTTPException(status_code=404, detail="LTI registration not found")

    settings = extract_registration_settings(registration.registration_data)
    return schemas.ManualLTIRegistrationTemplate(
        id=registration.id,
        name=(
            registration.friendly_name
            or registration.canvas_account_name
            or registration.issuer
        ),
        admin_name=registration.admin_name or "",
        admin_email=registration.admin_email or "",
        issuer=registration.issuer,
        auth_login_url=registration.auth_login_url,
        auth_token_url=registration.auth_token_url,
        key_set_url=registration.key_set_url,
        provider_id=settings.provider_id,
        sso_field=settings.sso_field,
        institution_ids=[institution.id for institution in registration.institutions],
        show_in_course_navigation=settings.show_in_course_navigation,
    )


@v1.patch(
    "/admin/lti/registrations/{registration_id}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.LTIRegistration,
)
async def update_lti_registration(
    registration_id: int,
    body: schemas.UpdateLTIRegistration,
    request: StateRequest,
):
    data = body.model_dump(exclude_unset=True)
    registration = await models.LTIRegistration.update(
        request.state["db"],
        registration_id,
        data,
        reviewer_id=request.state["session"].user.id,
    )
    if not registration:
        raise HTTPException(status_code=404, detail="LTI registration not found")
    return registration


@v1.patch(
    "/admin/lti/registrations/{registration_id}/status",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.LTIRegistration,
)
async def set_lti_registration_status(
    registration_id: int,
    body: schemas.SetLTIRegistrationStatus,
    request: StateRequest,
):
    # Get current registration to check previous status and get admin email
    current_registration = await models.LTIRegistration.get_by_id(
        request.state["db"], registration_id
    )
    if not current_registration:
        raise HTTPException(status_code=404, detail="LTI registration not found")

    previous_status = current_registration.review_status

    if (
        body.review_status == schemas.LTIRegistrationReviewStatus.APPROVED
        and not current_registration.client_id
    ):
        raise HTTPException(
            status_code=400,
            detail="A Canvas client ID is required before approval",
        )

    data: dict[str, Any] = {"review_status": body.review_status}
    if body.review_status == schemas.LTIRegistrationReviewStatus.APPROVED:
        data["enabled"] = True
    else:
        data["enabled"] = False
    registration = await models.LTIRegistration.update(
        request.state["db"],
        registration_id,
        data,
        reviewer_id=request.state["session"].user.id,
    )

    if not registration:
        raise HTTPException(status_code=404, detail="LTI registration not found")

    # Send email notification if status changed and admin email exists
    if previous_status != body.review_status and registration.admin_email:
        integration_name = (
            registration.friendly_name
            or registration.canvas_account_name
            or "LTI Integration"
        )
        admin_name = registration.admin_name or "Admin"

        try:
            if body.review_status == schemas.LTIRegistrationReviewStatus.APPROVED:
                await send_lti_registration_approved(
                    config.email.sender,
                    admin_email=registration.admin_email,
                    admin_name=admin_name,
                    integration_name=integration_name,
                )
            elif body.review_status == schemas.LTIRegistrationReviewStatus.REJECTED:
                await send_lti_registration_rejected(
                    config.email.sender,
                    admin_email=registration.admin_email,
                    admin_name=admin_name,
                    integration_name=integration_name,
                    review_notes=registration.review_notes,
                )
        except Exception:
            logging.exception(
                f"Failed to send LTI registration status email: {registration.admin_email}"
            )

    return registration


@v1.post(
    "/admin/lti/registrations/{registration_id}/manual/accept",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.LTIRegistration,
)
async def accept_manual_lti_registration(
    registration_id: int,
    body: schemas.AcceptManualLTIRegistration,
    request: StateRequest,
):
    registration = await models.LTIRegistration.get_by_id(
        request.state["db"], registration_id
    )
    if not registration:
        raise HTTPException(status_code=404, detail="LTI registration not found")
    if registration.registration_method != schemas.LTIRegistrationMethod.MANUAL:
        raise HTTPException(
            status_code=400, detail="Only manual registrations can be accepted here"
        )

    client_id = body.client_id
    existing = await models.LTIRegistration.get_by_issuer_and_client_id(
        request.state["db"], registration.issuer, client_id
    )
    if existing is not None and existing.id != registration.id:
        raise HTTPException(
            status_code=409,
            detail="That Canvas client ID is already registered for this issuer",
        )

    updated = await models.LTIRegistration.update(
        request.state["db"],
        registration_id,
        {
            "client_id": client_id,
            "review_status": schemas.LTIRegistrationReviewStatus.APPROVED,
            "enabled": True,
        },
        reviewer_id=request.state["session"].user.id,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="LTI registration not found")
    return updated


@v1.patch(
    "/admin/lti/registrations/{registration_id}/enabled",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.LTIRegistration,
)
async def set_lti_registration_enabled(
    registration_id: int,
    body: schemas.SetLTIRegistrationEnabled,
    request: StateRequest,
):
    # First get the registration to check its status
    registration = await models.LTIRegistration.get_by_id(
        request.state["db"], registration_id
    )
    if not registration:
        raise HTTPException(status_code=404, detail="LTI registration not found")
    # Only allow enabling if registration is approved
    if (
        body.enabled
        and registration.review_status != schemas.LTIRegistrationReviewStatus.APPROVED
    ):
        raise HTTPException(
            status_code=400,
            detail="Cannot enable registration that is not approved",
        )
    registration = await models.LTIRegistration.set_enabled(
        request.state["db"], registration_id, body.enabled
    )
    return registration


@v1.patch(
    "/admin/lti/registrations/{registration_id}/institutions",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.LTIRegistration,
)
async def set_lti_registration_institutions(
    registration_id: int,
    body: schemas.SetLTIRegistrationInstitutions,
    request: StateRequest,
):
    registration = await models.LTIRegistration.set_institutions(
        request.state["db"], registration_id, body.institution_ids
    )
    if not registration:
        raise HTTPException(status_code=404, detail="LTI registration not found")
    return registration


@v1.get(
    "/admin/lti/institutions",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.InstitutionsWithDefaultAPIKey,
)
async def get_institutions_with_default_api_key(request: StateRequest):
    institutions = await models.Institution.get_all_with_default_api_key(
        request.state["db"]
    )
    return {"institutions": institutions}


@v1.get(
    "/admin/lti/client/{client_id}/course/{course_id}",
    dependencies=[Depends(Authz("admin"))],
)
async def get_lti_class_link(
    client_id: str, course_id: str, issuer: str, request: StateRequest
):
    registration = await models.LTIRegistration.get_by_issuer_and_client_id(
        request.state["db"], issuer, client_id
    )
    if registration is None:
        raise HTTPException(status_code=404, detail="Unknown LTI registration")

    if registration.canvas_account_lti_guid:
        class_ = await find_class_by_course_id_search_by_canvas_account_lti_guid(
            request.state["db"],
            registration_id=registration.id,
            canvas_account_lti_guid=registration.canvas_account_lti_guid,
            course_id=course_id,
        )
    else:
        class_ = await find_class_by_course_id(
            request.state["db"],
            registration.id,
            course_id,
        )

    return {"result": class_}


@v1.get(
    "/institution/{institution_id}/classes",
    dependencies=[Depends(Authz("can_view", "institution:{institution_id}"))],
    response_model=schemas.Classes,
)
async def get_institution_classes(institution_id: str, request: StateRequest):
    classes = await models.Class.get_by_institution(
        request.state["db"], int(institution_id)
    )
    return {"classes": classes}


@v1.post(
    "/institution/{institution_id}/class",
    dependencies=[Depends(Authz("can_create_class", "institution:{institution_id}"))],
    response_model=schemas.Class,
)
async def create_class(
    institution_id: str, create: schemas.CreateClass, request: StateRequest
):
    if not create.any_can_publish_assistant:
        create.any_can_share_assistant = False
    new_class = await models.Class.create(
        request.state["db"], int(institution_id), create
    )

    user = await models.User.get_by_id(
        request.state["db"], request.state["session"].user.id
    )

    # Create an entry for the creator as the owner
    ucr = models.UserClassRole(
        user_id=request.state["session"].user.id,
        class_id=new_class.id,
        subscribed_to_summaries=not user.dna_as_create,
    )
    request.state["db"].add(ucr)

    grants = [
        (f"institution:{institution_id}", "parent", f"class:{new_class.id}"),
        (
            f"user:{request.state['session'].user.id}",
            "teacher",
            f"class:{new_class.id}",
        ),
    ]

    if not new_class.private:
        grants.append(
            (
                f"class:{new_class.id}#supervisor",
                "can_manage_threads",
                f"class:{new_class.id}",
            )
        )
        grants.append(
            (
                f"class:{new_class.id}#supervisor",
                "can_manage_assistants",
                f"class:{new_class.id}",
            )
        )

    if new_class.any_can_create_assistant:
        grants.append(
            (
                f"class:{new_class.id}#student",
                "can_create_assistants",
                f"class:{new_class.id}",
            )
        )

    if new_class.any_can_publish_assistant:
        grants.append(
            (
                f"class:{new_class.id}#student",
                "can_publish_assistants",
                f"class:{new_class.id}",
            )
        )

        if new_class.any_can_share_assistant:
            grants.append(
                (
                    f"class:{new_class.id}#student",
                    "can_share_assistants",
                    f"class:{new_class.id}",
                )
            )

    if new_class.any_can_publish_thread:
        grants.append(
            (
                f"class:{new_class.id}#student",
                "can_publish_threads",
                f"class:{new_class.id}",
            )
        )

    if new_class.any_can_upload_class_file:
        grants.append(
            (
                f"class:{new_class.id}#student",
                "can_upload_class_files",
                f"class:{new_class.id}",
            )
        )

    await request.state["authz"].write(grant=grants)

    return new_class


@v1.get(
    "/stats",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.StatisticsResponse,
)
async def get_stats(request: StateRequest):
    statistics = await get_statistics(request.state["db"])
    return schemas.StatisticsResponse(statistics=statistics)


@v1.get(
    "/stats/models",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.ModelStatisticsResponse,
)
async def get_models_stats(request: StateRequest):
    counts = await models.Assistant.get_count_by_model(request.state["db"])
    stats = [{"model": k, "assistant_count": v} for (k, v) in counts]
    return schemas.ModelStatisticsResponse(statistics=stats)


@v1.get(
    "/stats/runs",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.RunDailyAssistantMessageStatsResponse,
)
async def get_runs_multi_assistant_stats(
    request: StateRequest,
    days: int = 14,
    group_by: Literal["model", "assistant"] = "model",
    top_n: int = 10,
    summary_only: bool = False,
    sort_priority: Literal["count", "percentage"] = "percentage",
):
    statistics, summary = await get_runs_with_multiple_assistant_messages_stats(
        request.state["db"],
        days=days,
        group_by=group_by,
        limit=top_n,
        summary_only=summary_only,
        sort_priority=sort_priority,
    )
    return schemas.RunDailyAssistantMessageStatsResponse(
        statistics=statistics, summary=summary
    )


@v1.get(
    "/stats/institutions/{institution_id}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.StatisticsResponse,
)
async def get_stats_by_institution(institution_id: int, request: StateRequest):
    statistics = await get_institution_statistics(request.state["db"], institution_id)
    return schemas.StatisticsResponse(statistics=statistics)


@v1.get(
    "/stats/institutions/{institution_id}/threads",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.InstitutionClassThreadCountsResponse,
)
async def get_thread_counts_for_institution(institution_id: int, request: StateRequest):
    thread_counts = await get_thread_counts_by_class(
        request.state["db"], institution_id
    )
    return schemas.InstitutionClassThreadCountsResponse(
        institution_id=institution_id, classes=thread_counts
    )


@v1.get(
    "/stats/models/{model_name}/assistants",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.AssistantModelInfoResponse,
)
async def get_model_assistants(model_name: str, request: StateRequest):
    assistants = await models.Assistant.get_by_model_with_stats(
        request.state["db"], model_name
    )
    stats = [
        {
            "assistant_id": a.id,
            "assistant_name": a.name,
            "class_id": a.class_id,
            "class_name": a.class_name,
            "last_edited": a.updated or a.created,
            "last_user_activity": a.last_activity,
        }
        for a in assistants
    ]
    return schemas.AssistantModelInfoResponse(assistants=stats, model=model_name)


@v1.get(
    "/classes",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.Classes,
)
async def get_my_classes(request: StateRequest):
    ids = await request.state["authz"].list(
        f"user:{request.state['session'].user.id}",
        "can_view",
        "class",
    )
    classes = await models.Class.get_all_by_id(request.state["db"], ids)
    return {"classes": classes}


@v1.get(
    "/class/{class_id}",
    dependencies=[Depends(Authz("can_view", "class:{class_id}"))],
    response_model=schemas.Class,
)
async def get_class(class_id: str, request: StateRequest):
    class_ = await models.Class.get_by_id(request.state["db"], int(class_id))
    class_.download_link_expiration = convert_seconds(
        config.artifact_store.download_link_expiration
    )
    class_.ai_provider = (
        class_.api_key_obj.provider
        if class_.api_key_obj
        else ("openai" if class_.api_key else None)
    )
    return class_


@v1.get(
    "/class/{class_id}/upload_info",
    dependencies=[Depends(Authz("can_view", "class:{class_id}"))],
    response_model=schemas.FileUploadSupport,
)
async def get_class_upload_info(class_id: str, request: StateRequest):
    return {
        "types": FILE_TYPES,
        "allow_private": True,
        "private_file_max_size": config.upload.private_file_max_size,
        "class_file_max_size": config.upload.class_file_max_size,
        "assistant_avatar_max_size": config.upload.assistant_avatar_max_size,
    }


@v1.put(
    "/class/{class_id}",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.Class,
)
async def update_class(
    class_id: str, update: schemas.UpdateClass, request: StateRequest
):
    try:
        if (
            update.any_can_publish_assistant is not None
            and not update.any_can_publish_assistant
        ):
            update.any_can_share_assistant = False
        if "archived" in update.model_fields_set and update.archived is not None:
            update.archived = get_now_fn(request)()
        cls = await models.Class.update(request.state["db"], int(class_id), update)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    grants = []
    revokes = []
    can_create_asst = (
        f"class:{class_id}#student",
        "can_create_assistants",
        f"class:{class_id}",
    )
    can_pub_asst = (
        f"class:{class_id}#student",
        "can_publish_assistants",
        f"class:{class_id}",
    )
    can_share_asst = (
        f"class:{class_id}#student",
        "can_share_assistants",
        f"class:{class_id}",
    )
    can_pub_thread = (
        f"class:{class_id}#student",
        "can_publish_threads",
        f"class:{class_id}",
    )
    can_upload_class_file = (
        f"class:{class_id}#student",
        "can_upload_class_files",
        f"class:{class_id}",
    )
    supervisor_as_can_manage_threads = (
        f"class:{class_id}#supervisor",
        "can_manage_threads",
        f"class:{class_id}",
    )
    supervisor_as_can_manage_assistants = (
        f"class:{class_id}#supervisor",
        "can_manage_assistants",
        f"class:{class_id}",
    )

    if cls.any_can_create_assistant:
        grants.append(can_create_asst)
    else:
        revokes.append(can_create_asst)

    if cls.any_can_share_assistant and not cls.any_can_publish_assistant:
        grants.append(can_share_asst)
    else:
        revokes.append(can_share_asst)

    if cls.any_can_publish_assistant:
        grants.append(can_pub_asst)
    else:
        revokes.append(can_pub_asst)
        revokes.append(can_share_asst)

    if cls.any_can_publish_thread:
        grants.append(can_pub_thread)
    else:
        revokes.append(can_pub_thread)

    if cls.any_can_upload_class_file:
        grants.append(can_upload_class_file)
    else:
        revokes.append(can_upload_class_file)

    if cls.private:
        revokes.append(supervisor_as_can_manage_threads)
        revokes.append(supervisor_as_can_manage_assistants)
    else:
        grants.append(supervisor_as_can_manage_threads)
        grants.append(supervisor_as_can_manage_assistants)

    await request.state["authz"].write_safe(grant=grants, revoke=revokes)

    return cls


@v1.post(
    "/class/{class_id}/transfer",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.Class,
)
async def transfer_class(
    class_id: str, transfer: schemas.TransferClassRequest, request: StateRequest
):
    class_ = await models.Class.get_by_id(request.state["db"], int(class_id))
    if not class_:
        raise HTTPException(status_code=404, detail="Class not found")

    if transfer.institution_id == class_.institution_id:
        return class_

    target_institution = await models.Institution.get_by_id(
        request.state["db"], transfer.institution_id
    )
    if not target_institution:
        raise HTTPException(status_code=404, detail="Institution not found")

    if class_.institution_id is None:
        raise HTTPException(
            status_code=400, detail="This group is not linked to an institution."
        )

    checks: list[tuple[int, str]] = [
        (
            class_.institution_id,
            "You do not have permission to create a class in the current institution.",
        ),
        (
            transfer.institution_id,
            "You do not have permission to create a class in the target institution.",
        ),
    ]
    for inst_id, error_detail in checks:
        can_create = await request.state["authz"].test(
            request.state["auth_user"],
            "can_create_class",
            f"institution:{inst_id}",
        )
        if not can_create:
            raise HTTPException(status_code=403, detail=error_detail)

    updated_class, previous_institution_id = await models.Class.transfer_institution(
        request.state["db"], int(class_id), transfer.institution_id
    )

    grants = [
        (
            f"institution:{transfer.institution_id}",
            "parent",
            f"class:{class_id}",
        )
    ]
    revokes = []
    if previous_institution_id is not None:
        revokes.append(
            (
                f"institution:{previous_institution_id}",
                "parent",
                f"class:{class_id}",
            )
        )

    await request.state["authz"].write_safe(grant=grants, revoke=revokes)

    return updated_class


@v1.delete(
    "/class/{class_id}",
    dependencies=[Depends(Authz("can_delete", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def delete_class(class_id: str, request: StateRequest):
    class_ = await models.Class.get_by_id(request.state["db"], int(class_id))
    if not class_:
        raise HTTPException(status_code=404, detail="Group not found")

    if class_.api_key or class_.api_key_id:
        openai_client = await get_openai_client_for_class(request)
        # Delete all threads
        async for thread in models.Thread.get_ids_by_class_id(
            request.state["db"], class_.id
        ):
            await delete_thread(
                class_id,
                str(thread.id),
                request,
                openai_client=openai_client,
                thread=await get_bound_voice_thread(request, class_id, str(thread.id)),
            )

        # Delete all class assistants
        async for assistant_id in models.Assistant.async_get_by_class_id(
            request.state["db"], class_.id
        ):
            await delete_assistant(
                class_id,
                str(assistant_id),
                request,
                openai_client=openai_client,
                asst=await get_bound_assistant(request, class_id, str(assistant_id)),
            )

        # Double check that we deleted all vector stores
        async for vector_store_id in models.VectorStore.get_id_by_class_id(
            request.state["db"], class_.id
        ):
            await delete_vector_store(
                request.state["db"], openai_client, vector_store_id
            )

    async for lecture_video_id in models.LectureVideo.get_ids_by_class_id(
        request.state["db"], class_.id
    ):
        await lecture_video_service.delete_lecture_video(
            request.state["db"], lecture_video_id, authz=request.state["authz"]
        )

    # All private and class files associated with the class_id
    # are deleted by the database cascade
    if class_.lms_status and class_.lms_status not in {
        schemas.LMSStatus.DISMISSED,
        schemas.LMSStatus.NONE,
    }:
        await remove_canvas_connection(request.state["db"], class_.id, request=request)

    stmt = delete(models.UserClassRole).where(
        models.UserClassRole.class_id == class_.id
    )
    await request.state["db"].execute(stmt)

    await class_.delete(request.state["db"])
    return {"status": "ok"}


@v1.get(
    "/class/{class_id}/lti/classes",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.LTIClasses,
)
async def get_lti_canvas_classes(class_id: str, request: StateRequest):
    lti_classes = await models.LTIClass.get_by_class_id(
        request.state["db"], int(class_id)
    )

    lti_classes_results: list[schemas.LTIClass] = []

    for lti_class in lti_classes:
        lti_class_from_schema = schemas.LTIClass.model_validate(lti_class)
        lti_class_from_schema.client_id = lti_class.registration.client_id
        lti_class_from_schema.canvas_account_name = (
            lti_class.registration.canvas_account_name
        )
        lti_classes_results.append(lti_class_from_schema)

    return {"classes": lti_classes_results}


@v1.post(
    "/class/{class_id}/lti/classes/{lti_class_id}/sync",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def sync_lti_class_roster(
    class_id: str, lti_class_id: str, request: StateRequest, tasks: BackgroundTasks
):
    class_id_int = int(class_id)
    lti_class = await models.LTIClass.get_by_id(request.state["db"], int(lti_class_id))
    if not lti_class:
        raise HTTPException(status_code=404, detail="LTI class not found")
    if lti_class.class_id != class_id_int:
        raise HTTPException(
            status_code=400, detail="LTI class does not belong to the specified class"
        )

    async with ManualCourseBridgeClient(
        lti_class_id=lti_class.id, request=request, tasks=tasks
    ) as client:
        try:
            await client.sync_roster()
        except CourseBridgeWarning as e:
            raise HTTPException(
                status_code=400,
                detail=e.detail
                or "A roster sync through CourseBridge was recently completed.",
            ) from e
        except CourseBridgeException as e:
            raise HTTPException(
                status_code=500,
                detail=e.detail
                or "Syncing your roster through CourseBridge failed. Please try again later.",
            ) from e
        except Exception as e:
            logger.exception("sync_lti_class_roster: Exception occurred")
            raise HTTPException(
                status_code=500,
                detail="We faced an internal error while syncing with CourseBridge.",
            ) from e

    return {"status": "ok"}


@v1.delete(
    "/class/{class_id}/lti/classes/{lti_class_id}",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def delete_lti_class(
    class_id: str, lti_class_id: str, request: StateRequest, keep_users: bool = True
):
    class_id_int = int(class_id)
    lti_class = await models.LTIClass.get_by_id(request.state["db"], int(lti_class_id))
    if not lti_class:
        raise HTTPException(status_code=404, detail="LTI class not found")

    if lti_class.class_id != class_id_int:
        raise HTTPException(
            status_code=400, detail="LTI class does not belong to the specified class"
        )

    user_ids = await models.LTIClass.remove_lti_sync(
        request.state["db"],
        lti_class.id,
        class_id_int,
        schemas.LMSType.from_lti_platform(lti_class.lti_platform),
        keep_users=keep_users,
    )

    if user_ids:
        await delete_canvas_permissions(
            request.state["authz"], user_ids, str(class_id_int)
        )

    await models.LTIClass.delete(request.state["db"], lti_class.id)
    logger.info(
        f"Canvas LTI class {lti_class.id} unlinked from PingPong group {class_id_int} by user {request.state['session'].user.id}."
    )
    return {"status": "ok"}


@v1.get(
    "/class/{class_id}/lms/canvas/{tenant}/link",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.CanvasRedirect,
)
async def get_canvas_link(class_id: str, tenant: str, request: StateRequest):
    canvas_settings = get_canvas_config(tenant)
    async with LightweightCanvasClient(
        canvas_settings,
        int(class_id),
        request,
    ) as client:
        return {"url": client.get_oauth_link()}


@v1.post(
    "/class/{class_id}/lms/canvas/sync/dismiss",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def dismiss_canvas_sync(class_id: str, request: StateRequest):
    await models.Class.dismiss_lms_sync(request.state["db"], int(class_id))
    return {"status": "ok"}


@v1.post(
    "/class/{class_id}/lms/canvas/sync/enable",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def enable_canvas_sync(class_id: str, request: StateRequest):
    await models.Class.enable_lms_sync(request.state["db"], int(class_id))
    return {"status": "ok"}


@v1.get(
    "/class/{class_id}/lms/{lms_type}",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.LMSInstances,
)
async def get_available_lms_instances(
    class_id: str, lms_type: str, request: StateRequest
):
    return {
        "instances": [
            tenant for tenant in config.lms.lms_instances if tenant.type == lms_type
        ]
    }


@v1.get(
    "/class/{class_id}/lms/canvas/{tenant}/classes",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.LMSClasses,
)
async def get_canvas_classes(class_id: str, tenant: str, request: StateRequest):
    canvas_settings = get_canvas_config(tenant)
    async with LightweightCanvasClient(
        canvas_settings,
        int(class_id),
        request,
    ) as client:
        try:
            courses = await client.get_courses()
            return {"classes": courses}
        except ClientResponseError as e:
            # If we get a 4xx error, mark the class as having a sync error before raising the error.
            # This will prompt the user to re-connect to Canvas before we sync again.
            # Otherwise, just display an error message.
            if e.code == 401:
                await models.Class.mark_lms_sync_error(
                    request.state["db"], int(class_id)
                )
            logger.exception("get_canvas_classes: ClientResponseError occurred")
            raise HTTPException(
                status_code=e.code, detail="Canvas returned an error: " + e.message
            ) from e
        except CanvasInvalidTokenException:
            await models.Class.mark_lms_sync_error(request.state["db"], int(class_id))
            logger.exception("get_canvas_classes: CanvasInvalidTokenException occurred")
            raise HTTPException(
                status_code=401,
                detail="Your Canvas token is invalid. Please reconnect to Canvas. If the problem persists, please contact us.",
            )
        except CanvasException as e:
            logger.exception("get_canvas_classes: CanvasException occurred")
            raise HTTPException(
                status_code=e.code or 500,
                detail=e.detail
                or "We faced an error while getting your Canvas classes.",
            ) from e
        except CanvasWarning as e:
            logger.warning("get_canvas_classes: CanvasWarning occurred: %s", e.detail)
            raise HTTPException(
                status_code=e.code or 500,
                detail=e.detail
                or "We faced an error while getting your Canvas classes.",
            ) from e
        except Exception as e:
            logger.exception("get_canvas_classes: Exception occurred")
            raise HTTPException(
                status_code=500,
                detail="We faced an internal error while getting your Canvas classes.",
            ) from e


@v1.post(
    "/class/{class_id}/lms/canvas/{tenant}/classes/{canvas_class_id}/verify",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def verify_canvas_class_permissions(
    class_id: str, tenant: str, canvas_class_id: int, request: StateRequest
):
    canvas_settings = get_canvas_config(tenant)
    async with LightweightCanvasClient(
        canvas_settings,
        int(class_id),
        request,
    ) as client:
        try:
            await client.verify_access(canvas_class_id)
            return {"status": "ok"}
        except CanvasException as e:
            logger.exception(
                "verify_canvas_class_permissions: CanvasException occurred"
            )
            raise HTTPException(
                status_code=e.code or 500,
                detail=e.detail
                or "We faced an error while verifying your access to this Canvas class.",
            )
        except CanvasAccessException as e:
            logger.warning(
                "verify_canvas_class_permissions: CanvasAccessException occurred: %s",
                e.detail,
            )
            raise HTTPException(
                status_code=e.code or 403,
                detail=e.detail
                or "We faced an error while getting your Canvas classes.",
            ) from e
        except CanvasWarning as e:
            logger.warning(
                "verify_canvas_class_permissions: CanvasWarning occurred: %s", e.detail
            )
            raise HTTPException(
                status_code=e.code or 500,
                detail=e.detail
                or "We faced an error while verifying your access to this Canvas class.",
            ) from e
        except ClientResponseError as e:
            # If we get a 401 error, mark the class as having a sync error.
            # Otherwise, just display an error message.
            if e.code == 401:
                await models.Class.mark_lms_sync_error(
                    request.state["db"], int(class_id)
                )
            logger.exception(
                "verify_canvas_class_permissions: ClientResponseError occurred"
            )
            raise HTTPException(
                status_code=e.code, detail="Canvas returned an error: " + e.message
            )
        except CanvasInvalidTokenException:
            await models.Class.mark_lms_sync_error(request.state["db"], int(class_id))
            logger.exception(
                "verify_canvas_class_permissions: CanvasInvalidTokenException occurred"
            )
            raise HTTPException(
                status_code=401,
                detail="Your Canvas token is invalid. Please reconnect to Canvas. If the problem persists, please contact us.",
            )
        except Exception:
            logger.exception("verify_canvas_class_permissions: Exception occurred")
            raise HTTPException(
                status_code=500,
                detail="We faced an internal error while verifying your access to this Canvas class.",
            )


@v1.post(
    "/class/{class_id}/lms/canvas/{tenant}/classes/{canvas_class_id}",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def update_canvas_class(
    class_id: str, tenant: str, canvas_class_id: int, request: StateRequest
):
    canvas_settings = get_canvas_config(tenant)
    async with LightweightCanvasClient(
        canvas_settings,
        int(class_id),
        request,
    ) as client:
        try:
            await client.set_canvas_class(canvas_class_id)
            return {"status": "ok"}
        except CanvasException as e:
            logger.exception("update_canvas_class: CanvasException occurred")
            raise HTTPException(
                status_code=e.code or 500,
                detail=e.detail or "We faced an error while setting your Canvas class.",
            )
        except CanvasAccessException as e:
            logger.warning(
                "update_canvas_class: CanvasAccessException occurred: %s", e.detail
            )
            raise HTTPException(
                status_code=e.code or 403,
                detail=e.detail
                or "We faced an error while getting your Canvas classes.",
            ) from e
        except CanvasWarning as e:
            logger.warning("update_canvas_class: CanvasWarning occurred: %s", e.detail)
            raise HTTPException(
                status_code=e.code or 500,
                detail=e.detail or "We faced an error while setting your Canvas class.",
            ) from e
        except ClientResponseError as e:
            # If we get a 401 error, mark the class as having a sync error.
            # Otherwise, just display an error message.
            if e.code == 401:
                await models.Class.mark_lms_sync_error(
                    request.state["db"], int(class_id)
                )
            logger.exception("update_canvas_class: ClientResponseError occurred")
            raise HTTPException(
                status_code=e.code, detail="Canvas returned an error: " + e.message
            )
        except CanvasInvalidTokenException:
            await models.Class.mark_lms_sync_error(request.state["db"], int(class_id))
            logger.exception("sync_canvas_class: CanvasInvalidTokenException occurred")
            raise HTTPException(
                status_code=401,
                detail="Your Canvas token is invalid. Please reconnect to Canvas. If the problem persists, please contact us.",
            )
        except Exception:
            logger.exception("update_canvas_class: Exception occurred")
            raise HTTPException(
                status_code=500,
                detail="We faced an internal error while setting your Canvas class.",
            )


@v1.post(
    "/class/{class_id}/lms/canvas/{tenant}/sync",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def sync_canvas_class(
    class_id: str, tenant: str, request: StateRequest, tasks: BackgroundTasks
):
    class_ = await models.Class.get_by_id(request.state["db"], int(class_id))
    if not class_ or not class_.lms_user_id:
        raise HTTPException(status_code=404, detail="Canvas class not linked")
    canvas_settings = get_canvas_config(tenant)
    async with ManualCanvasClient(
        canvas_settings,
        int(class_id),
        class_.lms_user_id,
        request,
        tasks,
    ) as client:
        try:
            await client.sync_roster()
            return {"status": "ok"}
        except ClientResponseError as e:
            # If we get a 401 error, mark the class as having a sync error.
            # Otherwise, just display an error message.
            if e.code == 401:
                await models.Class.mark_lms_sync_error(
                    request.state["db"], int(class_id)
                )
            logger.exception("sync_canvas_class: ClientResponseError occurred")
            raise HTTPException(
                status_code=e.code, detail="Canvas returned an error: " + e.message
            )
        except (CanvasException, AddUserException) as e:
            if e.code == 403:
                await models.Class.mark_lms_sync_error(
                    request.state["db"], int(class_id)
                )
            logger.exception(
                "sync_canvas_class: CanvasException or AddUserException occurred"
            )
            raise HTTPException(
                status_code=e.code or 500,
                detail=e.detail or "We faced an error while syncing with Canvas.",
            )
        except CanvasWarning as e:
            logger.warning("sync_canvas_class: CanvasWarning occurred: %s", e.detail)
            raise HTTPException(
                status_code=e.code or 500,
                detail=e.detail or "We faced an error while syncing with Canvas.",
            )
        except CanvasInvalidTokenException:
            await models.Class.mark_lms_sync_error(request.state["db"], int(class_id))
            logger.exception("sync_canvas_class: CanvasInvalidTokenException occurred")
            raise HTTPException(
                status_code=401,
                detail="Your Canvas token is invalid. Please reconnect to Canvas. If the problem persists, please contact us.",
            )
        except Exception:
            logger.exception("sync_canvas_class: Exception occurred")
            raise HTTPException(
                status_code=500,
                detail="We faced an internal error while syncing with Canvas.",
            )


@v1.delete(
    "/class/{class_id}/lms/canvas/{tenant}/sync",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def unlink_canvas_class(
    class_id: str, tenant: str, request: StateRequest, keep_users: bool = True
):
    canvas_settings = get_canvas_config(tenant)
    userIds = await models.Class.remove_lms_sync(
        request.state["db"],
        int(class_id),
        canvas_settings.tenant,
        schemas.LMSType(canvas_settings.type),
        keep_users=keep_users,
    )
    await delete_canvas_permissions(request.state["authz"], userIds, class_id)
    logger.info(
        "Canvas class unlinked from PingPong class %s by user %s.",
        sanitize_for_log(class_id),
        sanitize_for_log(request.state["session"].user.id),
    )
    return {"status": "ok"}


@v1.delete(
    "/class/{class_id}/lms/canvas/{tenant}/account",
    dependencies=[Depends(Authz("can_edit_info", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def remove_canvas_connection(
    class_id: str,
    tenant: str,
    request: StateRequest,
    keep_users: bool = True,
):
    canvas_settings = get_canvas_config(tenant)
    async with LightweightCanvasClient(
        canvas_settings, int(class_id), request
    ) as client:
        try:
            await client.log_out()
        except ClientResponseError as e:
            logger.exception("delete_canvas_permissions: ClientResponseError occurred")
            raise HTTPException(
                status_code=e.code,
                detail="Canvas returned an error when removing your account: "
                + e.message,
            )
        except CanvasInvalidTokenException:
            logger.warning(
                "delete_canvas_permissions: CanvasInvalidTokenException occurred",
                exc_info=True,
            )
        except CanvasException as e:
            logger.exception("delete_canvas_permissions: CanvasException occurred")
            raise HTTPException(
                status_code=e.code or 500,
                detail="We faced an error while removing your account: " + e.detail,
            )
        except Exception:
            logger.exception("delete_canvas_permissions: Exception occurred")
            raise HTTPException(
                status_code=500,
                detail="We faced an internal error while removing your account.",
            )

        try:
            userIds = await models.Class.remove_lms_sync(
                request.state["db"],
                int(class_id),
                canvas_settings.tenant,
                schemas.LMSType(canvas_settings.type),
                kill_connection=True,
                keep_users=keep_users,
            )
            await delete_canvas_permissions(request.state["authz"], userIds, class_id)
            logger.info(
                "Canvas account removed from PingPong class %s by user %s.",
                sanitize_for_log(class_id),
                sanitize_for_log(request.state["session"].user.id),
            )
        except Exception:
            logger.exception("remove_canvas_connection: Exception occurred")
            raise HTTPException(
                status_code=500,
                detail="We faced an internal error while removing your account.",
            )

    return {"status": "ok"}


@v1.post(
    "/class/{class_id}/summarize",
    dependencies=[Depends(Authz("can_receive_summaries", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def request_class_summary(
    class_id: str,
    request: StateRequest,
    tasks: BackgroundTasks,
    openai_client: OpenAIClient,
    opts: schemas.ActivitySummaryOpts,
):
    class_ = await models.Class.get_by_id(request.state["db"], int(class_id))
    if not class_:
        raise HTTPException(status_code=404, detail="Group not found")
    if class_.private:
        raise HTTPException(
            status_code=403,
            detail="Cannot create assistant summaries for a private class",
        )
    user = await models.User.get_by_id(
        request.state["db"], request.state["session"].user.id
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    # Calculate date X days ago
    after = utcnow() - timedelta(days=opts.days or 7)

    tasks.add_task(
        safe_task,
        send_class_summary_to_user_task,
        openai_client,
        int(class_id),
        user.id,
        after,
        summarize_even_if_no_threads=True,
    )
    return {"status": "ok"}


@v1.get(
    "/class/{class_id}/summarize/subscription",
    dependencies=[Depends(Authz("can_receive_summaries", "class:{class_id}"))],
    response_model=schemas.SummarySubscriptionResult,
)
async def get_class_summary_subscription(class_id: str, request: StateRequest):
    subscribed = await models.UserClassRole.is_subscribed_to_summaries(
        request.state["db"], request.state["session"].user.id, int(class_id)
    )
    return {"subscribed": subscribed}


@v1.post(
    "/class/{class_id}/summarize/subscription",
    dependencies=[Depends(Authz("can_receive_summaries", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def subscribe_to_class_summary(class_id: str, request: StateRequest):
    class_ = await models.Class.get_by_id(request.state["db"], int(class_id))
    if not class_:
        raise HTTPException(status_code=404, detail="Group not found")
    if class_.private:
        raise HTTPException(
            status_code=403,
            detail="Cannot subscribe to Activity Summaries for a private group.",
        )
    if not class_.api_key_id and not class_.api_key:
        raise HTTPException(
            status_code=403,
            detail="Cannot subscribe to Activity Summaries for a group with no billing information.",
        )
    await models.UserClassRole.subscribe_to_summaries(
        request.state["db"], request.state["session"].user.id, int(class_id)
    )
    return {"status": "ok"}


@v1.delete(
    "/class/{class_id}/summarize/subscription",
    dependencies=[Depends(Authz("can_receive_summaries", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def unsubscribe_from_class_summary(class_id: str, request: StateRequest):
    class_ = await models.Class.get_by_id(request.state["db"], int(class_id))
    if not class_:
        raise HTTPException(status_code=404, detail="Group not found")
    if class_.private:
        raise HTTPException(
            status_code=403,
            detail="Cannot subscribe to Activity Summaries for a private group.",
        )
    if not class_.api_key_id and not class_.api_key:
        raise HTTPException(
            status_code=403,
            detail="Cannot subscribe to Activity Summaries for a group with no billing information.",
        )
    await models.UserClassRole.unsubscribe_from_summaries(
        request.state["db"], request.state["session"].user.id, int(class_id)
    )
    return {"status": "ok"}


@v1.get(
    "/class/{class_id}/supervisors",
    dependencies=[Depends(Authz("can_view", "class:{class_id}"))],
    response_model=schemas.ClassSupervisors,
)
async def list_class_supervisors(class_id: str, request: StateRequest):
    supervisor_ids = await request.state["authz"].list_entities(
        f"class:{class_id}",
        "supervisor",
        "user",
    )
    supervisors = await models.User.get_all_by_id_if_in_class(
        request.state["db"], supervisor_ids, int(class_id)
    )
    supervisors_users = []
    for supervisor in supervisors:
        supervisors_users.append(
            schemas.SupervisorUser(
                name=(
                    supervisor.display_name
                    if supervisor.display_name
                    else " ".join(
                        filter(None, [supervisor.first_name, supervisor.last_name])
                    )
                    or None
                ),
                email=supervisor.email,
            )
        )
    return {"users": supervisors_users}


@v1.get(
    "/class/{class_id}/users",
    dependencies=[Depends(Authz("can_view_users", "class:{class_id}"))],
    response_model=schemas.ClassUsers,
)
async def list_class_users(
    class_id: str,
    request: StateRequest,
    limit: int = 20,
    offset: int = 0,
    search: str = "",
):
    if offset < 0:
        raise HTTPException(status_code=400, detail="Offset must be non-negative")
    if limit < 1:
        raise HTTPException(status_code=400, detail="Limit must be positive")
    # Get hard-coded relations from DB. Everyone with an explicit role in the class.
    # NOTE: this is *not* necessarily everyone who has permission to view the class;
    # it's usually a subset, due to inherited permissions from parent objects.
    # To get the full list of everyone with access, we need to use the `/audit` endpoint.
    users = list[models.UserClassRole]()

    batch = list[Relation]()
    async for u in models.Class.get_members(
        request.state["db"], int(class_id), limit=limit, offset=offset, search=search
    ):
        users.append(u)
        for role in ["admin", "teacher", "student"]:
            batch.append((f"user:{u.user_id}", role, f"class:{class_id}"))

    total, results = await asyncio.gather(
        models.Class.get_member_count(
            request.state["db"], int(class_id), search=search
        ),
        request.state["authz"].check(batch),
    )

    class_users = list[schemas.ClassUser]()
    for i, u in enumerate(users):
        class_users.append(
            schemas.ClassUser(
                id=u.user_id,
                first_name=u.user.first_name,
                last_name=u.user.last_name,
                display_name=u.user.display_name,
                email=u.user.email,
                state=u.user.state,
                roles=schemas.ClassUserRoles(
                    admin=results[i * 3],
                    teacher=results[i * 3 + 1],
                    student=results[i * 3 + 2],
                ),
                explanation=[[]],
                lms_tenant=u.lms_tenant or None,
                lms_type=u.lms_type or None,
            )
        )

    return {"users": class_users, "limit": limit, "offset": offset, "total": total}


@v1.post(
    "/class/{class_id}/user/validate",
    dependencies=[Depends(Authz("can_manage_users", "class:{class_id}"))],
    response_model=schemas.EmailValidationResults,
)
async def validate_user_emails(
    class_id: str, data: schemas.EmailValidationRequest, request: StateRequest
):
    return await validate_email_addresses(request.state["db"], data.emails)


@v1.post(
    "/class/{class_id}/user/revalidate",
    dependencies=[Depends(Authz("can_manage_users", "class:{class_id}"))],
    response_model=schemas.EmailValidationResults,
)
async def revalidate_user_emails(
    class_id: str, data: schemas.EmailValidationResults, request: StateRequest
):
    return await revalidate_email_addresses(request.state["db"], data.results)


@v1.post(
    "/class/{class_id}/user",
    dependencies=[Depends(Authz("can_manage_users", "class:{class_id}"))],
    response_model=schemas.CreateUserResults,
)
async def add_users_to_class(
    class_id: str,
    new_ucr: schemas.CreateUserClassRoles,
    request: StateRequest,
    tasks: BackgroundTasks,
):
    try:
        return await AddNewUsersManual(
            class_id, new_ucr, request, tasks
        ).add_new_users()
    except AddUserException as e:
        logger.exception("add_users_to_class: AddUserException occurred")
        raise HTTPException(
            status_code=e.code or 500,
            detail=e.detail or "We faced an error while adding users.",
        )


@v1.put(
    "/class/{class_id}/user/{user_id}/role",
    dependencies=[Depends(Authz("can_manage_users", "class:{class_id}"))],
    response_model=schemas.UserClassRole,
)
async def update_user_class_role(
    class_id: str,
    user_id: str,
    update: schemas.UpdateUserClassRole,
    request: StateRequest,
):
    cid = int(class_id)
    uid = int(user_id)

    try:
        await check_permissions(request, uid, cid)
    except CheckUserPermissionException as e:
        logger.exception(
            "update_user_class_role: CheckUserPermissionException occurred"
        )
        raise HTTPException(
            status_code=e.code or 500,
            detail=e.detail or "We faced an error while verifying your permissions.",
        )
    except Exception:
        logger.exception("update_user_class_role: Exception occurred")
        raise HTTPException(
            status_code=500,
            detail="We faced an internal error while verifying your permissions.",
        )

    existing = await models.UserClassRole.get(request.state["db"], uid, cid)
    if not existing:
        raise HTTPException(status_code=404, detail="User not found in class")

    grants = list[Relation]()
    revokes = list[Relation]()

    # Grant the new role and revoke all others. The new role might be None.
    if update.role:
        grants.append((f"user:{uid}", update.role, f"class:{cid}"))
    for role in ["admin", "teacher", "student"]:
        if role != update.role:
            revokes.append((f"user:{uid}", role, f"class:{cid}"))

    # Save new role info to the database.
    await request.state["authz"].write_safe(grant=grants, revoke=revokes)

    return schemas.UserClassRole(
        user_id=existing.user_id,
        class_id=existing.class_id,
        # NOTE(jnu): This assumes the write to the authz server was successful,
        # and doesn't double check. Worst case, if a write silently failed,
        # the UI will be in an inconsistent state until the page is reloaded.
        roles=schemas.ClassUserRoles(
            admin=update.role == "admin",
            teacher=update.role == "teacher",
            student=update.role == "student",
        ),
    )


@v1.delete(
    "/class/{class_id}/user/{user_id}",
    dependencies=[Depends(Authz("supervisor", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def remove_user_from_class(class_id: int, user_id: int, request: StateRequest):
    try:
        await check_permissions(
            request,
            user_id,
            class_id,
        )
    except CheckUserPermissionException as e:
        logger.exception(
            "remove_user_from_class: CheckUserPermissionException occurred"
        )
        raise HTTPException(
            status_code=e.code or 500,
            detail=e.detail or "We faced an error while verifying your permissions.",
        )
    except Exception:
        logger.exception("remove_user_from_class: Exception occurred")
        raise HTTPException(
            status_code=500,
            detail="We faced an internal error while verifying your permissions.",
        )
    await models.UserClassRole.delete(request.state["db"], user_id, class_id)

    revokes = list[Relation]()
    for role in ["admin", "teacher", "student"]:
        revokes.append((f"user:{user_id}", role, f"class:{class_id}"))

    await request.state["authz"].write_safe(revoke=revokes)
    return {"status": "ok"}


def _class_ai_provider(class_: models.Class) -> schemas.AIProvider | None:
    if class_.api_key_obj is not None:
        return cast(schemas.AIProvider, class_.api_key_obj.provider)
    if class_.api_key:
        return schemas.AIProvider.OPENAI
    return None


def _lecture_video_elevenlabs_only_mode() -> bool:
    return config.feature_flags.lecture_video_elevenlabs_only_mode


def _lecture_video_providers_ready(
    *,
    has_gemini_credential: bool,
    has_elevenlabs_credential: bool,
) -> bool:
    if _lecture_video_elevenlabs_only_mode():
        return has_elevenlabs_credential
    return has_gemini_credential and has_elevenlabs_credential


async def _get_default_api_key_or_404(
    session: AsyncSession, api_key_id: int
) -> models.APIKey:
    api_key_obj = await models.APIKey.get_by_id(session, api_key_id)
    if api_key_obj is None:
        raise HTTPException(status_code=404, detail="API key not found")
    if not api_key_obj.available_as_default:
        raise HTTPException(
            status_code=400, detail="API key is not available as default"
        )
    return api_key_obj


async def _get_class_api_key_read_context(
    session: AsyncSession,
    class_id: int,
) -> dict[str, Any]:
    class_ = await models.Class.get_api_key_with_feature_credentials(session, class_id)
    if class_ is None:
        raise HTTPException(status_code=404, detail="Class not found")
    credentials = list(class_.feature_credentials)
    credentials_by_purpose = {
        credential.purpose: credential for credential in credentials
    }
    has_gemini_credential = (
        schemas.ClassCredentialPurpose.LECTURE_VIDEO_MANIFEST_GENERATION
        in credentials_by_purpose
    )
    has_elevenlabs_credential = (
        schemas.ClassCredentialPurpose.LECTURE_VIDEO_NARRATION_TTS
        in credentials_by_purpose
    )
    return {
        "class": class_,
        "credentials": credentials,
        "credentials_by_purpose": credentials_by_purpose,
        "has_api_key": bool(class_.api_key_obj or class_.api_key),
        "ai_provider": _class_ai_provider(class_),
        "has_gemini_credential": has_gemini_credential,
        "has_elevenlabs_credential": has_elevenlabs_credential,
        "lecture_video_enabled": _lecture_video_providers_ready(
            has_gemini_credential=has_gemini_credential,
            has_elevenlabs_credential=has_elevenlabs_credential,
        ),
    }


async def _get_class_lecture_video_provider_flags(
    session: AsyncSession,
    class_id: int,
) -> dict[str, bool]:
    configured_purposes = (
        await models.ClassCredential.get_configured_purposes_by_class_id(
            session,
            class_id,
            [
                schemas.ClassCredentialPurpose.LECTURE_VIDEO_MANIFEST_GENERATION,
                schemas.ClassCredentialPurpose.LECTURE_VIDEO_NARRATION_TTS,
            ],
        )
    )
    has_gemini_credential = (
        schemas.ClassCredentialPurpose.LECTURE_VIDEO_MANIFEST_GENERATION
        in configured_purposes
    )
    has_elevenlabs_credential = (
        schemas.ClassCredentialPurpose.LECTURE_VIDEO_NARRATION_TTS
        in configured_purposes
    )
    return {
        "has_gemini_credential": has_gemini_credential,
        "has_elevenlabs_credential": has_elevenlabs_credential,
        "lecture_video_enabled": _lecture_video_providers_ready(
            has_gemini_credential=has_gemini_credential,
            has_elevenlabs_credential=has_elevenlabs_credential,
        ),
    }


def _get_lecture_video_provider_prerequisite_message(
    class_context: dict[str, bool],
) -> str:
    if _lecture_video_elevenlabs_only_mode():
        if not class_context["has_elevenlabs_credential"]:
            return (
                "Configure an ElevenLabs credential in Manage Group to enable Lecture "
                "Video mode."
            )
        return "Lecture Video mode is in active development"

    if (
        not class_context["has_gemini_credential"]
        and not class_context["has_elevenlabs_credential"]
    ):
        return (
            "Configure Gemini and ElevenLabs credentials in Manage Group to enable "
            "Lecture Video mode."
        )
    if not class_context["has_gemini_credential"]:
        return "Configure a Gemini credential in Manage Group to enable Lecture Video mode."
    if not class_context["has_elevenlabs_credential"]:
        return (
            "Configure an ElevenLabs credential in Manage Group to enable Lecture "
            "Video mode."
        )
    return "Lecture Video mode is in active development"


async def _ensure_lecture_video_manifest_generation_configured(
    session: AsyncSession,
    class_id: int,
) -> None:
    lecture_video_context = await _get_class_lecture_video_provider_flags(
        session, class_id
    )
    if not lecture_video_context["has_gemini_credential"]:
        raise HTTPException(
            status_code=400,
            detail="Configure a Gemini credential in Manage Group before generating a lecture video manifest.",
        )


async def _get_lecture_video_editor_policy(
    request: StateRequest,
    class_id: int,
) -> schemas.LectureVideoAssistantEditorPolicy:
    show_mode_in_assistant_editor = await CanCreateLectureLessons().test_with_cache(
        request
    )

    if not show_mode_in_assistant_editor:
        return schemas.LectureVideoAssistantEditorPolicy(
            show_mode_in_assistant_editor=False,
            can_select_mode_in_assistant_editor=False,
            message=None,
        )

    class_context = await _get_class_lecture_video_provider_flags(
        request.state["db"], class_id
    )
    message = _get_lecture_video_provider_prerequisite_message(class_context)

    return schemas.LectureVideoAssistantEditorPolicy(
        show_mode_in_assistant_editor=show_mode_in_assistant_editor,
        can_select_mode_in_assistant_editor=(
            show_mode_in_assistant_editor and class_context["lecture_video_enabled"]
        ),
        message=message,
    )


@v1.get(
    "/class/{class_id}/api_key/check",
    dependencies=[Depends(Authz("can_view", "class:{class_id}"))],
    response_model=schemas.APIKeyCheck,
)
async def check_class_api_key(class_id: str, request: StateRequest):
    class_id_int = int(class_id)
    lecture_video_context = await _get_class_lecture_video_provider_flags(
        request.state["db"], class_id_int
    )
    return {
        "has_api_key": await models.Class.has_any_api_key(
            request.state["db"], class_id_int
        ),
        "has_lecture_video_providers": lecture_video_context["lecture_video_enabled"],
    }


def _serialize_class_credential_slot(
    purpose: schemas.ClassCredentialPurpose,
    credential: models.ClassCredential | None,
) -> schemas.ClassCredentialSlot:
    if credential is None or credential.api_key_obj is None:
        return schemas.ClassCredentialSlot(purpose=purpose, credential=None)
    return schemas.ClassCredentialSlot(
        purpose=purpose,
        credential=schemas.RedactedApiKey.from_api_key_obj(credential.api_key_obj),
    )


@v1.get(
    "/class/{class_id}/credentials",
    dependencies=[Depends(Authz("can_view_api_key", "class:{class_id}"))],
    response_model=schemas.ClassCredentialsResponse,
)
async def get_class_credentials(class_id: str, request: StateRequest):
    credentials = await models.ClassCredential.get_by_class_id(
        request.state["db"], int(class_id)
    )
    credentials_by_purpose = {
        credential.purpose: credential for credential in credentials
    }
    return {
        "credentials": [
            _serialize_class_credential_slot(
                purpose,
                credentials_by_purpose.get(purpose),
            )
            for purpose in schemas.ClassCredentialPurpose
        ]
    }


@v1.post(
    "/class/{class_id}/credentials",
    dependencies=[Depends(Authz("admin", "class:{class_id}"))],
    response_model=schemas.ClassCredentialResponse,
)
async def create_class_credential(
    class_id: str,
    update: schemas.CreateClassCredential,
    request: StateRequest,
):
    purpose = update.purpose
    provider = update.provider
    api_key_obj: models.APIKey | None = None
    if update.api_key_id is not None:
        if not await (Authz("admin") | ClassInstitutionAdmin()).test(request):
            raise HTTPException(status_code=404, detail="API key not found")
        api_key_obj = await _get_default_api_key_or_404(
            request.state["db"], update.api_key_id
        )
        try:
            provider = schemas.ClassCredentialProvider(api_key_obj.provider)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Default API key provider {api_key_obj.provider} is not supported "
                    "for class feature credentials."
                ),
            ) from exc
    elif not update.api_key:
        raise HTTPException(
            status_code=400,
            detail="API key must be provided to create the class credential.",
        )

    if provider is None:
        raise HTTPException(status_code=400, detail="Provider must be specified.")

    if not provider_matches_purpose(provider, purpose):
        expected_provider = expected_provider_for_purpose(purpose)
        raise HTTPException(
            status_code=400,
            detail=f"{purpose.value} only supports the {expected_provider.value} provider.",
        )
    existing_credential = await models.ClassCredential.get_by_class_id_and_purpose(
        request.state["db"],
        int(class_id),
        purpose,
    )
    if existing_credential is not None:
        raise HTTPException(
            status_code=400,
            detail="Credential already exists for this purpose and cannot be changed.",
        )
    try:
        if api_key_obj is not None:
            credential = await models.ClassCredential.create_from_api_key_id(
                request.state["db"],
                int(class_id),
                purpose,
                api_key_obj.id,
            )
            if credential is None:
                raise HTTPException(status_code=404, detail="API key not found")
        else:
            api_key_value = update.api_key
            if api_key_value is None:
                raise HTTPException(
                    status_code=400,
                    detail="API key must be provided to create the class credential.",
                )
            try:
                is_valid = await validate_class_credential(api_key_value, provider)
            except ClassCredentialValidationUnavailableError as exc:
                raise HTTPException(
                    status_code=503,
                    detail=(
                        "Unable to validate the API key right now because the provider is unavailable. "
                        "Please try again later."
                    ),
                ) from exc
            if not is_valid:
                raise HTTPException(
                    status_code=400,
                    detail="Invalid API key provided. Please try again.",
                )
            credential = await models.ClassCredential.create(
                request.state["db"],
                int(class_id),
                purpose,
                api_key_value,
                provider,
            )
    except (IntegrityError, models.ClassCredentialAlreadyExistsError) as exc:
        raise HTTPException(
            status_code=400,
            detail="Credential already exists for this purpose and cannot be changed.",
        ) from exc
    await request.state["authz"].write_safe(
        grant=[
            (
                f"user:{request.state['session'].user.id}",
                "can_view_api_key",
                f"class:{class_id}",
            )
        ]
    )
    return {"credential": _serialize_class_credential_slot(purpose, credential)}


@v1.put(
    "/class/{class_id}/api_key",
    dependencies=[Depends(Authz("admin", "class:{class_id}"))],
    response_model=schemas.APIKeyResponse,
)
async def update_class_api_key(
    class_id: str, update: schemas.UpdateApiKey, request: StateRequest
):
    class_ = await models.Class.get_api_key(request.state["db"], int(class_id))
    if not class_:
        raise HTTPException(status_code=404, detail="Class not found")
    if update.api_key_id is not None:
        if not await (Authz("admin") | ClassInstitutionAdmin()).test(request):
            raise HTTPException(status_code=404, detail="API key not found")

        api_key_obj = await _get_default_api_key_or_404(
            request.state["db"], update.api_key_id
        )
        try:
            schemas.AIProvider(api_key_obj.provider)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Default API key provider {api_key_obj.provider} is not supported "
                    "for class billing."
                ),
            ) from exc

        if class_.api_key_obj and class_.api_key_obj.id == api_key_obj.id:
            return {
                "api_key": schemas.RedactedApiKey.from_raw(
                    class_.api_key_obj.api_key,
                    class_.api_key_obj.provider,
                    class_.api_key_obj.endpoint,
                    class_.api_key_obj.api_version,
                    class_.api_key_obj.available_as_default,
                )
            }
        if class_.api_key_obj or class_.api_key:
            raise HTTPException(
                status_code=400,
                detail="API key already exists. Delete it first to create a new one.",
            )
        updated_api_key_obj = await models.Class.update_api_key_by_id(
            request.state["db"], int(class_id), api_key_obj.id
        )
        if updated_api_key_obj is None:
            raise HTTPException(status_code=404, detail="API key not found")
        await request.state["authz"].write_safe(
            grant=[
                (
                    f"user:{request.state['session'].user.id}",
                    "can_view_api_key",
                    f"class:{class_id}",
                )
            ]
        )
        return {"api_key": schemas.RedactedApiKey.from_api_key_obj(updated_api_key_obj)}

    if not update.api_key:
        raise HTTPException(
            status_code=400,
            detail="API key must be provided to update the class API key.",
        )
    if update.provider is None:
        raise HTTPException(
            status_code=400,
            detail="Provider must be provided to update the class API key.",
        )
    if (
        class_.api_key_obj
        and class_.api_key_obj.api_key == update.api_key
        and class_.api_key_obj.provider == update.provider
        and class_.api_key_obj.endpoint == update.endpoint
        and class_.api_key_obj.api_version == update.api_version
    ):
        return {
            "api_key": schemas.RedactedApiKey.from_raw(
                class_.api_key_obj.api_key,
                class_.api_key_obj.provider,
                class_.api_key_obj.endpoint,
                class_.api_key_obj.api_version,
                class_.api_key_obj.available_as_default,
            )
        }
    if class_.api_key == update.api_key:
        return {
            "api_key": schemas.RedactedApiKey.from_raw(
                class_.api_key,
                "openai",
            )
        }
    elif not class_.api_key_obj and not class_.api_key:
        response = await validate_api_key(
            update.api_key,
            update.provider.value,
            update.endpoint,
            update.api_version,
        )
        if not response.valid:
            raise HTTPException(
                status_code=400,
                detail="Invalid API connection information provided. Please try again.",
            )
        api_key_obj = await models.Class.update_api_key(
            request.state["db"],
            int(class_id),
            update.api_key,
            provider=update.provider,
            endpoint=update.endpoint if update.provider == "azure" else None,
            api_version=update.api_version if update.provider == "azure" else None,
            region=response.region if update.provider == "azure" else None,
            available_as_default=False,
        )
        await request.state["authz"].write_safe(
            grant=[
                (
                    f"user:{request.state['session'].user.id}",
                    "can_view_api_key",
                    f"class:{class_id}",
                )
            ]
        )
        return {"api_key": schemas.RedactedApiKey.from_api_key_obj(api_key_obj)}
    else:
        raise HTTPException(
            status_code=400,
            detail="API key already exists. Delete it first to create a new one.",
        )


@v1.get(
    "/class/{class_id}/api_key",
    dependencies=[
        Depends(
            Or(
                Authz("can_view_api_key", "class:{class_id}"),
                Authz("can_edit_info", "class:{class_id}"),
            )
        )
    ],
    response_model=schemas.ClassAPIKeyResponse,
)
async def get_class_api_key(class_id: str, request: StateRequest):
    class_id_int = int(class_id)
    can_view_api_key = await request.state["authz"].test(
        f"user:{request.state['session'].user.id}",
        "can_view_api_key",
        f"class:{class_id}",
    )
    if not can_view_api_key:
        lecture_video_context = await _get_class_lecture_video_provider_flags(
            request.state["db"], class_id_int
        )
        return {
            "ai_provider": await models.Class.get_ai_provider(
                request.state["db"], class_id_int
            ),
            "has_gemini_credential": lecture_video_context["has_gemini_credential"],
            "has_elevenlabs_credential": lecture_video_context[
                "has_elevenlabs_credential"
            ],
            "lecture_video_elevenlabs_only_mode": (
                _lecture_video_elevenlabs_only_mode()
            ),
        }

    class_context = await _get_class_api_key_read_context(
        request.state["db"], class_id_int
    )
    response: dict[str, Any] = {
        "ai_provider": class_context["ai_provider"],
        "has_gemini_credential": class_context["has_gemini_credential"],
        "has_elevenlabs_credential": class_context["has_elevenlabs_credential"],
        "lecture_video_elevenlabs_only_mode": (_lecture_video_elevenlabs_only_mode()),
    }

    redacted_api_key = None
    result = class_context["class"]
    if result.api_key_obj:
        api_key_obj = result.api_key_obj
        redacted_api_key = schemas.RedactedApiKey.from_raw(
            api_key_obj.api_key,
            api_key_obj.provider,
            api_key_obj.endpoint,
            api_key_obj.api_version,
        )
    elif result.api_key:
        redacted_api_key = schemas.RedactedApiKey.from_raw(
            result.api_key,
            provider="openai",
        )

    response["api_key"] = redacted_api_key
    response["credentials"] = [
        _serialize_class_credential_slot(
            purpose,
            class_context["credentials_by_purpose"].get(purpose),
        )
        for purpose in schemas.ClassCredentialPurpose
    ]
    return response


@v1.get(
    "/models",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.AssistantModelLiteResponse,
)
async def list_model_capabilities(request: StateRequest):
    lite_models = [
        schemas.AssistantModelLite(
            id=model_id,
            supports_vision=model_data["supports_vision"],
            supports_reasoning=model_data["supports_reasoning"],
            azure_supports_vision=False,
        )
        for model_id, model_data in KNOWN_MODELS.items()
    ]
    return schemas.AssistantModelLiteResponse(models=lite_models)


@v1.get(
    "/class/{class_id}/gemini/models",
    dependencies=[Depends(Authz("can_view", "class:{class_id}"))],
    response_model=schemas.LectureGenerationModels,
)
async def list_class_gemini_models(
    class_id: str, request: StateRequest, response: Response
):
    response.headers["Cache-Control"] = "private, no-store"
    return await list_class_generation_models(request.state["db"], int(class_id))


@v1.get(
    "/class/{class_id}/models",
    dependencies=[Depends(Authz("can_view", "class:{class_id}"))],
    response_model=schemas.AssistantModels,
)
async def list_class_models(
    class_id: str, request: StateRequest, openai_client: OpenAIClient
):
    """List available models for the class assistants."""
    try:
        all_models = await get_model_catalog(openai_client)
    except openai.AuthenticationError as e:
        raise HTTPException(
            status_code=401,
            detail="We couldn't fetch your available models: "
            + get_details_from_api_error(
                e, "OpenAI was unable to authenticate your request."
            ),
        )
    except openai.APIError as e:
        raise HTTPException(
            status_code=500,
            detail="We couldn't fetch your available models: "
            + get_details_from_api_error(
                e, "OpenAI was unable to process your request."
            ),
        )

    filtered: list[dict[str, Any]] = []
    included_model_ids = set()
    for m in all_models.models:
        model_id = (
            get_original_model_name_by_azure_equivalent(m.id)
            if isinstance(openai_client, openai.AsyncAzureOpenAI)
            else m.id
        )
        if model_id not in KNOWN_MODELS or model_id in included_model_ids:
            continue

        included_model_ids.add(model_id)
        filtered.append(
            {
                "id": model_id,
                "created": datetime.fromtimestamp(m.created or m.created_at or 0),
                "owner": m.owned_by or "",
                "default_prompt_id": KNOWN_MODELS[model_id].get("default_prompt_id"),
                "name": KNOWN_MODELS[model_id]["name"],
                "sort_order": KNOWN_MODELS[model_id]["sort_order"],
                "type": KNOWN_MODELS[model_id]["type"],
                "description": KNOWN_MODELS[model_id]["description"],
                "is_latest": KNOWN_MODELS[model_id]["is_latest"],
                "is_available": True,
                "is_new": KNOWN_MODELS[model_id]["is_new"],
                "highlight": KNOWN_MODELS[model_id]["highlight"],
                "supports_vision": KNOWN_MODELS[model_id]["supports_vision"],
                "supports_file_search": KNOWN_MODELS[model_id]["supports_file_search"],
                "supports_code_interpreter": KNOWN_MODELS[model_id][
                    "supports_code_interpreter"
                ],
                "supports_classic_assistants": KNOWN_MODELS[model_id][
                    "supports_classic_assistants"
                ],
                "supports_next_gen_assistants": KNOWN_MODELS[model_id][
                    "supports_next_gen_assistants"
                ],
                "supports_minimal_reasoning_effort": KNOWN_MODELS[model_id][
                    "supports_minimal_reasoning_effort"
                ],
                "supports_none_reasoning_effort": KNOWN_MODELS[model_id][
                    "supports_none_reasoning_effort"
                ],
                "supports_tools_with_none_reasoning_effort": KNOWN_MODELS[model_id].get(
                    "supports_tools_with_none_reasoning_effort", False
                ),
                "supports_verbosity": KNOWN_MODELS[model_id]["supports_verbosity"],
                "supports_web_search": KNOWN_MODELS[model_id]["supports_web_search"],
                "supports_mcp_server": KNOWN_MODELS[model_id]["supports_mcp_server"],
                "supports_temperature": KNOWN_MODELS[model_id]["supports_temperature"],
                "supports_temperature_with_reasoning_none": KNOWN_MODELS[model_id].get(
                    "supports_temperature_with_reasoning_none", False
                ),
                "supports_reasoning": KNOWN_MODELS[model_id]["supports_reasoning"],
                "reasoning_effort_levels": KNOWN_MODELS[model_id].get(
                    "reasoning_effort_levels"
                ),
            }
        )
    if isinstance(openai_client, openai.AsyncAzureOpenAI) and any(
        m.id == "gpt-4-turbo-2024-04-09" for m in all_models.models
    ):
        filtered.append(
            {
                "id": "gpt-4-turbo",
                "created": 0,
                "owner": "",
                "name": "GPT-4 Turbo",
                "sort_order": 4.1,
                "type": "chat",
                "is_new": False,
                "highlight": False,
                "is_latest": True,
                "supports_vision": True,
                "supports_file_search": True,
                "supports_code_interpreter": True,
                "supports_temperature": True,
                "supports_temperature_with_reasoning_none": False,
                "supports_reasoning": False,
                "supports_classic_assistants": True,
                "supports_next_gen_assistants": False,
                "supports_minimal_reasoning_effort": False,
                "supports_none_reasoning_effort": False,
                "supports_tools_with_none_reasoning_effort": False,
                "supports_verbosity": False,
                "supports_web_search": False,
                "supports_mcp_server": False,
                "description": "The latest GPT-4 Turbo model.",
            }
        )
    if isinstance(openai_client, openai.AsyncAzureOpenAI) and any(
        m.id == "gpt-4-0125-Preview" for m in all_models.models
    ):
        filtered.append(
            {
                "id": "gpt-4-turbo-preview",
                "created": 0,
                "owner": "",
                "name": "GPT-4 Turbo preview",
                "sort_order": 4.2,
                "type": "chat",
                "is_new": False,
                "highlight": False,
                "is_latest": True,
                "supports_vision": False,
                "supports_file_search": True,
                "supports_code_interpreter": True,
                "supports_temperature": True,
                "supports_temperature_with_reasoning_none": False,
                "supports_reasoning": False,
                "supports_classic_assistants": True,
                "supports_next_gen_assistants": False,
                "supports_minimal_reasoning_effort": False,
                "supports_none_reasoning_effort": False,
                "supports_tools_with_none_reasoning_effort": False,
                "supports_verbosity": False,
                "supports_web_search": False,
                "supports_mcp_server": False,
                "description": "The latest GPT-4 Turbo preview model.",
            }
        )

    # Retain missing known models as unavailable metadata so saved assistants
    # show the correct warning. Hidden records cannot be newly selected.
    for model_id in KNOWN_MODELS:
        if model_id in included_model_ids:
            continue
        filtered.append(
            schemas.AssistantModel(
                **KNOWN_MODELS[model_id],
                id=model_id,
                created=datetime.fromtimestamp(0),
                owner="",
                hide_in_model_selector=True,
                is_available=False,
            ).model_dump()
        )

    if not (
        await request.state["authz"].check(
            [
                (
                    f"user:{request.state['session'].user.id}",
                    "admin",
                    f"class:{class_id}",
                ),
            ]
        )
    )[0]:
        for model in filtered:
            model["hide_in_model_selector"] = (
                True
                if model["id"] in ADMIN_ONLY_MODELS
                else model.get("hide_in_model_selector")
            )

    for model in filtered:
        model["hide_in_model_selector"] = (
            True
            if model["id"] in HIDDEN_MODELS
            else model.get("hide_in_model_selector")
        )

    if isinstance(openai_client, openai.AsyncAzureOpenAI):
        filtered = [m for m in filtered if m["id"] not in AZURE_UNAVAILABLE_MODELS]

    # Vision is not supported in Azure, set vision_support_override to False
    if isinstance(openai_client, openai.AsyncAzureOpenAI):
        for model in filtered:
            model["vision_support_override"] = (
                False if model["supports_vision"] else None
            )

    filtered.sort(key=lambda x: x["sort_order"])

    default_prompt_ids = set(model.get("default_prompt_id") for model in filtered)
    default_prompts = [
        DEFAULT_PROMPTS.get(prompt_id)
        for prompt_id in default_prompt_ids
        if prompt_id in DEFAULT_PROMPTS
    ]
    return {
        "models": filtered,
        "cache_mode": all_models.cache_mode,
        "default_prompts": default_prompts,
        "enforce_classic_assistants": False,
    }


@v1.post(
    "/admin/model-cache/reset",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def reset_model_cache():
    await reset_model_catalog_cache()
    return {"status": "ok"}


@v1.get(
    "/admin/open-access/usage",
    dependencies=[Depends(Authz("admin") | InstitutionAdmin())],
    response_model=open_access_usage.UsageSummary,
)
async def open_access_usage_summary(
    request: StateRequest,
    start: date,
    end: date,
    tz: str = "UTC",
    granularity: open_access_usage.Granularity = "day",
):
    settings = require_open_access_settings()
    try:
        zone = ZoneInfo(tz)
    except (ZoneInfoNotFoundError, ValueError):
        raise HTTPException(status_code=400, detail="Unknown time zone.")
    if end < start or (end - start).days > 3 * 366:
        raise HTTPException(status_code=400, detail="Choose a period of up to 3 years.")
    return await open_access_usage.summarize(
        request.state["db"],
        settings,
        start,
        end,
        zone,
        granularity,
    )


@v1.websocket(
    "/class/{class_id}/thread/{thread_id}/audio",
)
async def audio_stream(
    websocket: StateWebSocket,
    class_id: str,
    thread_id: str,
    share_token: str | None = None,
    session_token: str | None = None,
    lti_session: str | None = None,
):
    websocket.state["anonymous_share_token"] = share_token
    websocket.state["anonymous_session_token"] = session_token
    # WebSocket requests from LTI iframes can lose first-party cookies.
    # Treat lti_session like a session cookie for websocket auth.
    if lti_session and websocket.cookies.get("session") is None:
        websocket.cookies["session"] = lti_session
    await browser_realtime_websocket(websocket, class_id, thread_id)


def _code_interpreter_content_from_tool_call(
    tool_call: models.ToolCall,
    *,
    show_code: bool,
    show_output: bool,
) -> list[schemas.CodeInterpreterMessageContent]:
    tool_content: list[schemas.CodeInterpreterMessageContent] = []

    if tool_call.code:
        tool_content.append(
            schemas.MessageContentCode(
                code=tool_call.code if show_code else "",
                type="code",
            )
        )

    for output in tool_call.outputs:
        if output.output_type == schemas.CodeInterpreterOutputType.IMAGE:
            tool_content.append(
                schemas.MessageContentCodeOutputImageURL(
                    url=output.url if show_output else "",
                    type="code_output_image_url",
                )
            )
        elif output.output_type == schemas.CodeInterpreterOutputType.LOGS:
            tool_content.append(
                schemas.MessageContentCodeOutputLogs(
                    logs=output.logs if show_output else "",
                    type="code_output_logs",
                )
            )

    if not tool_content:
        tool_content.append(schemas.MessageContentCode(code="", type="code"))

    return tool_content


@v1.get(
    "/class/{class_id}/thread/{thread_id}",
    dependencies=[
        Depends(
            Authz("can_view", "thread:{thread_id}"),
        )
    ],
    response_model=schemas.ThreadWithMeta,
)
async def get_thread(
    class_id: str,
    thread_id: str,
    request: StateRequest,
    thread: BoundVoiceThread,
    openai_client: VoiceThreadClient,
):
    if thread.lecture_slide_translation_id is not None:
        await request.state["db"].refresh(thread, ["lecture_slide_translation"])

    if thread.version <= 2:
        (
            messages,
            [assistant, file_names, all_files],
            is_supervisor_check,
            runs_result,
        ) = await asyncio.gather(
            openai_client.beta.threads.messages.list(
                thread.thread_id, limit=20, order="desc"
            ),
            models.Thread.get_thread_components(request.state["db"], thread.id),
            request.state["authz"].check(
                [
                    (
                        f"user:{request.state['session'].user.id}",
                        "supervisor",
                        f"class:{class_id}",
                    ),
                ]
            ),
            openai_client.beta.threads.runs.list(
                thread.thread_id, limit=1, order="desc"
            ),
        )
        messages.data = [
            schemas.ThreadMessage.model_validate(message.model_dump())
            for message in messages.data
        ]
        last_run = [r async for r in runs_result]
        current_user_ids = [
            request.state["session"].user.id
        ] + await models.User.get_previous_ids_by_id(
            request.state["db"], request.state["session"].user.id
        )
        if messages.data:
            users = {str(u.id): u for u in thread.users}

        is_supervisor = is_supervisor_check[0]
        is_current_user = False
        for message in messages.data:
            for content in message.content:
                if content.type == "text" and content.text.annotations:
                    for annotation in content.text.annotations:
                        if (
                            annotation.type == "file_citation"
                            and annotation.file_citation
                        ):
                            annotation.file_citation.file_name = file_names.get(
                                annotation.file_citation.file_id, "Unknown citation"
                            )
            user_id = message.metadata.pop("user_id", None)
            if not user_id:
                continue
            if int(user_id) in current_user_ids:
                is_current_user = True
                message.metadata["is_current_user"] = True
            else:
                message.metadata["is_current_user"] = False
            if user_id not in users:
                if is_current_user:
                    message.metadata["name"] = "Me"
                else:
                    message.metadata["name"] = "Unknown User"
            else:
                message.metadata["name"] = (
                    name(users[user_id])
                    if thread.display_user_info and is_supervisor
                    else "Anonymous User"
                    if thread.private
                    else pseudonym(thread, users[user_id])
                )
        placeholder_ci_calls = []
        if "code_interpreter" in thread.tools_available and messages.data:
            placeholder_ci_calls = await get_placeholder_ci_calls(
                request.state["db"],
                messages.data[0].assistant_id
                if messages.data[0].assistant_id
                else "None",
                thread.thread_id,
                thread.id,
                messages.data[-1].created_at,
            )

        if assistant:
            thread.assistant_names = {assistant.id: assistant.name}
        else:
            thread.assistant_names = {0: "Deleted Assistant"}
        thread.user_names = user_names(
            thread, request.state["session"].user.id, is_supervisor
        )

        effective_instructions = _effective_thread_instructions(
            thread, assistant, request.state["session"].user.id
        )
        can_view_prompt = False
        if effective_instructions and assistant:
            if not assistant.hide_prompt:
                can_view_prompt = True
            else:
                can_view_prompt = await request.state["authz"].test(
                    f"user:{request.state['session'].user.id}",
                    "can_edit",
                    f"assistant:{assistant.id}",
                )

        lecture_video_matches_assistant = _lecture_video_matches_assistant(
            thread, assistant
        )
        lecture_slide_matches_assistant = True
        lecture_video_tts_available = False
        lecture_video_captions_available = False
        lecture_video_session = None
        lecture_slide_deck = None
        lecture_slide_tts_available = False
        lecture_slide_captions_available = False
        interactive_lesson_session = None
        if thread.interaction_mode == schemas.InteractionMode.LECTURE_VIDEO:
            lecture_video_can_participate = await can_participate_thread(request)
            thread.is_current_user_participant = lecture_video_can_participate
            (
                lecture_video_tts_available,
                lecture_video_captions_available,
            ) = await _lecture_video_availability(request.state["db"], thread)
            lecture_video_session = await lecture_video_runtime.get_thread_session(
                request.state["db"],
                thread.id,
                request_controller_session_id=request.headers.get(
                    lecture_video_runtime.CONTROLLER_SESSION_HEADER
                ),
                request_actor=lesson_actor(request),
                nowfn=get_now_fn(request),
            )
        elif thread.interaction_mode == schemas.InteractionMode.LECTURE_SLIDES:
            lecture_slide_can_participate = await can_participate_thread(request)
            thread.is_current_user_participant = lecture_slide_can_participate
            (
                lecture_slide_tts_available,
                lecture_slide_captions_available,
            ) = await _lecture_slide_availability(request.state["db"], thread)
            slide_thread = await models.Thread.get_by_id_with_lecture_slide_context(
                request.state["db"], thread.id
            )
            if slide_thread is not None:
                lecture_slide_matches_assistant = (
                    lecture_slide_runtime.lecture_slide_matches_assistant(slide_thread)
                )
                lecture_slide_deck = _lecture_slide_deck_view(request, slide_thread)
                interactive_lesson_session = (
                    await lecture_slide_runtime.get_thread_session(
                        request.state["db"],
                        slide_thread.id,
                        request_controller_session_id=(
                            request.headers.get(
                                lecture_slide_runtime.CONTROLLER_SESSION_HEADER
                            )
                            or request.headers.get(
                                lecture_video_runtime.CONTROLLER_SESSION_HEADER
                            )
                        ),
                        request_actor=lesson_actor(request),
                        nowfn=get_now_fn(request),
                    )
                )

        return {
            "thread": thread,
            "assistant_avatar_url": (
                f"/api/v1/class/{thread.class_id}/thread/{thread.id}/assistant-avatar"
                f"?v={assistant.avatar_file_id}"
                if assistant and assistant.avatar_file_id is not None
                else None
            ),
            "model": assistant.model if assistant else "None",
            "tools_available": thread.tools_available,
            "run": last_run[0] if last_run else None,
            "messages": list(messages.data),
            "limit": 20,
            "ci_messages": placeholder_ci_calls,
            "fs_messages": [],
            "ws_messages": [],
            "mcp_messages": [],
            "reasoning_messages": [],
            "attachments": all_files,
            "instructions": effective_instructions if can_view_prompt else None,
            "lecture_video_matches_assistant": lecture_video_matches_assistant,
            "lecture_slide_matches_assistant": lecture_slide_matches_assistant,
            "lecture_video_session": lecture_video_session,
            "lecture_video_tts_available": lecture_video_tts_available,
            "lecture_video_captions_available": lecture_video_captions_available,
            "lecture_slide_deck": lecture_slide_deck,
            "lecture_slide_tts_available": lecture_slide_tts_available,
            "lecture_slide_captions_available": lecture_slide_captions_available,
            "interactive_lesson_session": interactive_lesson_session,
            "recording": thread.voice_mode_recording
            if is_supervisor or is_current_user
            else None,
            "has_more": messages.has_more,
        }
    elif thread.version == 3:
        limit = 20
        run_limit = max(1, ceil(limit / 2))
        run_ids, has_more_runs = await models.Run.get_run_window(
            request.state["db"],
            thread.id,
            run_limit,
            order="desc",
        )

        (
            [messages_v3, tool_calls_v3, reasoning_steps_v3],
            latest_run,
            [assistant, file_names, all_files],
            is_supervisor_check,
        ) = await asyncio.gather(
            models.Thread.list_messages_tool_calls(
                request.state["db"],
                thread.id,
                run_ids=run_ids,
                order="desc",
                include_hidden_messages=False,
            ),
            models.Thread.get_latest_run_by_thread_id(request.state["db"], thread.id),
            models.Thread.get_thread_components(request.state["db"], thread.id),
            is_class_supervisor(request, class_id),
        )
        request_current_user_ids = await viewer_user_ids(request)
        is_open_access = request.state["open_access"] is not None
        users = {str(u.id): u for u in thread.users}

        is_supervisor = is_supervisor_check
        is_current_user = False
        show_reasoning_summaries = is_supervisor or (
            assistant and not assistant.hide_reasoning_summaries
        )
        show_file_search_queries = is_supervisor or (
            assistant and not assistant.hide_file_search_queries
        )
        show_file_search_result_quotes = is_supervisor or (
            assistant and not assistant.hide_file_search_result_quotes
        )
        show_file_search_document_names = is_supervisor or (
            assistant and not assistant.hide_file_search_document_names
        )
        show_web_search_sources = is_supervisor or (
            assistant
            and not assistant.hide_web_search_sources
            and not _is_lecture_lesson_mode(thread.interaction_mode)
        )
        show_web_search_actions = is_supervisor or (
            assistant
            and not assistant.hide_web_search_actions
            and not _is_lecture_lesson_mode(thread.interaction_mode)
        )
        show_mcp_server_call_details = is_supervisor or (
            assistant and not assistant.hide_mcp_server_call_details
        )
        show_code_interpreter_code = is_supervisor or (
            assistant is not None and not assistant.hide_code_interpreter_code
        )
        show_code_interpreter_output = is_supervisor or (
            assistant is not None and not assistant.hide_code_interpreter_output
        )
        thread_messages: list[schemas.ThreadMessage] = []
        placeholder_ci_calls = []
        file_search_calls: list[schemas.FileSearchMessage] = []
        file_search_results: dict[str, schemas.FileSearchToolAnnotationResult] = {}
        web_search_calls: list[schemas.WebSearchMessage] = []
        mcp_messages: list[schemas.MCPMessage] = []
        reasoning_messages: list[schemas.ReasoningMessage] = []
        for tool_call in tool_calls_v3:
            if tool_call.type == schemas.ToolCallType.CODE_INTERPRETER:
                tool_content = _code_interpreter_content_from_tool_call(
                    tool_call,
                    show_code=show_code_interpreter_code,
                    show_output=show_code_interpreter_output,
                )

                placeholder_ci_calls.append(
                    schemas.CodeInterpreterMessage(
                        id=str(tool_call.id),
                        assistant_id=str(assistant.id) if assistant else "",
                        created_at=tool_call.created.timestamp(),
                        content=tool_content,
                        metadata={},
                        object="thread.message",
                        role="assistant",
                        run_id=str(tool_call.run_id),
                        thread_id=str(thread.id),
                        message_type="code_interpreter_call",
                        output_index=tool_call.output_index,
                    )
                )
            elif tool_call.type == schemas.ToolCallType.FILE_SEARCH:
                for result in tool_call.results:
                    if file_search_results.get(result.file_id):
                        file_search_results[result.file_id].text += (
                            "\n\n <hr/> \n\n" + result.text
                        )
                    else:
                        file_search_results[result.file_id] = (
                            schemas.FileSearchToolAnnotationResult(
                                file_id=result.file_id,
                                filename=result.filename,
                                text=result.text,
                            )
                        )
                file_search_calls.append(
                    schemas.FileSearchMessage(
                        id=str(tool_call.id),
                        assistant_id=str(assistant.id)
                        if assistant and assistant.id
                        else "",
                        created_at=tool_call.created.timestamp(),
                        content=[
                            schemas.FileSearchCall(
                                step_id=str(tool_call.id),
                                type="file_search_call",
                                status=tool_call.status.value,
                                queries=json.loads(tool_call.queries)
                                if tool_call.queries and show_file_search_queries
                                else [],
                            )
                        ],
                        metadata={},
                        object="thread.message",
                        role="assistant",
                        run_id=str(tool_call.run_id),
                        thread_id=str(thread.id),
                        message_type="file_search_call",
                        output_index=tool_call.output_index,
                    )
                )
            elif tool_call.type == schemas.ToolCallType.WEB_SEARCH:
                action = (
                    tool_call.web_search_actions[0]
                    if tool_call.web_search_actions and show_web_search_actions
                    else None
                )

                if not action or not action.type:
                    action_obj = None
                else:
                    match action.type:
                        case schemas.WebSearchActionType.SEARCH:
                            sources = (
                                [
                                    ActionSearchSource(url=source.url or "", type="url")
                                    for source in action.sources
                                ]
                                if action and action.sources and show_web_search_sources
                                else []
                            )
                            action_obj = ActionSearch(
                                query=action.query or "",
                                type="search",
                                sources=sources,
                            )
                        case schemas.WebSearchActionType.FIND:
                            action_obj = ActionFind(
                                url=action.url or "",
                                pattern=action.pattern or "",
                                type="find_in_page",
                            )
                        case schemas.WebSearchActionType.OPEN_PAGE:
                            action_obj = ActionOpenPage(
                                url=action.url or "",
                                type="open_page",
                            )
                        case _:
                            action_obj = None

                web_search_calls.append(
                    schemas.WebSearchMessage(
                        id=str(tool_call.id),
                        assistant_id=str(thread.assistant_id)
                        if thread.assistant_id
                        else "",
                        created_at=tool_call.created.timestamp(),
                        content=[
                            schemas.WebSearchCall(
                                step_id=str(tool_call.id),
                                type="web_search_call",
                                status=tool_call.status.value,
                                action=action_obj,
                            )
                        ],
                        metadata={},
                        object="thread.message",
                        role="assistant",
                        run_id=str(tool_call.run_id),
                        thread_id=str(thread.id),
                        output_index=tool_call.output_index,
                        message_type="web_search_call",
                    )
                )
            elif tool_call.type == schemas.ToolCallType.MCP_SERVER:
                parsed_error: dict[str, Any] | str | None = None
                if tool_call.error and show_mcp_server_call_details:
                    try:
                        parsed_error = json.loads(tool_call.error)
                    except json.JSONDecodeError:
                        parsed_error = tool_call.error

                mcp_server = tool_call.mcp_server_tool
                mcp_messages.append(
                    schemas.MCPMessage(
                        id=str(tool_call.id),
                        assistant_id=str(assistant.id) if assistant else "",
                        created_at=tool_call.created.timestamp(),
                        content=[
                            schemas.MCPServerCall(
                                step_id=str(tool_call.id),
                                type="mcp_server_call",
                                server_label=mcp_server.server_label
                                if mcp_server
                                else "",
                                server_name=mcp_server.display_name
                                if mcp_server
                                else None,
                                tool_name=tool_call.mcp_tool_name,
                                arguments=tool_call.mcp_arguments
                                if show_mcp_server_call_details
                                else None,
                                output=tool_call.mcp_output
                                if show_mcp_server_call_details
                                else None,
                                error=parsed_error,
                                status=tool_call.status.value,
                            )
                        ],
                        metadata={},
                        object="thread.message",
                        role="assistant",
                        run_id=str(tool_call.run_id),
                        thread_id=str(thread.id),
                        message_type="mcp_server_call",
                        output_index=tool_call.output_index,
                    )
                )
            elif tool_call.type == schemas.ToolCallType.MCP_LIST_TOOLS:
                parsed_error_list_tools: dict[str, Any] | str | None = None
                if tool_call.error and show_mcp_server_call_details:
                    try:
                        parsed_error_list_tools = json.loads(tool_call.error)
                    except json.JSONDecodeError:
                        parsed_error_list_tools = tool_call.error

                mcp_tools: list[schemas.MCPListToolsTool] = []
                if show_mcp_server_call_details:
                    for tool in tool_call.mcp_tools_listed:
                        try:
                            input_schema = (
                                json.loads(tool.input_schema)
                                if tool.input_schema
                                else None
                            )
                        except json.JSONDecodeError:
                            input_schema = None
                        try:
                            annotations = (
                                json.loads(tool.annotations)
                                if tool.annotations
                                else None
                            )
                        except json.JSONDecodeError:
                            annotations = None

                        mcp_tools.append(
                            schemas.MCPListToolsTool(
                                name=tool.name,
                                description=tool.description,
                                input_schema=input_schema,
                                annotations=annotations,
                            )
                        )

                mcp_server = tool_call.mcp_server_tool
                mcp_messages.append(
                    schemas.MCPMessage(
                        id=str(tool_call.id),
                        assistant_id=str(assistant.id) if assistant else "",
                        created_at=tool_call.created.timestamp(),
                        content=[
                            schemas.MCPListToolsCall(
                                step_id=str(tool_call.id),
                                type="mcp_list_tools_call",
                                server_label=mcp_server.server_label
                                if mcp_server
                                else "",
                                server_name=mcp_server.display_name
                                if mcp_server
                                else None,
                                tools=mcp_tools,
                                error=parsed_error_list_tools,
                                status=tool_call.status.value,
                            )
                        ],
                        metadata={},
                        object="thread.message",
                        role="assistant",
                        run_id=str(tool_call.run_id),
                        thread_id=str(thread.id),
                        message_type="mcp_list_tools_call",
                        output_index=tool_call.output_index,
                    )
                )

        for reasoning_step in reasoning_steps_v3:
            reasoning_messages.append(
                schemas.ReasoningMessage(
                    id=str(reasoning_step.id),
                    assistant_id=str(assistant.id)
                    if assistant and assistant.id
                    else "",
                    created_at=reasoning_step.created.timestamp(),
                    content=[
                        schemas.ReasoningCall(
                            step_id=reasoning_step.reasoning_id
                            or str(reasoning_step.id),
                            type="reasoning",
                            summary=[
                                schemas.ReasoningSummaryPart(
                                    id=part.id,
                                    summary_text=part.summary_text,
                                    part_index=part.part_index,
                                )
                                for part in (
                                    reasoning_step.summary_parts
                                    if show_reasoning_summaries
                                    else []
                                )
                            ],
                            status=reasoning_step.status,
                            thought_for=reasoning_step.thought_for,
                        )
                    ],
                    metadata={},
                    object="thread.message",
                    message_type="reasoning",
                    role="assistant",
                    run_id=str(reasoning_step.run_id),
                    thread_id=str(thread.id),
                    output_index=reasoning_step.output_index,
                )
            )

        allowed_message_ids = allowed_assistant_message_ids(
            messages_v3, tool_calls_v3, reasoning_steps_v3
        )

        messages_v3.reverse()
        for message in messages_v3:
            if message.role == "assistant" and message.id not in allowed_message_ids:
                logger.info(
                    "RESPONSES_MULTI_MESSAGE_THREAD_SKIP: Skipping consecutive assistant message with run_id %s",
                    message.run_id,
                )
                continue
            _message = schemas.ThreadMessage(
                id=str(message.id),
                thread_id=str(thread.id),
                assistant_id=str(assistant.id) if assistant and assistant.id else None,
                created_at=message.created.timestamp(),
                object="thread.message",
                role=message.role.value,
                content=[],
                status=message.message_status.value
                if message.message_status != "pending"
                else "in_progress",
                run_id=str(message.run_id) if message.run_id else None,
                output_index=message.output_index,
                metadata={
                    key: value
                    for key, value in (message.message_metadata or {}).items()
                    if key
                    in {
                        "check_attempt_id",
                        "check_question",
                        "check_question_id",
                        "check_question_number",
                        "check_outcome",
                    }
                },
            )
            attachments: list[Attachment] = []
            attachments_dict: dict[str, list[dict[str, str]]] = {}
            for attachment in message.file_search_attachments:
                attachments_dict.setdefault(attachment.file_id, []).append(
                    {"type": "file_search"}
                )

            for attachment in message.code_interpreter_attachments:
                attachments_dict.setdefault(attachment.file_id, []).append(
                    {"type": "code_interpreter"}
                )
            for file_id, tools in attachments_dict.items():
                attachments.append({"file_id": file_id, "tools": tools})

            _message.attachments = attachments
            for content in message.content:
                match content.type:
                    case schemas.MessagePartType.INPUT_TEXT:
                        _message.content.append(
                            schemas.ThreadTextContentBlock(
                                text=schemas.ThreadText(
                                    value=content.text, annotations=[]
                                ),
                                type="text",
                            )
                        )
                    case schemas.MessagePartType.INPUT_IMAGE:
                        _message.content.append(
                            ImageFileContentBlock(
                                type="image_file",
                                image_file=ImageFile(
                                    file_id=content.input_image_file_id,
                                ),
                            )
                        )
                    case schemas.MessagePartType.OUTPUT_TEXT:
                        _annotations: list[schemas.ThreadAnnotation] = []
                        _file_ids_file_citation_annotation: set[str] = set()
                        if content.annotations:
                            for annotation in content.annotations:
                                if (
                                    annotation.type
                                    == schemas.AnnotationType.FILE_CITATION
                                    and show_file_search_document_names
                                ):
                                    _file_record = file_search_results.get(
                                        annotation.file_id
                                    )
                                    if _file_record:
                                        if (
                                            annotation.file_id
                                            not in _file_ids_file_citation_annotation
                                        ):
                                            _file_ids_file_citation_annotation.add(
                                                annotation.file_id
                                            )
                                            _file_citation = FileCitationAnnotation(
                                                end_index=annotation.end_index or 0,
                                                start_index=annotation.start_index or 0,
                                                file_citation=FileCitation(
                                                    file_id=_file_record.file_id,
                                                    file_name=_file_record.filename,
                                                    quote=_file_record.text
                                                    if show_file_search_result_quotes
                                                    else "",
                                                ),
                                                text="responses_v3",
                                                type="file_citation",
                                            )
                                            _annotations.append(_file_citation)
                                elif (
                                    annotation.type == schemas.AnnotationType.FILE_PATH
                                    or (
                                        annotation.type
                                        == schemas.AnnotationType.CONTAINER_FILE_CITATION
                                        and not annotation.vision_file_id
                                    )
                                ):
                                    _annotations.append(
                                        FilePathAnnotation(
                                            type="file_path",
                                            end_index=annotation.end_index,
                                            start_index=annotation.start_index,
                                            file_path=FilePath(
                                                file_id=str(
                                                    annotation.file_object_id
                                                    or annotation.file_id
                                                ),
                                            ),
                                            text=annotation.text or "",
                                        )
                                    )
                                elif (
                                    annotation.type
                                    == schemas.AnnotationType.CONTAINER_FILE_CITATION
                                    and annotation.vision_file_id
                                ):
                                    _message.content.insert(
                                        0,
                                        ImageFileContentBlock(
                                            image_file=ImageFile(
                                                file_id=annotation.vision_file_id,
                                            ),
                                            type="image_file",
                                        ),
                                    )
                                elif (
                                    annotation.type
                                    == schemas.AnnotationType.URL_CITATION
                                ):
                                    _annotations.append(
                                        AnnotationURLCitation(
                                            type="url_citation",
                                            end_index=annotation.end_index or 0,
                                            start_index=annotation.start_index or 0,
                                            url=annotation.url or "",
                                            title=annotation.title or "",
                                            text=annotation.text or "",
                                        )
                                    )

                        _message.content.append(
                            schemas.ThreadTextContentBlock(
                                type="text",
                                text=schemas.ThreadText(
                                    value=_display_message_part_text_for_thread(
                                        thread, message, content
                                    ),
                                    annotations=_annotations,
                                ),
                            )
                        )
                        _append_followup_suggestions_for_thread(
                            thread, message, content, _message.content
                        )

            if not message.user_id:
                if is_open_access and message.role == schemas.MessageRole.USER:
                    _message.metadata = {
                        **(_message.metadata or {}),
                        "is_current_user": True,
                        "name": "Me",
                    }
                thread_messages.append(_message)
                continue

            if int(message.user_id) in request_current_user_ids:
                is_current_user = True
                _message.metadata = {
                    **(_message.metadata or {}),
                    "is_current_user": True,
                }
            else:
                _message.metadata = {
                    **(_message.metadata or {}),
                    "is_current_user": False,
                }

            if str(message.user_id) not in users:
                if is_current_user:
                    _message.metadata["name"] = "Me"
                else:
                    _message.metadata["name"] = "Unknown User"
            else:
                message_user = users[str(message.user_id)]
                if (
                    thread.display_user_info
                    and is_supervisor
                    and not message_user.anonymous_link_id
                ):
                    _message.metadata["name"] = name(message_user) or "Unknown User"
                elif thread.private:
                    _message.metadata["name"] = "Anonymous User"
                else:
                    _message.metadata["name"] = pseudonym(thread, message_user)
            thread_messages.append(_message)

        if assistant:
            thread.assistant_names = {assistant.id: assistant.name}
        else:
            thread.assistant_names = {0: "Deleted Assistant"}
        thread.user_names = (
            ["Me"]
            if is_open_access
            else user_names(thread, request_user_id(request), is_supervisor)
        )

        effective_instructions = _effective_thread_instructions(
            thread, assistant, request_user_id(request)
        )
        can_view_prompt = False
        if effective_instructions and assistant:
            if not assistant.hide_prompt:
                can_view_prompt = True
            elif not is_open_access:
                can_view_prompt = await request.state["authz"].test(
                    f"user:{request.state['session'].user.id}",
                    "can_edit",
                    f"assistant:{assistant.id}",
                )

        lecture_video_matches_assistant = _lecture_video_matches_assistant(
            thread, assistant
        )
        open_access = request.state["open_access"]
        open_access_block = (
            await open_access_limits.chat_block(
                require_open_access_settings(),
                open_access.principal,
                thread.id,
                get_now_fn(request)(),
            )
            if open_access is not None
            else None
        )
        if open_access_block in open_access_limits.QUOTA_CODES and (
            _is_lecture_lesson_mode(thread.interaction_mode)
        ):
            await lesson_checks.pass_pending_check(request.state["db"], thread, None)
        lecture_slide_matches_assistant = True
        lecture_video_tts_available = False
        lecture_video_captions_available = False
        lecture_video_session = None
        lecture_slide_deck = None
        lecture_slide_tts_available = False
        lecture_slide_captions_available = False
        interactive_lesson_session = None
        if thread.interaction_mode == schemas.InteractionMode.LECTURE_VIDEO:
            lecture_video_can_participate = await can_participate_thread(request)
            thread.is_current_user_participant = lecture_video_can_participate
            (
                lecture_video_tts_available,
                lecture_video_captions_available,
            ) = await _lecture_video_availability(request.state["db"], thread)
            lecture_video_session = await lecture_video_runtime.get_thread_session(
                request.state["db"],
                thread.id,
                request_controller_session_id=request.headers.get(
                    lecture_video_runtime.CONTROLLER_SESSION_HEADER
                ),
                request_actor=lesson_actor(request),
                nowfn=get_now_fn(request),
            )
        elif thread.interaction_mode == schemas.InteractionMode.LECTURE_SLIDES:
            lecture_slide_can_participate = await can_participate_thread(request)
            thread.is_current_user_participant = lecture_slide_can_participate
            (
                lecture_slide_tts_available,
                lecture_slide_captions_available,
            ) = await _lecture_slide_availability(request.state["db"], thread)
            slide_thread = await models.Thread.get_by_id_with_lecture_slide_context(
                request.state["db"], thread.id
            )
            if slide_thread is not None:
                lecture_slide_matches_assistant = (
                    lecture_slide_runtime.lecture_slide_matches_assistant(slide_thread)
                )
                lecture_slide_deck = _lecture_slide_deck_view(request, slide_thread)
                interactive_lesson_session = (
                    await lecture_slide_runtime.get_thread_session(
                        request.state["db"],
                        slide_thread.id,
                        request_controller_session_id=(
                            request.headers.get(
                                lecture_slide_runtime.CONTROLLER_SESSION_HEADER
                            )
                            or request.headers.get(
                                lecture_video_runtime.CONTROLLER_SESSION_HEADER
                            )
                        ),
                        request_actor=lesson_actor(request),
                        nowfn=get_now_fn(request),
                    )
                )

        if latest_run:
            last_run_db = schemas.OpenAIRun(
                id=str(latest_run.run_id),
                assistant_id=str(thread.assistant_id),
                created_at=int(latest_run.created.timestamp()),
                completed_at=(
                    int(latest_run.completed.timestamp())
                    if latest_run.completed
                    else None
                ),
                cancelled_at=None,
                expires_at=None,
                failed_at=None,
                status=latest_run.status.value,
                thread_id=str(thread_id),
                instructions=effective_instructions or "",
                last_error=schemas.OpenAIRunError(
                    message=latest_run.error_message,
                    code=latest_run.error_code,
                )
                if latest_run.error_message
                else None,
                metadata={},
                model=assistant.model if assistant else "None",
                object="thread.run",
                tools=[],
            )
        read_only = await models.Thread.has_flagged_moderation(
            request.state["db"], thread.id
        )
        read_only_message = moderation.CONVERSATION_CLOSED_DETAIL if read_only else None
        if not read_only and open_access_block is not None:
            read_only = True
            read_only_message = open_access_limits.MESSAGES[open_access_block]
        return {
            "thread": thread,
            "assistant_avatar_url": (
                f"/api/v1/class/{thread.class_id}/thread/{thread.id}/assistant-avatar"
                f"?v={assistant.avatar_file_id}"
                if assistant and assistant.avatar_file_id is not None
                else None
            ),
            "model": assistant.model if assistant else "None",
            "tools_available": thread.tools_available,
            "run": last_run_db if latest_run else None,
            "read_only": read_only,
            "read_only_message": read_only_message,
            "messages": thread_messages,
            "limit": 20,
            "ci_messages": placeholder_ci_calls,
            "fs_messages": file_search_calls,
            "ws_messages": web_search_calls,
            "mcp_messages": mcp_messages,
            "reasoning_messages": reasoning_messages,
            "attachments": all_files,
            "instructions": effective_instructions if can_view_prompt else None,
            "lecture_video_id": thread.lecture_video_id,
            "lecture_video_matches_assistant": lecture_video_matches_assistant,
            "lecture_slide_matches_assistant": lecture_slide_matches_assistant,
            "lecture_video_session": lecture_video_session,
            "lecture_video_tts_available": lecture_video_tts_available,
            "lecture_video_captions_available": lecture_video_captions_available,
            "lecture_slide_deck": lecture_slide_deck,
            "lecture_slide_tts_available": lecture_slide_tts_available,
            "lecture_slide_captions_available": lecture_slide_captions_available,
            "interactive_lesson_session": interactive_lesson_session,
            "recording": thread.voice_mode_recording
            if is_supervisor or is_current_user
            else None,
            "has_more": has_more_runs,
        }
    else:
        raise HTTPException(status_code=400, detail="Invalid thread version")


def _parse_single_byte_range(
    range_header: str | None, content_length: int
) -> tuple[int | None, int | None, bool]:
    """Parse a single HTTP bytes range.

    Returns:
        tuple: (start, end, is_partial)
    """
    if not range_header:
        return None, None, False

    if content_length <= 0:
        raise ValueError("Range not satisfiable.")

    if not range_header.startswith("bytes="):
        raise ValueError("Malformed Range header.")

    ranges = range_header[len("bytes=") :].strip()
    if "," in ranges:
        raise ValueError("Multiple byte ranges are not supported.")

    if "-" not in ranges:
        raise ValueError("Malformed Range header.")

    start_raw, end_raw = ranges.split("-", 1)
    if not start_raw and not end_raw:
        raise ValueError("Malformed Range header.")

    # Suffix byte range request, e.g. bytes=-1024
    if not start_raw:
        try:
            suffix_length = int(end_raw)
        except ValueError as e:
            raise ValueError("Malformed Range header.") from e
        if suffix_length <= 0:
            raise ValueError("Invalid Range header.")
        if suffix_length >= content_length:
            return 0, content_length - 1, True
        return content_length - suffix_length, content_length - 1, True

    try:
        start = int(start_raw)
    except ValueError as e:
        raise ValueError("Malformed Range header.") from e

    if start < 0 or start >= content_length:
        raise ValueError("Range not satisfiable.")

    if not end_raw:
        return start, content_length - 1, True

    try:
        end = int(end_raw)
    except ValueError as e:
        raise ValueError("Malformed Range header.") from e

    if end < start:
        raise ValueError("Range not satisfiable.")

    return start, min(end, content_length - 1), True


async def _stream_audio_file_response(
    *,
    store,
    key: str,
    content_length: int,
    content_type: str | None,
    range_header: str | None,
    store_error_log: str,
    unexpected_error_log: str,
    retrieval_error_detail: str,
    cache_control: str | None = None,
    etag: str | None = None,
) -> StreamingResponse:
    total_length = content_length
    try:
        start, end, is_partial = _parse_single_byte_range(range_header, total_length)
    except ValueError as e:
        raise HTTPException(
            status_code=416,
            detail=str(e),
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes */{total_length}",
            },
        ) from e

    try:
        iterator = store.stream_file_range(
            key=key,
            start=start,
            end=end,
        ).__aiter__()
        first_chunk = await iterator.__anext__()
    except StopAsyncIteration:

        async def empty_stream():
            if False:
                yield b""

        stream = empty_stream()
    except AudioStoreError as e:
        if e.code == 416:
            raise HTTPException(
                status_code=416,
                detail=e.detail,
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes */{total_length}",
                },
            ) from e
        status_code = e.code if e.code is not None and 400 <= e.code <= 599 else 400
        raise HTTPException(
            status_code=status_code,
            detail=e.detail or retrieval_error_detail,
        ) from e
    except Exception as e:
        logger.exception(unexpected_error_log)
        raise HTTPException(status_code=500, detail=retrieval_error_detail) from e
    else:

        async def response_stream():
            yield first_chunk
            async for chunk in iterator:
                yield chunk

        stream = response_stream()

    response_headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(
            (end - start + 1)
            if is_partial and start is not None and end is not None
            else total_length
        ),
    }
    if cache_control is not None:
        response_headers["Cache-Control"] = cache_control
    if etag is not None:
        response_headers["ETag"] = etag
    status_code = 200
    if is_partial and start is not None and end is not None:
        response_headers["Content-Range"] = f"bytes {start}-{end}/{total_length}"
        status_code = 206

    return StreamingResponse(
        stream,
        status_code=status_code,
        media_type=content_type or "application/octet-stream",
        headers=response_headers,
    )


async def _stream_video_store_response(
    *,
    key: str,
    content_length: int,
    content_type: str | None,
    range_header: str | None,
    cache_control: str | None = None,
    retrieval_error_detail: str,
) -> StreamingResponse:
    if not config.video_store:
        raise HTTPException(status_code=404, detail="No Video Store exists.")
    try:
        start, end, is_partial = _parse_single_byte_range(range_header, content_length)
    except ValueError as exc:
        raise HTTPException(
            status_code=416,
            detail=str(exc),
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes */{content_length}",
            },
        ) from exc

    try:
        stream = await prefetch_stream(
            config.video_store.store.stream_video_range(
                key=key,
                start=start,
                end=end,
            ),
            store_error=VideoStoreError,
            logger=logger,
            store_error_log="VideoStoreError while streaming lecture slide media; aborting stream.",
            unexpected_error_log="Unexpected error while streaming lecture slide media",
        )
    except VideoStoreError as exc:
        if exc.detail and "range" in exc.detail.lower():
            raise HTTPException(
                status_code=416,
                detail=exc.detail,
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes */{content_length}",
                },
            ) from exc
        raise HTTPException(status_code=404, detail=retrieval_error_detail) from exc

    response_headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(
            (end - start + 1)
            if is_partial and start is not None and end is not None
            else content_length
        ),
    }
    if cache_control is not None:
        response_headers["Cache-Control"] = cache_control
    status_code = 200
    if is_partial and start is not None and end is not None:
        response_headers["Content-Range"] = f"bytes {start}-{end}/{content_length}"
        status_code = 206
    return StreamingResponse(
        stream,
        status_code=status_code,
        media_type=content_type or "application/octet-stream",
        headers=response_headers,
    )


@v1.get(
    "/class/{class_id}/thread/{thread_id}/video",
    dependencies=[
        Depends(
            Authz("can_view", "thread:{thread_id}"),
        )
    ],
    response_class=StreamingResponse,
)
async def get_thread_video(
    class_id: str,
    thread_id: str,
    request: StateRequest,
):
    if not config.video_store:
        raise HTTPException(status_code=404, detail="No Video Store exists.")

    thread = await get_thread_for_class(request.state["db"], class_id, int(thread_id))
    if (
        thread.interaction_mode != schemas.InteractionMode.LECTURE_VIDEO
        or not thread.lecture_video_id
    ):
        raise HTTPException(
            status_code=404,
            detail="This thread does not have a lecture video.",
        )

    assistant = (
        await models.Assistant.get_by_id(request.state["db"], int(thread.assistant_id))
        if thread.assistant_id
        else None
    )
    if not _lecture_video_matches_assistant(thread, assistant):
        raise HTTPException(
            status_code=409,
            detail=lecture_video_runtime.MSG_LESSON_UPDATED,
        )

    lecture_video = await models.LectureVideo.get_by_id(
        request.state["db"], thread.lecture_video_id
    )
    if not lecture_video:
        raise HTTPException(
            status_code=404,
            detail="This thread does not have a lecture video.",
        )

    try:
        metadata = await config.video_store.store.get_video_metadata(
            lecture_video.stored_object.key
        )
    except VideoStoreError as e:
        raise HTTPException(
            status_code=400,
            detail=f"Unable to retrieve lecture video: {e.detail or str(e)}",
        ) from e
    except TypeError as e:
        raise HTTPException(
            status_code=400, detail=f"Invalid lecture video: {e}"
        ) from e
    except Exception as e:
        logger.exception("Unexpected error retrieving lecture video metadata")
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred while retrieving the lecture video.",
        ) from e

    total_length = metadata.content_length
    range_header = request.headers.get("range")
    try:
        start, end, is_partial = _parse_single_byte_range(range_header, total_length)
    except ValueError as e:
        raise HTTPException(
            status_code=416,
            detail=str(e),
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes */{total_length}",
            },
        ) from e

    try:
        stream = await prefetch_stream(
            config.video_store.store.stream_video_range(
                key=lecture_video.stored_object.key,
                start=start,
                end=end,
            ),
            store_error=VideoStoreError,
            logger=logger,
            store_error_log="VideoStoreError while streaming lecture video; aborting stream.",
            unexpected_error_log="Unexpected error while streaming lecture video",
        )

        response_headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(
                (end - start + 1)
                if is_partial and start is not None and end is not None
                else total_length
            ),
        }
        status_code = 200
        if is_partial and start is not None and end is not None:
            response_headers["Content-Range"] = f"bytes {start}-{end}/{total_length}"
            status_code = 206

        return StreamingResponse(
            stream,
            status_code=status_code,
            media_type=metadata.content_type,
            headers=response_headers,
        )
    except VideoStoreError as e:
        if e.detail and "range" in e.detail.lower():
            raise HTTPException(
                status_code=416,
                detail=e.detail,
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes */{total_length}",
                },
            ) from e
        raise HTTPException(
            status_code=400,
            detail=f"Unable to stream lecture video: {e.detail or str(e)}",
        ) from e
    except Exception as e:
        logger.exception("get_thread_video: Unexpected exception occurred")
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred while streaming the lecture video.",
        ) from e


@v1.get(
    "/class/{class_id}/thread/{thread_id}/lecture-video/captions.vtt",
    dependencies=[Depends(Authz("can_view", "thread:{thread_id}"))],
    response_class=StreamingResponse,
)
async def get_thread_lecture_video_captions(
    class_id: str,
    thread_id: str,
    request: StateRequest,
):
    if not config.video_store:
        raise HTTPException(status_code=404, detail="No Video Store exists.")

    thread = await models.Thread.get_by_id_for_class(
        request.state["db"], int(class_id), int(thread_id)
    )
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    if (
        thread.interaction_mode != schemas.InteractionMode.LECTURE_VIDEO
        or thread.lecture_video_id is None
    ):
        raise HTTPException(status_code=404, detail="Lecture video thread not found.")

    assistant = (
        await models.Assistant.get_by_id(request.state["db"], int(thread.assistant_id))
        if thread.assistant_id
        else None
    )
    if not _lecture_video_matches_assistant(thread, assistant):
        raise HTTPException(
            status_code=409,
            detail=lecture_video_runtime.MSG_LESSON_UPDATED,
        )

    caption = await request.state["db"].scalar(
        select(models.LectureVideoCaptionStoredObject)
        .join(
            models.LectureVideo,
            models.LectureVideo.caption_stored_object_id
            == models.LectureVideoCaptionStoredObject.id,
        )
        .where(models.LectureVideo.id == thread.lecture_video_id)
    )
    if caption is None:
        raise HTTPException(status_code=404, detail="Captions not available.")

    etag = f'"{caption.key}"'
    normalized_etag = caption.key
    etag_candidates = []
    for candidate in request.headers.get("if-none-match", "").split(","):
        normalized_candidate = candidate.strip()
        if normalized_candidate.startswith("W/"):
            normalized_candidate = normalized_candidate[2:].strip()
        if (
            len(normalized_candidate) >= 2
            and normalized_candidate[0] == '"'
            and normalized_candidate[-1] == '"'
        ):
            normalized_candidate = normalized_candidate[1:-1]
        etag_candidates.append(normalized_candidate)
    if "*" in etag_candidates or normalized_etag in etag_candidates:
        return Response(
            status_code=304,
            headers={
                "Cache-Control": "private, no-cache",
                "ETag": etag,
            },
        )

    try:
        stream = await prefetch_stream(
            config.video_store.store.stream_video_range(key=caption.key),
            store_error=VideoStoreError,
            logger=logger,
            store_error_log="VideoStoreError while streaming lecture video captions; aborting stream.",
            unexpected_error_log="Unexpected error while streaming lecture video captions",
        )
    except VideoStoreError as e:
        raise HTTPException(
            status_code=404,
            detail=f"Unable to stream lecture video captions: {e.detail or str(e)}",
        ) from e

    return StreamingResponse(
        stream,
        media_type=caption.content_type or "text/vtt",
        headers={
            "Cache-Control": "private, no-cache",
            "Content-Length": str(caption.content_length),
            "ETag": etag,
        },
    )


async def _get_lecture_slide_thread_with_deck_or_404(
    db: AsyncSession,
    class_id: str,
    thread_id: str,
) -> models.Thread:
    thread = await models.Thread.get_by_id_with_lecture_slide_context(
        db, int(thread_id)
    )
    if thread is None or thread.class_id != int(class_id):
        raise HTTPException(status_code=404, detail="Thread not found")
    if (
        thread.interaction_mode != schemas.InteractionMode.LECTURE_SLIDES
        or thread.lecture_slide_deck is None
    ):
        raise HTTPException(status_code=404, detail="Lecture slide thread not found.")
    if not lecture_slide_runtime.lecture_slide_matches_assistant(thread):
        raise HTTPException(
            status_code=409,
            detail=lecture_slide_runtime.MSG_LESSON_UPDATED,
        )
    return thread


@v1.get(
    "/class/{class_id}/thread/{thread_id}/lecture-slides/audio",
    dependencies=[Depends(Authz("can_view", "thread:{thread_id}"))],
    response_class=StreamingResponse,
)
async def get_thread_lecture_slide_continuous_narration(
    class_id: str,
    thread_id: str,
    request: StateRequest,
):
    if not config.lecture_video_audio_store:
        raise HTTPException(
            status_code=404, detail="No Lecture Video Audio Store exists."
        )

    thread = await _get_lecture_slide_thread_with_deck_or_404(
        request.state["db"], class_id, thread_id
    )
    deck = cast(models.LectureSlideDeck, thread.lecture_slide_deck)
    narration = (
        translation.continuous_narration_stored_object
        if (
            translation := lecture_slide_runtime.usable_lecture_slide_translation(
                thread
            )
        )
        is not None
        else deck.continuous_narration_stored_object
    )
    if narration is None:
        raise HTTPException(
            status_code=404, detail="Lecture slide narration not found."
        )

    try:
        return await _stream_audio_file_response(
            store=config.lecture_video_audio_store.store,
            key=narration.key,
            content_length=narration.content_length,
            content_type=narration.content_type,
            range_header=request.headers.get("range"),
            store_error_log="AudioStoreError while streaming lecture slide narration; aborting stream.",
            unexpected_error_log="Unexpected error while streaming lecture slide narration",
            retrieval_error_detail="Unable to retrieve the lecture slide narration audio.",
        )
    except HTTPException:
        raise
    except AudioStoreError as e:
        raise HTTPException(
            status_code=400,
            detail="Unable to retrieve the lecture slide narration audio.",
        ) from e
    except Exception as e:
        logger.exception(
            "get_thread_lecture_slide_continuous_narration: Exception occurred"
        )
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred while retrieving the lecture slide narration.",
        ) from e


@v1.get(
    "/class/{class_id}/thread/{thread_id}/lecture-slides/{page_id}/narration",
    dependencies=[Depends(Authz("can_view", "thread:{thread_id}"))],
    response_class=StreamingResponse,
)
async def get_thread_lecture_slide_page_narration(
    class_id: str,
    thread_id: str,
    page_id: int,
    request: StateRequest,
):
    if not config.lecture_video_audio_store:
        raise HTTPException(
            status_code=404, detail="No Lecture Video Audio Store exists."
        )

    thread = await _get_lecture_slide_thread_with_deck_or_404(
        request.state["db"], class_id, thread_id
    )
    deck = cast(models.LectureSlideDeck, thread.lecture_slide_deck)
    page = next((item for item in deck.pages if item.id == page_id), None)
    if page is None:
        raise HTTPException(status_code=404, detail="Lecture slide page not found.")

    translation = lecture_slide_runtime.usable_lecture_slide_translation(thread)
    if translation is not None:
        translated_page = next(
            (item for item in translation.pages if item.position == page.position),
            None,
        )
        narration = (
            translated_page.narration_stored_object
            if translated_page is not None
            else None
        )
    else:
        narration = (
            page.narration.stored_object
            if (
                page.narration is not None
                and page.narration.status == schemas.LectureSlideNarrationStatus.READY
            )
            else None
        )
    if narration is None:
        raise HTTPException(
            status_code=404, detail="Lecture slide narration not found."
        )

    try:
        return await _stream_audio_file_response(
            store=config.lecture_video_audio_store.store,
            key=narration.key,
            content_length=narration.content_length,
            content_type=narration.content_type,
            range_header=request.headers.get("range"),
            store_error_log="AudioStoreError while streaming lecture slide page narration; aborting stream.",
            unexpected_error_log="Unexpected error while streaming lecture slide page narration",
            retrieval_error_detail="Unable to retrieve the lecture slide narration audio.",
            cache_control="private, max-age=31536000, immutable",
            etag=f'"{narration.id}"',
        )
    except HTTPException:
        raise
    except AudioStoreError as e:
        raise HTTPException(
            status_code=400,
            detail="Unable to retrieve the lecture slide narration audio.",
        ) from e
    except Exception as e:
        logger.exception("get_thread_lecture_slide_page_narration: Exception occurred")
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred while retrieving the lecture slide narration.",
        ) from e


@v1.get(
    "/class/{class_id}/thread/{thread_id}/lecture-slides/languages",
    dependencies=[Depends(Authz("can_view", "thread:{thread_id}"))],
    response_model=schemas.LectureSlideThreadLanguagesResponse,
)
async def get_thread_lecture_slide_languages(
    class_id: str,
    thread_id: str,
    request: StateRequest,
):
    db = request.state["db"]
    thread = await _get_lecture_slide_thread_with_deck_or_404(db, class_id, thread_id)
    deck = cast(models.LectureSlideDeck, thread.lecture_slide_deck)
    languages = [
        schemas.LectureSlideLanguage(code="original", name="English (original)")
    ]
    for translation in await models.LectureSlideTranslation.list_by_deck(db, deck.id):
        if await lecture_threads.translation_is_playable(db, deck, translation):
            languages.append(
                schemas.LectureSlideLanguage(
                    code=translation.language_code, name=translation.language_name
                )
            )
    return schemas.LectureSlideThreadLanguagesResponse(
        languages=languages,
        current_language_code=thread.lecture_language_code or "original",
    )


@v1.get(
    "/class/{class_id}/thread/{thread_id}/lecture-slides/captions.vtt",
    dependencies=[Depends(Authz("can_view", "thread:{thread_id}"))],
    response_class=StreamingResponse,
)
async def get_thread_lecture_slide_captions(
    class_id: str,
    thread_id: str,
    request: StateRequest,
):
    if not config.video_store:
        raise HTTPException(status_code=404, detail="No Video Store exists.")

    thread = await _get_lecture_slide_thread_with_deck_or_404(
        request.state["db"], class_id, thread_id
    )
    deck = cast(models.LectureSlideDeck, thread.lecture_slide_deck)
    caption = (
        translation.caption_stored_object
        if (
            translation := lecture_slide_runtime.usable_lecture_slide_translation(
                thread
            )
        )
        is not None
        else deck.caption_stored_object
    )
    if caption is None:
        raise HTTPException(status_code=404, detail="Captions not available.")

    etag = f'"{caption.key}"'
    normalized_etag = caption.key
    etag_candidates = []
    for candidate in request.headers.get("if-none-match", "").split(","):
        normalized_candidate = candidate.strip()
        if normalized_candidate.startswith("W/"):
            normalized_candidate = normalized_candidate[2:].strip()
        if (
            len(normalized_candidate) >= 2
            and normalized_candidate[0] == '"'
            and normalized_candidate[-1] == '"'
        ):
            normalized_candidate = normalized_candidate[1:-1]
        etag_candidates.append(normalized_candidate)
    if "*" in etag_candidates or normalized_etag in etag_candidates:
        return Response(
            status_code=304,
            headers={
                "Cache-Control": "private, no-cache",
                "ETag": etag,
            },
        )

    try:
        stream = await prefetch_stream(
            config.video_store.store.stream_video_range(key=caption.key),
            store_error=VideoStoreError,
            logger=logger,
            store_error_log="VideoStoreError while streaming lecture slide captions; aborting stream.",
            unexpected_error_log="Unexpected error while streaming lecture slide captions",
        )
    except VideoStoreError as e:
        raise HTTPException(
            status_code=404,
            detail=f"Unable to stream lecture slide captions: {e.detail or str(e)}",
        ) from e

    return StreamingResponse(
        stream,
        media_type=caption.content_type or "text/vtt",
        headers={
            "Cache-Control": "private, no-cache",
            "Content-Length": str(caption.content_length),
            "ETag": etag,
        },
    )


@v1.get(
    "/class/{class_id}/thread/{thread_id}/lecture-slides/{page_id}/image",
    dependencies=[Depends(Authz("can_view", "thread:{thread_id}"))],
    response_class=StreamingResponse,
)
async def get_thread_lecture_slide_page_image(
    class_id: str,
    thread_id: str,
    page_id: int,
    request: StateRequest,
):
    if not config.video_store:
        raise HTTPException(status_code=404, detail="No Video Store exists.")

    thread = await _get_lecture_slide_thread_with_deck_or_404(
        request.state["db"], class_id, thread_id
    )
    deck = cast(models.LectureSlideDeck, thread.lecture_slide_deck)
    page = next((page for page in deck.pages if page.id == page_id), None)
    if page is None or (
        page.image_stored_object is None and page.media_stored_object is None
    ):
        raise HTTPException(status_code=404, detail="Lecture slide content not found.")

    image = page.media_stored_object or page.image_stored_object
    assert image is not None
    total_length = image.content_length
    range_header = request.headers.get("range")
    try:
        start, end, is_partial = _parse_single_byte_range(range_header, total_length)
    except ValueError as e:
        raise HTTPException(
            status_code=416,
            detail=str(e),
            headers={
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes */{total_length}",
            },
        ) from e

    try:
        stream = await prefetch_stream(
            config.video_store.store.stream_video_range(
                key=image.key,
                start=start,
                end=end,
            ),
            store_error=VideoStoreError,
            logger=logger,
            store_error_log="VideoStoreError while streaming lecture slide image; aborting stream.",
            unexpected_error_log="Unexpected error while streaming lecture slide image",
        )
        response_headers = {
            "Accept-Ranges": "bytes",
            "Content-Length": str(
                (end - start + 1)
                if is_partial and start is not None and end is not None
                else total_length
            ),
        }
        status_code = 200
        if is_partial and start is not None and end is not None:
            response_headers["Content-Range"] = f"bytes {start}-{end}/{total_length}"
            status_code = 206
        return StreamingResponse(
            stream,
            status_code=status_code,
            media_type=image.content_type or "image/png",
            headers=response_headers,
        )
    except VideoStoreError as e:
        if e.detail and "range" in e.detail.lower():
            raise HTTPException(
                status_code=416,
                detail=e.detail,
                headers={
                    "Accept-Ranges": "bytes",
                    "Content-Range": f"bytes */{total_length}",
                },
            ) from e
        raise HTTPException(
            status_code=400,
            detail=f"Unable to stream lecture slide image: {e.detail or str(e)}",
        ) from e
    except Exception as e:
        logger.exception("get_thread_lecture_slide_page_image: Exception occurred")
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred while streaming the lecture slide content.",
        ) from e


@v1.get(
    "/class/{class_id}/thread/{thread_id}/lecture-slides/narration/{narration_id}",
    dependencies=[Depends(Authz("can_participate", "thread:{thread_id}"))],
    response_class=StreamingResponse,
)
async def get_thread_lecture_slide_narration(
    class_id: str,
    thread_id: str,
    narration_id: int,
    request: StateRequest,
):
    if not config.lecture_video_audio_store:
        raise HTTPException(
            status_code=404, detail="No Lecture Video Audio Store exists."
        )

    thread = await _get_lecture_slide_thread_with_deck_or_404(
        request.state["db"], class_id, thread_id
    )
    if thread.lecture_slide_state is None:
        try:
            state = await lecture_slide_runtime.get_or_initialize_thread_state(
                request.state["db"], thread.id
            )
        except lecture_slide_runtime.LectureSlideRuntimeError as err:
            _raise_lecture_slide_runtime_http_error(err)
        narration_thread = state.thread
    else:
        narration_thread = thread

    if not lecture_slide_runtime.narration_allowed_for_thread_state(
        narration_thread, narration_id
    ):
        raise HTTPException(
            status_code=404, detail="Lecture slide narration not found."
        )

    narration = await models.LectureSlideNarration.get_by_id(
        request.state["db"], narration_id
    )
    if (
        narration is None
        or narration.status != schemas.LectureSlideNarrationStatus.READY
        or narration.stored_object is None
    ):
        raise HTTPException(
            status_code=404, detail="Lecture slide narration not found."
        )

    audio = narration.stored_object
    translation = lecture_slide_runtime.usable_lecture_slide_translation(thread)
    if translation is not None:
        audio = await request.state["db"].scalar(
            select(models.LectureSlideNarrationStoredObject)
            .join(
                models.LectureSlideTranslationNarration,
                models.LectureSlideTranslationNarration.stored_object_id
                == models.LectureSlideNarrationStoredObject.id,
            )
            .where(
                models.LectureSlideTranslationNarration.translation_id
                == translation.id,
                models.LectureSlideTranslationNarration.source_narration_id
                == narration_id,
            )
        )
        if audio is None:
            raise HTTPException(
                404,
                "Translated lecture feedback is not available. Prepare this language again.",
            )

    try:
        return await _stream_audio_file_response(
            store=config.lecture_video_audio_store.store,
            key=audio.key,
            content_length=audio.content_length,
            content_type=audio.content_type,
            range_header=request.headers.get("range"),
            store_error_log="AudioStoreError while streaming lecture slide narration; aborting stream.",
            unexpected_error_log="Unexpected error while streaming lecture slide narration",
            retrieval_error_detail="Unable to retrieve the lecture slide narration audio.",
        )
    except HTTPException:
        raise
    except AudioStoreError as e:
        raise HTTPException(
            status_code=400,
            detail="Unable to retrieve the lecture slide narration audio.",
        ) from e
    except Exception as e:
        logger.exception("get_thread_lecture_slide_narration: Exception occurred")
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred while retrieving the lecture slide narration.",
        ) from e


@v1.get(
    "/class/{class_id}/thread/{thread_id}/lecture-video/narration/{narration_id}",
    dependencies=[Depends(Authz("can_participate", "thread:{thread_id}"))],
    response_class=StreamingResponse,
)
async def get_thread_lecture_video_narration(
    class_id: str,
    thread_id: str,
    narration_id: int,
    request: StateRequest,
):
    if not config.lecture_video_audio_store:
        raise HTTPException(
            status_code=404, detail="No Lecture Video Audio Store exists."
        )

    thread = (
        await models.Thread.get_by_id_for_class_with_lecture_video_narration_context(
            request.state["db"], int(class_id), int(thread_id)
        )
    )
    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    if thread.interaction_mode != schemas.InteractionMode.LECTURE_VIDEO:
        raise HTTPException(status_code=404, detail="Lecture video thread not found.")
    if thread.lecture_video_state is None:
        try:
            state = await lecture_video_runtime.get_or_initialize_thread_state(
                request.state["db"], thread.id
            )
        except lecture_video_runtime.LectureVideoRuntimeError as err:
            _raise_lecture_video_runtime_http_error(err)
        narration_thread = state.thread
    else:
        narration_thread = thread
    if not _lecture_video_matches_assistant(
        narration_thread, narration_thread.assistant
    ):
        raise HTTPException(
            status_code=409,
            detail=lecture_video_runtime.MSG_LESSON_UPDATED,
        )

    if not lecture_video_runtime.narration_allowed_for_thread_state(
        narration_thread, narration_id
    ):
        raise HTTPException(
            status_code=404, detail="Lecture video narration not found."
        )

    narration = await models.LectureVideoNarration.get_by_id(
        request.state["db"], narration_id
    )
    if (
        narration is None
        or narration.status != schemas.LectureVideoNarrationStatus.READY
        or narration.stored_object is None
    ):
        raise HTTPException(
            status_code=404, detail="Lecture video narration not found."
        )

    try:
        return await _stream_audio_file_response(
            store=config.lecture_video_audio_store.store,
            key=narration.stored_object.key,
            content_length=narration.stored_object.content_length,
            content_type=narration.stored_object.content_type,
            range_header=request.headers.get("range"),
            store_error_log="AudioStoreError while streaming lecture narration; aborting stream.",
            unexpected_error_log="Unexpected error while streaming lecture narration",
            retrieval_error_detail="Unable to retrieve the lecture narration audio.",
        )
    except HTTPException:
        raise
    except AudioStoreError as e:
        raise HTTPException(
            status_code=400,
            detail="Unable to retrieve the lecture narration audio.",
        ) from e
    except Exception as e:
        logger.exception("get_thread_lecture_video_narration: Exception occurred")
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred while retrieving the lecture narration.",
        ) from e


@v1.post(
    "/class/{class_id}/thread/{thread_id}/lecture-video/control/acquire",
    dependencies=[
        Depends(Authz("can_participate", "thread:{thread_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureVideoControlAcquireResponse,
)
async def acquire_lecture_video_control(
    class_id: str,
    thread_id: str,
    request: StateRequest,
):
    thread, _ = await get_thread_for_interaction(
        request,
        class_id,
        thread_id,
        interaction_mode=schemas.InteractionMode.LECTURE_VIDEO,
        missing_detail="Thread not found",
    )
    try:
        (
            controller_session_id,
            lecture_video_session,
        ) = await lecture_video_runtime.acquire_control(
            request.state["db"],
            thread.id,
            lesson_actor(request),
            nowfn=get_now_fn(request),
        )
    except lecture_video_runtime.LectureVideoRuntimeError as err:
        _raise_lecture_video_runtime_http_error(err)

    return {
        "controller_session_id": controller_session_id,
        "lecture_video_session": lecture_video_session,
    }


@v1.post(
    "/class/{class_id}/thread/{thread_id}/lecture-video/control/release",
    dependencies=[Depends(Authz("can_participate", "thread:{thread_id}"))],
    response_model=schemas.LectureVideoControlReleaseResponse,
)
async def release_lecture_video_control(
    class_id: str,
    thread_id: str,
    data: schemas.LectureVideoControlReleaseRequest,
    request: StateRequest,
):
    thread = await get_lecture_video_thread_or_404(
        request.state["db"], class_id, thread_id
    )
    try:
        lecture_video_session = await lecture_video_runtime.release_control(
            request.state["db"],
            thread.id,
            lesson_actor(request),
            data.controller_session_id,
            nowfn=get_now_fn(request),
        )
    except lecture_video_runtime.LectureVideoRuntimeError as err:
        _raise_lecture_video_runtime_http_error(err)
    return {"lecture_video_session": lecture_video_session}


@v1.post(
    "/class/{class_id}/thread/{thread_id}/lecture-video/control/renew",
    dependencies=[
        Depends(Authz("can_participate", "thread:{thread_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureVideoControlRenewResponse,
)
async def renew_lecture_video_control(
    class_id: str,
    thread_id: str,
    data: schemas.LectureVideoControlRenewRequest,
    request: StateRequest,
):
    thread, _ = await get_thread_for_interaction(
        request,
        class_id,
        thread_id,
        interaction_mode=schemas.InteractionMode.LECTURE_VIDEO,
        missing_detail="Thread not found",
    )
    try:
        lease_expires_at = await lecture_video_runtime.renew_control(
            request.state["db"],
            thread.id,
            lesson_actor(request),
            data.controller_session_id,
            nowfn=get_now_fn(request),
        )
    except lecture_video_runtime.LectureVideoRuntimeError as err:
        _raise_lecture_video_runtime_http_error(err)
    return {
        "lease_expires_at": lease_expires_at,
        "lease_duration_ms": lecture_video_runtime.CONTROLLER_LEASE_DURATION_MS,
    }


@v1.post(
    "/class/{class_id}/thread/{thread_id}/lecture-video/interactions",
    dependencies=[
        Depends(Authz("can_participate", "thread:{thread_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureVideoInteractionResponse,
)
async def post_lecture_video_interaction(
    class_id: str,
    thread_id: str,
    data: schemas.LectureVideoInteractionRequest,
    request: StateRequest,
):
    thread, _ = await get_thread_for_interaction(
        request,
        class_id,
        thread_id,
        interaction_mode=schemas.InteractionMode.LECTURE_VIDEO,
        missing_detail="Thread not found",
    )
    try:
        lecture_video_session = await lecture_video_runtime.process_interaction(
            request.state["db"],
            thread.id,
            lesson_actor(request),
            data,
            nowfn=get_now_fn(request),
        )
    except lecture_video_runtime.LectureVideoRuntimeError as err:
        _raise_lecture_video_runtime_http_error(err)
    return {"lecture_video_session": lecture_video_session}


@v1.post(
    "/class/{class_id}/thread/{thread_id}/lecture-slide/control/acquire",
    dependencies=[
        Depends(Authz("can_participate", "thread:{thread_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.InteractiveLessonControlAcquireResponse,
)
async def acquire_lecture_slide_control(
    class_id: str,
    thread_id: str,
    request: StateRequest,
):
    thread, _ = await get_thread_for_interaction(
        request,
        class_id,
        thread_id,
        interaction_mode=schemas.InteractionMode.LECTURE_SLIDES,
        missing_detail="Thread not found",
    )
    try:
        (
            controller_session_id,
            interactive_lesson_session,
        ) = await lecture_slide_runtime.acquire_control(
            request.state["db"],
            thread.id,
            lesson_actor(request),
            nowfn=get_now_fn(request),
        )
    except lecture_slide_runtime.LectureSlideRuntimeError as err:
        _raise_lecture_slide_runtime_http_error(err)

    return {
        "controller_session_id": controller_session_id,
        "interactive_lesson_session": interactive_lesson_session,
    }


@v1.post(
    "/class/{class_id}/thread/{thread_id}/lecture-slide/control/release",
    dependencies=[Depends(Authz("can_participate", "thread:{thread_id}"))],
    response_model=schemas.InteractiveLessonControlReleaseResponse,
)
async def release_lecture_slide_control(
    class_id: str,
    thread_id: str,
    data: schemas.InteractiveLessonControlReleaseRequest,
    request: StateRequest,
):
    thread = await get_lecture_slide_thread_or_404(
        request.state["db"], class_id, thread_id
    )
    try:
        interactive_lesson_session = await lecture_slide_runtime.release_control(
            request.state["db"],
            thread.id,
            lesson_actor(request),
            data.controller_session_id,
            nowfn=get_now_fn(request),
        )
    except lecture_slide_runtime.LectureSlideRuntimeError as err:
        _raise_lecture_slide_runtime_http_error(err)
    return {"interactive_lesson_session": interactive_lesson_session}


@v1.post(
    "/class/{class_id}/thread/{thread_id}/lecture-slide/control/renew",
    dependencies=[
        Depends(Authz("can_participate", "thread:{thread_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.InteractiveLessonControlRenewResponse,
)
async def renew_lecture_slide_control(
    class_id: str,
    thread_id: str,
    data: schemas.InteractiveLessonControlRenewRequest,
    request: StateRequest,
):
    thread, _ = await get_thread_for_interaction(
        request,
        class_id,
        thread_id,
        interaction_mode=schemas.InteractionMode.LECTURE_SLIDES,
        missing_detail="Thread not found",
    )
    try:
        lease_expires_at = await lecture_slide_runtime.renew_control(
            request.state["db"],
            thread.id,
            lesson_actor(request),
            data.controller_session_id,
            nowfn=get_now_fn(request),
        )
    except lecture_slide_runtime.LectureSlideRuntimeError as err:
        _raise_lecture_slide_runtime_http_error(err)
    return {
        "lease_expires_at": lease_expires_at,
        "lease_duration_ms": lecture_slide_runtime.CONTROLLER_LEASE_DURATION_MS,
    }


@v1.post(
    "/class/{class_id}/thread/{thread_id}/lecture-slide/interactions",
    dependencies=[
        Depends(Authz("can_participate", "thread:{thread_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.InteractiveLessonInteractionResponse,
)
async def post_lecture_slide_interaction(
    class_id: str,
    thread_id: str,
    data: schemas.InteractiveLessonInteractionRequest,
    request: StateRequest,
):
    thread, _ = await get_thread_for_interaction(
        request,
        class_id,
        thread_id,
        interaction_mode=schemas.InteractionMode.LECTURE_SLIDES,
        missing_detail="Thread not found",
    )
    try:
        interactive_lesson_session = await lecture_slide_runtime.process_interaction(
            request.state["db"],
            thread.id,
            lesson_actor(request),
            data,
            nowfn=get_now_fn(request),
        )
        open_access = request.state["open_access"]
        if open_access is not None:
            thread.last_activity = func.now()
        if (
            open_access is not None
            and interactive_lesson_session.state
            == schemas.InteractiveLessonSessionState.AWAITING_ANSWER
            and interactive_lesson_session.current_question is not None
            and interactive_lesson_session.current_question.type == "open_ended"
            and await open_access_limits.chat_block(
                require_open_access_settings(),
                open_access.principal,
                thread.id,
                get_now_fn(request)(),
            )
            and await lesson_checks.pass_pending_check(
                request.state["db"], thread, None
            )
        ):
            refreshed = await lecture_slide_runtime.get_thread_session(
                request.state["db"],
                thread.id,
                request_controller_session_id=data.controller_session_id,
                request_actor=lesson_actor(request),
                nowfn=get_now_fn(request),
            )
            if refreshed is not None:
                interactive_lesson_session = refreshed
    except lecture_slide_runtime.LectureSlideRuntimeError as err:
        _raise_lecture_slide_runtime_http_error(err)
    return {"interactive_lesson_session": interactive_lesson_session}


async def _get_lesson_history(
    class_id: str,
    thread_id: str,
    request: StateRequest,
) -> schemas.LessonInteractionHistory:
    thread_summary = await models.Thread.get_by_id_for_class_with_interaction_mode(
        request.state["db"], int(class_id), int(thread_id)
    )
    if thread_summary is None:
        raise HTTPException(status_code=404, detail="Thread not found")
    if thread_summary.interaction_mode == schemas.InteractionMode.LECTURE_VIDEO:
        thread = await models.Thread.get_by_id_for_class_with_lecture_video_context(
            request.state["db"], int(class_id), int(thread_id)
        )
        interaction_model = models.LectureVideoInteraction
        lesson_state = thread.lecture_video_state if thread is not None else None
    elif thread_summary.interaction_mode == schemas.InteractionMode.LECTURE_SLIDES:
        thread = await models.Thread.get_by_id_for_class_with_lecture_slide_context(
            request.state["db"], int(class_id), int(thread_id)
        )
        interaction_model = models.LectureSlideInteraction
        lesson_state = thread.lecture_slide_state if thread is not None else None
    else:
        raise HTTPException(status_code=404, detail="Lesson thread not found.")

    if thread is None:
        raise HTTPException(status_code=404, detail="Thread not found")

    translated_questions = (
        {
            question.id: question
            for question in lecture_slide_runtime._SLIDE_ADAPTER.get_questions(thread)
        }
        if thread.interaction_mode == schemas.InteractionMode.LECTURE_SLIDES
        else {}
    )
    translated_options = {
        option.id: option
        for question in translated_questions.values()
        for option in question.options
    }
    interactions = await interaction_model.list_question_history_by_thread_id(
        request.state["db"], thread.id
    )
    reveal_all_correct_options = (
        lesson_state is not None and lesson_state.state.value == "completed"
    )
    answered_question_ids = {
        interaction.question_id
        for interaction in interactions
        if interaction.event_type.value == "answer_submitted"
        and interaction.question_id is not None
    }
    is_open_access = request.state["open_access"] is not None
    current_user_ids: list[int] = []
    is_supervisor = False
    if not is_open_access:
        user_id = request.state["session"].user.id
        current_user_ids = [user_id] + await models.User.get_previous_ids_by_id(
            request.state["db"], user_id
        )
        is_supervisor = (
            await request.state["authz"].check(
                [(f"user:{user_id}", "supervisor", f"class:{class_id}")]
            )
        )[0]
    users = {user.id: user for user in thread.users}

    return schemas.LessonInteractionHistory(
        interactions=[
            schemas.LessonInteractionHistoryItem(
                event_index=interaction.event_index,
                event_type=interaction.event_type.value,
                actor_name="Me"
                if is_open_access
                else display_name_for_thread_user(
                    thread,
                    interaction.actor_user_id,
                    users,
                    current_user_ids=current_user_ids,
                    is_supervisor=is_supervisor,
                ),
                question_id=interaction.question_id,
                question_text=translated_questions.get(
                    interaction.question_id, interaction.question
                ).question_text
                if interaction.question
                else None,
                question_options=(
                    [
                        schemas.LessonInteractionHistoryOption(
                            id=option.id,
                            option_text=option.option_text,
                            post_answer_text=(
                                option.post_answer_text or None
                                if option.id == interaction.option_id
                                else None
                            ),
                        )
                        for option in sorted(
                            translated_questions.get(
                                interaction.question_id, interaction.question
                            ).options,
                            key=lambda item: item.position,
                        )
                    ]
                    if (interaction.question)
                    else None
                ),
                correct_option_id=(
                    interaction.question.correct_option.id
                    if interaction.question
                    and interaction.question.correct_option
                    and (
                        reveal_all_correct_options
                        or interaction.question_id in answered_question_ids
                    )
                    else None
                ),
                option_id=interaction.option_id,
                option_text=translated_options.get(
                    interaction.option_id, interaction.option
                ).option_text
                if interaction.option
                else None,
                offset_ms=interaction.offset_ms,
                from_offset_ms=interaction.from_offset_ms,
                to_offset_ms=interaction.to_offset_ms,
                check_outcome=lesson_checks.outcome_for_interaction(interaction),
                created=interaction.created,
            )
            for interaction in interactions
        ]
    )


@v1.get(
    "/class/{class_id}/thread/{thread_id}/lesson/history",
    dependencies=[Depends(Authz("can_view", "thread:{thread_id}"))],
    response_model=schemas.LessonInteractionHistory,
)
async def get_lesson_history(
    class_id: str,
    thread_id: str,
    request: StateRequest,
):
    return await _get_lesson_history(class_id, thread_id, request)


@v1.get(
    "/class/{class_id}/thread/{thread_id}/recording",
    dependencies=[
        Depends(
            Authz("can_view", "thread:{thread_id}"),
        )
    ],
    response_class=StreamingResponse,
)
async def get_thread_recording(
    class_id: str,
    thread_id: str,
    request: StateRequest,
):
    user_id = request.state["session"].user.id
    thread, is_supervisor_check = await asyncio.gather(
        get_thread_for_class(
            request.state["db"],
            class_id,
            int(thread_id),
            loader=models.Thread.get_by_id_with_users_voice_mode,
        ),
        request.state["authz"].check(
            [
                (
                    f"user:{user_id}",
                    "supervisor",
                    f"class:{class_id}",
                ),
            ]
        ),
    )

    if not thread.voice_mode_recording:
        raise HTTPException(
            status_code=404,
            detail="This thread does not have a recording.",
        )
    is_participant = user_id in [u.id for u in thread.users]
    if not (is_supervisor_check[0] or is_participant):
        raise HTTPException(
            status_code=403,
            detail="You do not have permission to view this recording.",
        )

    try:
        stream = await prefetch_stream(
            config.audio_store.store.get_file(thread.voice_mode_recording.recording_id),
            store_error=AudioStoreError,
            logger=logger,
            store_error_log="AudioStoreError while streaming recording; aborting stream.",
            unexpected_error_log="Unexpected error while streaming recording",
        )
        return StreamingResponse(
            stream,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": content_disposition(
                    "attachment", str(thread.voice_mode_recording)
                )
            },
        )
    except AudioStoreError:
        raise HTTPException(
            status_code=400,
            detail="Unable to retrieve the recording. It may not exist or has been deleted.",
        )
    except Exception:
        logger.exception("get_thread_recording: Exception occurred")
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred while retrieving the recording.",
        )


@v1.post(
    "/class/{class_id}/thread/{thread_id}/recording/transcribe",
    dependencies=[
        Depends(
            Authz("can_view", "thread:{thread_id}"),
        ),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.GenericStatus,
)
async def transcribe_thread_recording(
    class_id: str,
    thread_id: str,
    request: StateRequest,
    tasks: BackgroundTasks,
    thread: BoundVoiceThread,
    openai_client: VoiceThreadClient,
):
    user_id = request.state["session"].user.id
    is_supervisor_check = await request.state["authz"].check(
        [(f"user:{user_id}", "supervisor", f"class:{class_id}")]
    )

    if not thread.voice_mode_recording:
        raise HTTPException(
            status_code=404,
            detail="This thread does not have a recording.",
        )
    is_participant = user_id in [u.id for u in thread.users]
    if not (is_supervisor_check[0] or is_participant):
        raise HTTPException(
            status_code=403,
            detail="You do not have permission to transcribe this recording.",
        )

    tasks.add_task(
        safe_task,
        transcribe_thread_recording_and_email_link,
        openai_client,
        class_id,
        thread_id,
        user_id,
    )
    return {"status": "ok"}


@v1.get(
    "/class/{class_id}/thread/{thread_id}/recording/transcribe/download",
    dependencies=[
        Depends(
            Authz("can_view", "thread:{thread_id}"),
        )
    ],
)
async def redirect_to_transcription_download(
    class_id: str,
    thread_id: str,
    request: StateRequest,
):
    await get_thread_for_class(request.state["db"], class_id, thread_id)
    token = request.query_params.get("token")
    nowfn = get_now_fn(request)
    try:
        auth_token = decode_auth_token(token, nowfn=nowfn)
        sub_data = json.loads(auth_token.sub)
        requestor_user_id = sub_data["user_id"]
        download_name = sub_data["download_name"]
        if requestor_user_id != request.state["session"].user.id:
            return RedirectResponse(
                config.url(f"/group/{class_id}/manage?error_code=8"),
                status_code=303,
            )
        return StreamingResponse(
            config.artifact_store.store.get(download_name),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": content_disposition("attachment", download_name)
            },
        )
    except TimeException:
        return RedirectResponse(
            config.url(f"/group/{class_id}/manage?error_code=7"),
            status_code=303,
        )
    except ArtifactStoreError:
        return RedirectResponse(
            config.url(f"/group/{class_id}/manage?error_code=9"),
            status_code=303,
        )
    except (jwt.exceptions.PyJWTError, Exception):
        return RedirectResponse(
            config.url(f"/group/{class_id}/manage?error_code=6"),
            status_code=303,
        )


@v1.get(
    "/class/{class_id}/thread/{thread_id}/ci_messages",
    dependencies=[
        Depends(
            Authz("can_view", "thread:{thread_id}"),
        )
    ],
    response_model=schemas.CodeInterpreterMessages,
)
async def get_ci_messages(
    class_id: str,
    thread_id: str,
    request: StateRequest,
    thread: BoundThread,
    openai_client: ThreadClient,
    run_id: str,
    step_id: str,
):
    assistant, is_supervisor_check = await asyncio.gather(
        models.Assistant.get_by_id(request.state["db"], thread.assistant_id),
        request.state["authz"].check(
            [
                (
                    f"user:{request.state['session'].user.id}",
                    "supervisor",
                    f"class:{class_id}",
                ),
            ]
        ),
    )
    is_supervisor = is_supervisor_check[0]
    show_code_interpreter_code = is_supervisor or (
        assistant is not None and not assistant.hide_code_interpreter_code
    )
    show_code_interpreter_output = is_supervisor or (
        assistant is not None and not assistant.hide_code_interpreter_output
    )
    if thread.version <= 2:
        messages = await get_ci_messages_from_step(
            openai_client,
            thread.thread_id,
            run_id,
            step_id,
            show_code_interpreter_code=show_code_interpreter_code,
            show_code_interpreter_output=show_code_interpreter_output,
        )
        ci_call = await models.CodeInterpreterCall.get_by_step_id(
            request.state["db"], thread.id, step_id
        )
        if ci_call:
            for message in messages:
                message.metadata["ci_call_id"] = str(ci_call.id)
    else:
        raise HTTPException(status_code=400, detail="Invalid thread version")
    return {
        "ci_messages": messages,
    }


def _validate_activity_range(after: datetime | None, before: datetime | None) -> None:
    if after and before and after > before:
        raise HTTPException(
            status_code=400,
            detail="Start date must be before end date",
        )


async def _validate_export_assistant_ids(
    session: AsyncSession, class_id: int, assistant_ids: list[int] | None
) -> list[int] | None:
    if not assistant_ids:
        return None

    parsed_ids = list(dict.fromkeys(assistant_ids))
    if any(id_ <= 0 for id_ in parsed_ids):
        raise HTTPException(status_code=400, detail="Assistant IDs must be positive")

    class_assistant_ids = {
        assistant.id
        for assistant in await models.Assistant.get_by_class_id(session, class_id)
    }
    invalid_ids = [id_ for id_ in parsed_ids if id_ not in class_assistant_ids]
    if invalid_ids:
        raise HTTPException(
            status_code=400,
            detail="Assistant IDs must belong to this class",
        )

    return parsed_ids


@v1.post(
    "/class/{class_id}/export",
    dependencies=[Depends(Authz("supervisor", "class:{class_id}"))],
    response_model=schemas.GenericStatus,
)
async def export_class_threads(
    class_id: str,
    export_options: schemas.ThreadExportRequest,
    request: StateRequest,
    tasks: BackgroundTasks,
    openai_client: OpenAIClient,
):
    class_ = await models.Class.get_by_id(request.state["db"], int(class_id))
    if not class_:
        raise HTTPException(status_code=404, detail="Class not found")
    if class_.private:
        raise HTTPException(
            status_code=403,
            detail="Cannot export private classes",
        )
    _validate_activity_range(
        export_options.last_activity_after,
        export_options.last_activity_before,
    )
    include_only_assistant_ids = await _validate_export_assistant_ids(
        request.state["db"], int(class_id), export_options.assistant_ids
    )
    tasks.add_task(
        safe_task,
        export_class_threads_anonymized,
        openai_client,
        class_id,
        request.state["session"].user.id,
        include_only_assistant_ids=include_only_assistant_ids,
        last_activity_after=export_options.last_activity_after,
        last_activity_before=export_options.last_activity_before,
    )
    return {"status": "ok"}


@v1.post(
    "/class/{class_id}/copy",
    dependencies=[Depends(Authz("admin") | ClassInstitutionAdmin())],
    response_model=schemas.GenericStatus,
)
async def copy_class(
    class_id: str,
    copy_options: schemas.CopyClassRequest,
    request: StateRequest,
    tasks: BackgroundTasks,
    openai_client: OpenAIClient,
):
    class_ = await models.Class.get_by_id(request.state["db"], int(class_id))
    if not class_:
        raise HTTPException(status_code=404, detail="Class not found")

    target_institution_id = copy_options.institution_id or class_.institution_id
    can_create_class = await request.state["authz"].test(
        request.state["auth_user"],
        "can_create_class",
        f"institution:{target_institution_id}",
    )
    if not can_create_class:
        raise HTTPException(
            status_code=403,
            detail="You do not have permission to create a class in the target institution.",
        )

    copy_options.institution_id = target_institution_id
    if (
        copy_options.copy_assistants == "all"
        and copy_options.copy_users == "moderators"
    ):
        raise HTTPException(
            status_code=400,
            detail="Cannot copy only moderators when copying all assistants.",
        )
    tasks.add_task(
        safe_task,
        copy_group,
        copy_options,
        openai_client,
        class_id,
        request.state["session"].user.id,
    )
    return {"status": "ok"}


@v1.post(
    "/admin/migrate/assistants/model",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def migrate_models(
    req: schemas.AssistantModelUpgradeRequest,
    request: StateRequest,
    tasks: BackgroundTasks,
):
    tasks.add_task(
        safe_task, upgrade_assistants_model, req.deprecated_model, req.replacement_model
    )
    return {"status": "ok"}


@v1.get(
    "/admin/export/threads",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def export_class_threads_multiple_classes(
    data: schemas.MultipleClassThreadExportRequest,
    request: StateRequest,
    tasks: BackgroundTasks,
):
    _validate_activity_range(data.last_activity_after, data.last_activity_before)
    tasks.add_task(
        safe_task,
        export_threads_multiple_classes,
        data.class_ids,
        request.state["session"].user.id,
        data.include_user_emails,
        data.user_ids,
        data.user_emails,
        last_activity_after=data.last_activity_after,
        last_activity_before=data.last_activity_before,
    )
    return {"status": "ok"}


@v1.get(
    "/admin/{class_id}/lms",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.ClassLMSInfo,
)
async def get_class_lms_data(class_id: str, request: StateRequest):
    class_ = await models.Class.get_by_id(request.state["db"], int(class_id))
    if not class_:
        raise HTTPException(status_code=404, detail="Class not found")

    return class_


@v1.get(
    "/class/{class_id}/export/download",
    dependencies=[Depends(Authz("supervisor", "class:{class_id}"))],
)
async def redirect_to_export(class_id: str, request: StateRequest):
    token = request.query_params.get("token")
    nowfn = get_now_fn(request)
    try:
        auth_token = decode_auth_token(token, nowfn=nowfn)
        sub_data = json.loads(auth_token.sub)
        requestor_user_id = sub_data["user_id"]
        download_name = sub_data["download_name"]
        if requestor_user_id != request.state["session"].user.id:
            return RedirectResponse(
                config.url(f"/group/{class_id}/manage?error_code=8"),
                status_code=303,
            )
        return StreamingResponse(
            config.artifact_store.store.get(download_name),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": content_disposition("attachment", download_name)
            },
        )
    except TimeException:
        return RedirectResponse(
            config.url(f"/group/{class_id}/manage?error_code=7"),
            status_code=303,
        )
    except ArtifactStoreError:
        return RedirectResponse(
            config.url(f"/group/{class_id}/manage?error_code=9"),
            status_code=303,
        )
    except (jwt.exceptions.PyJWTError, Exception):
        return RedirectResponse(
            config.url(f"/group/{class_id}/manage?error_code=6"),
            status_code=303,
        )


@v1.get(
    "/class/{class_id}/thread/{thread_id}/messages",
    dependencies=[
        Depends(
            Authz("can_view", "thread:{thread_id}"),
        )
    ],
    response_model=schemas.ThreadMessages,
)
async def list_thread_messages(
    class_id: str,
    thread_id: str,
    request: StateRequest,
    thread: BoundThreadWithUsers,
    openai_client: ThreadWithUsersClient,
    limit: int = 20,
    before: str | None = None,
):
    if limit < 1:
        raise HTTPException(
            status_code=400,
            detail="Limit must be positive",
        )

    limit = min(limit, 100)

    if thread.lecture_slide_translation_id is not None:
        await request.state["db"].refresh(thread, ["lecture_slide_translation"])

    if thread.version <= 2:
        messages_task = openai_client.beta.threads.messages.list(
            thread.thread_id, limit=limit, order="asc", before=before
        )
        file_names_task = models.Thread.get_file_search_files(
            request.state["db"], thread.id
        )
        is_supervisor_check_task = request.state["authz"].check(
            [
                (
                    f"user:{request.state['session'].user.id}",
                    "supervisor",
                    f"class:{class_id}",
                ),
            ]
        )

        messages, file_names, is_supervisor_check = await asyncio.gather(
            messages_task,
            file_names_task,
            is_supervisor_check_task,
        )

        messages.data = [
            schemas.ThreadMessage.model_validate(message.model_dump())
            for message in messages.data
        ]

        current_user_ids = [
            request.state["session"].user.id
        ] + await models.User.get_previous_ids_by_id(
            request.state["db"], request.state["session"].user.id
        )
        if messages.data:
            users = {u.id: u.created for u in thread.users}

        is_supervisor = is_supervisor_check[0]
        is_current_user = False
        for message in messages.data:
            for content in message.content:
                if content.type == "text" and content.text.annotations:
                    for annotation in content.text.annotations:
                        if (
                            annotation.type == "file_citation"
                            and annotation.file_citation
                        ):
                            annotation.file_citation.file_name = file_names.get(
                                annotation.file_citation.file_id, "Unknown citation"
                            )
            user_id = message.metadata.pop("user_id", None)
            if not user_id:
                continue
            if int(user_id) in current_user_ids:
                is_current_user = True
                message.metadata["is_current_user"] = True
            else:
                message.metadata["is_current_user"] = False
            if user_id not in users:
                if is_current_user:
                    message.metadata["name"] = "Me"
                else:
                    message.metadata["name"] = "Unknown User"
            else:
                message.metadata["name"] = (
                    name(users[user_id])
                    if thread.display_user_info and is_supervisor
                    else "Anonymous User"
                    if thread.private
                    else pseudonym(thread, users[user_id])
                )

        placeholder_ci_calls = []
        # Only run the extra steps if code_interpreter is available
        if "code_interpreter" in thread.tools_available and messages.data:
            placeholder_ci_calls = await get_placeholder_ci_calls(
                request.state["db"],
                messages.data[0].assistant_id
                if messages.data[0].assistant_id
                else "None",
                thread.thread_id,
                thread.id,
                messages.data[0].created_at,
                messages.data[-1].created_at,
            )

        return {
            "messages": list(messages.data),
            "ci_messages": placeholder_ci_calls,
            "fs_messages": [],
            "ws_messages": [],
            "mcp_messages": [],
            "limit": limit,
            "has_more": messages.has_more,
        }
    elif thread.version == 3:
        run_limit = max(1, ceil(limit / 2))
        before_run_id: int | None = None
        if before is not None:
            try:
                before_run_id = int(before)
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail="Invalid before parameter",
                )

        run_ids, has_more_runs = await models.Run.get_run_window(
            request.state["db"],
            thread.id,
            run_limit,
            before_run_pk=before_run_id,
            order="asc",
        )

        if not run_ids:
            return {
                "messages": [],
                "ci_messages": [],
                "fs_messages": [],
                "ws_messages": [],
                "mcp_messages": [],
                "limit": limit,
                "has_more": False,
            }

        async def get_assistant(
            session: AsyncSession, id_: int | None, class_id: int = int(class_id)
        ) -> list[models.Assistant]:
            if id_ is None:
                return []
            assistant = await models.Assistant.get_by_id(session, id_)
            if not assistant or assistant.class_id != class_id:
                return []
            return [assistant]

        (
            [messages_v3, tool_calls_v3, reasoning_steps_v3],
            assistants,
            file_names,
            is_supervisor_check,
        ) = await asyncio.gather(
            models.Thread.list_messages_tool_calls(
                request.state["db"],
                thread.id,
                run_ids=run_ids,
                order="asc",
                include_hidden_messages=False,
            ),
            get_assistant(request.state["db"], thread.assistant_id),
            models.Thread.get_file_search_files(request.state["db"], thread.id),
            is_class_supervisor(request, class_id),
        )

        request_current_user_ids = await viewer_user_ids(request)
        is_open_access = request.state["open_access"] is not None
        users = {str(u.id): u for u in thread.users}

        is_supervisor = is_supervisor_check
        is_current_user = False

        if assistants and len(assistants) == 1:
            assistant = assistants[0]
        else:
            assistant = None

        show_reasoning_summaries = is_supervisor or (
            assistant and not assistant.hide_reasoning_summaries
        )
        show_file_search_queries = is_supervisor or (
            assistant and not assistant.hide_file_search_queries
        )
        show_file_search_result_quotes = is_supervisor or (
            assistant and not assistant.hide_file_search_result_quotes
        )
        show_file_search_document_names = is_supervisor or (
            assistant and not assistant.hide_file_search_document_names
        )
        show_web_search_sources = is_supervisor or (
            assistant
            and not assistant.hide_web_search_sources
            and not _is_lecture_lesson_mode(thread.interaction_mode)
        )
        show_web_search_actions = is_supervisor or (
            assistant
            and not assistant.hide_web_search_actions
            and not _is_lecture_lesson_mode(thread.interaction_mode)
        )
        show_mcp_server_call_details = is_supervisor or (
            assistant and not assistant.hide_mcp_server_call_details
        )
        show_code_interpreter_code = is_supervisor or (
            assistant is not None and not assistant.hide_code_interpreter_code
        )
        show_code_interpreter_output = is_supervisor or (
            assistant is not None and not assistant.hide_code_interpreter_output
        )

        thread_messages: list[schemas.ThreadMessage] = []
        placeholder_ci_calls = []
        file_search_calls: list[schemas.FileSearchMessage] = []
        file_search_results: dict[str, schemas.FileSearchToolAnnotationResult] = {}
        reasoning_messages: list[schemas.ReasoningMessage] = []
        web_search_calls: list[schemas.WebSearchMessage] = []
        mcp_messages: list[schemas.MCPMessage] = []
        for tool_call in tool_calls_v3:
            if tool_call.type == schemas.ToolCallType.CODE_INTERPRETER:
                tool_content = _code_interpreter_content_from_tool_call(
                    tool_call,
                    show_code=show_code_interpreter_code,
                    show_output=show_code_interpreter_output,
                )

                placeholder_ci_calls.append(
                    schemas.CodeInterpreterMessage(
                        id=str(tool_call.id),
                        assistant_id=str(thread.assistant_id)
                        if thread.assistant_id
                        else "",
                        created_at=tool_call.created.timestamp(),
                        content=tool_content,
                        metadata={},
                        object="thread.message",
                        role="assistant",
                        run_id=str(tool_call.run_id),
                        thread_id=str(thread.id),
                        output_index=tool_call.output_index,
                    )
                )
            elif tool_call.type == schemas.ToolCallType.FILE_SEARCH:
                for result in tool_call.results:
                    if file_search_results.get(result.file_id):
                        file_search_results[result.file_id].text += (
                            "\n\n <hr/> \n\n" + result.text
                        )
                    else:
                        file_search_results[result.file_id] = (
                            schemas.FileSearchToolAnnotationResult(
                                file_id=result.file_id,
                                filename=result.filename,
                                text=result.text,
                            )
                        )

                file_search_calls.append(
                    schemas.FileSearchMessage(
                        id=str(tool_call.id),
                        assistant_id=str(thread.assistant_id)
                        if thread.assistant_id
                        else "",
                        created_at=tool_call.created.timestamp(),
                        content=[
                            schemas.FileSearchCall(
                                step_id=str(tool_call.id),
                                type="file_search_call",
                                status=tool_call.status.value,
                                queries=json.loads(tool_call.queries)
                                if tool_call.queries and show_file_search_queries
                                else [],
                            )
                        ],
                        metadata={},
                        object="thread.message",
                        role="assistant",
                        run_id=str(tool_call.run_id),
                        thread_id=str(thread.id),
                        message_type="file_search_call",
                        output_index=tool_call.output_index,
                    )
                )
            elif tool_call.type == schemas.ToolCallType.WEB_SEARCH:
                action = (
                    tool_call.web_search_actions[0]
                    if tool_call.web_search_actions and show_web_search_actions
                    else None
                )

                if not action or not action.type:
                    action_obj = None
                else:
                    match action.type:
                        case schemas.WebSearchActionType.SEARCH:
                            sources = (
                                [
                                    ActionSearchSource(url=source.url or "", type="url")
                                    for source in action.sources
                                ]
                                if action and action.sources and show_web_search_sources
                                else []
                            )
                            action_obj = ActionSearch(
                                query=action.query or "",
                                type="search",
                                sources=sources,
                            )
                        case schemas.WebSearchActionType.FIND:
                            action_obj = ActionFind(
                                url=action.url or "",
                                pattern=action.pattern or "",
                                type="find_in_page",
                            )
                        case schemas.WebSearchActionType.OPEN_PAGE:
                            action_obj = ActionOpenPage(
                                url=action.url or "",
                                type="open_page",
                            )
                        case _:
                            action_obj = None

                web_search_calls.append(
                    schemas.WebSearchMessage(
                        id=str(tool_call.id),
                        assistant_id=str(thread.assistant_id)
                        if thread.assistant_id
                        else "",
                        created_at=tool_call.created.timestamp(),
                        content=[
                            schemas.WebSearchCall(
                                step_id=str(tool_call.id),
                                type="web_search_call",
                                status=tool_call.status.value,
                                action=action_obj,
                            )
                        ],
                        metadata={},
                        object="thread.message",
                        role="assistant",
                        run_id=str(tool_call.run_id),
                        thread_id=str(thread.id),
                        output_index=tool_call.output_index,
                        message_type="web_search_call",
                    )
                )
            elif tool_call.type == schemas.ToolCallType.MCP_SERVER:
                parsed_error: dict[str, Any] | str | None = None
                if tool_call.error and show_mcp_server_call_details:
                    try:
                        parsed_error = json.loads(tool_call.error)
                    except json.JSONDecodeError:
                        parsed_error = tool_call.error

                mcp_server = tool_call.mcp_server_tool
                mcp_messages.append(
                    schemas.MCPMessage(
                        id=str(tool_call.id),
                        assistant_id=str(thread.assistant_id)
                        if thread.assistant_id
                        else "",
                        created_at=tool_call.created.timestamp(),
                        content=[
                            schemas.MCPServerCall(
                                step_id=str(tool_call.id),
                                type="mcp_server_call",
                                server_label=mcp_server.server_label
                                if mcp_server
                                else "",
                                server_name=mcp_server.display_name
                                if mcp_server
                                else None,
                                tool_name=tool_call.mcp_tool_name,
                                arguments=tool_call.mcp_arguments
                                if show_mcp_server_call_details
                                else None,
                                output=tool_call.mcp_output
                                if show_mcp_server_call_details
                                else None,
                                error=parsed_error,
                                status=tool_call.status.value,
                            )
                        ],
                        metadata={},
                        object="thread.message",
                        role="assistant",
                        run_id=str(tool_call.run_id),
                        thread_id=str(thread.id),
                        message_type="mcp_server_call",
                        output_index=tool_call.output_index,
                    )
                )
            elif tool_call.type == schemas.ToolCallType.MCP_LIST_TOOLS:
                parsed_error_list_tools: dict[str, Any] | str | None = None
                if tool_call.error and show_mcp_server_call_details:
                    try:
                        parsed_error_list_tools = json.loads(tool_call.error)
                    except json.JSONDecodeError:
                        parsed_error_list_tools = tool_call.error

                mcp_tools: list[schemas.MCPListToolsTool] = []
                if show_mcp_server_call_details:
                    for tool in tool_call.mcp_tools_listed:
                        try:
                            input_schema = (
                                json.loads(tool.input_schema)
                                if tool.input_schema
                                else None
                            )
                        except json.JSONDecodeError:
                            input_schema = None
                        try:
                            annotations = (
                                json.loads(tool.annotations)
                                if tool.annotations
                                else None
                            )
                        except json.JSONDecodeError:
                            annotations = None

                        mcp_tools.append(
                            schemas.MCPListToolsTool(
                                name=tool.name,
                                description=tool.description,
                                input_schema=input_schema,
                                annotations=annotations,
                            )
                        )

                mcp_server = tool_call.mcp_server_tool
                mcp_messages.append(
                    schemas.MCPMessage(
                        id=str(tool_call.id),
                        assistant_id=str(thread.assistant_id)
                        if thread.assistant_id
                        else "",
                        created_at=tool_call.created.timestamp(),
                        content=[
                            schemas.MCPListToolsCall(
                                step_id=str(tool_call.id),
                                type="mcp_list_tools_call",
                                server_label=mcp_server.server_label
                                if mcp_server
                                else "",
                                server_name=mcp_server.display_name
                                if mcp_server
                                else None,
                                tools=mcp_tools,
                                error=parsed_error_list_tools,
                                status=tool_call.status.value,
                            )
                        ],
                        metadata={},
                        object="thread.message",
                        role="assistant",
                        run_id=str(tool_call.run_id),
                        thread_id=str(thread.id),
                        message_type="mcp_list_tools_call",
                        output_index=tool_call.output_index,
                    )
                )

        for reasoning_step in reasoning_steps_v3:
            reasoning_messages.append(
                schemas.ReasoningMessage(
                    id=str(reasoning_step.id),
                    assistant_id=str(thread.assistant_id)
                    if thread.assistant_id
                    else "",
                    created_at=reasoning_step.created.timestamp(),
                    content=[
                        schemas.ReasoningCall(
                            step_id=reasoning_step.reasoning_id
                            or str(reasoning_step.id),
                            type="reasoning",
                            summary=[
                                schemas.ReasoningSummaryPart(
                                    id=part.id,
                                    summary_text=part.summary_text,
                                    part_index=part.part_index,
                                )
                                for part in (
                                    reasoning_step.summary_parts
                                    if show_reasoning_summaries
                                    else []
                                )
                            ],
                            status=reasoning_step.status,
                            thought_for=reasoning_step.thought_for,
                        )
                    ],
                    metadata={},
                    object="thread.message",
                    message_type="reasoning",
                    role="assistant",
                    run_id=str(reasoning_step.run_id),
                    thread_id=str(thread.id),
                    output_index=reasoning_step.output_index,
                )
            )

        allowed_message_ids = allowed_assistant_message_ids(
            messages_v3, tool_calls_v3, reasoning_steps_v3
        )

        for message in messages_v3:
            if message.role == "assistant" and message.id not in allowed_message_ids:
                logger.info(
                    "RESPONSES_MULTI_MESSAGE_LIST_MESSAGES_SKIP: Skipping consecutive assistant message with run_id %s",
                    message.run_id,
                )
                continue
            _message = schemas.ThreadMessage(
                id=str(message.id),
                thread_id=str(thread.id),
                assistant_id=str(thread.assistant_id) if thread.assistant_id else "",
                created_at=message.created.timestamp(),
                object="thread.message",
                role=message.role.value,
                content=[],
                status=message.message_status.value
                if message.message_status != "pending"
                else "in_progress",
                run_id=str(message.run_id) if message.run_id else None,
                output_index=message.output_index,
                metadata={
                    key: value
                    for key, value in (message.message_metadata or {}).items()
                    if key
                    in {
                        "check_attempt_id",
                        "check_question",
                        "check_question_id",
                        "check_question_number",
                        "check_outcome",
                    }
                },
            )
            attachments: list[Attachment] = []
            attachments_dict: dict[str, list[dict[str, str]]] = {}
            for attachment in message.file_search_attachments:
                attachments_dict.setdefault(attachment.file_id, []).append(
                    {"type": "file_search"}
                )

            for attachment in message.code_interpreter_attachments:
                attachments_dict.setdefault(attachment.file_id, []).append(
                    {"type": "code_interpreter"}
                )
            for file_id, tools in attachments_dict.items():
                attachments.append({"file_id": file_id, "tools": tools})

            _message.attachments = attachments
            for content in message.content:
                match content.type:
                    case schemas.MessagePartType.INPUT_TEXT:
                        _message.content.append(
                            schemas.ThreadTextContentBlock(
                                text=schemas.ThreadText(
                                    value=content.text, annotations=[]
                                ),
                                type="text",
                            )
                        )
                    case schemas.MessagePartType.INPUT_IMAGE:
                        _message.content.append(
                            ImageFileContentBlock(
                                type="image_file",
                                image_file=ImageFile(
                                    file_id=content.input_image_file_id,
                                ),
                            )
                        )
                    case schemas.MessagePartType.OUTPUT_TEXT:
                        _annotations: list[Annotation] = []
                        _file_ids_file_citation_annotation: set[str] = set()
                        if content.annotations:
                            for annotation in content.annotations:
                                if (
                                    annotation.type
                                    == schemas.AnnotationType.FILE_CITATION
                                    and show_file_search_document_names
                                ):
                                    _file_record = file_search_results.get(
                                        annotation.file_id
                                    )
                                    if _file_record:
                                        if (
                                            annotation.file_id
                                            not in _file_ids_file_citation_annotation
                                        ):
                                            _file_ids_file_citation_annotation.add(
                                                annotation.file_id
                                            )
                                            _file_citation = FileCitationAnnotation(
                                                end_index=annotation.end_index or 0,
                                                start_index=annotation.start_index or 0,
                                                file_citation=FileCitation(
                                                    file_id=_file_record.file_id,
                                                    file_name=_file_record.filename,
                                                    quote=_file_record.text
                                                    if show_file_search_result_quotes
                                                    else "",
                                                ),
                                                text="responses_v3",
                                                type="file_citation",
                                            )
                                            _annotations.append(_file_citation)
                                elif (
                                    annotation.type == schemas.AnnotationType.FILE_PATH
                                    or (
                                        annotation.type
                                        == schemas.AnnotationType.CONTAINER_FILE_CITATION
                                        and not annotation.vision_file_id
                                    )
                                ):
                                    _annotations.append(
                                        FilePathAnnotation(
                                            type="file_path",
                                            end_index=annotation.end_index,
                                            start_index=annotation.start_index,
                                            file_path=FilePath(
                                                file_id=str(
                                                    annotation.file_object_id
                                                    or annotation.file_id
                                                ),
                                            ),
                                            text=annotation.text or "",
                                        )
                                    )
                                elif (
                                    annotation.type
                                    == schemas.AnnotationType.CONTAINER_FILE_CITATION
                                    and annotation.vision_file_id
                                ):
                                    _message.content.insert(
                                        0,
                                        ImageFileContentBlock(
                                            image_file=ImageFile(
                                                file_id=annotation.vision_file_id,
                                            ),
                                            type="image_file",
                                        ),
                                    )
                                elif (
                                    annotation.type
                                    == schemas.AnnotationType.URL_CITATION
                                ):
                                    _annotations.append(
                                        AnnotationURLCitation(
                                            type="url_citation",
                                            end_index=annotation.end_index or 0,
                                            start_index=annotation.start_index or 0,
                                            url=annotation.url or "",
                                            title=annotation.title or "",
                                            text=annotation.text or "",
                                        )
                                    )

                        _message.content.append(
                            schemas.ThreadTextContentBlock(
                                type="text",
                                text=schemas.ThreadText(
                                    value=_display_message_part_text_for_thread(
                                        thread, message, content
                                    ),
                                    annotations=_annotations,
                                ),
                            )
                        )
                        _append_followup_suggestions_for_thread(
                            thread, message, content, _message.content
                        )

            if not message.user_id:
                if is_open_access and message.role == schemas.MessageRole.USER:
                    _message.metadata = {
                        **(_message.metadata or {}),
                        "is_current_user": True,
                        "name": "Me",
                    }
                thread_messages.append(_message)
                continue

            if int(message.user_id) in request_current_user_ids:
                is_current_user = True
                _message.metadata = {
                    **(_message.metadata or {}),
                    "is_current_user": True,
                }
            else:
                _message.metadata = {
                    **(_message.metadata or {}),
                    "is_current_user": False,
                }

            if str(message.user_id) not in users:
                if is_current_user:
                    _message.metadata["name"] = "Me"
                else:
                    _message.metadata["name"] = "Unknown User"
            else:
                message_user = users[str(message.user_id)]
                if (
                    thread.display_user_info
                    and is_supervisor
                    and not message_user.anonymous_link_id
                ):
                    _message.metadata["name"] = name(message_user) or "Unknown User"
                elif thread.private:
                    _message.metadata["name"] = "Anonymous User"
                else:
                    _message.metadata["name"] = pseudonym(thread, message_user)
            thread_messages.append(_message)

        return {
            "messages": thread_messages,
            "ci_messages": [],
            "fs_messages": file_search_calls,
            "ws_messages": web_search_calls,
            "mcp_messages": mcp_messages,
            "reasoning_messages": reasoning_messages,
            "limit": limit,
            "has_more": has_more_runs,
        }
    else:
        raise HTTPException(status_code=400, detail="Invalid thread version")


@v1.get(
    "/class/{class_id}/thread/{thread_id}/details",
    dependencies=[Depends(Authz("admin", "class:{class_id}"))],
)
async def get_thread_details(
    class_id: str,
    thread_id: str,
    request: StateRequest,
):
    thread = await get_thread_for_class(
        request.state["db"],
        class_id,
        int(thread_id),
        loader=models.Thread.get_by_id_extended_details,
    )

    coalesced = []
    for run in thread.runs:
        for msg in run.messages:
            msg._kind = "message"  # transient attribute, not persisted
            coalesced.append(msg)

        for tool_call in run.tool_calls:
            tool_call._kind = "tool_call"
            coalesced.append(tool_call)

        for step in run.reasoning_steps:
            step._kind = "reasoning_step"
            coalesced.append(step)
    coalesced.sort(key=lambda x: getattr(x, "output_index", 0))

    return {
        "conversation_items": coalesced,
        "thread": thread,
    }


@v1.get(
    "/class/{class_id}/thread/{thread_id}/last_run",
    dependencies=[
        Depends(Authz("can_view", "thread:{thread_id}")),
    ],
    response_model=schemas.ThreadRun,
)
async def get_last_run(
    class_id: str,
    thread_id: str,
    request: StateRequest,
    thread: BoundThread,
    openai_client: ThreadClient,
    block: bool = True,
):
    TIMEOUT = 60  # seconds

    if thread.version <= 2:
        # Streaming is not supported right now, so we need to poll to get the last run.
        # https://platform.openai.com/docs/assistants/how-it-works/runs-and-run-steps
        runs = [
            r
            async for r in await openai_client.beta.threads.runs.list(
                thread.thread_id, limit=1, order="desc"
            )
        ]

        if not runs:
            return {"thread": thread, "run": None}

        last_run = runs[0]

        if not block:
            return {"thread": thread, "run": last_run}

        t0 = time.monotonic()
        while last_run.status not in {
            "completed",
            "failed",
            "incomplete",
            "expired",
            "cancelled",
        }:
            if time.monotonic() - t0 > TIMEOUT:
                raise HTTPException(
                    status_code=504, detail="Timeout waiting for run to complete"
                )
            # Poll until the run is complete.
            await asyncio.sleep(1)
            try:
                last_run = await openai_client.beta.threads.runs.retrieve(
                    last_run.id, thread_id=thread.thread_id
                )
            except openai.APIConnectionError as e:
                logger.exception("Error connecting to OpenAI: %s", e)
                # Continue polling

        return {"thread": thread, "run": last_run}
    elif thread.version == 3:
        last_run = await models.Thread.get_latest_run_by_thread_id(
            request.state["db"], thread.id
        )

        if not last_run:
            return {"thread": thread, "run": None}

        if not block:
            return {"thread": thread, "run": last_run}

        t0 = time.monotonic()
        while last_run.status not in {
            schemas.RunStatus.COMPLETED,
            schemas.RunStatus.FAILED,
            schemas.RunStatus.INCOMPLETE,
        }:
            if time.monotonic() - t0 > TIMEOUT:
                raise HTTPException(
                    status_code=504, detail="Timeout waiting for run to complete"
                )
            # Poll until the run is complete.
            await asyncio.sleep(1)
            try:
                await request.state["db"].refresh(last_run)
            except Exception as e:
                logger.exception("Error refreshing run status: %s", e)
                # Continue polling

        return {"thread": thread, "run": last_run}
    else:
        raise HTTPException(status_code=400, detail="Invalid thread version")


@v1.get(
    "/threads/recent",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.Threads,
)
async def list_recent_threads(
    request: StateRequest, limit: int = 5, before: str | None = None
):
    if limit < 1:
        raise HTTPException(
            status_code=400,
            detail="Limit must be positive",
        )

    # Parse `before` timestamp if it was given
    current_latest_time: datetime | None = (
        datetime.fromisoformat(before) if before else None
    )
    thread_ids = await request.state["authz"].list(
        f"user:{request.state['session'].user.id}",
        "can_participate",
        "thread",
    )
    threads = await models.Thread.get_n_by_id(
        request.state["db"],
        thread_ids,
        limit,
        before=current_latest_time,
    )
    if not threads:
        return {"threads": []}

    class_ids = set(t.class_id for t in threads if t.class_id is not None)

    is_supervisor_in_class_check = await request.state["authz"].check(
        [
            (
                f"user:{request.state['session'].user.id}",
                "supervisor",
                f"class:{class_id}",
            )
            for class_id in class_ids
        ]
    )
    is_supervisor_dict = {
        class_id: is_supervisor
        for class_id, is_supervisor in zip(
            class_ids, is_supervisor_in_class_check, strict=False
        )
    }

    return {
        "threads": process_threads(
            threads, request.state["session"].user.id, is_supervisor_dict
        )
    }


@v1.get(
    "/threads",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.Threads,
)
async def list_all_threads(
    request: StateRequest,
    limit: int = 20,
    before: str | None = None,
    private: bool | None = None,
    class_id: int | None = None,
):
    if limit < 1:
        raise HTTPException(
            status_code=400,
            detail="Limit must be positive",
        )

    # Parse `before` timestamp if it was given
    current_latest_time: datetime | None = (
        datetime.fromisoformat(before) if before else None
    )

    # Normally we expect users either to be able to see a small number of threads.
    # A few users have access to a large number of threads. Currently, these two
    # cases require different query strategies.
    #
    # For low cardinality users, we can query the set of threads they can see from
    # the authz server and then pull them from the database.
    #
    # For high cardinality users, it's much faster to pull all threads from the database
    # and filter out the relative few they can't see.
    user_ref = f"user:{request.state['session'].user.id}"
    is_root_admin_coro = request.state["authz"].test(
        user_ref,
        "admin",
        request.state["authz"].root,
    )
    institution_admins_coro = request.state["authz"].list(
        user_ref,
        "admin",
        "institution",
    )
    is_root_admin, institution_admin_ids = await asyncio.gather(
        is_root_admin_coro, institution_admins_coro
    )
    expect_high_cardinality = is_root_admin or bool(institution_admin_ids)

    if expect_high_cardinality:
        logger.info("Using high-cardinality strategy for all_threads query")

        async def _batch_check_can_view(
            threads: list[models.Thread],
        ) -> list[models.Thread]:
            allows = await request.state["authz"].check(
                [
                    (
                        user_ref,
                        "can_view",
                        f"thread:{t.id}",
                    )
                    for t in threads
                ]
            )
            return [t for t, allow in zip(threads, allows, strict=False) if allow]

        threads = await models.Thread.get_n(
            request.state["db"],
            n=limit,
            before=current_latest_time,
            class_id=class_id,
            private=private,
            filter_batch=_batch_check_can_view,
        )
    else:
        logger.info("Using low-cardinality strategy for all_threads query")
        thread_ids = await request.state["authz"].list(
            user_ref,
            "can_view",
            "thread",
        )
        logger.info("/threads: FGA Returned %s thread_ids", len(thread_ids))
        threads = await models.Thread.get_n_by_id(
            request.state["db"],
            thread_ids,
            limit,
            before=current_latest_time,
            private=private,
            class_id=class_id,
        )

    if not threads:
        return {"threads": []}

    class_ids = set(t.class_id for t in threads if t.class_id is not None)

    is_supervisor_in_class_check = await request.state["authz"].check(
        [
            (
                user_ref,
                "supervisor",
                f"class:{class_id}",
            )
            for class_id in class_ids
        ]
    )
    is_supervisor_dict = {
        class_id: is_supervisor
        for class_id, is_supervisor in zip(
            class_ids, is_supervisor_in_class_check, strict=False
        )
    }

    return {
        "threads": process_threads(
            threads, request.state["session"].user.id, is_supervisor_dict
        )
    }


@v1.get(
    "/class/{class_id}/threads",
    dependencies=[Depends(Authz("can_view", "class:{class_id}"))],
    response_model=schemas.Threads,
)
async def list_threads(
    class_id: str, request: StateRequest, limit: int = 20, before: str | None = None
):
    if limit < 1:
        raise HTTPException(
            status_code=400,
            detail="Limit must be positive",
        )

    # Parse `before` timestamp if it was given
    current_latest_time: datetime | None = (
        datetime.fromisoformat(before) if before else None
    )
    can_view_coro = request.state["authz"].list(
        f"user:{request.state['session'].user.id}",
        "can_view",
        "thread",
    )
    in_class_coro = request.state["authz"].list(
        f"class:{class_id}",
        "parent",
        "thread",
    )
    can_view, in_class = await asyncio.gather(can_view_coro, in_class_coro)
    thread_ids = list(set(can_view) & set(in_class))
    threads = await models.Thread.get_n_by_id(
        request.state["db"],
        thread_ids,
        limit,
        before=current_latest_time,
        class_id=int(class_id),
    )

    if not threads:
        return {"threads": []}

    class_ids = set(t.class_id for t in threads if t.class_id is not None)

    is_supervisor_in_class_check = await request.state["authz"].check(
        [
            (
                f"user:{request.state['session'].user.id}",
                "supervisor",
                f"class:{class_id}",
            )
            for class_id in class_ids
        ]
    )
    is_supervisor_dict = {
        class_id: is_supervisor
        for class_id, is_supervisor in zip(
            class_ids, is_supervisor_in_class_check, strict=False
        )
    }

    return {
        "threads": process_threads(
            threads, request.state["session"].user.id, is_supervisor_dict
        )
    }


@v1.post(
    "/class/{class_id}/thread/audio",
    dependencies=[
        Depends(Authz("can_create_thread", "class:{class_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.ThreadWithOptionalToken,
)
async def create_audio_thread(
    class_id: str,
    req: schemas.CreateAudioThread,
    request: StateRequest,
    openai_client: OpenAIClient,
):
    thread = None

    assistant = await get_assistant_for_interaction(request, class_id, req.assistant_id)

    anonymous_session: models.AnonymousSession | None = None
    anonymous_user: models.User | None = None

    anonymous_session_with_logged_in_user = False
    parties_ids = req.parties or []
    if (
        request.state["session"].user is not None
        and request.state["session"].status != schemas.SessionStatus.ANONYMOUS
    ):
        anonymous_session_with_logged_in_user = True
        if request.state["session"].user.id not in parties_ids:
            parties_ids.append(request.state["session"].user.id)

    if assistant.interaction_mode != schemas.InteractionMode.VOICE:
        raise HTTPException(
            status_code=400,
            detail="This assistant is not compatible with this thread creation endpoint. Provide a voice assistant.",
        )

    await ensure_model_available(openai_client, assistant.model)

    if request.state["is_anonymous"]:
        anonymous_session = await models.AnonymousSession.create(
            request.state["db"],
            str(uuid.uuid7()),
            user_id=request.state["anonymous_session"].user.id,
        )
        anonymous_user = anonymous_session.user

    class_ = None
    if assistant.version <= 2:
        try:
            thread, class_, parties = await asyncio.gather(
                openai_client.beta.threads.create(
                    metadata={
                        "user_id": str(request.state["session"].user.id),
                    },
                ),
                models.Class.get_by_id(request.state["db"], int(class_id)),
                models.User.get_all_by_id(request.state["db"], parties_ids),
            )
        except openai.InternalServerError:
            logger.exception("Error creating thread")
            if thread:
                await openai_client.beta.threads.delete(thread.id)
            raise HTTPException(
                status_code=503,
                detail="OpenAI is experiencing issues so we can't create your conversation right now. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
            )
        except (openai.APIError, Exception):
            logger.exception("Error creating thread")
            if thread:
                await openai_client.beta.threads.delete(thread.id)
            raise HTTPException(
                status_code=400,
                detail="Something went wrong while creating your conversation. Please try again later. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
            )
        if not thread:
            raise HTTPException(
                status_code=500,
                detail="We faced an error while creating your conversation. Please try again later. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
            )
    elif assistant.version == 3:
        try:
            class_, parties = await asyncio.gather(
                models.Class.get_by_id(request.state["db"], int(class_id)),
                models.User.get_all_by_id(request.state["db"], parties_ids),
            )
        except (openai.APIError, Exception):
            logger.exception("Error creating thread")
            raise HTTPException(
                status_code=400,
                detail="Something went wrong while creating your conversation. Please try again later. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
            )
    else:
        raise HTTPException(
            status_code=400,
            detail="Invalid assistant version",
        )

    if not class_:
        if thread:
            await openai_client.beta.threads.delete(thread.id)
        raise HTTPException(
            status_code=404,
            detail="Class not found",
        )

    all_parties = parties or []
    if anonymous_user:
        all_parties.append(anonymous_user)
    new_thread = {
        "name": "Audio Conversation",
        "input_moderation_enabled": bool(assistant.input_moderation_enabled),
        "class_id": int(class_id),
        "private": True if all_parties else False,
        "interaction_mode": "voice",
        "users": all_parties,
        "thread_id": thread.id if thread else None,
        "anonymous_sessions": [anonymous_session] if anonymous_session else [],
        "conversation_id": req.conversation_id,
        "assistant_id": req.assistant_id,
        "vector_store_id": None,
        "code_interpreter_file_ids": [],
        "image_file_ids": [],
        "tools_available": json.dumps([]),
        "version": assistant.version,
        "last_activity": func.now(),
        "instructions": format_instructions(
            assistant.instructions,
            assistant.use_latex,
            assistant.use_image_descriptions,
            use_mermaid=assistant.use_mermaid,
            use_svg=assistant.use_svg,
            disable_prompt_randomization=assistant.disable_prompt_randomization,
            thread_id=thread.id if thread else None,
            user_id=request.state["session"].user.id,
        ),
        "timezone": req.timezone,
        "display_user_info": assistant.should_record_user_information
        and not class_.private,
        "prevent_user_thread_deletion": (
            assistant.prevent_user_thread_deletion
            and assistant.should_record_user_information
            and not class_.private
        ),
    }

    result: None | models.Thread = None
    try:
        result = await models.Thread.create(request.state["db"], new_thread)
        if assistant.version == 3:
            result.instructions = format_instructions(
                assistant.instructions,
                assistant.use_latex,
                assistant.use_image_descriptions,
                use_mermaid=assistant.use_mermaid,
                use_svg=assistant.use_svg,
                disable_prompt_randomization=assistant.disable_prompt_randomization,
                thread_id=result.id,
                user_id=request.state["session"].user.id,
            )
            request.state["db"].add(result)
            await request.state["db"].flush()
            await request.state["db"].refresh(result)

        grants = [
            (f"class:{class_id}", "parent", f"thread:{result.id}"),
        ] + [(f"user:{p.id}", "party", f"thread:{result.id}") for p in parties]
        if anonymous_session:
            grants.extend(
                [
                    (
                        f"anonymous_user:{anonymous_session.session_token}",
                        "anonymous_party",
                        f"thread:{result.id}",
                    ),
                    (
                        f"anonymous_user:{anonymous_session.session_token}",
                        "can_upload_user_files",
                        f"class:{class_id}",
                    ),
                ]
            )
            if anonymous_session_with_logged_in_user:
                grants.append(
                    (
                        f"user:{request.state['session'].user.id}",
                        "anonymous_party",
                        f"thread:{result.id}",
                    )
                )
        await request.state["authz"].write(grant=grants)

        return {
            "thread": result,
            "session_token": anonymous_session.session_token
            if anonymous_session
            else None,
        }
    except Exception as e:
        logger.exception("Error creating thread")
        if thread:
            # If the thread was created, delete it
            await openai_client.beta.threads.delete(thread.id)
        if result:
            # Delete users-threads mapping
            for user in result.users:
                result.users.remove(user)
            await result.delete(request.state["db"])
        raise e


@v1.post(
    "/class/{class_id}/thread/lecture",
    dependencies=[
        Depends(Authz("can_create_thread", "class:{class_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.ThreadWithOptionalToken,
)
async def create_lecture_thread(
    class_id: str,
    req: schemas.CreateLectureThread,
    request: StateRequest,
):
    assistant = await get_assistant_for_interaction(
        request, class_id, req.assistant_id, load_lecture_context=True
    )

    anonymous_session: models.AnonymousSession | None = None
    anonymous_user: models.User | None = None

    anonymous_session_with_logged_in_user = False
    parties_ids = req.parties or []
    if (
        request.state["session"].user is not None
        and request.state["session"].status != schemas.SessionStatus.ANONYMOUS
    ):
        anonymous_session_with_logged_in_user = True
        if request.state["session"].user.id not in parties_ids:
            parties_ids.append(request.state["session"].user.id)

    if assistant.interaction_mode not in (
        schemas.InteractionMode.LECTURE_VIDEO,
        schemas.InteractionMode.LECTURE_SLIDES,
    ):
        raise HTTPException(
            status_code=400,
            detail="This assistant is not compatible with this thread creation endpoint. Provide a lecture video or lecture slides assistant.",
        )

    if runtime_model_cache_enabled():
        billing = await models.Class.get_api_key(request.state["db"], int(class_id))
        if billing and billing.api_key_obj is not None:
            try:
                openai_client = get_openai_client_from_api_key(billing.api_key_obj)
            except GetOpenAIClientException as exc:
                raise HTTPException(
                    status_code=exc.code or 400, detail=exc.detail
                ) from exc
            await ensure_model_available(openai_client, assistant.model)

    if request.state["is_anonymous"]:
        anonymous_session = await models.AnonymousSession.create(
            request.state["db"],
            str(uuid.uuid7()),
            user_id=request.state["anonymous_session"].user.id,
        )
        anonymous_user = anonymous_session.user

    target = await lecture_threads.resolve_lecture_thread_target(
        request.state["db"], assistant, req.language_code
    )

    class_, parties = await asyncio.gather(
        models.Class.get_by_id(request.state["db"], int(class_id)),
        models.User.get_all_by_id(request.state["db"], parties_ids),
    )

    if not class_:
        raise HTTPException(
            status_code=404,
            detail="Class not found",
        )
    all_parties = parties or []
    if anonymous_user:
        all_parties.append(anonymous_user)

    result: None | models.Thread = None
    try:
        try:
            result = await lecture_threads.create_lecture_thread(
                request.state["db"],
                assistant=assistant,
                class_=class_,
                target=target,
                users=all_parties,
                anonymous_session=anonymous_session,
                timezone=req.timezone,
                conversation_id=req.conversation_id,
            )
        except interactive_lesson_runtime.InteractiveLessonRuntimeError as err:
            if target.is_slide_lesson:
                _raise_lecture_slide_runtime_http_error(err)
            _raise_lecture_video_runtime_http_error(err)

        grants = [
            (f"class:{class_id}", "parent", f"thread:{result.id}"),
        ] + [(f"user:{p.id}", "party", f"thread:{result.id}") for p in parties]
        if anonymous_session:
            grants.extend(
                [
                    (
                        f"anonymous_user:{anonymous_session.session_token}",
                        "anonymous_party",
                        f"thread:{result.id}",
                    ),
                    (
                        f"anonymous_user:{anonymous_session.session_token}",
                        "can_upload_user_files",
                        f"class:{class_id}",
                    ),
                ]
            )
            if anonymous_session_with_logged_in_user:
                grants.append(
                    (
                        f"user:{request.state['session'].user.id}",
                        "anonymous_party",
                        f"thread:{result.id}",
                    )
                )
        await request.state["authz"].write_safe(grant=grants)

        return {
            "thread": result,
            "session_token": anonymous_session.session_token
            if anonymous_session
            else None,
        }
    except HTTPException:
        logger.exception("Error creating thread")
        if result:
            # Delete users-threads mapping
            for user in result.users:
                result.users.remove(user)
            await result.delete(request.state["db"])
        raise
    except Exception as e:
        logger.exception("Error creating thread")
        if result:
            # Delete users-threads mapping
            for user in result.users:
                result.users.remove(user)
            await result.delete(request.state["db"])
        raise HTTPException(
            status_code=400,
            detail="Something went wrong while creating your Lecture presentation. Please try again later. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
        ) from e


@v1.post(
    "/class/{class_id}/thread",
    dependencies=[
        Depends(Authz("can_create_thread", "class:{class_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.ThreadWithOptionalToken,
)
async def create_thread(
    class_id: str,
    req: schemas.CreateThread,
    request: StateRequest,
    openai_client: OpenAIClient,
):
    vector_store_id = None
    vector_store_object_id = None
    tool_resources: ToolResources = {}

    assistant = await get_assistant_for_interaction(request, class_id, req.assistant_id)

    await get_attachment_files_for_class(
        request.state["db"],
        class_id,
        (req.file_search_file_ids or [])
        + (req.code_interpreter_file_ids or [])
        + (req.vision_file_ids or []),
    )

    if assistant.interaction_mode in (
        schemas.InteractionMode.LECTURE_VIDEO,
        schemas.InteractionMode.LECTURE_SLIDES,
        schemas.InteractionMode.VOICE,
    ):
        raise HTTPException(
            status_code=400,
            detail="This assistant requires a dedicated thread creation endpoint.",
        )

    await ensure_model_available(openai_client, assistant.model)

    if assistant.assistant_should_message_first and req.message:
        raise HTTPException(
            status_code=400,
            detail="The assistant you selected is configured to message first. Please do not include a message in your request.",
        )

    if not assistant.assistant_should_message_first and not req.message:
        raise HTTPException(
            status_code=400,
            detail="Please include a message in your request.",
        )

    if not req.message and (
        req.vision_file_ids or req.file_search_file_ids or req.code_interpreter_file_ids
    ):
        raise HTTPException(
            status_code=400,
            detail="You must provide a message if you are uploading files or images.",
        )

    # Check if user file uploads are allowed for this assistant
    if not assistant.allow_user_file_uploads and (
        req.file_search_file_ids or req.code_interpreter_file_ids
    ):
        raise HTTPException(
            status_code=403,
            detail="You can't upload files with this assistant. Remove the files and try again.",
        )

    if not assistant.allow_user_image_uploads and req.vision_file_ids:
        raise HTTPException(
            status_code=403,
            detail="You can't upload photos with this assistant. Remove the photos and try again.",
        )

    class_ = await models.Class.get_by_id(request.state["db"], int(class_id))
    if not class_:
        raise HTTPException(
            status_code=404,
            detail="Class not found",
        )

    if req.file_search_file_ids:
        vector_store_id, vector_store_object_id = await create_vector_store(
            request.state["db"],
            openai_client,
            class_id,
            req.file_search_file_ids,
            type=schemas.VectorStoreType.THREAD,
            upload_to_oai=assistant.version == 3,
        )
        tool_resources["file_search"] = {"vector_store_ids": [vector_store_id]}

    vision_image_descriptions = None
    if req.vision_image_descriptions:
        vision_image_descriptions = generate_vision_image_descriptions_string(
            req.vision_image_descriptions
        )
    messageContent: MessageContentPartParam = [
        {
            "type": "text",
            "text": (req.message or "") + (vision_image_descriptions or ""),
        }
    ]

    attachments: list[Attachment] = []
    attachments_dict: dict[str, list[dict[str, str]]] = {}

    if req.file_search_file_ids:
        for file_id in req.file_search_file_ids:
            attachments_dict.setdefault(file_id, []).append({"type": "file_search"})

    if req.code_interpreter_file_ids:
        for file_id in req.code_interpreter_file_ids:
            attachments_dict.setdefault(file_id, []).append(
                {"type": "code_interpreter"}
            )

    for file_id, tools in attachments_dict.items():
        attachments.append({"file_id": file_id, "tools": tools})

    if req.vision_file_ids:
        [
            messageContent.append({"type": "image_file", "image_file": {"file_id": id}})
            for id in req.vision_file_ids
        ]

    thread = None

    anonymous_session: models.AnonymousSession | None = None
    anonymous_user: models.User | None = None
    if request.state["is_anonymous"]:
        anonymous_session = await models.AnonymousSession.create(
            request.state["db"],
            str(uuid.uuid7()),
            user_id=request.state["anonymous_session"].user.id,
        )
        anonymous_user = anonymous_session.user

    anonymous_session_with_logged_in_user = False
    parties_ids = req.parties or []
    if (
        request.state["session"].user is not None
        and request.state["session"].status != schemas.SessionStatus.ANONYMOUS
    ):
        anonymous_session_with_logged_in_user = True
        if request.state["session"].user.id not in parties_ids:
            parties_ids.append(request.state["session"].user.id)

    metadata: dict[str, str | int] = {
        "user_id": str(request.state["session"].user.id),
    }

    if request.state["anonymous_share_token"] is not None:
        metadata["share_token"] = str(request.state["anonymous_share_token"])
    if anonymous_session is not None:
        metadata["anonymous_session_token"] = str(anonymous_session.session_token)

    tools_export = req.model_dump(include={"tools_available"})

    if assistant.version <= 2:
        try:
            thread, parties, thread_name = await asyncio.gather(
                openai_client.beta.threads.create(
                    messages=[
                        {
                            "metadata": metadata,
                            "role": "user",
                            "content": messageContent,
                            "attachments": attachments,
                        }
                    ]
                    if req.message
                    else [],
                    tool_resources=tool_resources,
                ),
                models.User.get_all_by_id(request.state["db"], parties_ids),
                get_initial_thread_conversation_name(
                    openai_client,
                    request.state["db"],
                    req.message,
                    req.vision_file_ids,
                    class_id,
                    response_safety_identifier=request.state[
                        "response_safety_identifier"
                    ],
                ),
            )
        except openai.InternalServerError:
            logger.exception("Error creating thread")
            if vector_store_id:
                await openai_client.vector_stores.delete(vector_store_id)
            if thread:
                await openai_client.beta.threads.delete(thread.id)
            raise HTTPException(
                status_code=503,
                detail="OpenAI is experiencing issues so we can't create your conversation right now. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
            )
        except (openai.APIError, Exception):
            logger.exception("Error creating thread")
            if vector_store_id:
                await openai_client.vector_stores.delete(vector_store_id)
            if thread:
                await openai_client.beta.threads.delete(thread.id)
            raise HTTPException(
                status_code=400,
                detail="Something went wrong while creating your conversation. Please try again later. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
            )

        if not thread:
            if vector_store_id:
                await openai_client.vector_stores.delete(vector_store_id)
            raise HTTPException(
                status_code=500,
                detail="We faced an error while creating your conversation. Please try again later. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
            )
    elif assistant.version == 3:
        try:
            parties, thread_name = await asyncio.gather(
                models.User.get_all_by_id(request.state["db"], parties_ids),
                get_initial_thread_conversation_name(
                    openai_client,
                    request.state["db"],
                    req.message,
                    req.vision_file_ids,
                    class_id,
                    response_safety_identifier=request.state[
                        "response_safety_identifier"
                    ],
                ),
            )
        except openai.InternalServerError:
            logger.exception("Error creating thread")
            if vector_store_id:
                await openai_client.vector_stores.delete(vector_store_id)
            raise HTTPException(
                status_code=503,
                detail="OpenAI is experiencing issues so we can't create your conversation right now. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
            )
        except (openai.APIError, Exception):
            logger.exception("Error creating thread")
            if vector_store_id:
                await openai_client.vector_stores.delete(vector_store_id)
            raise HTTPException(
                status_code=400,
                detail="Something went wrong while creating your conversation. Please try again later. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
            )
    else:
        if vector_store_id:
            await openai_client.vector_stores.delete(vector_store_id)
        raise HTTPException(
            status_code=400,
            detail="Unsupported assistant version.",
        )
    all_parties = parties or []
    if anonymous_user:
        all_parties.append(anonymous_user)
    new_thread = {
        "name": thread_name,
        "input_moderation_enabled": bool(assistant.input_moderation_enabled),
        "class_id": int(class_id),
        "private": True if all_parties else False,
        "users": all_parties,
        "thread_id": thread.id if thread else None,
        "anonymous_sessions": [anonymous_session] if anonymous_session else [],
        "conversation_id": req.conversation_id,
        "assistant_id": req.assistant_id,
        "vector_store_id": vector_store_object_id,
        "code_interpreter_file_ids": req.code_interpreter_file_ids or [],
        "image_file_ids": req.vision_file_ids or [],
        "tools_available": json.dumps(tools_export["tools_available"] or []),
        "version": assistant.version,
        "last_activity": func.now(),
        "instructions": format_instructions(
            assistant.instructions,
            assistant.use_latex,
            assistant.use_image_descriptions,
            use_mermaid=assistant.use_mermaid,
            use_svg=assistant.use_svg,
            disable_prompt_randomization=assistant.disable_prompt_randomization,
            thread_id=thread.id if thread and thread.id else None,
            user_id=request.state["session"].user.id,
        )
        if thread and thread.id
        else None,
        "timezone": req.timezone,
        "display_user_info": assistant.should_record_user_information
        and not class_.private,
        "prevent_user_thread_deletion": (
            assistant.prevent_user_thread_deletion
            and assistant.should_record_user_information
            and not class_.private
        ),
    }

    thread_db_record: None | models.Thread = None
    try:
        thread_db_record = await models.Thread.create(request.state["db"], new_thread)

        mcp_tool_ids = await models.Assistant.get_mcp_tool_ids_by_assistant_id(
            request.state["db"], assistant.id
        )
        if mcp_tool_ids:
            await models.Thread.add_mcp_server_tools(
                request.state["db"], thread_db_record.id, mcp_tool_ids
            )

        if assistant.version == 3:
            thread_db_record.instructions = format_instructions(
                assistant.instructions,
                assistant.use_latex,
                assistant.use_image_descriptions,
                use_mermaid=assistant.use_mermaid,
                use_svg=assistant.use_svg,
                disable_prompt_randomization=assistant.disable_prompt_randomization,
                thread_id=thread_db_record.id,
                user_id=request.state["session"].user.id,
            )
            tasks_to_run = []

            async def empty_file_list() -> list[models.File]:
                return []

            if req.code_interpreter_file_ids:
                tasks_to_run.append(
                    models.File.get_all_by_file_id(
                        request.state["db"],
                        req.code_interpreter_file_ids,
                        class_id=int(class_id),
                    )
                )
            else:
                tasks_to_run.append(empty_file_list())  # placeholder

            if req.file_search_file_ids:
                tasks_to_run.append(
                    models.File.get_all_by_file_id(
                        request.state["db"],
                        req.file_search_file_ids,
                        class_id=int(class_id),
                    )
                )
            else:
                tasks_to_run.append(empty_file_list())  # placeholder

            code_interpreter_files, file_search_files = await asyncio.gather(
                *tasks_to_run
            )

            messageContentParts: list[models.MessagePart] = []
            part_index = 0
            for part in messageContent:
                if part["type"] == "text":
                    messageContentParts.append(
                        models.MessagePart(
                            part_index=part_index,
                            type=schemas.MessagePartType.INPUT_TEXT,
                            text=part["text"],
                        )
                    )
                elif part["type"] == "image_file":
                    messageContentParts.append(
                        models.MessagePart(
                            part_index=part_index,
                            type=schemas.MessagePartType.INPUT_IMAGE,
                            input_image_file_id=part["image_file"]["file_id"],
                        )
                    )
                part_index += 1

            run_messages = [
                _current_datetime_context_message(
                    thread_id=thread_db_record.id,
                    output_index=0,
                    timezone=thread_db_record.timezone,
                )
            ]
            if messageContentParts:
                run_messages.append(
                    models.Message(
                        thread_id=thread_db_record.id,
                        output_index=1,
                        message_status=schemas.MessageStatus.COMPLETED,
                        role=schemas.MessageRole.USER,
                        user_id=request.state["session"].user.id,
                        content=messageContentParts,
                        file_search_attachments=file_search_files,
                        code_interpreter_attachments=code_interpreter_files,
                    )
                )

            run = models.Run.for_thread(
                thread_db_record,
                status=schemas.RunStatus.PENDING,
                creator_id=request.state["session"].user.id,
                assistant_id=assistant.id,
                model=assistant.model,
                verbosity=assistant.verbosity,
                reasoning_effort=assistant.reasoning_effort,
                temperature=assistant.temperature,
                tools_available=thread_db_record.tools_available,
                instructions=thread_db_record.instructions,
                messages=run_messages,
            )

            request.state["db"].add(run)
            await request.state["db"].flush()

            if mcp_tool_ids:
                await models.Run.add_mcp_server_tools(
                    request.state["db"], run.id, mcp_tool_ids
                )

        grants = [
            (f"class:{class_id}", "parent", f"thread:{thread_db_record.id}"),
        ] + [
            (f"user:{p.id}", "party", f"thread:{thread_db_record.id}") for p in parties
        ]
        revokes = []
        if anonymous_session:
            grants.extend(
                [
                    (
                        f"anonymous_user:{anonymous_session.session_token}",
                        "anonymous_party",
                        f"thread:{thread_db_record.id}",
                    ),
                    (
                        f"anonymous_user:{anonymous_session.session_token}",
                        "can_upload_user_files",
                        f"class:{class_id}",
                    ),
                ]
            )
            if anonymous_session_with_logged_in_user:
                grants.append(
                    (
                        f"user:{request.state['session'].user.id}",
                        "anonymous_party",
                        f"thread:{thread_db_record.id}",
                    )
                )
            if (
                req.file_search_file_ids
                or req.code_interpreter_file_ids
                or req.vision_file_ids
            ):
                all_file_ids = (
                    (req.file_search_file_ids or [])
                    + (req.code_interpreter_file_ids or [])
                    + (req.vision_file_ids or [])
                )
                files = await models.File.get_all_by_file_id(
                    request.state["db"], all_file_ids, class_id=int(class_id)
                )
                for file in files:
                    grants.append(
                        (
                            f"anonymous_user:{anonymous_session.session_token}",
                            "owner",
                            f"user_file:{file.id}",
                        )
                    )
                    # Revoke can_delete permission from the anonymous link
                    # now that the file is associated with an anonymous session
                    if (
                        request.state["anonymous_share_token"]
                        and file.anonymous_link_id == request.state["anonymous_link_id"]
                    ):
                        revokes.append(
                            (
                                f"anonymous_link:{request.state['anonymous_share_token']}",
                                "can_delete",
                                f"user_file:{file.id}",
                            )
                        )

                    file.anonymous_session_id = anonymous_session.id
                    request.state["db"].add(file)
                if files:
                    await request.state["db"].flush()

        await request.state["authz"].write_safe(grant=grants, revoke=revokes)

        return {
            "thread": thread_db_record,
            "session_token": anonymous_session.session_token
            if anonymous_session
            else None,
        }
    except Exception as e:
        logger.exception("Error creating thread")
        if vector_store_id:
            await openai_client.vector_stores.delete(vector_store_id)
        if thread:
            await openai_client.beta.threads.delete(thread.id)
        if thread_db_record:
            await thread_db_record.delete(request.state["db"])
        raise e


@v1.post(
    "/class/{class_id}/thread/{thread_id}/run",
    dependencies=[
        Depends(Authz("can_participate", "thread:{thread_id}")),
        Depends(ClassNotArchived()),
    ],
)
async def create_run(
    class_id: str,
    thread_id: str,
    request: StateRequest,
    context: BoundRunContext,
    openai_client: RunClient,
    req: schemas.CreateThreadRunRequest = Body(default=None),
):
    thread, asst = context
    mcp_tool_ids = await models.Thread.get_mcp_tool_ids_by_thread_id(
        request.state["db"], thread.id
    )

    _ensure_lecture_video_thread_version(thread)

    if thread.version == 3:
        try:
            thread = await get_thread_for_class(
                request.state["db"], class_id, int(thread_id), for_update=True
            )
            last_run = await models.Thread.get_latest_run_by_thread_id(
                request.state["db"], thread.id
            )
            await _ensure_thread_accepts_turn(request, thread.id)
            file_search_file_ids: list[str] = []

            if last_run and last_run.status == schemas.RunStatus.PENDING:
                run_to_complete = last_run
                if run_to_complete.model is None:
                    run_to_complete.model = asst.model
                file_search_file_ids = (
                    await models.Run.get_file_search_files_from_messages(
                        request.state["db"], last_run.id
                    )
                )
            elif last_run is None or (
                last_run
                and last_run.status
                in {
                    schemas.RunStatus.COMPLETED,
                    schemas.RunStatus.FAILED,
                    schemas.RunStatus.INCOMPLETE,
                }
            ):
                await _ensure_thread_instructions_migrated(
                    request.state["db"],
                    thread,
                    asst,
                    request.state["session"].user.id,
                )

                thread.input_moderation_enabled = bool(asst.input_moderation_enabled)
                run_to_complete = models.Run.for_thread(
                    thread,
                    status=schemas.RunStatus.PENDING,
                    creator_id=request.state["session"].user.id,
                    assistant_id=asst.id,
                    model=asst.model,
                    reasoning_effort=asst.reasoning_effort,
                    temperature=asst.temperature,
                    tools_available=thread.tools_available,
                    instructions=_build_run_instructions(
                        thread, asst, request.state["session"].user.id
                    ),
                    verbosity=asst.verbosity,
                )
                request.state["db"].add(run_to_complete)
                await request.state["db"].flush()
                await request.state["db"].refresh(run_to_complete)
                file_search_file_ids = []
            else:
                raise HTTPException(
                    status_code=409,
                    detail="OpenAI is still processing your last request. We're fetching the latest status...",
                )

            async def get_vector_store_id_by_id_or_none(
                db: AsyncSession, vector_store_id: int | None
            ) -> str | None:
                if vector_store_id:
                    return await models.VectorStore.get_vector_store_id_by_id(
                        db, vector_store_id
                    )
                return None

            [
                file_names,
                thread_vector_store_id,
                assistant_vector_store_id,
                code_interpreter_file_ids,
                is_supervisor_check,
            ] = await asyncio.gather(
                models.Thread.get_file_search_files(request.state["db"], thread.id),
                get_vector_store_id_by_id_or_none(
                    request.state["db"], thread.vector_store_id
                ),
                get_vector_store_id_by_id_or_none(
                    request.state["db"], asst.vector_store_id
                ),
                models.Thread.get_code_interpreter_file_obj_ids_including_assistant(
                    request.state["db"], thread.id, asst.id
                ),
                request.state["authz"].check(
                    [
                        (
                            f"user:{request.state['session'].user.id}",
                            "supervisor",
                            f"class:{class_id}",
                        )
                    ]
                ),
            )

            is_supervisor = is_supervisor_check[0]
            mcp_server_tools_by_server_label: dict[str, models.MCPServerTool] = {}

            if mcp_tool_ids:
                mcp_server_tools = await models.Run.add_mcp_server_tools_return_tools(
                    request.state["db"], run_to_complete.id, mcp_tool_ids
                )
                for tool in mcp_server_tools:
                    if tool.enabled:
                        mcp_server_tools_by_server_label[tool.server_label] = tool

            run_to_complete.status = schemas.RunStatus.QUEUED
            request.state["db"].add(run_to_complete)
            await request.state["db"].flush()
            await request.state["db"].refresh(run_to_complete)

            blocked = await _moderate_run_input(request, openai_client, run_to_complete)
            if blocked is not None:
                return blocked
            stream = run_response(
                openai_client,
                run=run_to_complete,
                class_id=class_id,
                interaction_mode=thread.interaction_mode,
                file_names=file_names,
                assistant_vector_store_id=assistant_vector_store_id,
                thread_vector_store_id=thread_vector_store_id,
                attached_file_search_file_ids=file_search_file_ids,
                code_interpreter_file_ids=code_interpreter_file_ids,
                mcp_server_tools_by_server_label=mcp_server_tools_by_server_label,
                user_auth=request.state["auth_user"],
                anonymous_user_auth=request.state["anonymous_session_token_auth"],
                anonymous_link_auth=request.state["anonymous_share_token_auth"],
                anonymous_session_id=request.state["anonymous_session_id"],
                anonymous_link_id=request.state["anonymous_link_id"],
                response_safety_identifier=request.state["response_safety_identifier"],
                show_file_search_document_names=is_supervisor
                or not asst.hide_file_search_document_names,
                show_file_search_queries=is_supervisor
                or not asst.hide_file_search_queries,
                show_file_search_result_quotes=is_supervisor
                or not asst.hide_file_search_result_quotes,
                show_reasoning_summaries=is_supervisor
                or not asst.hide_reasoning_summaries,
                show_web_search_sources=is_supervisor
                or (
                    not asst.hide_web_search_sources
                    and not _is_lecture_lesson_mode(thread.interaction_mode)
                ),
                show_web_search_actions=is_supervisor
                or (
                    not asst.hide_web_search_actions
                    and not _is_lecture_lesson_mode(thread.interaction_mode)
                ),
                show_code_interpreter_code=is_supervisor
                or not asst.hide_code_interpreter_code,
                show_code_interpreter_output=is_supervisor
                or not asst.hide_code_interpreter_output,
                show_mcp_server_call_details=is_supervisor
                or not asst.hide_mcp_server_call_details,
                lecture_video_dual_text_mode=_lecture_lesson_dual_text_enabled(thread),
                lecture_video_followups_mode=_lecture_lesson_followups_enabled(thread),
                omit_message_ids=_is_lecture_lesson_mode(thread.interaction_mode),
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.exception("Error running thread")
            raise HTTPException(
                status_code=500,
                detail="We faced an error while sending your message. " + str(e),
            )
    elif thread.version <= 2:
        try:
            file_names = await models.Thread.get_file_search_files(
                request.state["db"], thread.id
            )
            vector_store_id = (
                await models.VectorStore.get_vector_store_id_by_id(
                    request.state["db"], thread.vector_store_id
                )
                if thread.vector_store_id
                else None
            )
            is_supervisor_check = await request.state["authz"].check(
                [
                    (
                        f"user:{request.state['session'].user.id}",
                        "supervisor",
                        f"class:{class_id}",
                    )
                ]
            )
            is_supervisor = is_supervisor_check[0]

            # One-time migration for threads that don't have instructions set
            if not thread.instructions:
                logger.info(
                    "Thread %s does not have instructions set, migrating from assistant instructions",
                    thread.id,
                )
                thread.instructions = format_instructions(
                    asst.instructions,
                    asst.use_latex,
                    asst.use_image_descriptions,
                    use_mermaid=asst.use_mermaid,
                    use_svg=asst.use_svg,
                    disable_prompt_randomization=asst.disable_prompt_randomization,
                    thread_id=thread.thread_id,
                    user_id=request.state["session"].user.id,
                )
                request.state["db"].add(thread)
                await request.state["db"].flush()
                await request.state["db"].refresh(thread)

            stream = run_thread(
                openai_client,
                class_id=class_id,
                thread_id=thread.thread_id,
                local_thread_id=thread.id,
                assistant_id=asst.assistant_id,
                message=[],
                file_names=file_names,
                vector_store_id=vector_store_id,
                instructions=inject_timestamp_to_instructions(
                    thread.instructions, req.timezone if req else thread.timezone
                ),
                user_auth=request.state["auth_user"],
                anonymous_user_auth=request.state["anonymous_session_token_auth"],
                show_code_interpreter_code=is_supervisor
                or not asst.hide_code_interpreter_code,
                show_code_interpreter_output=is_supervisor
                or not asst.hide_code_interpreter_output,
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.exception("Error running thread")
            raise HTTPException(
                status_code=500,
                detail="We faced an error while sending your message. " + str(e),
            )
    else:
        raise HTTPException(
            status_code=400,
            detail="Invalid thread version",
        )

    return StreamingResponse(stream, media_type="text/event-stream")


@v1.post(
    "/class/{class_id}/thread/{thread_id}",
    dependencies=[
        Depends(Authz("can_participate", "thread:{thread_id}")),
        Depends(ClassNotArchived()),
    ],
)
async def send_message(
    class_id: str,
    thread_id: str,
    data: schemas.NewThreadMessage,
    request: StateRequest,
    context: BoundMessageContext,
    openai_client: MessageClient,
):
    mcp_tool_ids: list[int] = []
    try:
        thread, asst = context
        if request.state["open_access"] is not None and (
            data.file_search_file_ids
            or data.code_interpreter_file_ids
            or data.vision_file_ids
            or data.vision_image_descriptions
        ):
            raise OpenAccessError(
                403, "open_access_uploads_disabled", "File uploads are disabled."
            )
        open_access_settings = (
            config.open_access if request.state["open_access"] is not None else None
        )
        if (
            open_access_settings is not None
            and len(data.message) > open_access_settings.limits.message_max_characters
        ):
            raise OpenAccessError(
                400, "open_access_message_too_long", "Your message is too long."
            )
        await get_attachment_files_for_class(
            request.state["db"],
            class_id,
            (data.file_search_file_ids or [])
            + (data.code_interpreter_file_ids or [])
            + (data.vision_file_ids or []),
        )

        _ensure_lecture_video_thread_version(thread)
        if thread.tools_available and "mcp_server" in thread.tools_available:
            mcp_tool_ids = await models.Thread.get_mcp_tool_ids_by_thread_id(
                request.state["db"], thread.id
            )

        tool_resources: ToolResources = {}

        await ensure_model_available(openai_client, asst.model)

        if asst.version is not None and thread.version < asst.version:
            raise HTTPException(
                status_code=409,
                detail="You are using an older version of this assistant. Start a new chat to continue.",
            )

        if thread.version <= 2:
            last_runs_result = await openai_client.beta.threads.runs.list(
                thread.thread_id, limit=1, order="desc"
            )
            last_run = last_runs_result.data[0] if last_runs_result.data else None

            if not last_run:
                raise HTTPException(
                    status_code=500,
                    detail="OpenAI was unable to process your request. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
                )

            if last_run.status not in {
                "completed",
                "failed",
                "incomplete",
                "expired",
                "cancelled",
            }:
                raise HTTPException(
                    status_code=409,
                    detail="OpenAI is still processing your last request. We're fetching the latest status...",
                )
        elif thread.version == 3:
            thread = await get_thread_for_class(
                request.state["db"], class_id, int(thread_id), for_update=True
            )
            last_run = await models.Thread.get_latest_run_by_thread_id(
                request.state["db"], thread.id
            )

            if not last_run and not _allows_first_message_without_prior_run(thread):
                raise HTTPException(
                    status_code=500,
                    detail="We're having trouble fetching information about this conversation. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
                )
            await _ensure_thread_accepts_turn(request, thread.id)

            if last_run and last_run.status in {
                schemas.RunStatus.QUEUED,
                schemas.RunStatus.PENDING,
                schemas.RunStatus.IN_PROGRESS,
            }:
                raise HTTPException(
                    status_code=409,
                    detail="OpenAI is still processing your last request. We're fetching the latest status...",
                )
            if open_access_settings is not None:
                if not open_access_usage.priced(asst.model):
                    audit.audit("oa.unpriced_model", model=asst.model)
                    raise open_access_limits.limit_error("open_access_capacity")
                try:
                    await open_access_limits.reserve_turn(
                        open_access_settings,
                        request.state["open_access"].principal,
                        thread.id,
                        get_now_fn(request)(),
                    )
                except OpenAccessError as exc:
                    if exc.error_code in open_access_limits.QUOTA_CODES and (
                        await lesson_checks.pass_pending_check(
                            request.state["db"], thread, None
                        )
                    ):
                        await request.state["db"].commit()
                    raise
        else:
            raise HTTPException(
                status_code=400,
                detail="Invalid thread version",
            )
    except HTTPException:
        raise
    except Exception as e:
        logger.exception("Error sending message to thread: %s", e)
        raise HTTPException(
            status_code=500,
            detail="We faced an error while sending your message. Please try again later. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
        )

    try:
        # Check if user file uploads are allowed for this assistant
        if not asst.allow_user_file_uploads and (
            data.file_search_file_ids or data.code_interpreter_file_ids
        ):
            raise HTTPException(
                status_code=403,
                detail="You can't upload files with this assistant. Remove the files and try again.",
            )

        if not asst.allow_user_image_uploads and data.vision_file_ids:
            raise HTTPException(
                status_code=403,
                detail="You can't upload photos with this assistant. Remove the photos and try again.",
            )
        lecture_chat_prep: Any | None = None

        # Generate the title before adding this turn's messages to the transcript.
        if thread.interaction_mode not in {
            schemas.InteractionMode.LECTURE_VIDEO,
            schemas.InteractionMode.LECTURE_SLIDES,
        } and (thread.user_message_ct == 3 or thread.name is None):
            thread.name = await get_thread_conversation_name(
                openai_client,
                request.state["db"],
                data,
                str(thread.id) if thread.version == 3 else thread.thread_id,
                class_id,
                thread_version=thread.version,
                response_safety_identifier=request.state["response_safety_identifier"],
            )

        if data.file_search_file_ids:
            if thread.vector_store_id:
                # Vector store already exists, update
                if thread.version == 3:
                    await append_vector_store_files(
                        request.state["db"],
                        openai_client,
                        thread.vector_store_id,
                        data.file_search_file_ids,
                        class_id=thread.class_id,
                    )
                else:
                    await add_vector_store_files_to_db(
                        request.state["db"],
                        thread.vector_store_id,
                        data.file_search_file_ids,
                        class_id=thread.class_id,
                    )
            else:
                # Store doesn't exist, create a new one
                # (empty, since we're adding files as attachments)
                # and relate files with new vector store
                vector_store_id, vector_store_object_id = await create_vector_store(
                    request.state["db"],
                    openai_client,
                    class_id,
                    data.file_search_file_ids,
                    type=schemas.VectorStoreType.THREAD,
                    upload_to_oai=thread.version == 3,
                )
                thread.vector_store_id = vector_store_object_id
                tool_resources["file_search"] = {"vector_store_ids": [vector_store_id]}

                existing_file_ids = [
                    file_id
                    async for file_id in models.Thread.get_file_ids_by_id(
                        request.state["db"], thread.id
                    )
                ]
                tool_resources["code_interpreter"] = {"file_ids": existing_file_ids}

                if thread.version <= 2:
                    try:
                        await openai_client.beta.threads.update(
                            thread.thread_id, tool_resources=tool_resources
                        )
                    except openai.BadRequestError as e:
                        raise HTTPException(
                            400,
                            get_details_from_api_error(
                                e, "OpenAI rejected this request"
                            ),
                        )

                thread.updated = func.now()

        if data.code_interpreter_file_ids:
            await models.Thread.add_code_interpreter_files(
                request.state["db"],
                thread.id,
                data.code_interpreter_file_ids,
                class_id=thread.class_id,
            )

        vision_image_descriptions = None
        if data.vision_image_descriptions:
            vision_image_descriptions = generate_vision_image_descriptions_string(
                data.vision_image_descriptions
            )

        messageContent: MessageContentPartParam = [
            {
                "type": "text",
                "text": data.message + (vision_image_descriptions or ""),
            }
        ]

        if data.vision_file_ids:
            await models.Thread.add_image_files(
                request.state["db"],
                thread.id,
                data.vision_file_ids,
                class_id=thread.class_id,
            )
            [
                messageContent.append(
                    {"type": "image_file", "image_file": {"file_id": id}}
                )
                for id in data.vision_file_ids
            ]

        thread.last_activity = func.now()
        thread.user_message_ct += 1

        await _ensure_thread_instructions_migrated(
            request.state["db"],
            thread,
            asst,
            request_user_id(request),
        )

        metrics.inbound_messages.inc(
            app=config.public_url,
            class_=int(class_id),
            user=request_user_id(request) or 0,
            thread=thread.thread_id or str(thread.id),
        )

        file_names = await models.Thread.get_file_search_files(
            request.state["db"], thread.id
        )
        thread_vector_store_id = (
            await models.VectorStore.get_vector_store_id_by_id(
                request.state["db"], thread.vector_store_id
            )
            if thread.vector_store_id
            else None
        )

        if thread.version <= 2:
            is_supervisor_check = await request.state["authz"].check(
                [
                    (
                        f"user:{request.state['session'].user.id}",
                        "supervisor",
                        f"class:{class_id}",
                    )
                ]
            )
            is_supervisor = is_supervisor_check[0]
            metadata: dict[str, str | int] = {
                "user_id": str(request.state["session"].user.id),
            }
            if request.state["anonymous_share_token"] is not None:
                metadata["share_token"] = str(request.state["anonymous_share_token"])
            if request.state["anonymous_session_token"] is not None:
                metadata["anonymous_session_token"] = str(
                    request.state["anonymous_session_token"]
                )
            # Create a generator that will stream chunks to the client.
            stream = run_thread(
                openai_client,
                class_id=class_id,
                thread_id=thread.thread_id,
                local_thread_id=thread.id,
                assistant_id=asst.assistant_id,
                message=messageContent,
                metadata=metadata,
                file_names=file_names,
                file_search_file_ids=data.file_search_file_ids,
                code_interpreter_file_ids=data.code_interpreter_file_ids,
                vector_store_id=thread_vector_store_id,
                instructions=inject_timestamp_to_instructions(
                    thread.instructions,
                    data.timezone if data.timezone else thread.timezone,
                ),
                user_auth=request.state["auth_user"],
                anonymous_user_auth=request.state["anonymous_session_token_auth"],
                show_code_interpreter_code=is_supervisor
                or not asst.hide_code_interpreter_code,
                show_code_interpreter_output=is_supervisor
                or not asst.hide_code_interpreter_output,
            )
        elif thread.version == 3:
            tasks_to_run = []

            async def empty_file_list() -> list[models.File]:
                return []

            if data.code_interpreter_file_ids:
                tasks_to_run.append(
                    models.File.get_all_by_file_id(
                        request.state["db"],
                        data.code_interpreter_file_ids,
                        class_id=int(class_id),
                    )
                )
            else:
                tasks_to_run.append(empty_file_list())  # placeholder

            if data.file_search_file_ids:
                tasks_to_run.append(
                    models.File.get_all_by_file_id(
                        request.state["db"],
                        data.file_search_file_ids,
                        class_id=int(class_id),
                    )
                )
            else:
                tasks_to_run.append(empty_file_list())  # placeholder

            (
                code_interpreter_files,
                file_search_files,
            ) = await asyncio.gather(*tasks_to_run)

            [
                is_supervisor_check,
                ci_all_files,
                prev_output_sequence,
            ] = await asyncio.gather(
                is_class_supervisor(request, class_id),
                models.Thread.get_code_interpreter_file_obj_ids_including_assistant(
                    request.state["db"], thread.id, asst.id
                ),
                models.Thread.get_max_output_sequence(request.state["db"], thread.id),
            )

            is_supervisor = is_supervisor_check

            if thread.interaction_mode == schemas.InteractionMode.LECTURE_VIDEO:
                lecture_chat_prep = await lecture_video_chat.prepare_lecture_chat_turn(
                    request=request,
                    openai_client=openai_client,
                    class_id=class_id,
                    thread=thread,
                    user_id=request.state["session"].user.id,
                    prev_output_sequence=prev_output_sequence,
                    lecture_video_playback_position_ms=(
                        data.lecture_video_playback_position_ms
                    ),
                )
            elif thread.interaction_mode == schemas.InteractionMode.LECTURE_SLIDES:
                lecture_chat_prep = await lecture_slide_chat.prepare_lecture_chat_turn(
                    request=request,
                    class_id=class_id,
                    thread=thread,
                    user_id=request_user_id(request),
                    prev_output_sequence=prev_output_sequence,
                    lecture_video_playback_position_ms=(
                        data.lecture_video_playback_position_ms
                    ),
                )

            check_attempt_id = (
                await lesson_checks.prepare_check(
                    request.state["db"],
                    thread,
                    lecture_chat_prep,
                    evaluation_instructions=asst.lecture_check_instructions,
                )
                if lecture_chat_prep is not None
                else None
            )

            # Resolve TTS credentials for lecture chat audio streaming.
            # Skip entirely when the client explicitly opted out of speech.
            tts_voice_id: str | None = None
            tts_api_key: str | None = None
            tts_voice_settings: dict[str, Any] | None = None
            tts_model_id = schemas.ElevenLabsTTSModel.FLASH_V2_5.value
            speech_allowed = (
                open_access_settings is None
                or await open_access_limits.speech_available(
                    open_access_settings,
                    request.state["open_access"].principal,
                    get_now_fn(request)(),
                )
            )
            if (
                speech_allowed
                and (check_attempt_id is not None or data.generate_speech is not False)
            ) and (
                (
                    thread.interaction_mode == schemas.InteractionMode.LECTURE_VIDEO
                    and thread.lecture_video_id
                )
                or (
                    thread.interaction_mode == schemas.InteractionMode.LECTURE_SLIDES
                    and thread.lecture_slide_deck_id
                )
            ):
                lesson_voice_id: str | None = None
                lecture_video = (
                    await models.LectureVideo.get_by_id(
                        request.state["db"], thread.lecture_video_id
                    )
                    if thread.interaction_mode == schemas.InteractionMode.LECTURE_VIDEO
                    else None
                )
                if lecture_video is not None:
                    lesson_voice_id = lecture_video.voice_id
                elif thread.lecture_slide_deck_id is not None:
                    lesson_voice_id = await request.state["db"].scalar(
                        select(models.LectureSlideDeck.voice_id).where(
                            models.LectureSlideDeck.id == thread.lecture_slide_deck_id
                        )
                    )
                normalized_lesson_voice_id = (lesson_voice_id or "").strip()
                if normalized_lesson_voice_id:
                    credential = (
                        await models.ClassCredential.get_by_class_id_and_purpose(
                            request.state["db"],
                            int(class_id),
                            schemas.ClassCredentialPurpose.LECTURE_VIDEO_NARRATION_TTS,
                        )
                    )
                    if credential and credential.api_key_obj:
                        live_chat_profile = profile_for(asst, "live_chat")
                        tts_voice_id = normalized_lesson_voice_id
                        tts_api_key = credential.api_key_obj.api_key
                        tts_model_id = live_chat_profile.model.value
                        tts_voice_settings = voice_settings_for_profile(
                            live_chat_profile
                        )

            show_reasoning_summaries = is_supervisor or (
                asst and not asst.hide_reasoning_summaries
            )
            show_file_search_queries = is_supervisor or (
                asst and not asst.hide_file_search_queries
            )
            show_file_search_result_quotes = is_supervisor or (
                asst and not asst.hide_file_search_result_quotes
            )
            show_file_search_document_names = is_supervisor or (
                asst and not asst.hide_file_search_document_names
            )
            show_web_search_sources = is_supervisor or (
                asst
                and not asst.hide_web_search_sources
                and not _is_lecture_lesson_mode(thread.interaction_mode)
            )
            show_web_search_actions = is_supervisor or (
                asst
                and not asst.hide_web_search_actions
                and not _is_lecture_lesson_mode(thread.interaction_mode)
            )
            show_mcp_server_call_details = is_supervisor or (
                asst and not asst.hide_mcp_server_call_details
            )

            messageContentParts: list[models.MessagePart] = []
            part_index = 0
            for part in messageContent:
                if part["type"] == "text":
                    messageContentParts.append(
                        models.MessagePart(
                            part_index=part_index,
                            type=schemas.MessagePartType.INPUT_TEXT,
                            text=part["text"],
                        )
                    )
                elif part["type"] == "image_file":
                    messageContentParts.append(
                        models.MessagePart(
                            part_index=part_index,
                            type=schemas.MessagePartType.INPUT_IMAGE,
                            input_image_file_id=part["image_file"]["file_id"],
                        )
                    )
                part_index += 1
            if lecture_chat_prep is not None:
                user_output_index = lecture_chat_prep.user_output_index
                run_messages = [*lecture_chat_prep.prepended_messages]
            else:
                user_output_index = prev_output_sequence + 2
                run_messages = [
                    _current_datetime_context_message(
                        thread_id=thread.id,
                        output_index=prev_output_sequence + 1,
                        timezone=data.timezone if data.timezone else thread.timezone,
                    )
                ]
            run_messages.append(
                models.Message(
                    thread_id=thread.id,
                    output_index=user_output_index,
                    message_status=schemas.MessageStatus.COMPLETED,
                    role=schemas.MessageRole.USER,
                    is_hidden=False,
                    user_id=request_user_id(request),
                    message_metadata=(
                        lecture_chat_prep.user_message_metadata
                        if lecture_chat_prep is not None
                        else None
                    ),
                    content=messageContentParts,
                    file_search_attachments=file_search_files,
                    code_interpreter_attachments=code_interpreter_files,
                )
            )

            thread.input_moderation_enabled = bool(asst.input_moderation_enabled) or (
                open_access_settings is not None
                and open_access_settings.input_moderation
            )
            run_to_complete = models.Run.for_thread(
                thread,
                status=schemas.RunStatus.PENDING,
                creator_id=request_user_id(request),
                assistant_id=asst.id,
                model=asst.model,
                reasoning_effort=asst.reasoning_effort,
                temperature=asst.temperature,
                tools_available=thread.tools_available,
                instructions=(
                    _build_run_instructions(thread, asst, request_user_id(request))
                    or ""
                )
                + (
                    "\n" + lecture_chat_prep.check_instructions
                    if lecture_chat_prep is not None
                    else ""
                ),
                verbosity=asst.verbosity,
                messages=run_messages,
            )

            mcp_server_tools_by_server_label: dict[str, models.MCPServerTool] = {}

            if mcp_tool_ids:
                mcp_server_tools = await models.Run.add_mcp_server_tools_return_tools(
                    request.state["db"], run_to_complete.id, mcp_tool_ids
                )
                for tool in mcp_server_tools:
                    if tool.enabled:
                        mcp_server_tools_by_server_label[tool.server_label] = tool

            request.state["db"].add(run_to_complete)
            await request.state["db"].flush()
            await request.state["db"].refresh(run_to_complete)

            assistant_vector_store_id = (
                await models.VectorStore.get_vector_store_id_by_id(
                    request.state["db"], asst.vector_store_id
                )
                if asst.vector_store_id
                else None
            )

            blocked = await _moderate_run_input(request, openai_client, run_to_complete)
            if blocked is not None:
                return blocked
            tts_usage = TTSUsage(tts_model_id if tts_voice_id else None)
            stream = run_response(
                openai_client,
                run=run_to_complete,
                class_id=class_id,
                interaction_mode=thread.interaction_mode,
                file_names=file_names,
                assistant_vector_store_id=assistant_vector_store_id,
                thread_vector_store_id=thread_vector_store_id,
                attached_file_search_file_ids=data.file_search_file_ids or [],
                code_interpreter_file_ids=ci_all_files,
                mcp_server_tools_by_server_label=mcp_server_tools_by_server_label,
                show_reasoning_summaries=show_reasoning_summaries,
                show_file_search_queries=show_file_search_queries,
                show_file_search_result_quotes=show_file_search_result_quotes,
                show_file_search_document_names=show_file_search_document_names,
                show_web_search_sources=show_web_search_sources,
                show_web_search_actions=show_web_search_actions,
                show_code_interpreter_code=is_supervisor
                or not asst.hide_code_interpreter_code,
                show_code_interpreter_output=is_supervisor
                or not asst.hide_code_interpreter_output,
                show_mcp_server_call_details=show_mcp_server_call_details,
                user_auth=request.state["auth_user"],
                anonymous_user_auth=request.state["anonymous_session_token_auth"],
                anonymous_link_auth=request.state["anonymous_share_token_auth"],
                anonymous_session_id=request.state["anonymous_session_id"],
                anonymous_link_id=request.state["anonymous_link_id"],
                response_safety_identifier=request.state["response_safety_identifier"],
                tts_voice_id=tts_voice_id,
                tts_api_key=tts_api_key,
                tts_voice_settings=tts_voice_settings,
                tts_model_id=tts_model_id,
                lecture_video_dual_text_mode=_lecture_lesson_dual_text_enabled(thread),
                lecture_video_followups_mode=_lecture_lesson_followups_enabled(thread),
                user_assistant_messages_only=(
                    lecture_chat_prep.user_assistant_messages_only
                    if lecture_chat_prep is not None
                    else False
                ),
                include_developer_messages=(
                    getattr(lecture_chat_prep, "include_developer_messages", False)
                    if lecture_chat_prep is not None
                    else False
                ),
                omit_message_ids=_is_lecture_lesson_mode(thread.interaction_mode),
                max_output_tokens=(
                    open_access_settings.limits.reply_max_output_tokens
                    if open_access_settings is not None
                    else None
                ),
                service_tier=(
                    open_access_settings.service_tier
                    if open_access_settings is not None
                    else None
                ),
                min_output_index=(
                    await open_access_history_start(
                        request.state["db"],
                        thread.id,
                        open_access_settings.limits.recent_exchanges,
                        check_attempt_id,
                    )
                    if open_access_settings is not None
                    else None
                ),
                on_tts_text=tts_usage.add if open_access_settings is not None else None,
                store=open_access_settings is None,
            )
            if check_attempt_id is not None:
                stream = _stream_lesson_check(
                    stream, run_to_complete.id, check_attempt_id
                )
            if open_access_settings is not None:
                stream = _stream_open_access_usage(
                    stream,
                    open_access_settings,
                    request.state["open_access"].principal,
                    run_to_complete.id,
                    tts_usage,
                    get_now_fn(request),
                )

        else:
            raise HTTPException(
                status_code=400,
                detail="Invalid thread version",
            )
    except HTTPException:
        raise
    except Exception:
        logger.exception("Error running thread")
        raise HTTPException(
            status_code=500,
            detail="We faced an error while sending your message. Please try again later.",
        )
    if request.state["open_access"] is not None:
        await request.state["db"].commit()
    return StreamingResponse(stream, media_type="text/event-stream")


@v1.post(
    "/class/{class_id}/thread/{thread_id}/publish",
    dependencies=[
        Depends(Authz("can_publish", "thread:{thread_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.GenericStatus,
)
async def publish_thread(class_id: str, thread_id: str, request: StateRequest):
    thread = await get_thread_for_class(request.state["db"], class_id, int(thread_id))
    thread.private = False
    request.state["db"].add(thread)
    await request.state["authz"].write_safe(
        grant=[(f"class:{class_id}#member", "can_view", f"thread:{thread_id}")]
    )
    return {"status": "ok"}


@v1.delete(
    "/class/{class_id}/thread/{thread_id}/publish",
    dependencies=[
        Depends(Authz("can_publish", "thread:{thread_id}")),
    ],
    response_model=schemas.GenericStatus,
)
async def unpublish_thread(class_id: str, thread_id: str, request: StateRequest):
    thread = await get_thread_for_class(request.state["db"], class_id, int(thread_id))
    thread.private = True
    request.state["db"].add(thread)
    await request.state["authz"].write_safe(
        revoke=[(f"class:{class_id}#member", "can_view", f"thread:{thread_id}")]
    )
    return {"status": "ok"}


@v1.delete(
    "/class/{class_id}/thread/{thread_id}/message/{message_id}/file/{file_id}",
    dependencies=[
        Depends(Authz("can_participate", "thread:{thread_id}")),
    ],
    response_model=schemas.GenericStatus,
)
async def remove_file_from_thread(
    class_id: str,
    thread_id: str,
    message_id: str,
    file_id: str,
    request: StateRequest,
    thread: BoundThread,
    openai_client: ThreadClient,
):
    if thread.version <= 2:
        message = await _get_assistants_api_message_by_id(
            openai_client,
            thread.thread_id,
            message_id,
        )
        attachment_tools = _assistants_api_message_attachment_tools(message, file_id)
        if not attachment_tools:
            raise HTTPException(status_code=404, detail="File not found")

        file = await models.File.get_by_file_id(
            request.state["db"], file_id, class_id=int(class_id)
        )
        if not file or _is_image_content_type(file.content_type):
            raise HTTPException(status_code=404, detail="File not found")
        if not _request_session_owns_uploaded_file(request, file):
            raise HTTPException(status_code=403, detail="You cannot delete this file")

        if (
            "file_search" in attachment_tools
            and not await models.Thread.thread_vector_store_contains_file(
                request.state["db"],
                thread.id,
                file.id,
            )
        ):
            raise HTTPException(status_code=404, detail="File not found")
        if (
            "code_interpreter" in attachment_tools
            and not await models.Thread.thread_code_interpreter_contains_file(
                request.state["db"],
                thread.id,
                file.id,
            )
        ):
            raise HTTPException(status_code=404, detail="File not found")

        remote_vector_store_id = None
        if "code_interpreter" in attachment_tools:
            await models.Thread.detach_file_from_thread_code_interpreter(
                request.state["db"], thread.id, file.id
            )
        if "file_search" in attachment_tools:
            await models.Thread.detach_file_from_thread_vector_store(
                request.state["db"], thread.id, file.id
            )
            if thread.vector_store_id:
                remote_vector_store_id = (
                    await models.VectorStore.get_vector_store_id_by_id(
                        request.state["db"], thread.vector_store_id
                    )
                )
    elif thread.version == 3:
        try:
            message_obj_id = int(message_id)
            file_obj_id = int(file_id)
        except ValueError:
            raise HTTPException(status_code=404, detail="File not found")

        message = await models.Message.get_by_id_with_annotations(
            request.state["db"], message_obj_id
        )
        if (
            not message
            or message.thread_id != thread.id
            or message.role != schemas.MessageRole.USER
        ):
            raise HTTPException(status_code=404, detail="File not found")

        file = await models.File.get_by_id(request.state["db"], file_obj_id)
        if not file:
            raise HTTPException(status_code=404, detail="File not found")
        if not _request_session_owns_uploaded_file(request, file):
            raise HTTPException(status_code=403, detail="You cannot delete this file")

        has_file_search_attachment = (
            await models.Message.contains_file_search_attachment(
                request.state["db"], message.id, file.id
            )
        )
        has_code_interpreter_attachment = (
            await models.Message.contains_code_interpreter_attachment(
                request.state["db"], message.id, file.id
            )
        )
        if not has_file_search_attachment and not has_code_interpreter_attachment:
            raise HTTPException(status_code=404, detail="File not found")

        if (
            has_file_search_attachment
            and not await models.Thread.thread_vector_store_contains_file(
                request.state["db"],
                thread.id,
                file.id,
            )
        ):
            raise HTTPException(status_code=404, detail="File not found")
        if (
            has_code_interpreter_attachment
            and not await models.Thread.thread_code_interpreter_contains_file(
                request.state["db"],
                thread.id,
                file.id,
            )
        ):
            raise HTTPException(status_code=404, detail="File not found")

        remote_vector_store_id = None
        if has_code_interpreter_attachment:
            await models.Message.detach_code_interpreter_attachment(
                request.state["db"], message.id, file.id
            )
            if not await models.Message.thread_has_other_code_interpreter_attachment(
                request.state["db"], thread.id, file.id, message.id
            ):
                await models.Thread.detach_file_from_thread_code_interpreter(
                    request.state["db"], thread.id, file.id
                )
        if has_file_search_attachment:
            await models.Message.detach_file_search_attachment(
                request.state["db"], message.id, file.id
            )
            if not await models.Message.thread_has_other_file_search_attachment(
                request.state["db"], thread.id, file.id, message.id
            ):
                await models.Thread.detach_file_from_thread_vector_store(
                    request.state["db"], thread.id, file.id
                )
                if thread.vector_store_id:
                    remote_vector_store_id = (
                        await models.VectorStore.get_vector_store_id_by_id(
                            request.state["db"], thread.vector_store_id
                        )
                    )
    else:
        raise HTTPException(status_code=400, detail="Invalid thread version")

    if remote_vector_store_id:
        try:
            await openai_client.vector_stores.files.delete(
                vector_store_id=remote_vector_store_id,
                file_id=file.file_id,
            )
        except openai.NotFoundError:
            logger.debug(
                "OpenAI file %s already deleted or missing when attempting cleanup",
                file.file_id,
            )

        except openai.BadRequestError as e:
            raise HTTPException(
                400, get_details_from_api_error(e, "OpenAI rejected this request")
            )

    try:
        await _delete_thread_attachment_file_if_unreferenced(
            request,
            openai_client,
            file.id,
            int(class_id),
        )
    except openai.BadRequestError as e:
        raise HTTPException(
            400, get_details_from_api_error(e, "OpenAI rejected this request")
        )

    return {"status": "ok"}


@v1.delete(
    "/class/{class_id}/thread/{thread_id}",
    dependencies=[Depends(Authz("can_delete", "thread:{thread_id}"))],
    response_model=schemas.GenericStatus,
)
async def delete_thread(
    class_id: str,
    thread_id: str,
    request: StateRequest,
    thread: BoundVoiceThread,
    openai_client: VoiceThreadClient,
):
    class_ = await models.Class.get_by_id(request.state["db"], thread.class_id)
    if class_ is None:
        raise HTTPException(status_code=404, detail="Group not found")

    if (
        thread.display_user_info
        and thread.prevent_user_thread_deletion
        and not class_.private
        and not await Authz(
            "can_manage_threads", f"class:{thread.class_id}"
        ).test_with_cache(request)
    ):
        raise HTTPException(
            status_code=403,
            detail="Recorded conversations cannot be deleted by participants.",
        )

    # Detach the vector store from the thread and delete it
    vector_store_obj_id = None
    file_ids_to_delete = []
    if thread.vector_store_id:
        vector_store_id = thread.vector_store_id
        thread.vector_store_id = None
        # Keep the OAI vector store ID for deletion
        result_vector = await delete_vector_store_db_returning_file_ids(
            request.state["db"], vector_store_id
        )
        vector_store_obj_id = result_vector.vector_store_id
        file_ids_to_delete.extend(result_vector.deleted_file_ids)

    # Remove any CI files associations with the thread
    stmt = (
        delete(models.code_interpreter_file_thread_association)
        .where(
            models.code_interpreter_file_thread_association.c.thread_id
            == int(thread.id)
        )
        .returning(models.code_interpreter_file_thread_association.c.file_id)
    )
    result_ci = await request.state["db"].execute(stmt)
    file_ids_to_delete.extend([row[0] for row in result_ci.fetchall()])

    # Remove any image files associations with the thread
    stmt = (
        delete(models.image_file_thread_association)
        .where(models.image_file_thread_association.c.thread_id == int(thread.id))
        .returning(models.image_file_thread_association.c.file_id)
    )
    result_image = await request.state["db"].execute(stmt)
    file_ids_to_delete.extend([row[0] for row in result_image.fetchall()])

    revokes = [(f"class:{class_id}", "parent", f"thread:{thread_id}")] + [
        (f"user:{u.id}", "party", f"thread:{thread_id}") for u in thread.users
    ]

    if not thread.private:
        revokes.append(
            (f"class:{class_id}#member", "can_view", f"thread:{thread.id}"),
        )

    if thread.voice_mode_recording:
        try:
            await config.audio_store.store.delete_file(
                key=thread.voice_mode_recording.recording_id
            )
            await models.VoiceModeRecording.delete(
                request.state["db"], thread.voice_mode_recording.id
            )
        except Exception as e:
            logger.exception(
                "Error deleting voice mode recording for thread %s: %s",
                thread.id,
                e,
            )

    # Keep the OAI thread ID for deletion
    thread_obj_id = thread.thread_id
    thread_version = thread.version
    await thread.delete(request.state["db"])

    # Delete vector store as late as possible to avoid orphaned thread
    if vector_store_obj_id:
        await delete_vector_store_oai(openai_client, vector_store_obj_id)

    if thread_version <= 2:
        try:
            await openai_client.beta.threads.delete(thread_obj_id)
        except openai.NotFoundError:
            # Thread was already removed in OpenAI; local cleanup can continue.
            logger.debug(
                "OpenAI thread %s already deleted or missing when attempting cleanup",
                thread_obj_id,
            )
        except openai.BadRequestError as e:
            raise HTTPException(
                400, get_details_from_api_error(e, "OpenAI rejected this request")
            )

    # clean up grants
    await request.state["authz"].write_safe(revoke=revokes)
    return {"status": "ok"}


@v1.post(
    "/class/{class_id}/file",
    dependencies=[
        Depends(Authz("can_upload_class_files", "class:{class_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.File,
)
async def create_file(
    class_id: str,
    request: StateRequest,
    upload: UploadFile,
    openai_client: OpenAIClient,
):
    if upload.size > config.upload.class_file_max_size:
        raise HTTPException(
            status_code=413,
            detail=f"File too large. Max size is {humanize.naturalsize(config.upload.private_file_max_size)}.",
        )

    return await handle_create_file(
        request.state["db"],
        request.state["authz"],
        openai_client,
        upload=upload,
        class_id=int(class_id),
        uploader_id=request.state["session"].user.id,
        private=False,
    )


@v1.post(
    "/class/{class_id}/user/{user_id}/file",
    dependencies=[
        Depends(Authz("can_upload_user_files", "class:{class_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.File,
)
async def create_user_file(
    class_id: str,
    user_id: str,
    request: StateRequest,
    upload: UploadFile,
    openai_client: OpenAIClient,
    purpose: schemas.FileUploadPurpose = Form("assistants"),
    use_image_descriptions: bool = Form(False),
) -> schemas.File:
    if upload.size > config.upload.private_file_max_size:
        raise HTTPException(
            status_code=413,
            detail=f"File too large. Max size is {humanize.naturalsize(config.upload.private_file_max_size)}.",
        )

    return await handle_create_file(
        request.state["db"],
        request.state["authz"],
        openai_client,
        upload=upload,
        class_id=int(class_id),
        uploader_id=request.state["session"].user.id,
        private=True,
        purpose=purpose,
        use_image_descriptions=use_image_descriptions,
        user_auth=request.state["auth_user"],
        anonymous_user_auth=request.state["anonymous_session_token_auth"],
        anonymous_link_auth=request.state["anonymous_share_token_auth"],
        anonymous_session_id=request.state["anonymous_session_id"],
        anonymous_link_id=request.state["anonymous_link_id"],
    )


@v1.post(
    "/class/{class_id}/lecture-video",
    dependencies=[
        Depends(CanCreateLectureLessons()),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureVideoSummary,
)
async def create_lecture_video(
    class_id: str,
    request: StateRequest,
    upload: UploadFile,
):
    # Uploads are class-scoped because upload does not require an assistant to exist yet.
    lecture_video = await lecture_video_service.create_lecture_video(
        request.state["db"],
        class_id=int(class_id),
        uploader_id=request.state["session"].user.id,
        upload=upload,
    )
    await lecture_video_service.grant_lecture_video_permissions_or_cleanup(
        request.state["db"], request.state["authz"], lecture_video
    )
    return await lecture_video_service.lecture_video_summary_from_model(
        request.state["db"], lecture_video
    )


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/lecture-video/upload",
    dependencies=[
        Depends(Authz("can_edit", "assistant:{assistant_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureVideoSummary,
)
async def upload_lecture_video_for_assistant(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
    upload: UploadFile,
):
    await lecture_video_service.get_lecture_video_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    lecture_video = await lecture_video_service.create_lecture_video(
        request.state["db"],
        class_id=int(class_id),
        uploader_id=request.state["session"].user.id,
        upload=upload,
    )
    await lecture_video_service.grant_lecture_video_permissions_or_cleanup(
        request.state["db"], request.state["authz"], lecture_video
    )
    return await lecture_video_service.lecture_video_summary_from_model(
        request.state["db"], lecture_video
    )


@v1.post(
    "/class/{class_id}/lecture-slides",
    dependencies=[
        Depends(CanCreateLectureLessons()),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureSlideSummary,
)
async def create_lecture_slide_deck(
    class_id: str,
    request: StateRequest,
    upload: UploadFile,
):
    deck = await lecture_slide_service.create_lecture_slide_deck(
        request.state["db"],
        class_id=int(class_id),
        uploader_id=request.state["session"].user.id,
        upload=upload,
    )
    return await lecture_slide_service.lecture_slide_summary_from_model(deck)


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/upload",
    dependencies=[
        Depends(Authz("can_edit", "assistant:{assistant_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureSlideSummary,
)
async def upload_lecture_slide_deck_for_assistant(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
    upload: UploadFile,
):
    await lecture_slide_service.get_lecture_slide_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    deck = await lecture_slide_service.create_lecture_slide_deck(
        request.state["db"],
        class_id=int(class_id),
        uploader_id=request.state["session"].user.id,
        upload=upload,
    )
    return await lecture_slide_service.lecture_slide_summary_from_model(deck)


async def _create_lecture_slide_media_response(
    class_id: str, request: StateRequest, upload: UploadFile
) -> schemas.LectureSlideMediaUpload | schemas.LectureSlidePdfUpload:
    if upload.content_type == "application/pdf" or (
        upload.filename or ""
    ).lower().endswith(".pdf"):
        pages = await lecture_slide_service.create_lecture_slide_pdf_media_uploads(
            request.state["db"],
            class_id=int(class_id),
            uploader_id=request.state["session"].user.id,
            upload=upload,
        )
        return schemas.LectureSlidePdfUpload(
            pages=[
                lecture_slide_service.lecture_slide_media_summary_from_model(page)
                for page in pages
            ]
        )
    media = await lecture_slide_service.create_lecture_slide_media_upload(
        request.state["db"],
        class_id=int(class_id),
        uploader_id=request.state["session"].user.id,
        upload=upload,
    )
    return lecture_slide_service.lecture_slide_media_summary_from_model(media)


@v1.post(
    "/class/{class_id}/lecture-slides/media",
    dependencies=[
        Depends(CanCreateLectureLessons()),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureSlideMediaUpload | schemas.LectureSlidePdfUpload,
)
async def upload_lecture_slide_media(
    class_id: str, request: StateRequest, upload: UploadFile
):
    return await _create_lecture_slide_media_response(class_id, request, upload)


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/media/upload",
    dependencies=[
        Depends(Authz("can_edit", "assistant:{assistant_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureSlideMediaUpload | schemas.LectureSlidePdfUpload,
)
async def upload_lecture_slide_media_for_assistant(
    class_id: str, assistant_id: str, request: StateRequest, upload: UploadFile
):
    await lecture_slide_service.get_lecture_slide_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    return await _create_lecture_slide_media_response(class_id, request, upload)


@v1.get(
    "/class/{class_id}/lecture-slides/media/{media_id}",
    dependencies=[Depends(CanCreateLectureLessons())],
    response_class=StreamingResponse,
)
async def get_owned_lecture_slide_media(
    class_id: str, media_id: int, request: StateRequest
):
    media = await request.state["db"].get(
        models.LectureSlideMediaStoredObject, media_id
    )
    if media is None or media.class_id != int(class_id):
        raise HTTPException(404, "Lecture slide media not found.")
    if media.uploader_id != request.state["session"].user.id:
        raise HTTPException(
            403, "Only the uploader can preview unattached lecture slide media."
        )
    return await _stream_video_store_response(
        key=media.key,
        content_length=media.content_length,
        content_type=media.content_type,
        range_header=request.headers.get("range"),
        cache_control="private, max-age=86400",
        retrieval_error_detail="Unable to stream lecture slide media.",
    )


async def _delete_unattached_lecture_slide_media_response(
    class_id: str, media_id: int, request: StateRequest
) -> schemas.GenericStatus:
    await lecture_slide_service.delete_unattached_lecture_slide_media(
        request.state["db"],
        media_id=media_id,
        class_id=int(class_id),
        uploader_id=request.state["session"].user.id,
    )
    return schemas.GenericStatus(status="ok")


@v1.delete(
    "/class/{class_id}/lecture-slides/media/{media_id}",
    dependencies=[Depends(CanCreateLectureLessons())],
    response_model=schemas.GenericStatus,
)
async def delete_lecture_slide_media(
    class_id: str, media_id: int, request: StateRequest
):
    return await _delete_unattached_lecture_slide_media_response(
        class_id, media_id, request
    )


@v1.delete(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/media/{media_id}",
    dependencies=[Depends(Authz("can_edit", "assistant:{assistant_id}"))],
    response_model=schemas.GenericStatus,
)
async def delete_lecture_slide_media_for_assistant(
    class_id: str,
    assistant_id: str,
    media_id: int,
    request: StateRequest,
):
    await lecture_slide_service.get_lecture_slide_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    return await _delete_unattached_lecture_slide_media_response(
        class_id, media_id, request
    )


@v1.post(
    "/class/{class_id}/lecture-slides/additional-context",
    dependencies=[
        Depends(CanCreateLectureLessons()),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureSlideAdditionalContextFileSummary,
)
async def upload_lecture_slide_additional_context_file(
    class_id: str,
    request: StateRequest,
    upload: UploadFile,
):
    return await _create_lecture_slide_additional_context_file_response(
        class_id, request, upload
    )


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/additional-context/upload",
    dependencies=[
        Depends(Authz("can_edit", "assistant:{assistant_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureSlideAdditionalContextFileSummary,
)
async def upload_lecture_slide_additional_context_file_for_assistant(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
    upload: UploadFile,
):
    await lecture_slide_service.get_lecture_slide_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    return await _create_lecture_slide_additional_context_file_response(
        class_id, request, upload
    )


async def _create_lecture_slide_additional_context_file_response(
    class_id: str,
    request: StateRequest,
    upload: UploadFile,
) -> schemas.LectureSlideAdditionalContextFileSummary:
    context_file = (
        await lecture_slide_service.create_lecture_slide_additional_context_file(
            request.state["db"],
            class_id=int(class_id),
            uploader_id=request.state["session"].user.id,
            upload=upload,
        )
    )
    file_target = f"user_file:{context_file.file_object_id}"
    try:
        await request.state["authz"].write(
            grant=[
                (f"class:{int(class_id)}", "parent", file_target),
                (f"user:{request.state['session'].user.id}", "owner", file_target),
            ]
        )
    except Exception:
        await (
            lecture_slide_service.cleanup_lecture_slide_additional_context_file_upload(
                request.state["db"], context_file
            )
        )
        raise
    return lecture_slide_service.lecture_slide_context_file_summary_from_model(
        context_file
    )


async def _stream_lecture_slide_source_pdf(
    deck: models.LectureSlideDeck,
) -> StreamingResponse:
    if not config.video_store:
        raise HTTPException(status_code=404, detail="No Video Store exists.")
    if deck.source_stored_object is None:
        raise HTTPException(status_code=404, detail="Lecture slide source not found.")

    source = deck.source_stored_object
    try:
        stream = await prefetch_stream(
            config.video_store.store.stream_video_range(key=source.key),
            store_error=VideoStoreError,
            logger=logger,
            store_error_log="VideoStoreError while streaming lecture slide source PDF; aborting stream.",
            unexpected_error_log="Unexpected error while streaming lecture slide source PDF",
        )
    except VideoStoreError as e:
        raise HTTPException(
            status_code=404,
            detail=f"Unable to stream lecture slide source PDF: {e.detail or str(e)}",
        ) from e

    return StreamingResponse(
        stream,
        media_type=source.content_type or "application/pdf",
        headers={
            "Cache-Control": "private, max-age=86400",
            "Content-Disposition": content_disposition(
                "inline", source.original_filename
            ),
        },
    )


@v1.get(
    "/class/{class_id}/lecture-slides/{lecture_slide_deck_id}/source",
    dependencies=[Depends(Authz("can_view", "class:{class_id}"))],
    response_class=StreamingResponse,
)
async def get_owned_lecture_slide_source(
    class_id: str,
    lecture_slide_deck_id: str,
    request: StateRequest,
):
    deck = await models.LectureSlideDeck.get_by_id_for_class(
        request.state["db"], int(lecture_slide_deck_id), int(class_id)
    )
    if deck is None:
        raise HTTPException(status_code=404, detail="Lecture slide deck not found.")
    lecture_slide_service.ensure_lecture_slide_deck_uploaded_by_user(
        deck, request.state["session"].user.id
    )
    return await _stream_lecture_slide_source_pdf(deck)


@v1.get(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/source",
    dependencies=[Depends(Authz("can_edit", "assistant:{assistant_id}"))],
    response_class=StreamingResponse,
)
async def get_assistant_lecture_slide_source(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
):
    assistant = await lecture_slide_service.get_lecture_slide_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    if assistant.lecture_slide_deck_id is None:
        raise HTTPException(status_code=404, detail="Lecture slide deck not found.")
    deck = await models.LectureSlideDeck.get_by_id_for_class(
        request.state["db"], assistant.lecture_slide_deck_id, int(class_id)
    )
    if deck is None:
        raise HTTPException(status_code=404, detail="Lecture slide deck not found.")
    return await _stream_lecture_slide_source_pdf(deck)


@v1.get(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/media/{media_id}",
    dependencies=[Depends(Authz("can_edit", "assistant:{assistant_id}"))],
    response_class=StreamingResponse,
)
async def get_assistant_lecture_slide_media(
    class_id: str,
    assistant_id: str,
    media_id: int,
    request: StateRequest,
):
    if not config.video_store:
        raise HTTPException(status_code=404, detail="No Video Store exists.")
    assistant = await lecture_slide_service.get_lecture_slide_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    media = await request.state["db"].scalar(
        select(models.LectureSlideMediaStoredObject)
        .join(
            models.LectureSlidePage,
            models.LectureSlidePage.media_stored_object_id
            == models.LectureSlideMediaStoredObject.id,
        )
        .where(
            models.LectureSlideMediaStoredObject.id == media_id,
            models.LectureSlidePage.lecture_slide_deck_id
            == assistant.lecture_slide_deck_id,
        )
    )
    if media is None:
        media = await request.state["db"].scalar(
            select(models.LectureSlideMediaStoredObject).where(
                models.LectureSlideMediaStoredObject.id == media_id,
                models.LectureSlideMediaStoredObject.class_id == int(class_id),
                models.LectureSlideMediaStoredObject.uploader_id
                == request.state["session"].user.id,
            )
        )
    if media is None:
        raise HTTPException(status_code=404, detail="Lecture slide media not found.")
    return await _stream_video_store_response(
        key=media.key,
        content_length=media.content_length,
        content_type=media.content_type,
        range_header=request.headers.get("range"),
        cache_control="private, max-age=86400",
        retrieval_error_detail="Unable to stream lecture slide media.",
    )


@v1.get(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/thumbnail",
    dependencies=[Depends(Authz("can_view", "assistant:{assistant_id}"))],
    response_class=StreamingResponse,
)
async def get_assistant_lecture_slide_thumbnail(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
):
    if not config.video_store:
        raise HTTPException(status_code=404, detail="No Video Store exists.")

    assistant = await lecture_slide_service.get_lecture_slide_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    if assistant.lecture_slide_deck_id is None:
        raise HTTPException(status_code=404, detail="Lecture slide deck not found.")

    image_stored_object_id = await request.state["db"].scalar(
        select(models.LectureSlidePage.image_stored_object_id)
        .where(
            models.LectureSlidePage.lecture_slide_deck_id
            == assistant.lecture_slide_deck_id,
            models.LectureSlidePage.image_stored_object_id.is_not(None),
        )
        .order_by(models.LectureSlidePage.position)
        .limit(1)
    )
    if image_stored_object_id is None:
        raise HTTPException(
            status_code=404, detail="Lecture slide thumbnail not found."
        )

    image = await request.state["db"].get(
        models.LectureSlideImageStoredObject, image_stored_object_id
    )
    if image is None:
        raise HTTPException(
            status_code=404, detail="Lecture slide thumbnail not found."
        )

    try:
        stream = await prefetch_stream(
            config.video_store.store.stream_video_range(key=image.key),
            store_error=VideoStoreError,
            logger=logger,
            store_error_log="VideoStoreError while streaming lecture slide thumbnail; aborting stream.",
            unexpected_error_log="Unexpected error while streaming lecture slide thumbnail",
        )
    except VideoStoreError as e:
        raise HTTPException(
            status_code=404,
            detail=f"Unable to stream lecture slide thumbnail: {e.detail or str(e)}",
        ) from e

    return StreamingResponse(
        stream,
        media_type=image.content_type or "image/png",
        headers={"Cache-Control": "private, max-age=86400"},
    )


@v1.get(
    "/class/{class_id}/assistant/{assistant_id}/lecture-video/poster",
    dependencies=[Depends(Authz("can_view", "assistant:{assistant_id}"))],
    response_class=StreamingResponse,
)
async def get_assistant_lecture_video_poster(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
):
    if not config.video_store:
        raise HTTPException(status_code=404, detail="No Video Store exists.")

    assistant = await lecture_video_service.get_lecture_video_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    if assistant.lecture_video_id is None:
        raise HTTPException(status_code=404, detail="Lecture video not found.")

    lecture_video = await models.LectureVideo.get_by_id(
        request.state["db"], assistant.lecture_video_id
    )
    if lecture_video is None:
        raise HTTPException(status_code=404, detail="Lecture video not found.")

    if lecture_video.poster_stored_object_id is None:
        raise HTTPException(status_code=404, detail="Poster not available.")

    poster = await request.state["db"].get(
        models.LectureVideoPosterStoredObject, lecture_video.poster_stored_object_id
    )
    if poster is None:
        raise HTTPException(status_code=404, detail="Poster not available.")

    try:
        stream = await prefetch_stream(
            config.video_store.store.stream_video_range(key=poster.key),
            store_error=VideoStoreError,
            logger=logger,
            store_error_log="VideoStoreError while streaming lecture video poster; aborting stream.",
            unexpected_error_log="Unexpected error while streaming lecture video poster",
        )
    except VideoStoreError as e:
        raise HTTPException(
            status_code=404,
            detail=f"Unable to stream lecture video poster: {e.detail or str(e)}",
        ) from e

    return StreamingResponse(
        stream,
        media_type=poster.content_type or "image/webp",
        headers={"Cache-Control": "private, max-age=86400"},
    )


@v1.delete(
    "/class/{class_id}/lecture-video/{lecture_video_id}",
    dependencies=[
        Depends(
            And(
                CanCreateLectureLessons(),
                Authz("can_delete", "lecture_video:{lecture_video_id}"),
            )
        )
    ],
    response_model=schemas.GenericStatus,
)
async def delete_lecture_video(
    class_id: str, lecture_video_id: str, request: StateRequest
):
    lecture_video = await models.LectureVideo.get_by_id_for_class(
        request.state["db"], int(lecture_video_id), int(class_id)
    )
    if lecture_video is None:
        raise HTTPException(404, "Lecture video not found.")

    lecture_video_service.ensure_lecture_video_uploaded_by_user(
        lecture_video, request.state["session"].user.id
    )
    await lecture_video_service.ensure_lecture_video_is_unused(
        request.state["db"], lecture_video.id
    )
    await lecture_video_service.delete_lecture_video(
        request.state["db"], lecture_video.id, authz=request.state["authz"]
    )
    return {"status": "ok"}


@v1.delete(
    "/class/{class_id}/assistant/{assistant_id}/lecture-video/{lecture_video_id}",
    dependencies=[
        Depends(
            And(
                Authz("can_edit", "assistant:{assistant_id}"),
                Authz("can_delete", "lecture_video:{lecture_video_id}"),
            )
        )
    ],
    response_model=schemas.GenericStatus,
)
async def delete_assistant_lecture_video(
    class_id: str, assistant_id: str, lecture_video_id: str, request: StateRequest
):
    await lecture_video_service.get_lecture_video_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )

    lecture_video = await models.LectureVideo.get_by_id_for_class(
        request.state["db"], int(lecture_video_id), int(class_id)
    )
    if lecture_video is None:
        raise HTTPException(404, "Lecture video not found.")

    lecture_video_service.ensure_lecture_video_uploaded_by_user(
        lecture_video, request.state["session"].user.id
    )
    await lecture_video_service.ensure_lecture_video_is_unused(
        request.state["db"], lecture_video.id
    )
    await lecture_video_service.delete_lecture_video(
        request.state["db"], lecture_video.id, authz=request.state["authz"]
    )
    return {"status": "ok"}


class LectureVideoVoiceValidationError(ValueError):
    pass


_ELEVENLABS_VOICE_SETTING_FIELDS = (
    ("elevenlabs_stability", "stability"),
    ("elevenlabs_similarity_boost", "similarity_boost"),
    ("elevenlabs_use_speaker_boost", "use_speaker_boost"),
    ("elevenlabs_style", "style"),
    ("elevenlabs_speed", "speed"),
)


def _elevenlabs_voice_settings_from_validation_request(
    body: schemas.ValidateLectureVideoVoiceRequest | schemas.CreateAssistant,
) -> dict[str, Any]:
    return {
        settings_key: getattr(body, model_field)
        for model_field, settings_key in _ELEVENLABS_VOICE_SETTING_FIELDS
    }


async def _get_lecture_video_voice_sample_or_raise(
    class_id: int,
    request: StateRequest,
    voice_id: str,
    *,
    profile: schemas.ElevenLabsTTSProfile | None = None,
    voice_settings: dict[str, Any] | None = None,
) -> tuple[str, str, bytes]:
    credential = await models.ClassCredential.get_by_class_id_and_purpose(
        request.state["db"],
        class_id,
        schemas.ClassCredentialPurpose.LECTURE_VIDEO_NARRATION_TTS,
    )
    if credential is None or credential.api_key_obj is None:
        raise LectureVideoVoiceValidationError(
            "An ElevenLabs credential is required before validating a lecture "
            "video voice."
        )

    try:
        kwargs: dict[str, Any] = {
            "voice_settings": (
                voice_settings_for_profile(profile)
                if profile is not None
                else voice_settings
            )
        }
        if profile is not None:
            kwargs["model_id"] = profile.model.value
        return await synthesize_elevenlabs_voice_sample(
            credential.api_key_obj.api_key,
            voice_id,
            **kwargs,
        )
    except ClassCredentialVoiceValidationError as exc:
        raise LectureVideoVoiceValidationError(str(exc)) from exc


async def validate_lecture_video_voice_id_or_raise(
    class_id: int,
    request: StateRequest,
    voice_id: str,
    *,
    profile: schemas.ElevenLabsTTSProfile | None = None,
    voice_settings: dict[str, Any] | None = None,
) -> None:
    await _get_lecture_video_voice_sample_or_raise(
        class_id,
        request,
        voice_id,
        profile=profile,
        voice_settings=voice_settings,
    )


def _raise_http_for_lecture_video_voice_validation_error(exc: Exception) -> NoReturn:
    if isinstance(exc, LectureVideoVoiceValidationError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, ClassCredentialValidationSSLError):
        raise HTTPException(
            status_code=503,
            detail=(
                "Unable to validate the voice right now because ElevenLabs is "
                "unavailable due to an SSL error. Please try again later."
            ),
        ) from exc
    if isinstance(exc, ClassCredentialValidationUnavailableError):
        raise HTTPException(
            status_code=503,
            detail=(
                "Unable to validate the voice right now because ElevenLabs is "
                "unavailable. Please try again later."
            ),
        ) from exc
    raise exc


async def _validate_lecture_video_voice_id(
    class_id: int,
    request: StateRequest,
    voice_id: str,
    *,
    profile: schemas.ElevenLabsTTSProfile | None = None,
    voice_settings: dict[str, Any] | None = None,
) -> Response:
    try:
        (
            sample_text,
            content_type,
            audio,
        ) = await _get_lecture_video_voice_sample_or_raise(
            class_id,
            request,
            voice_id,
            profile=profile,
            voice_settings=voice_settings,
        )
    except (
        LectureVideoVoiceValidationError,
        ClassCredentialValidationSSLError,
        ClassCredentialValidationUnavailableError,
    ) as exc:
        _raise_http_for_lecture_video_voice_validation_error(exc)

    return Response(
        content=audio,
        media_type=content_type,
        headers={ELEVENLABS_VOICE_SAMPLE_TEXT_HEADER: sample_text},
    )


@v1.get(
    "/class/{class_id}/lecture-video/editor-policy",
    dependencies=[Depends(Authz("can_view", "class:{class_id}"))],
    response_model=schemas.LectureVideoAssistantEditorPolicy,
)
async def get_class_lecture_video_editor_policy(
    class_id: str,
    request: StateRequest,
):
    return await _get_lecture_video_editor_policy(request, int(class_id))


@v1.get(
    "/class/{class_id}/lecture-lesson/editor-config",
    dependencies=[Depends(Authz("can_view", "class:{class_id}"))],
    response_model=schemas.LectureLessonEditorConfig,
)
async def get_class_lecture_lesson_editor_config(
    class_id: str,
    request: StateRequest,
    response: Response,
):
    response.headers["Cache-Control"] = "private, no-store"
    lecture_video_context = await _get_class_lecture_video_provider_flags(
        request.state["db"], int(class_id)
    )

    return schemas.LectureLessonEditorConfig(
        lecture_check_instructions=lesson_checks.DEFAULT_EVALUATION_INSTRUCTIONS,
        lecture_lesson_available=lecture_video_context["lecture_video_enabled"],
        instructions=lecture_video_manifest_generation.DEFAULT_LECTURE_VIDEO_INSTRUCTIONS,
        generation_prompt=lecture_video_manifest_generation.DEFAULT_GENERATION_PROMPT_CONTENT,
        can_generate_manifest=lecture_video_context["has_gemini_credential"],
        lecture_slides_instructions=lecture_slide_processing.DEFAULT_LECTURE_SLIDE_INSTRUCTIONS,
        lecture_slide_generation_prompt=lecture_slide_processing.DEFAULT_GENERATION_PROMPT_CONTENT,
        lecture_slide_narration_prompt=lecture_slide_processing.DEFAULT_NARRATION_PROMPT,
    )


@v1.get(
    "/class/{class_id}/assistant/{assistant_id}/lecture-video/config",
    dependencies=[Depends(Authz("can_edit", "assistant:{assistant_id}"))],
    response_model=schemas.LectureVideoConfigResponse,
    response_model_exclude_unset=True,
)
async def get_assistant_lecture_video_config(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
):
    assistant = await lecture_video_service.get_lecture_video_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    if assistant.lecture_video_id is None:
        raise HTTPException(404, "Lecture video not found.")

    lecture_video = await models.LectureVideo.get_by_id_with_manifest_context(
        request.state["db"], assistant.lecture_video_id
    )
    if lecture_video is None:
        raise HTTPException(404, "Lecture video not found.")

    lecture_video_manifest = None
    if lecture_video.questions:
        try:
            lecture_video_manifest = (
                lecture_video_service.lecture_video_manifest_from_model(
                    lecture_video,
                    include_pronunciation_annotations=True,
                )
            )
        except (ValidationError, ValueError) as e:
            logger.warning(
                "Stored lecture video manifest is invalid. assistant_id=%s lecture_video_id=%s",
                assistant.id,
                lecture_video.id,
                exc_info=True,
            )
            raise HTTPException(409, "Stored lecture video manifest is invalid.") from e

    lecture_video_chat_available = lecture_video_service.lecture_video_chat_metadata(
        lecture_video
    )
    manifest_generation_status = (
        await lecture_video_service.latest_processing_run_summary(
            request.state["db"],
            lecture_video.id,
            schemas.LectureVideoProcessingStage.MANIFEST_GENERATION,
        )
    )

    response_lecture_video_manifest = (
        lecture_video_manifest.model_dump(mode="json")
        if lecture_video_manifest is not None
        else None
    )
    response_kwargs: dict[str, Any] = {
        "lecture_video": await lecture_video_service.lecture_video_summary_from_model(
            request.state["db"], lecture_video
        ),
        "lecture_video_manifest": response_lecture_video_manifest,
        "voice_id": lecture_video.voice_id or "",
        "lecture_video_chat_available": lecture_video_chat_available,
        "video_description_duration_ms": lecture_video.video_description_duration_ms,
        "overwrite_manifest": lecture_video.manual_manifest,
    }
    if lecture_video.generation_prompt is not None:
        response_kwargs["generation_prompt"] = lecture_video.generation_prompt
    if manifest_generation_status is not None:
        response_kwargs["manifest_generation_status"] = manifest_generation_status
    return schemas.LectureVideoConfigResponse(**response_kwargs)


@v1.get(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/config",
    dependencies=[Depends(Authz("can_edit", "assistant:{assistant_id}"))],
    response_model=schemas.LectureSlideConfigResponse,
    response_model_exclude_unset=True,
)
async def get_assistant_lecture_slide_config(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
):
    assistant = await lecture_slide_service.get_lecture_slide_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    if assistant.lecture_slide_deck_id is None:
        raise HTTPException(404, "Lecture slide deck not found.")

    deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
        request.state["db"], assistant.lecture_slide_deck_id
    )
    if deck is None or deck.class_id != int(class_id):
        raise HTTPException(404, "Lecture slide deck not found.")

    processing_status = await lecture_slide_service.latest_processing_run_summary(
        request.state["db"], deck.id
    )
    pages = [
        schemas.LectureSlideEditorPageView(
            id=page.id,
            position=page.position,
            content_kind=page.content_kind,
            video_muted=page.video_muted,
            media_has_audio=page.media_stored_object.has_audio
            if page.media_stored_object is not None
            else None,
            source_page_number=page.source_page_number,
            title=page.title,
            extracted_text=page.extracted_text,
            image_description=page.image_description,
            start_offset_ms=page.start_offset_ms,
            end_offset_ms=page.end_offset_ms,
            image_stored_object_id=page.image_stored_object_id,
            media_stored_object_id=page.media_stored_object_id,
            media_url=(
                str(
                    request.url_for(
                        "get_assistant_lecture_slide_media",
                        class_id=class_id,
                        assistant_id=assistant_id,
                        media_id=str(page.media_stored_object_id),
                    )
                )
                if page.media_stored_object_id is not None
                else None
            ),
            media_content_type=(
                page.media_stored_object.content_type
                if page.media_stored_object is not None
                else None
            ),
            media_filename=(
                page.media_stored_object.original_filename
                if page.media_stored_object is not None
                else None
            ),
            media_duration_ms=(
                page.media_stored_object.duration_ms
                if page.media_stored_object is not None
                else None
            ),
            media_width_px=(
                page.media_stored_object.width_px
                if page.media_stored_object is not None
                else None
            ),
            media_height_px=(
                page.media_stored_object.height_px
                if page.media_stored_object is not None
                else None
            ),
            user_notes=page.user_notes,
            narration_text=(
                combine_manual_tts_pronunciation_text(
                    page.narration_text or "",
                    page.narration_tts_text,
                )
                or None
            ),
        )
        for page in sorted(deck.pages, key=lambda item: item.position)
    ]
    questions = []
    for question in sorted(deck.questions, key=lambda item: item.position):
        if question.slide_offset_ms is None or question.stop_offset_ms is None:
            continue
        correct_option_id = (
            question.correct_option.id if question.correct_option is not None else None
        )
        questions.append(
            schemas.LectureSlideQuestionView(
                id=question.id,
                position=question.position,
                slide_position=question.slide_position,
                slide_offset_ms=question.slide_offset_ms,
                stop_offset_ms=question.stop_offset_ms,
                type=question.question_type,
                passing_criteria=question.passing_criteria,
                allow_skip=question.allow_skip,
                question_text=question.question_text,
                intro_text=combine_manual_tts_pronunciation_text(
                    question.intro_text,
                    (
                        question.intro_narration.tts_text
                        if question.intro_narration is not None
                        else None
                    ),
                ),
                options=[
                    schemas.LectureSlideQuestionOptionView(
                        id=option.id,
                        option_text=option.option_text,
                        post_answer_text=combine_manual_tts_pronunciation_text(
                            option.post_answer_text or "",
                            (
                                option.post_narration.tts_text
                                if option.post_narration is not None
                                else None
                            ),
                        ),
                        continue_slide_position=option.continue_slide_position,
                        continue_slide_offset_ms=option.continue_slide_offset_ms,
                        continue_offset_ms=option.continue_offset_ms,
                        correct=option.id == correct_option_id,
                    )
                    for option in sorted(
                        question.options, key=lambda item: item.position
                    )
                ],
            )
        )
    raw_question_drafts = (deck.context_data or {}).get(
        schemas.LECTURE_SLIDE_MANUAL_QUESTIONS_CONTEXT_KEY
    )
    question_drafts = (
        [
            schemas.LectureSlideQuestionInput.model_validate(question)
            for question in raw_question_drafts
        ]
        if isinstance(raw_question_drafts, list)
        else [
            schemas.LectureSlideQuestionInput(
                id=question.id,
                mode=schemas.LectureSlideQuestionDraftMode.COMPLETE,
                type=question.question_type,
                passing_criteria=question.passing_criteria,
                allow_skip=question.allow_skip,
                slide_position=question.slide_position,
                question_text=question.question_text,
                intro_text=combine_manual_tts_pronunciation_text(
                    question.intro_text,
                    (
                        question.intro_narration.tts_text
                        if question.intro_narration is not None
                        else None
                    ),
                ),
                options=[
                    schemas.LectureSlideQuestionOptionInput(
                        id=option.id,
                        option_text=option.option_text,
                        post_answer_text=combine_manual_tts_pronunciation_text(
                            option.post_answer_text or "",
                            (
                                option.post_narration.tts_text
                                if option.post_narration is not None
                                else None
                            ),
                        ),
                        correct=option.id
                        == (
                            question.correct_option.id
                            if question.correct_option is not None
                            else None
                        ),
                    )
                    for option in sorted(
                        question.options, key=lambda item: item.position
                    )
                ],
            )
            for question in sorted(deck.questions, key=lambda item: item.position)
        ]
    )
    return schemas.LectureSlideConfigResponse(
        lecture_slide_deck=cast(
            schemas.LectureSlideSummary,
            await lecture_slide_service.lecture_slide_summary_from_model(deck),
        ),
        voice_id=deck.voice_id or "",
        generation_prompt=deck.generation_prompt,
        narration_prompt=deck.narration_prompt,
        pages=pages,
        questions=questions,
        question_drafts=question_drafts,
        processing_status=processing_status,
    )


def _lecture_slide_languages(
    *,
    can_prepare: bool,
    model: schemas.ElevenLabsTTSModel = schemas.ElevenLabsTTSModel.FLASH_V2_5,
) -> schemas.LectureSlideLanguagesResponse:
    supported_languages = ELEVENLABS_MODEL_LANGUAGES[model]
    return schemas.LectureSlideLanguagesResponse(
        can_prepare=can_prepare,
        languages=[
            schemas.LectureSlideLanguage(code="original", name="English (original)"),
            *[
                schemas.LectureSlideLanguage(
                    code=language.code,
                    name=language.name,
                )
                for language in supported_languages
                if language.code != "en"
            ],
        ],
    )


@v1.get(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/languages",
    dependencies=[Depends(Authz("can_create_thread", "class:{class_id}"))],
    response_model=schemas.LectureSlideLanguagesResponse,
)
async def get_lecture_slide_translation_languages(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
):
    assistant = await lecture_slide_service.get_lecture_slide_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    await require_assistant_interaction(request, assistant.id)

    can_prepare = await (
        Authz("can_edit", f"assistant:{assistant_id}")
        | Authz("supervisor", f"class:{class_id}")
    ).test_with_cache(request)
    return _lecture_slide_languages(
        can_prepare=can_prepare,
        model=profile_for(assistant, "narration").model,
    )


@v1.get(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/translations/{language_code}",
    dependencies=[Depends(Authz("can_create_thread", "class:{class_id}"))],
    response_model=schemas.LectureSlideTranslationStatusResponse,
)
async def get_lecture_slide_translation_status(
    class_id: str,
    assistant_id: str,
    language_code: str,
    request: StateRequest,
):
    assistant = await lecture_slide_service.get_lecture_slide_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    await require_assistant_interaction(request, assistant.id)

    if assistant.lecture_slide_deck_id is None:
        raise HTTPException(404, "Lecture slide deck not found.")
    normalized_code = language_code.strip().lower()
    if normalized_code == "original":
        return schemas.LectureSlideTranslationStatusResponse(
            language_code="original",
            status="ready",
        )
    narration_model = profile_for(assistant, "narration").model
    supported_languages = ELEVENLABS_MODEL_LANGUAGES[narration_model]
    if not any(language.code == normalized_code for language in supported_languages):
        raise HTTPException(
            422,
            "The selected language is not supported by the configured ElevenLabs model.",
        )
    translation = await models.LectureSlideTranslation.get_by_deck_and_language(
        request.state["db"],
        assistant.lecture_slide_deck_id,
        normalized_code,
    )
    return lecture_slide_processing.lecture_slide_translation_status_response(
        translation,
        language_code=normalized_code,
        needs_reprocessing=await lecture_slide_processing.translation_needs_feedback(
            request.state["db"], translation
        ),
    )


@v1.get(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/translations",
    dependencies=[
        Depends(
            Authz("can_edit", "assistant:{assistant_id}")
            | Authz("supervisor", "class:{class_id}")
        )
    ],
    response_model=schemas.LectureSlideTranslationStatusesResponse,
)
async def list_lecture_slide_translations(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
):
    assistant = await lecture_slide_service.get_lecture_slide_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    if assistant.lecture_slide_deck_id is None:
        raise HTTPException(404, "Lecture slide deck not found.")
    translations = await models.LectureSlideTranslation.list_by_deck(
        request.state["db"], assistant.lecture_slide_deck_id
    )
    return schemas.LectureSlideTranslationStatusesResponse(
        translations=[
            lecture_slide_processing.lecture_slide_translation_status_response(
                translation,
                language_code=translation.language_code,
                needs_reprocessing=await lecture_slide_processing.translation_needs_feedback(
                    request.state["db"], translation
                ),
            )
            for translation in translations
        ]
    )


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/translations",
    dependencies=[
        Depends(
            Authz("can_edit", "assistant:{assistant_id}")
            | Authz("supervisor", "class:{class_id}")
        ),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureSlideTranslationStatusResponse,
)
async def prepare_lecture_slide_translation(
    class_id: str,
    assistant_id: str,
    req: schemas.PrepareLectureSlideTranslationRequest,
    request: StateRequest,
):
    statuses = await _prepare_lecture_slide_translations(
        request, class_id, assistant_id, [req.language_code]
    )
    return statuses[0]


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/translations/batch",
    dependencies=[
        Depends(
            Authz("can_edit", "assistant:{assistant_id}")
            | Authz("supervisor", "class:{class_id}")
        ),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureSlideTranslationStatusesResponse,
)
async def prepare_lecture_slide_translations(
    class_id: str,
    assistant_id: str,
    req: schemas.PrepareLectureSlideTranslationsRequest,
    request: StateRequest,
):
    return schemas.LectureSlideTranslationStatusesResponse(
        translations=await _prepare_lecture_slide_translations(
            request, class_id, assistant_id, req.language_codes
        )
    )


async def _prepare_lecture_slide_translations(
    request: StateRequest,
    class_id: str,
    assistant_id: str,
    language_codes: list[str],
) -> list[schemas.LectureSlideTranslationStatusResponse]:
    assistant = await lecture_slide_service.get_lecture_slide_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    if assistant.lecture_slide_deck_id is None:
        raise HTTPException(404, "Lecture slide deck not found.")
    deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
        request.state["db"], assistant.lecture_slide_deck_id
    )
    if deck is None:
        raise HTTPException(404, "Lecture slide deck not found.")
    if deck.status != schemas.LectureSlideDeckStatus.READY:
        raise HTTPException(409, "This lecture slide deck is not ready.")

    narration_model = profile_for(assistant, "narration").model
    supported_languages = {
        item.code: item for item in ELEVENLABS_MODEL_LANGUAGES[narration_model]
    }
    languages = []
    for code in dict.fromkeys(code.strip().lower() for code in language_codes):
        if code in {"original", "en"}:
            raise HTTPException(
                400, "The original lesson does not require preparation."
            )
        if code not in supported_languages:
            raise HTTPException(
                422,
                "The selected language is not supported by the configured ElevenLabs model.",
            )
        languages.append(supported_languages[code])
    for language in languages:
        await lecture_slide_processing.queue_lecture_slide_translation(
            request.state["db"],
            deck,
            language_code=language.code,
            language_name=language.name,
            openai_model=assistant.model,
        )
    await request.state["db"].commit()
    statuses = []
    for language in languages:
        translation = await models.LectureSlideTranslation.get_by_deck_and_language(
            request.state["db"], deck.id, language.code
        )
        statuses.append(
            lecture_slide_processing.lecture_slide_translation_status_response(
                translation,
                language_code=language.code,
                needs_reprocessing=await lecture_slide_processing.translation_needs_feedback(
                    request.state["db"], translation
                ),
            )
        )
    return statuses


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/lecture-video/retry",
    dependencies=[
        Depends(Authz("can_edit", "assistant:{assistant_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureVideoSummary,
)
async def retry_assistant_lecture_video_processing(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
):
    assistant = await lecture_video_service.get_lecture_video_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    if assistant.lecture_video_id is None:
        raise HTTPException(404, "Lecture video not found.")

    lecture_video = await models.LectureVideo.get_by_id_with_copy_context(
        request.state["db"], assistant.lecture_video_id
    )
    if lecture_video is None:
        raise HTTPException(404, "Lecture video not found.")
    if lecture_video.status != schemas.LectureVideoStatus.FAILED:
        raise HTTPException(
            status_code=409,
            detail="Lecture video retry is only available after lecture video processing fails.",
        )

    claimed_for_retry = (
        await lecture_video_processing.claim_failed_lecture_video_for_retry(
            request.state["db"], lecture_video.id
        )
    )
    if not claimed_for_retry:
        raise HTTPException(
            status_code=409,
            detail="Lecture video retry is only available after lecture video processing fails.",
        )

    refreshed_lecture_video = await models.LectureVideo.get_by_id_with_copy_context(
        request.state["db"], lecture_video.id
    )
    if refreshed_lecture_video is None:
        raise HTTPException(404, "Lecture video not found.")

    latest_failed_stage = await request.state["db"].scalar(
        select(models.LectureVideoProcessingRun.stage)
        .where(
            models.LectureVideoProcessingRun.lecture_video_id_snapshot
            == lecture_video.id,
            models.LectureVideoProcessingRun.status
            == schemas.LectureVideoProcessingRunStatus.FAILED,
        )
        .order_by(
            models.LectureVideoProcessingRun.finished_at.desc().nulls_last(),
            models.LectureVideoProcessingRun.id.desc(),
        )
        .limit(1)
    )

    needs_manifest_generation = (
        latest_failed_stage == schemas.LectureVideoProcessingStage.MANIFEST_GENERATION
        or (
            not refreshed_lecture_video.manual_manifest
            and len(refreshed_lecture_video.questions) == 0
        )
    )
    audio_keys_to_delete: list[str] = []
    if needs_manifest_generation:
        await _ensure_lecture_video_manifest_generation_configured(
            request.state["db"], int(class_id)
        )
        retry_run = (
            await lecture_video_processing.queue_manifest_generation_processing_run(
                request.state["db"],
                refreshed_lecture_video,
                assistant_id_at_start=assistant.id,
            )
        )
    else:
        audio_keys_to_delete = (
            await lecture_video_processing.reset_failed_narrations_for_retry(
                request.state["db"], lecture_video.id
            )
        )
        retry_run = await lecture_video_processing.queue_narration_processing_run(
            request.state["db"],
            refreshed_lecture_video,
            assistant_id_at_start=assistant.id,
        )
    if retry_run is None:
        raise HTTPException(
            status_code=409,
            detail="Lecture video retry is no longer available because the assistant or lecture video configuration changed.",
        )
    if audio_keys_to_delete and config.lecture_video_audio_store:
        for key in audio_keys_to_delete:
            await lecture_video_processing._delete_audio_key_quietly(key)
    refreshed_lecture_video_summary = await models.LectureVideo.get_by_id(
        request.state["db"], lecture_video.id
    )
    return await lecture_video_service.lecture_video_summary_from_model(
        request.state["db"], refreshed_lecture_video_summary or refreshed_lecture_video
    )


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/lecture-slides/retry",
    dependencies=[
        Depends(Authz("can_edit", "assistant:{assistant_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.LectureSlideSummary,
)
async def retry_assistant_lecture_slide_processing(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
):
    assistant = await lecture_slide_service.get_lecture_slide_assistant_for_class(
        request.state["db"], int(assistant_id), int(class_id)
    )
    if assistant.lecture_slide_deck_id is None:
        raise HTTPException(404, "Lecture slide deck not found.")

    deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
        request.state["db"], assistant.lecture_slide_deck_id
    )
    if deck is None or deck.class_id != int(class_id):
        raise HTTPException(404, "Lecture slide deck not found.")
    if deck.status != schemas.LectureSlideDeckStatus.FAILED:
        raise HTTPException(
            status_code=409,
            detail="Lecture slide retry is only available after lecture slide processing fails.",
        )

    latest_failed_run = await request.state["db"].scalar(
        select(models.LectureSlideProcessingRun)
        .where(
            models.LectureSlideProcessingRun.lecture_slide_deck_id_snapshot == deck.id,
            models.LectureSlideProcessingRun.status
            == schemas.LectureSlideProcessingRunStatus.FAILED,
        )
        .order_by(
            models.LectureSlideProcessingRun.finished_at.desc().nulls_last(),
            models.LectureSlideProcessingRun.id.desc(),
        )
        .limit(1)
    )
    if latest_failed_run is None:
        raise HTTPException(
            status_code=409,
            detail="Lecture slide retry is only available after lecture slide processing fails.",
        )

    retry_stage = schemas.LectureSlideProcessingStage(latest_failed_run.stage)
    if retry_stage == schemas.LectureSlideProcessingStage.NARRATION_TRANSCRIPTION:
        retry_stage = schemas.LectureSlideProcessingStage.NARRATION_AUDIO

    retry_run = await lecture_slide_processing.queue_lecture_slide_processing_run(
        request.state["db"],
        deck,
        requested_by_assistant_id=assistant.id,
        stage=retry_stage,
        narration_positions=latest_failed_run.narration_positions,
        force_manifest_generation=latest_failed_run.force_manifest_generation,
    )
    if retry_run is None:
        raise HTTPException(
            status_code=409,
            detail="Lecture slide retry is no longer available because the assistant or lecture slide configuration changed.",
        )

    refreshed_deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
        request.state["db"], deck.id
    )
    return await lecture_slide_service.lecture_slide_summary_from_model(
        refreshed_deck or deck
    )


@v1.post(
    "/class/{class_id}/lecture-video/voice/validate",
    dependencies=[
        Depends(Authz("can_create_assistants", "class:{class_id}")),
        Depends(CanCreateLectureLessons()),
    ],
    responses={
        200: {
            "content": {"audio/ogg": {}},
            "headers": {
                ELEVENLABS_VOICE_SAMPLE_TEXT_HEADER: {
                    "description": "Sample text used to generate the validation audio.",
                    "schema": {"type": "string"},
                }
            },
        }
    },
)
async def validate_class_lecture_video_voice(
    class_id: str,
    body: schemas.ValidateLectureVideoVoiceRequest,
    request: StateRequest,
):
    return await _validate_lecture_video_voice_id(
        int(class_id),
        request,
        body.voice_id,
        profile=(
            body.elevenlabs_profile
            if "elevenlabs_profile" in body.model_fields_set
            else None
        ),
        voice_settings=(
            None
            if "elevenlabs_profile" in body.model_fields_set
            else _elevenlabs_voice_settings_from_validation_request(body)
        ),
    )


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/lecture-video/voice/validate",
    dependencies=[Depends(Authz("can_edit", "assistant:{assistant_id}"))],
    responses={
        200: {
            "content": {"audio/ogg": {}},
            "headers": {
                ELEVENLABS_VOICE_SAMPLE_TEXT_HEADER: {
                    "description": "Sample text used to generate the validation audio.",
                    "schema": {"type": "string"},
                }
            },
        }
    },
)
async def validate_assistant_lecture_video_voice(
    class_id: str,
    assistant_id: str,
    body: schemas.ValidateLectureVideoVoiceRequest,
    request: StateRequest,
):
    assistant = await get_assistant_for_class(
        request.state["db"],
        class_id,
        int(assistant_id),
        detail=f"Assistant {assistant_id} not found.",
    )
    if assistant.interaction_mode not in {
        schemas.InteractionMode.LECTURE_VIDEO,
        schemas.InteractionMode.LECTURE_SLIDES,
    }:
        raise HTTPException(
            400,
            "This endpoint only supports assistants in Lecture Video or Lecture Slides mode.",
        )
    return await _validate_lecture_video_voice_id(
        int(class_id),
        request,
        body.voice_id,
        profile=(
            body.elevenlabs_profile
            if "elevenlabs_profile" in body.model_fields_set
            else None
        ),
        voice_settings=(
            None
            if "elevenlabs_profile" in body.model_fields_set
            else _elevenlabs_voice_settings_from_validation_request(body)
        ),
    )


@v1.delete(
    "/class/{class_id}/file/{file_id}",
    dependencies=[Depends(Authz("can_delete", "class_file:{file_id}"))],
    response_model=schemas.GenericStatus,
)
async def delete_file(
    class_id: str,
    file_id: str,
    request: StateRequest,
    bound_file: BoundFile,
    openai_client: FileClient,
):
    return await handle_delete_bound_file(
        request.state["db"], request.state["authz"], openai_client, bound_file
    )


@v1.delete(
    "/class/{class_id}/user/{user_id}/file/{file_id}",
    dependencies=[
        Depends(Authz("can_delete", "user_file:{file_id}")),
    ],
    response_model=schemas.GenericStatus,
)
async def delete_user_file(
    class_id: str,
    user_id: str,
    file_id: str,
    request: StateRequest,
    bound_file: BoundFile,
    openai_client: FileClient,
):
    return await handle_delete_bound_file(
        request.state["db"], request.state["authz"], openai_client, bound_file
    )


@v1.get(
    "/class/{class_id}/files",
    dependencies=[Depends(Authz("member", "class:{class_id}"))],
    response_model=schemas.Files,
)
async def list_files(class_id: str, request: StateRequest):
    ids = await request.state["authz"].list(
        f"user:{request.state['session'].user.id}", "can_view", "class_file"
    )
    class_ids = await request.state["authz"].list(
        f"class:{class_id}",
        "parent",
        "class_file",
    )

    file_ids = list(set(ids) & set(class_ids))
    files = await models.File.get_all_by_id(request.state["db"], file_ids)
    return {"files": files}


@v1.get(
    "/class/{class_id}/assistants",
    dependencies=[Depends(Authz("can_view_assistants", "class:{class_id}"))],
    response_model=schemas.Assistants,
)
async def list_assistants(class_id: str, request: StateRequest):
    # Only return assistants that are in the class and are visible to the current user.
    all_for_class = await models.Assistant.get_by_class_id_with_lecture_video(
        request.state["db"], int(class_id)
    )
    filters = await request.state["authz"].check(
        [
            (
                request.state["auth_user"]
                if not request.state["is_anonymous"]
                else request.state["anonymous_share_token_auth"],
                "can_view",
                f"assistant:{a.id}",
            )
            for a in all_for_class
        ]
    )
    assts = [a for a, f in zip(all_for_class, filters, strict=False) if f]

    creator_ids = {a.creator_id for a in assts}
    creators = await models.User.get_all_by_id(request.state["db"], list(creator_ids))
    creator_perms = await request.state["authz"].check(
        [
            (
                f"user:{id_}",
                "supervisor",
                f"class:{class_id}",
            )
            for id_ in creator_ids
        ]
    )
    endorsed_creators = {
        id_ for id_, perm in zip(creator_ids, creator_perms, strict=False) if perm
    }

    ret_assistants = list[schemas.Assistant]()
    has_elevated_perm_check = await request.state["authz"].check(
        [
            (
                request.state["auth_user"]
                if not request.state["is_anonymous"]
                else request.state["anonymous_share_token_auth"],
                "can_edit",
                f"assistant:{asst.id}",
            )
            for asst in assts
        ]
    )
    is_class_supervisor = await request.state["authz"].test(
        f"user:{request.state['session'].user.id}",
        "supervisor",
        f"class:{class_id}",
    )
    for asst, has_elevated_permissions in zip(
        assts, has_elevated_perm_check, strict=False
    ):
        cur_asst = await assistant_service.assistant_response_from_model(
            request.state["db"], asst
        )

        if not has_elevated_permissions:
            cur_asst.notes = None

            if asst.hide_prompt:
                cur_asst.instructions = ""

        # For now, "endorsed" creators are published assistants that were
        # created by a teacher or admin.
        #
        # TODO(jnu): separate this into an explicit category where teachers
        # can mark any public assistant as "endorsed."
        # https://github.com/stanford-policylab/pingpong/issues/226
        if asst.published and asst.creator_id in endorsed_creators:
            cur_asst.endorsed = True

        if is_class_supervisor:
            cur_asst.share_links = await models.AnonymousLink.get_by_assistant_id(
                request.state["db"], asst.id
            )

        ret_assistants.append(cur_asst)

    return {
        "assistants": ret_assistants,
        "creators": {c.id: c for c in creators},
    }


ASSISTANT_AVATAR_CONTENT_TYPES = {
    "image/gif": ".gif",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


def _assistant_avatar_matches_content_type(content_type: str, header: bytes) -> bool:
    if content_type == "image/png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if content_type == "image/jpeg":
        return header.startswith(b"\xff\xd8\xff")
    if content_type == "image/gif":
        return header.startswith((b"GIF87a", b"GIF89a"))
    if content_type == "image/webp":
        return (
            len(header) >= 12 and header.startswith(b"RIFF") and header[8:12] == b"WEBP"
        )
    return False


def _schedule_avatar_store_deletion(
    request: StateRequest, keys: list[str], *, after_commit: bool
) -> None:
    if not keys:
        return

    async def delete_keys() -> None:
        for key in keys:
            try:
                await config.file_store.store.delete(key)
            except Exception:
                logger.exception(
                    "Failed to clean up assistant avatar object %s",
                    sanitize_for_log(key),
                )

    callback_key = "after_db_commit" if after_commit else "after_db_rollback"
    request.state[callback_key].append(delete_keys)


async def _delete_avatar_file_record(
    session: AsyncSession, avatar_file: models.File
) -> list[str]:
    candidate_s3_file_id = avatar_file.s3_file_id
    await models.File.delete(session, avatar_file.id)
    await session.flush()
    if candidate_s3_file_id is None:
        return []

    orphaned_s3_files = await models.S3File.get_orphaned_by_ids(
        session, [candidate_s3_file_id]
    )
    await models.S3File.delete_by_ids(
        session, [s3_file.id for s3_file in orphaned_s3_files]
    )
    await session.flush()
    return [s3_file.key for s3_file in orphaned_s3_files]


async def _delete_assistant_avatar(
    session: AsyncSession, assistant: models.Assistant
) -> list[str]:
    avatar_file_id = assistant.avatar_file_id
    if avatar_file_id is None:
        return []

    avatar_file = await models.File.get_by_id_with_download(session, avatar_file_id)
    assistant.avatar_file_id = None
    session.add(assistant)
    await session.flush()

    if avatar_file is None:
        return []

    return await _delete_avatar_file_record(session, avatar_file)


async def _ensure_assistant_avatar_is_editable(
    request: StateRequest, assistant: models.Assistant, class_id: str
) -> None:
    if not assistant.locked:
        return
    if await request.state["authz"].test(
        f"user:{request.state['session'].user.id}",
        "admin",
        f"class:{class_id}",
    ):
        return
    raise HTTPException(
        403,
        "This assistant is locked and cannot be edited. "
        "Please create a new assistant if you need to make changes.",
    )


@v1.get(
    "/class/{class_id}/assistant/{assistant_id}/avatar",
    dependencies=[Depends(Authz("can_view", "assistant:{assistant_id}"))],
)
async def get_assistant_avatar(class_id: str, assistant_id: str, request: StateRequest):
    assistant = await get_assistant_for_class(
        request.state["db"],
        class_id,
        int(assistant_id),
        detail="Assistant avatar not found.",
    )
    if assistant.avatar_file_id is None:
        raise HTTPException(404, "Assistant avatar not found.")

    avatar_file = await models.File.get_by_id_with_download(
        request.state["db"], assistant.avatar_file_id
    )
    if avatar_file is None or avatar_file.s3_file is None:
        raise HTTPException(404, "Assistant avatar not found.")

    return StreamingResponse(
        config.file_store.store.get(name=avatar_file.s3_file.key),
        media_type=avatar_file.content_type,
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )


@v1.get(
    "/class/{class_id}/thread/{thread_id}/assistant-avatar",
    dependencies=[Depends(Authz("can_view", "thread:{thread_id}"))],
)
async def get_thread_assistant_avatar(
    class_id: str, thread_id: str, request: StateRequest
):
    thread = await get_thread_for_class(
        request.state["db"],
        class_id,
        int(thread_id),
        detail="Assistant avatar not found.",
    )
    if thread.assistant_id is None:
        raise HTTPException(404, "Assistant avatar not found.")

    assistant = await models.Assistant.get_by_id(
        request.state["db"], thread.assistant_id
    )
    if assistant is None or assistant.avatar_file_id is None:
        raise HTTPException(404, "Assistant avatar not found.")

    avatar_file = await models.File.get_by_id_with_download(
        request.state["db"], assistant.avatar_file_id
    )
    if avatar_file is None or avatar_file.s3_file is None:
        raise HTTPException(404, "Assistant avatar not found.")

    return StreamingResponse(
        config.file_store.store.get(name=avatar_file.s3_file.key),
        media_type=avatar_file.content_type,
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/avatar",
    dependencies=[
        Depends(Authz("can_edit", "assistant:{assistant_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.Assistant,
)
async def upload_assistant_avatar(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
    upload: UploadFile,
):
    assistant = await get_assistant_for_class(
        request.state["db"], class_id, int(assistant_id)
    )
    await _ensure_assistant_avatar_is_editable(request, assistant, class_id)

    content_type = (upload.content_type or "").lower().split(";", maxsplit=1)[0]
    suffix = ASSISTANT_AVATAR_CONTENT_TYPES.get(content_type)
    if suffix is None:
        raise HTTPException(415, "Avatar must be a PNG, JPEG, GIF, or WebP image.")
    upload.file.seek(0, 2)
    upload_size = upload.file.tell()
    upload.file.seek(0)
    if upload_size > config.upload.assistant_avatar_max_size:
        raise HTTPException(
            413,
            "Avatar is too large. "
            f"Maximum size is {humanize.naturalsize(config.upload.assistant_avatar_max_size)}.",
        )
    header = upload.file.read(16)
    upload.file.seek(0)
    if not _assistant_avatar_matches_content_type(content_type, header):
        raise HTTPException(415, "Uploaded file does not match its image type.")

    key = f"assistant_avatar_{uuid.uuid7()}{suffix}"
    avatar_file = models.File(
        name=upload.filename or f"avatar{suffix}",
        content_type=content_type,
        file_id="",
        class_id=assistant.class_id,
        uploader_id=request.state["session"].user.id,
        private=False,
    )
    request.state["db"].add(avatar_file)
    await request.state["db"].flush()

    try:
        await config.file_store.store.put(key, upload.file, content_type)
        await models.S3File.create(
            request.state["db"], key=key, file_obj_ids=[avatar_file.id]
        )
    except Exception:
        await models.File.delete(request.state["db"], avatar_file.id)
        try:
            await config.file_store.store.delete(key)
        except Exception:
            logger.exception("Failed to clean up assistant avatar upload %s", key)
        raise
    _schedule_avatar_store_deletion(request, [key], after_commit=False)

    old_avatar_file_id = assistant.avatar_file_id
    assistant.avatar_file_id = avatar_file.id
    request.state["db"].add(assistant)
    await request.state["db"].flush()

    if old_avatar_file_id is not None and old_avatar_file_id != avatar_file.id:
        old_file = await models.File.get_by_id_with_download(
            request.state["db"], old_avatar_file_id
        )
        if old_file is not None:
            old_avatar_keys = await _delete_avatar_file_record(
                request.state["db"], old_file
            )
            _schedule_avatar_store_deletion(request, old_avatar_keys, after_commit=True)

    loaded_assistant = await models.Assistant.get_by_id_with_lecture_video(
        request.state["db"], assistant.id
    )
    return await assistant_service.assistant_response_from_model(
        request.state["db"], loaded_assistant or assistant
    )


@v1.delete(
    "/class/{class_id}/assistant/{assistant_id}/avatar",
    dependencies=[
        Depends(Authz("can_edit", "assistant:{assistant_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.Assistant,
)
async def delete_assistant_avatar(
    class_id: str, assistant_id: str, request: StateRequest
):
    assistant = await get_assistant_for_class(
        request.state["db"], class_id, int(assistant_id)
    )
    await _ensure_assistant_avatar_is_editable(request, assistant, class_id)

    old_avatar_keys = await _delete_assistant_avatar(request.state["db"], assistant)
    _schedule_avatar_store_deletion(request, old_avatar_keys, after_commit=True)
    loaded_assistant = await models.Assistant.get_by_id_with_lecture_video(
        request.state["db"], assistant.id
    )
    return await assistant_service.assistant_response_from_model(
        request.state["db"], loaded_assistant or assistant
    )


async def _validate_lecture_gemini_model(
    request: StateRequest, class_id: str, model_id: str | None
) -> None:
    if model_id is None:
        return
    available = await list_class_generation_models(request.state["db"], int(class_id))
    if not any(model.id == model_id for model in available.models):
        raise HTTPException(
            400, "The selected Google material creation model is not available."
        )


async def _validate_lecture_generation_model(
    request: StateRequest,
    class_id: str,
    model_id: str | None,
    available_models: list[schemas.AssistantModel],
    *,
    current_model: str | None = None,
) -> None:
    if model_id is None:
        return
    model = next((item for item in available_models if item.id == model_id), None)
    if (
        model is None
        or not model.is_available
        or (model.hide_in_model_selector and model_id != current_model)
        or model.type != schemas.InteractionMode.CHAT
        or not model.supports_next_gen_assistants
    ):
        raise HTTPException(
            400, "The selected material creation model is not available."
        )
    if (
        model_id != current_model
        and model_id in ADMIN_ONLY_MODELS
        and not await request.state["authz"].test(
            f"user:{request.state['session'].user.id}", "admin", f"class:{class_id}"
        )
    ):
        raise HTTPException(
            400, "The selected material creation model is not available."
        )


@v1.post(
    "/class/{class_id}/assistant",
    dependencies=[
        Depends(Authz("can_create_assistants", "class:{class_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.Assistant,
)
async def create_assistant(
    class_id: str,
    req: schemas.CreateAssistant,
    request: StateRequest,
    openai_client: OpenAIClient,
):
    await get_attachment_files_for_class(
        request.state["db"],
        class_id,
        (req.file_search_file_ids or []) + (req.code_interpreter_file_ids or []),
    )
    class_id_int = int(class_id)
    creator_id = request.state["session"].user.id

    class_models_response = schemas.AssistantModels.model_validate(
        await list_class_models(
            class_id=class_id, request=request, openai_client=openai_client
        )
    )
    class_models = class_models_response.models
    if req.interaction_mode == schemas.InteractionMode.LECTURE_VIDEO:
        await _validate_lecture_gemini_model(
            request, class_id, req.lecture_gemini_model
        )
    await _validate_lecture_generation_model(
        request, class_id, req.lecture_generation_model, class_models
    )

    model_record = next(
        (model for model in class_models if model.id == req.model), None
    )

    if not model_record or not model_record.is_available:
        raise HTTPException(
            status_code=400,
            detail="The selected model is not available. Select an available model before saving the assistant.",
        )

    # Hidden models cannot be selected for new assistants.
    if model_record.hide_in_model_selector:
        raise HTTPException(
            status_code=400,
            detail=f"Model {req.model} is not available for use.",
        )

    # For now, allow chat mode models to be used in lecture video assistants
    # TODO: Introduce lecture_video type in AssistantModelDict.type
    _interaction_mode = (
        schemas.InteractionMode.CHAT
        if req.interaction_mode
        in {
            schemas.InteractionMode.LECTURE_VIDEO,
            schemas.InteractionMode.LECTURE_SLIDES,
        }
        else req.interaction_mode
    )

    # Check that the model supports the interaction mode
    if model_record.type != _interaction_mode:
        raise HTTPException(
            status_code=400,
            detail=f"Model {req.model} is not available for use in {req.interaction_mode} mode.",
        )

    # Check that the model supports the assistant version
    if req.create_classic_assistant and not model_record.supports_classic_assistants:
        raise HTTPException(
            status_code=400,
            detail=f"Model {req.model} does not support classic assistants.",
        )

    if (
        not req.create_classic_assistant
        and not model_record.supports_next_gen_assistants
    ):
        raise HTTPException(
            status_code=400,
            detail=f"Model {req.model} does not support next generation assistants.",
        )

    reasoning_effort_map = get_reasoning_effort_map(model_record.id)
    if (
        req.reasoning_effort is not None
        and req.reasoning_effort not in reasoning_effort_map
    ):
        raise HTTPException(
            400,
            f"Reasoning effort is not supported for model {model_record.name}.",
        )

    if (
        req.reasoning_effort == -1
        and req.tools
        and len(req.tools) > 0
        and (
            "minimal" in reasoning_effort_map.values()
            or (
                reasoning_effort_map.get(-1) == "none"
                and not model_record.supports_tools_with_none_reasoning_effort
            )
        )
    ):
        raise HTTPException(
            400,
            (
                "You cannot use tools when the reasoning effort is set to 'None'. Please select a higher reasoning effort level."
                if reasoning_effort_map.get(-1) == "none"
                and not model_record.supports_tools_with_none_reasoning_effort
                else "You cannot use tools when the reasoning effort is set to 'Minimal'. Please select a higher reasoning effort level."
            ),
        )

    if req.verbosity is not None and not model_record.supports_verbosity:
        raise HTTPException(
            400,
            "The selected model does not support verbosity settings. Please select a different model or remove the verbosity setting.",
        )

    if req.temperature is not None and not supports_temperature_for_reasoning(
        model_record.id, req.reasoning_effort
    ):
        raise HTTPException(
            400,
            "The selected model and reasoning effort do not support temperature settings. Please select a different model or reasoning effort, or remove the temperature setting.",
        )

    # Check that the model is not admin-only
    if not await request.state["authz"].test(
        f"user:{creator_id}",
        "admin",
        f"class:{class_id}",
    ):
        if req.model in ADMIN_ONLY_MODELS:
            raise HTTPException(
                status_code=400,
                detail=f"Model {req.model} is not available for use.",
            )

    if req.interaction_mode in {
        schemas.InteractionMode.LECTURE_VIDEO,
        schemas.InteractionMode.LECTURE_SLIDES,
    }:
        if not await CanCreateLectureLessons().test_with_cache(request):
            raise HTTPException(
                status_code=403,
                detail="You lack permission to create assistants in lecture lesson modes.",
            )
    if req.published:
        if not await request.state["authz"].test(
            f"user:{creator_id}", "can_publish_assistants", f"class:{class_id}"
        ):
            raise HTTPException(403, "You lack permission to publish an assistant.")

    class_ = await models.Class.get_by_id(request.state["db"], class_id_int)
    if not class_:
        raise HTTPException(
            status_code=404,
            detail=f"Associated class {class_id} not found.",
        )
    deleted_private_files = req.deleted_private_files or []
    await validate_private_file_delete_permissions(
        request.state["db"], class_id_int, deleted_private_files
    )

    # Check Azure compatibility for lecture lesson modes.
    if (
        req.interaction_mode
        in {
            schemas.InteractionMode.LECTURE_VIDEO,
            schemas.InteractionMode.LECTURE_SLIDES,
        }
        and class_.api_key_obj
        and class_.api_key_obj.provider == "azure"
    ):
        raise HTTPException(
            status_code=400,
            detail="Assistants in lecture lesson modes do not support Azure OpenAI. Please select a different interaction mode or use another group.",
        )
    if req.interaction_mode == schemas.InteractionMode.LECTURE_VIDEO:
        lecture_video_context = await _get_class_lecture_video_provider_flags(
            request.state["db"], class_id_int
        )
        if not lecture_video_context["lecture_video_enabled"]:
            raise HTTPException(
                status_code=400,
                detail=_get_lecture_video_provider_prerequisite_message(
                    lecture_video_context
                ),
            )

    # Update (June 2026): Ignore assistant version change requests.
    # Support for Classic Assistants and Threads is deprecated,
    # as the OpenAI Assistants API service is shutting down on August 26, 2026.
    # It will be removed in PingPong 8.0.
    assistant_version = 3
    # if req.interaction_mode in {
    #     schemas.InteractionMode.LECTURE_VIDEO,
    #     schemas.InteractionMode.LECTURE_SLIDES,
    # }:
    #     # Lecture lesson assistants require Version 3
    #     assistant_version = 3
    # else:
    #     if not req.create_classic_assistant:
    #         assistant_version = 3
    #     else:
    #         assistant_version = 2
    del req.create_classic_assistant

    if req.input_moderation_enabled and not _is_lecture_lesson_mode(
        req.interaction_mode
    ):
        raise HTTPException(
            status_code=400,
            detail="Input monitoring is only available for lecture video and lecture slides assistants.",
        )

    # Check that the class is not private if user information should be recorded
    if class_.private and (
        "should_record_user_information" in req.model_fields_set
        and req.should_record_user_information
    ):
        raise HTTPException(
            status_code=400,
            detail="This class is private and does not allow recording user information.",
        )
    if req.prevent_user_thread_deletion and not req.should_record_user_information:
        raise HTTPException(
            status_code=400,
            detail="Preventing conversation deletion requires recording user information.",
        )
    if req.hide_file_search_document_names and not req.hide_file_search_result_quotes:
        raise HTTPException(
            status_code=400,
            detail="Cannot hide document names while showing result quotes. Please enable 'Hide File Search Result Quotes from Members' or disable 'Completely Hide File Search Results from Members'.",
        )

    if req.hide_web_search_actions and not req.hide_web_search_sources:
        raise HTTPException(
            status_code=400,
            detail="Cannot hide web search actions while showing sources. Please enable 'Hide Web Search Sources from Members' or disable 'Completely Hide Web Search Actions from Members'.",
        )

    uses_web_search = {"type": "web_search"} in req.tools
    if uses_web_search and not model_record.supports_web_search:
        raise HTTPException(
            status_code=400,
            detail="The selected model does not support Web Search. Please select a different model or remove the Web Search tool.",
        )

    uses_mcp_server = {"type": "mcp_server"} in req.tools
    if uses_mcp_server and not model_record.supports_mcp_server:
        raise HTTPException(
            status_code=400,
            detail="The selected model does not support MCP Servers. Please select a different model or remove the MCP Server tool.",
        )
    if uses_mcp_server and assistant_version <= 2:
        # Intentionally retained while the deprecated Classic Assistants path remains.
        # codeql[py/unreachable-statement]
        raise HTTPException(
            status_code=400,
            detail="Classic Assistants do not support MCP Server tools. To use MCP Servers, create a Next-Gen Assistant.",
        )

    # Validate MCP servers - auth_type must match provided credentials
    for mcp_input in req.mcp_servers:
        if (
            mcp_input.auth_type == schemas.MCPAuthType.TOKEN
            and not mcp_input.authorization_token
        ):
            raise HTTPException(
                status_code=400,
                detail=f"MCP server '{mcp_input.server_url}' has auth_type 'token' but no authorization_token provided.",
            )
        if mcp_input.auth_type == schemas.MCPAuthType.HEADER and not mcp_input.headers:
            raise HTTPException(
                status_code=400,
                detail=f"MCP server '{mcp_input.server_url}' has auth_type 'header' but no headers provided.",
            )

    if uses_web_search and assistant_version <= 2:
        # Intentionally retained while the deprecated Classic Assistants path remains.
        # codeql[py/unreachable-statement]
        raise HTTPException(
            status_code=400,
            detail="Classic Assistants do not support Web Search capabilities. To use Web Search, create a Next-Gen Assistant.",
        )

    tool_resources: ToolResources = {}
    vector_store_object_id = None
    uses_voice = req.interaction_mode == schemas.InteractionMode.VOICE
    is_video = req.interaction_mode == schemas.InteractionMode.LECTURE_VIDEO
    is_slides = req.interaction_mode == schemas.InteractionMode.LECTURE_SLIDES
    is_lesson_mode = is_video or is_slides
    if is_video and req.lecture_gemini_model is None:
        req.lecture_gemini_model = DEFAULT_LECTURE_GEMINI_MODEL
    if is_lesson_mode:
        req.use_latex = True
        req.use_mermaid = True
        req.use_svg = True
    lecture_video_object_id = None
    lecture_video_manifest = None
    lecture_video_voice_id = None
    lecture_video_voice_id_validated = False
    lecture_video_generation_prompt = None
    lecture_video_video_description_duration_ms = None
    lecture_video_voice_profile = req.elevenlabs_config.knowledge_check
    overwrite_lecture_video_manifest = (
        bool(req.overwrite_manifest)
        if "overwrite_manifest" in req.model_fields_set
        else False
    )
    lecture_slide_deck_object_id = None
    lecture_slide_deck = None
    lecture_slide_voice_id = None
    lecture_slide_generation_prompt = None
    lecture_slide_narration_prompt = None
    lecture_slide_page_notes_present = (
        "lecture_slide_page_notes" in req.model_fields_set
    )
    lecture_slide_content_items_present = (
        "lecture_slide_content_items" in req.model_fields_set
    )
    lecture_slide_context_files_present = (
        "lecture_slide_additional_context_file_ids" in req.model_fields_set
    )
    lecture_slide_questions_present = "lecture_slide_questions" in req.model_fields_set
    lecture_slide_page_notes = req.lecture_slide_page_notes
    lecture_slide_content_items = req.lecture_slide_content_items
    lecture_slide_additional_context_file_ids = (
        req.lecture_slide_additional_context_file_ids
    )
    lecture_slide_additional_context_file_metadata = (
        req.lecture_slide_additional_context_file_metadata
    )
    lecture_slide_questions = req.lecture_slide_questions

    if is_video:
        if req.lecture_video_id is None:
            raise HTTPException(
                status_code=400,
                detail="Specifying a lecture_video_id is required for lecture video assistants.",
            )
        if overwrite_lecture_video_manifest and req.lecture_video_manifest is None:
            raise HTTPException(
                status_code=400,
                detail="Specifying a lecture_video_manifest is required when overwriting a lecture video manifest.",
            )
        if (
            not overwrite_lecture_video_manifest
            and req.lecture_video_manifest is not None
        ):
            raise HTTPException(
                status_code=400,
                detail="lecture_video_manifest cannot be supplied when overwrite_manifest is false.",
            )
        if req.voice_id is None:
            raise HTTPException(
                status_code=400,
                detail="Specifying a voice_id is required for lecture video assistants.",
            )
        if not overwrite_lecture_video_manifest:
            await _ensure_lecture_video_manifest_generation_configured(
                request.state["db"], class_id_int
            )

        lecture_video = await models.LectureVideo.get_by_id_for_class(
            request.state["db"], req.lecture_video_id, class_id_int
        )
        if not lecture_video:
            raise HTTPException(
                status_code=404,
                detail="Could not find the lecture video you specified. Please try again.",
            )
        await lecture_video_service.ensure_lecture_video_is_unassigned(
            request.state["db"], lecture_video.id
        )
        lecture_video_object_id = lecture_video.id
        lecture_video_manifest = req.lecture_video_manifest
        lecture_video_voice_id = req.voice_id
        lecture_video_generation_prompt = req.generation_prompt
        lecture_video_video_description_duration_ms = req.video_description_duration_ms
        try:
            await validate_lecture_video_voice_id_or_raise(
                class_id_int,
                request,
                lecture_video_voice_id,
                profile=lecture_video_voice_profile,
            )
        except (
            LectureVideoVoiceValidationError,
            ClassCredentialValidationSSLError,
            ClassCredentialValidationUnavailableError,
        ) as exc:
            _raise_http_for_lecture_video_voice_validation_error(exc)
        lecture_video_voice_id_validated = True
    elif not is_slides and (
        req.lecture_video_id is not None
        or req.lecture_video_manifest is not None
        or req.lecture_slide_deck_id is not None
        or req.lecture_slide_page_notes
        or req.lecture_slide_content_items
        or req.lecture_slide_additional_context_file_ids
        or req.lecture_slide_questions
        or req.voice_id is not None
        or req.generation_prompt is not None
        or req.narration_prompt is not None
        or req.video_description_duration_ms is not None
        or req.overwrite_manifest is not None
    ):
        raise HTTPException(
            status_code=400,
            detail="Lecture lesson data can only be set for assistants in Lecture Video or Lecture Slides mode.",
        )

    if is_slides:
        lecture_video_voice_profile = req.elevenlabs_config.narration
        if req.lecture_slide_deck_id is None:
            raise HTTPException(
                status_code=400,
                detail="Specifying a lecture_slide_deck_id is required for lecture slide assistants.",
            )
        if req.voice_id is None:
            raise HTTPException(
                status_code=400,
                detail="Specifying a voice_id is required for lecture slide assistants.",
            )
        lecture_slide_deck = await models.LectureSlideDeck.get_by_id_for_class(
            request.state["db"], req.lecture_slide_deck_id, class_id_int
        )
        if not lecture_slide_deck:
            raise HTTPException(
                status_code=404,
                detail="Could not find the lecture slide deck you specified. Please try again.",
            )
        await lecture_slide_service.ensure_lecture_slide_deck_is_unassigned(
            request.state["db"], lecture_slide_deck.id
        )
        lecture_slide_deck_object_id = lecture_slide_deck.id
        lecture_slide_voice_id = req.voice_id
        lecture_slide_generation_prompt = req.generation_prompt
        lecture_slide_narration_prompt = req.narration_prompt
        lecture_slide_additional_context_file_ids = (
            req.lecture_slide_additional_context_file_ids
        )
        lecture_slide_additional_context_file_metadata = (
            req.lecture_slide_additional_context_file_metadata
        )
        try:
            await validate_lecture_video_voice_id_or_raise(
                class_id_int,
                request,
                lecture_slide_voice_id,
                profile=lecture_video_voice_profile,
            )
        except (
            LectureVideoVoiceValidationError,
            ClassCredentialValidationSSLError,
            ClassCredentialValidationUnavailableError,
        ) as exc:
            _raise_http_for_lecture_video_voice_validation_error(exc)

    if req.file_search_file_ids:
        if len(req.file_search_file_ids) > 1000:
            raise HTTPException(
                status_code=400,
                detail="You can only select up to 1000 files for File Search.",
            )
        if uses_voice:
            raise HTTPException(
                status_code=400,
                detail="File search is not supported in Voice mode.",
            )
        vector_store_id, vector_store_object_id = await create_vector_store(
            request.state["db"],
            openai_client,
            class_id,
            req.file_search_file_ids,
            type=schemas.VectorStoreType.ASSISTANT,
        )
        tool_resources["file_search"] = {"vector_store_ids": [vector_store_id]}

    del req.file_search_file_ids

    if req.code_interpreter_file_ids:
        if uses_voice:
            raise HTTPException(
                status_code=400,
                detail="Code interpreter is not supported in Voice mode.",
            )
        tool_resources["code_interpreter"] = {"file_ids": req.code_interpreter_file_ids}

    if assistant_version <= 2:
        # Intentionally retained while the deprecated Classic Assistants path remains.
        # codeql[py/unreachable-statement]
        try:
            if uses_voice:
                _model = "gpt-4o"
            else:
                _model = (
                    get_azure_model_deployment_name_equivalent(req.model)
                    if isinstance(openai_client, openai.AsyncAzureOpenAI)
                    else req.model
                )

            # Set default temperature based on the interaction mode
            # This is to ensure that the temperature is set
            # appropriately for the mode.
            if "temperature" not in req.model_fields_set or req.temperature is None:
                if uses_voice:
                    req.temperature = 0.8
                else:
                    req.temperature = 0.2

            new_asst = await openai_client.beta.assistants.create(
                instructions=format_instructions(
                    req.instructions,
                    use_latex=req.use_latex,
                    use_mermaid=req.use_mermaid,
                    use_svg=req.use_svg,
                    use_image_descriptions=req.use_image_descriptions,
                ),
                model=_model,
                tools=req.tools,
                temperature=req.temperature,
                metadata={"class_id": class_id, "creator_id": str(creator_id)},
                tool_resources=tool_resources,
            )
        except openai.BadRequestError as e:
            await record_model_error(openai_client, e)
            raise HTTPException(
                400, get_details_from_api_error(e, "OpenAI rejected this request")
            )
        except openai.NotFoundError as e:
            await record_model_error(openai_client, e)
            if e.code == "DeploymentNotFound":
                raise HTTPException(
                    404,
                    f"Deployment <b>{_model}</b> does not exist on Azure. Please make sure the <b>deployment name</b> matches the one in Azure. If you created the deployment within the last 5 minutes, please wait a moment and try again.",
                )
            raise HTTPException(
                404, get_details_from_api_error(e, "OpenAI rejected this request")
            )
    elif assistant_version == 3:
        responses_api_transition_logger.debug(
            "Creating a Version 3 assistant; skipping creation of OpenAI Assistants API object."
        )
        new_asst = None
    else:
        raise HTTPException(400, "Invalid assistant version")

    try:
        del req.deleted_private_files
        mcp_servers_input = req.mcp_servers or []
        del req.mcp_servers
        del req.lecture_video_id
        del req.lecture_video_manifest
        del req.lecture_slide_deck_id
        del req.lecture_slide_page_notes
        del req.lecture_slide_content_items
        del req.lecture_slide_additional_context_file_ids
        del req.lecture_slide_additional_context_file_metadata
        del req.lecture_slide_questions
        del req.voice_id
        del req.generation_prompt
        del req.narration_prompt
        del req.video_description_duration_ms
        del req.overwrite_manifest

        try:
            asst = await models.Assistant.create(
                request.state["db"],
                req,
                class_id=class_id_int,
                user_id=creator_id,
                assistant_id=new_asst.id if new_asst else None,
                vector_store_id=vector_store_object_id,
                lecture_video_id=lecture_video_object_id,
                lecture_slide_deck_id=lecture_slide_deck_object_id,
                version=assistant_version,
            )
        except IntegrityError as e:
            lecture_video_service.raise_if_lecture_video_assignment_conflict(e)
            lecture_slide_service.raise_if_lecture_slide_assignment_conflict(e)
            raise

        if is_video:
            assert lecture_video is not None  # for mypy
            if lecture_video_voice_id is None:
                raise HTTPException(400, "Lecture video voice is required.")
            if not lecture_video_voice_id_validated:
                try:
                    await validate_lecture_video_voice_id_or_raise(
                        class_id_int,
                        request,
                        lecture_video_voice_id,
                        profile=lecture_video_voice_profile,
                    )
                except (
                    LectureVideoVoiceValidationError,
                    ClassCredentialValidationSSLError,
                    ClassCredentialValidationUnavailableError,
                ) as exc:
                    _raise_http_for_lecture_video_voice_validation_error(exc)
            lecture_video.voice_id = lecture_video_voice_id
            lecture_video.generation_prompt = lecture_video_generation_prompt
            if lecture_video_video_description_duration_ms is not None:
                lecture_video.video_description_duration_ms = (
                    lecture_video_video_description_duration_ms
                )
            if overwrite_lecture_video_manifest:
                if lecture_video_manifest is None:
                    raise HTTPException(400, "Lecture video manifest is required.")
                await lecture_video_processing.cancel_manifest_generation_processing_runs(
                    request.state["db"],
                    lecture_video.id,
                    schemas.LectureVideoProcessingCancelReason.MANUAL_MANIFEST_REPLACED,
                )
                await lecture_video_service.persist_manifest(
                    request.state["db"],
                    lecture_video,
                    lecture_video_manifest,
                    voice_id=lecture_video_voice_id,
                    manual_manifest=True,
                )
                await lecture_video_processing.queue_narration_processing_run(
                    request.state["db"],
                    lecture_video,
                    assistant_id_at_start=asst.id,
                )
            else:
                lecture_video.manual_manifest = False
                await lecture_video_processing.queue_manifest_generation_processing_run(
                    request.state["db"],
                    lecture_video,
                    assistant_id_at_start=asst.id,
                )

        if is_slides:
            assert lecture_slide_deck is not None
            if lecture_slide_voice_id is None:
                raise HTTPException(400, "Lecture slide voice is required.")
            lecture_slide_deck.voice_id = lecture_slide_voice_id
            lecture_slide_deck.generation_prompt = lecture_slide_generation_prompt
            lecture_slide_deck.narration_prompt = lecture_slide_narration_prompt
            if lecture_slide_content_items_present:
                await lecture_slide_service.apply_lecture_slide_content_items(
                    request.state["db"],
                    lecture_slide_deck,
                    lecture_slide_content_items,
                    uploader_id=request.state["session"].user.id,
                )
            elif not lecture_slide_deck.pages:
                await lecture_slide_service.apply_lecture_slide_content_items(
                    request.state["db"],
                    lecture_slide_deck,
                    lecture_slide_service.default_lecture_slide_content_items(
                        lecture_slide_deck
                    ),
                    uploader_id=request.state["session"].user.id,
                )
            if lecture_slide_page_notes_present:
                await lecture_slide_service.apply_lecture_slide_page_notes(
                    request.state["db"], lecture_slide_deck, lecture_slide_page_notes
                )
            if lecture_slide_context_files_present:
                await (
                    lecture_slide_service.apply_lecture_slide_additional_context_files(
                        request.state["db"],
                        lecture_slide_deck,
                        lecture_slide_additional_context_file_ids,
                        uploader_id=request.state["session"].user.id,
                        metadata=lecture_slide_additional_context_file_metadata,
                    )
                )
            if lecture_slide_questions_present:
                await lecture_slide_service.apply_lecture_slide_question_drafts(
                    request.state["db"],
                    lecture_slide_deck,
                    lecture_slide_questions,
                    preserve_complete_manifest=True,
                )
            await lecture_slide_processing.queue_lecture_slide_processing_run(
                request.state["db"],
                lecture_slide_deck,
                requested_by_assistant_id=asst.id,
            )

        # Delete private files uploaded but not attached to the assistant
        files_to_delete = await models.File.get_files_not_used_by_assistant(
            request.state["db"], asst.id, deleted_private_files
        )
        await handle_delete_files(
            request.state["db"],
            request.state["authz"],
            openai_client,
            files_to_delete,
            class_id=int(class_id),
            skip_in_use=True,
        )

        # Create MCP servers and associate with assistant
        if mcp_servers_input:

            async def create_mcp_server(
                mcp_input: schemas.MCPServerToolInput, assistant_id: int
            ) -> models.MCPServerTool:
                headers_json = None
                authorization_token = None
                if mcp_input.auth_type == schemas.MCPAuthType.HEADER:
                    headers_json = (
                        json.dumps(mcp_input.headers) if mcp_input.headers else None
                    )
                elif mcp_input.auth_type == schemas.MCPAuthType.TOKEN:
                    authorization_token = mcp_input.authorization_token

                tool = await models.MCPServerTool.create(
                    request.state["db"],
                    {
                        "display_name": mcp_input.display_name,
                        "server_url": mcp_input.server_url_str,
                        "headers": headers_json,
                        "authorization_token": authorization_token,
                        "description": mcp_input.description,
                        "enabled": mcp_input.enabled,
                        "created_by_user_id": request.state["session"].user.id,
                    },
                )

                # Log which user created the MCP server tool and some basic info
                logger.info(
                    "User %s created MCP server tool %s for assistant %s with URL %s and display name '%s'",
                    sanitize_for_log(request.state["session"].user.id),
                    sanitize_for_log(tool.server_label),
                    sanitize_for_log(assistant_id),
                    sanitize_for_log(tool.server_url),
                    sanitize_for_log(tool.display_name),
                )
                return tool

            mcp_servers = []
            for mcp_input in mcp_servers_input:
                mcp_servers.append(await create_mcp_server(mcp_input, asst.id))
            await models.Assistant.synchronize_assistant_mcp_server_tools(
                request.state["db"],
                asst.id,
                [s.id for s in mcp_servers],
                skip_delete=True,
            )

        grants = [
            (f"class:{class_id}", "parent", f"assistant:{asst.id}"),
            (f"user:{creator_id}", "owner", f"assistant:{asst.id}"),
        ]

        if req.published:
            grants.append(
                (f"class:{class_id}#member", "can_view", f"assistant:{asst.id}"),
            )

        await request.state["authz"].write(grant=grants)
        loaded_assistant = await models.Assistant.get_by_id_with_lecture_video(
            request.state["db"], asst.id
        )
        return await assistant_service.assistant_response_from_model(
            request.state["db"], loaded_assistant or asst
        )
    except HTTPException:
        if vector_store_object_id:
            await openai_client.vector_stores.delete(vector_store_id)
        if new_asst and new_asst.id:
            await openai_client.beta.assistants.delete(new_asst.id)
        raise
    except Exception as e:
        if vector_store_object_id:
            await openai_client.vector_stores.delete(vector_store_id)
        if new_asst and new_asst.id:
            await openai_client.beta.assistants.delete(new_asst.id)
        raise e


@v1.post(
    "/class/{class_id}/assistant_instructions",
    dependencies=[
        Depends(Authz("can_create_assistants", "class:{class_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.AssistantInstructionsPreviewResponse,
)
async def preview_assistant_instructions(
    class_id: str,
    req: schemas.AssistantInstructionsPreviewRequest,
    request: StateRequest,
):
    return {
        "instructions_preview": format_instructions(
            req.instructions,
            use_latex=True
            if _is_lecture_lesson_mode(req.interaction_mode)
            else req.use_latex,
            use_mermaid=True
            if _is_lecture_lesson_mode(req.interaction_mode)
            else req.use_mermaid,
            use_svg=True
            if _is_lecture_lesson_mode(req.interaction_mode)
            else req.use_svg,
            disable_prompt_randomization=req.disable_prompt_randomization,
            user_id=request.state["session"].user.id,
            thread_id=f"preview_{uuid.uuid4()}",
            interaction_mode=req.interaction_mode,
        )
    }


def _classes_share_api_key(src: models.Class | None, tgt: models.Class | None) -> bool:
    """
    Return True if both classes have the same configured API key or key id.
    """
    if not src or not tgt:
        return False
    if src.api_key_id and tgt.api_key_id:
        return src.api_key_id == tgt.api_key_id
    if src.api_key and tgt.api_key:
        return src.api_key == tgt.api_key
    return False


async def _ensure_lecture_video_assistant_copy_allowed(
    session: AsyncSession,
    assistant: models.Assistant,
    target_class_id: int,
) -> None:
    try:
        ensure_lecture_video_assistant_copy_ready(assistant)
    except ValueError as e:
        raise HTTPException(
            status_code=409,
            detail=str(e),
        ) from e

    if assistant.interaction_mode != schemas.InteractionMode.LECTURE_VIDEO:
        return

    try:
        await ensure_lecture_video_copy_credentials(
            session, assistant.class_id, target_class_id
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/copy",
    dependencies=[
        Depends(Authz("can_edit", "assistant:{assistant_id}")),
    ],
    response_model=schemas.Assistant,
)
async def copy_assistant(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
    assistant: BoundAssistantForCopy,
    openai_client: AssistantCopyClient,
    copy_options: schemas.CopyAssistantRequest | None = Body(default=None),
):
    class_id_int = int(class_id)
    source_class = await models.Class.get_by_id(request.state["db"], class_id_int)
    if not source_class:
        raise HTTPException(status_code=404, detail="Class not found")

    def _default_copy_name(name: str) -> str:
        suffix = " (Copy)"
        max_len = 100
        if len(name) + len(suffix) > max_len:
            name = name[: max_len - len(suffix)]
        return f"{name}{suffix}"

    target_class_id = (
        copy_options.target_class_id
        if copy_options and copy_options.target_class_id
        else class_id_int
    )

    target_class = await models.Class.get_by_id(request.state["db"], target_class_id)
    if not target_class:
        raise HTTPException(
            status_code=404,
            detail="Target class not found",
        )
    if target_class.archived is not None:
        raise HTTPException(status_code=409, detail=ARCHIVED_DETAIL)

    if not (source_class.api_key_id or source_class.api_key):
        raise HTTPException(
            status_code=400,
            detail="Source class has no API key configured.",
        )

    if not (target_class.api_key_id or target_class.api_key):
        raise HTTPException(
            status_code=400,
            detail="Target class has no API key configured.",
        )

    if not _classes_share_api_key(source_class, target_class):
        raise HTTPException(
            status_code=400,
            detail="Source and target classes must share the same API key to copy assistants.",
        )
    await _ensure_lecture_video_assistant_copy_allowed(
        request.state["db"], assistant, target_class_id
    )

    can_create_in_target = await request.state["authz"].test(
        request.state["auth_user"],
        "can_create_assistants",
        f"class:{target_class_id}",
    )
    if not can_create_in_target:
        raise HTTPException(
            status_code=403,
            detail="You do not have permission to create assistants in the target group.",
        )

    if target_class_id == class_id_int:
        target_openai_client = openai_client
    else:
        try:
            target_openai_client = await get_openai_client_by_class_id(
                request.state["db"], target_class_id
            )
        except GetOpenAIClientException as e:
            raise HTTPException(status_code=e.code or 400, detail=e.detail)

    requested_name = (
        copy_options.name.strip() if copy_options and copy_options.name else None
    )

    new_assistant = await copy_assistant_to_class(
        request.state["db"],
        request.state["authz"],
        target_openai_client,
        target_class_id,
        assistant,
        new_name=requested_name or _default_copy_name(assistant.name),
        require_published=False,
        force_private=True,
        creator_id=request.state["session"].user.id,
    )
    if not new_assistant:
        raise HTTPException(status_code=400, detail="Assistant could not be copied.")
    loaded_assistant = await models.Assistant.get_by_id_with_lecture_video(
        request.state["db"], new_assistant.id
    )
    return await assistant_service.assistant_response_from_model(
        request.state["db"], loaded_assistant or new_assistant
    )


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/copy/check",
    dependencies=[
        Depends(Authz("can_edit", "assistant:{assistant_id}")),
    ],
    response_model=schemas.CopyAssistantCheckResponse,
)
async def copy_assistant_check(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
    copy_options: schemas.CopyAssistantRequest,
):
    assistant = await get_assistant_for_class(
        request.state["db"],
        class_id,
        int(assistant_id),
        loader=models.Assistant.get_by_id_with_lecture_video,
        detail="Assistant not found",
    )
    class_id_int = int(class_id)
    source_class = await models.Class.get_by_id(request.state["db"], class_id_int)
    if not source_class:
        raise HTTPException(status_code=404, detail="Class not found")

    target_class_id = copy_options.target_class_id or class_id_int
    target_class = await models.Class.get_by_id(request.state["db"], target_class_id)
    if not target_class:
        raise HTTPException(
            status_code=404,
            detail="Target class not found",
        )
    if target_class.archived is not None:
        raise HTTPException(status_code=409, detail=ARCHIVED_DETAIL)

    if not (target_class.api_key_id or target_class.api_key):
        raise HTTPException(
            status_code=400,
            detail="Target class has no API key configured.",
        )

    if not (source_class.api_key_id or source_class.api_key):
        raise HTTPException(
            status_code=400,
            detail="Source class has no API key configured.",
        )

    if not _classes_share_api_key(source_class, target_class):
        raise HTTPException(
            status_code=400,
            detail="Source and target classes must share the same API key to copy assistants.",
        )
    await _ensure_lecture_video_assistant_copy_allowed(
        request.state["db"], assistant, target_class_id
    )

    can_create_in_target = await request.state["authz"].test(
        request.state["auth_user"],
        "can_create_assistants",
        f"class:{target_class_id}",
    )
    if not can_create_in_target:
        raise HTTPException(
            status_code=403,
            detail="You do not have permission to create assistants in the target group.",
        )

    return schemas.CopyAssistantCheckResponse(allowed=True)


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/share",
    dependencies=[
        Depends(
            Authz("can_edit", "assistant:{assistant_id}"),
        ),
        Depends(Authz("can_share_assistants", "class:{class_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.GenericStatus,
)
async def share_assistant(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
):
    """
    Create an anonymous share of an assistant with the class.
    """
    asst = await get_assistant_for_class(
        request.state["db"],
        class_id,
        int(assistant_id),
        detail=f"Assistant {assistant_id} not found.",
    )

    if not asst.published:
        raise HTTPException(
            status_code=400,
            detail="This assistant is not published and cannot be shared.",
        )

    # Create a new anonymous link for the assistant
    share_link = await models.AnonymousLink.create(
        request.state["db"],
        share_token=str(uuid.uuid7()),
        assistant_id=asst.id,
    )

    await models.User.create_anonymous_user(
        request.state["db"],
        anonymous_link_id=share_link.id,
    )

    auth_user = f"anonymous_link:{share_link.share_token}"
    await request.state["authz"].write_safe(
        grant=[
            (auth_user, "can_view", f"class:{class_id}"),
            (
                auth_user,
                "can_create_thread",
                f"class:{class_id}",
            ),
            (auth_user, "can_view", f"assistant:{assistant_id}"),
        ]
    )
    return {"status": "ok"}


@v1.delete(
    "/class/{class_id}/assistant/{assistant_id}/share/{share_id}",
    dependencies=[
        Depends(
            Authz("can_edit", "assistant:{assistant_id}"),
        ),
        Depends(Authz("can_share_assistants", "class:{class_id}")),
    ],
    response_model=schemas.GenericStatus,
)
async def unshare_assistant(
    class_id: str,
    assistant_id: str,
    share_id: str,
    request: StateRequest,
):
    """
    Remove an anonymous share of an assistant with the class.
    """
    share_link = await get_assistant_share_for_class(
        request.state["db"], class_id, assistant_id, share_id, wrong_parent_status=400
    )

    if not share_link.active:
        raise HTTPException(
            status_code=400,
            detail="This share link is already inactive.",
        )

    auth_user = f"anonymous_link:{share_link.share_token}"

    await models.AnonymousLink.revoke(
        request.state["db"],
        share_link.id,
    )
    session_grants = []
    for anonymous_session in await models.AnonymousSession.get_by_link_id(
        request.state["db"], share_link.id
    ):
        session_user = f"anonymous_user:{anonymous_session.session_token}"
        session_grants.append(
            (session_user, "can_upload_user_files", f"class:{class_id}")
        )
        if anonymous_session.thread_id:
            session_grants.append(
                (
                    session_user,
                    "anonymous_party",
                    f"thread:{anonymous_session.thread_id}",
                )
            )
    await request.state["authz"].write_safe(
        revoke=[
            (auth_user, "can_view", f"class:{class_id}"),
            (
                auth_user,
                "can_create_thread",
                f"class:{class_id}",
            ),
            (auth_user, "can_view", f"assistant:{assistant_id}"),
            *session_grants,
        ]
    )
    return {"status": "ok"}


@v1.put(
    "/class/{class_id}/assistant/{assistant_id}/share/{share_id}",
    dependencies=[
        Depends(
            Authz("can_edit", "assistant:{assistant_id}"),
        ),
        Depends(Authz("can_share_assistants", "class:{class_id}")),
    ],
    response_model=schemas.GenericStatus,
)
async def update_assistant_share_name(
    class_id: str,
    assistant_id: str,
    share_id: str,
    req: schemas.UpdateAssistantShareNameRequest,
    request: StateRequest,
):
    """
    Update the name of an anonymous share of an assistant with the class.
    """
    share_link = await get_assistant_share_for_class(
        request.state["db"], class_id, assistant_id, share_id
    )

    share_link.name = req.name
    request.state["db"].add(share_link)
    await request.state["db"].flush()

    return {"status": "ok"}


def _lecture_slide_update_processing_stage(
    *,
    needs_full_processing: bool,
    needs_narration_text: bool,
    needs_audio: bool,
    needs_questions: bool,
) -> schemas.LectureSlideProcessingStage | None:
    if needs_full_processing:
        return schemas.LectureSlideProcessingStage.SLIDE_ASSET_EXTRACTION
    if needs_narration_text:
        return schemas.LectureSlideProcessingStage.NARRATION_TEXT
    if needs_audio:
        return schemas.LectureSlideProcessingStage.NARRATION_AUDIO
    if needs_questions:
        return schemas.LectureSlideProcessingStage.MANIFEST_GENERATION
    return None


@v1.put(
    "/class/{class_id}/assistant/{assistant_id}",
    dependencies=[
        Depends(Authz("can_edit", "assistant:{assistant_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.Assistant,
)
async def update_assistant(
    class_id: str,
    assistant_id: str,
    req: schemas.UpdateAssistant,
    request: StateRequest,
    asst: BoundAssistantForEdit,
    openai_client: AssistantEditClient,
):
    # Get the existing assistant.
    grants = list[Relation]()
    revokes = list[Relation]()

    await get_attachment_files_for_class(
        request.state["db"],
        class_id,
        (req.file_search_file_ids or []) + (req.code_interpreter_file_ids or []),
    )
    # Users without publish permission can't toggle the published status of assistants.
    is_toggling_publish_status = (
        "published" in req.model_fields_set
        and req.published is not None
        and (
            (req.published is True and asst.published is None)
            or (req.published is False and asst.published is not None)
        )
    )

    if is_toggling_publish_status:
        if not await request.state["authz"].test(
            f"user:{request.state['session'].user.id}",
            "can_publish",
            f"assistant:{assistant_id}",
        ):
            raise HTTPException(
                status_code=403,
                detail="You are not allowed to toggle the published status of assistants for this class.",
            )

    if not req.model_fields_set:
        return await assistant_service.assistant_response_from_model(
            request.state["db"], asst
        )

    interaction_mode = (
        req.interaction_mode
        if (
            "interaction_mode" in req.model_fields_set
            and req.interaction_mode is not None
        )
        else schemas.InteractionMode(asst.interaction_mode)
    )
    input_moderation_enabled = (
        req.input_moderation_enabled
        if req.input_moderation_enabled is not None
        else asst.input_moderation_enabled
    )
    if input_moderation_enabled and not _is_lecture_lesson_mode(interaction_mode):
        raise HTTPException(
            status_code=400,
            detail="Input monitoring is only available for lecture video and lecture slides assistants.",
        )

    # Only Administrators can edit locked assistants
    allowed_locked_fields = {"published", "use_image_descriptions"}
    if asst.locked and not req.model_fields_set.issubset(allowed_locked_fields):
        if not await request.state["authz"].test(
            f"user:{request.state['session'].user.id}",
            "admin",
            f"class:{class_id}",
        ):
            raise HTTPException(
                403,
                "This assistant is locked and cannot be edited. Please create a new assistant if you need to make changes.",
            )

    class_ = await models.Class.get_by_id(request.state["db"], int(class_id))
    if not class_:
        raise HTTPException(
            status_code=404,
            detail=f"Associated class {class_id} not found.",
        )
    if (
        "deleted_private_files" in req.model_fields_set
        and req.deleted_private_files != []
    ):
        await validate_private_file_delete_permissions(
            request.state["db"], int(class_id), req.deleted_private_files
        )

    # Check that the class is not private if user information should be recorded
    if class_.private and (
        "should_record_user_information" in req.model_fields_set
        and req.should_record_user_information is not None
        and req.should_record_user_information
    ):
        raise HTTPException(
            status_code=400,
            detail="This class is private and does not allow recording user information.",
        )
    should_record_user_information = (
        req.should_record_user_information
        if (
            "should_record_user_information" in req.model_fields_set
            and req.should_record_user_information is not None
        )
        else asst.should_record_user_information
    )
    if (
        "prevent_user_thread_deletion" in req.model_fields_set
        and req.prevent_user_thread_deletion
        and not should_record_user_information
    ):
        raise HTTPException(
            status_code=400,
            detail="Preventing conversation deletion requires recording user information.",
        )
    openai_update: dict[str, Any] = {}
    tool_resources: ToolResources = {}
    update_tool_resources = False
    update_instructions = False
    uses_voice = interaction_mode == schemas.InteractionMode.VOICE
    is_video = interaction_mode == schemas.InteractionMode.LECTURE_VIDEO
    is_slides = interaction_mode == schemas.InteractionMode.LECTURE_SLIDES
    is_lesson_mode = is_video or is_slides
    lecture_video = asst.lecture_video
    lecture_video_manifest = None
    lecture_video_voice_id = None
    lecture_video_generation_prompt = None
    lecture_video_video_description_duration_ms = None
    current_elevenlabs_config = config_from_assistant(asst)
    requested_elevenlabs_config = (
        req.elevenlabs_config
        if "elevenlabs_config" in req.model_fields_set
        and req.elevenlabs_config is not None
        else current_elevenlabs_config
    )
    narration_profile_changed = profile_fingerprint(
        current_elevenlabs_config.narration
    ) != profile_fingerprint(requested_elevenlabs_config.narration)
    knowledge_check_profile_changed = profile_fingerprint(
        current_elevenlabs_config.knowledge_check
    ) != profile_fingerprint(requested_elevenlabs_config.knowledge_check)
    if "elevenlabs_config" in req.model_fields_set:
        asst.elevenlabs_config = config_payload(
            requested_elevenlabs_config,
            existing_raw=asst.elevenlabs_config,
        )
    lecture_video_voice_id_validated = False
    regenerate_requested = bool(req.regenerate_requested)
    regenerate_audio_requested = bool(req.regenerate_audio_requested)
    overwrite_lecture_video_manifest = (
        bool(req.overwrite_manifest)
        if "overwrite_manifest" in req.model_fields_set
        else False
    )
    lecture_video_specific_fields_present = (
        "lecture_video_id" in req.model_fields_set
        or "lecture_video_manifest" in req.model_fields_set
        or "video_description_duration_ms" in req.model_fields_set
        or "regenerate_requested" in req.model_fields_set
        or "overwrite_manifest" in req.model_fields_set
    )
    shared_lecture_fields_present = (
        "voice_id" in req.model_fields_set
        or "generation_prompt" in req.model_fields_set
        or "regenerate_audio_requested" in req.model_fields_set
    )
    lecture_video_fields_present = lecture_video_specific_fields_present or (
        is_video and (shared_lecture_fields_present or knowledge_check_profile_changed)
    )
    lecture_slide_deck = asst.lecture_slide_deck
    lecture_slide_voice_id = None
    lecture_slide_generation_prompt = None
    lecture_slide_narration_prompt = None
    lecture_slide_specific_fields_present = (
        "lecture_slide_deck_id" in req.model_fields_set
        or "lecture_slide_page_notes" in req.model_fields_set
        or "lecture_slide_content_items" in req.model_fields_set
        or "lecture_slide_additional_context_file_ids" in req.model_fields_set
        or "lecture_slide_questions" in req.model_fields_set
        or "narration_prompt" in req.model_fields_set
        or "regenerate_narration_requested" in req.model_fields_set
        or "regenerate_questions_requested" in req.model_fields_set
    )
    lecture_slide_fields_present = lecture_slide_specific_fields_present or (
        is_slides
        and (
            shared_lecture_fields_present
            or narration_profile_changed
            or knowledge_check_profile_changed
        )
    )

    # Prevent updating existing assistants to lecture video mode
    if is_video and asst.interaction_mode != schemas.InteractionMode.LECTURE_VIDEO:
        raise HTTPException(
            status_code=400,
            detail="Cannot convert existing assistants to Lecture Video mode. Please create a new assistant.",
        )
    if is_slides and asst.interaction_mode != schemas.InteractionMode.LECTURE_SLIDES:
        raise HTTPException(
            status_code=400,
            detail="Cannot convert existing assistants to Lecture Slides mode. Please create a new assistant.",
        )

    # Prevent changing lecture video assistants to other interaction modes
    if not is_video and asst.interaction_mode == schemas.InteractionMode.LECTURE_VIDEO:
        raise HTTPException(
            status_code=400,
            detail="Assistants in Lecture Video mode cannot be switched to another interaction mode. Please create a new assistant.",
        )
    if (
        not is_slides
        and asst.interaction_mode == schemas.InteractionMode.LECTURE_SLIDES
    ):
        raise HTTPException(
            status_code=400,
            detail="Assistants in Lecture Slides mode cannot be switched to another interaction mode. Please create a new assistant.",
        )
    if lecture_video_fields_present and lecture_slide_fields_present:
        raise HTTPException(
            status_code=400,
            detail="Lecture video data and lecture slide data cannot be updated together.",
        )
    if (
        "allow_lesson_timeline_bypass" in req.model_fields_set
        and req.allow_lesson_timeline_bypass is True
        and not is_lesson_mode
    ):
        raise HTTPException(
            status_code=400,
            detail="allow_lesson_timeline_bypass can only be set for lecture lesson assistants.",
        )

    if lecture_video_fields_present:
        if not is_video:
            raise HTTPException(
                status_code=400,
                detail="Lecture video data can only be set for assistants in Lecture Video mode.",
            )
        if req.lecture_video_id is None:
            raise HTTPException(
                status_code=400,
                detail="Specifying a lecture_video_id is required when updating lecture video data.",
            )
        if overwrite_lecture_video_manifest and req.lecture_video_manifest is None:
            raise HTTPException(
                status_code=400,
                detail="Specifying a lecture_video_manifest is required when overwriting a lecture video manifest.",
            )
        if (
            not overwrite_lecture_video_manifest
            and req.lecture_video_manifest is not None
        ):
            raise HTTPException(
                status_code=400,
                detail="lecture_video_manifest cannot be supplied when overwrite_manifest is false.",
            )
        if req.voice_id is None:
            raise HTTPException(
                status_code=400,
                detail="Specifying a voice_id is required when updating lecture video data.",
            )
        if (
            "video_description_duration_ms" in req.model_fields_set
            and req.video_description_duration_ms is None
        ):
            raise HTTPException(
                status_code=400,
                detail="Lecture video description duration is required.",
            )
        lecture_video = await models.LectureVideo.get_by_id_for_class(
            request.state["db"], req.lecture_video_id, int(class_id)
        )
        if not lecture_video:
            raise HTTPException(
                status_code=404,
                detail="Could not find the lecture video you specified. Please try again.",
            )
        await lecture_video_service.ensure_lecture_video_is_unassigned(
            request.state["db"], lecture_video.id, exclude_assistant_id=asst.id
        )
        lecture_video_manifest = req.lecture_video_manifest
        lecture_video_voice_id = req.voice_id
        lecture_video_generation_prompt = req.generation_prompt
        lecture_video_video_description_duration_ms = req.video_description_duration_ms
        try:
            await validate_lecture_video_voice_id_or_raise(
                int(class_id),
                request,
                lecture_video_voice_id,
                profile=requested_elevenlabs_config.knowledge_check,
            )
        except (
            LectureVideoVoiceValidationError,
            ClassCredentialValidationSSLError,
            ClassCredentialValidationUnavailableError,
        ) as exc:
            _raise_http_for_lecture_video_voice_validation_error(exc)
        lecture_video_voice_id_validated = True
    if lecture_slide_fields_present:
        if not is_slides:
            raise HTTPException(
                status_code=400,
                detail="Lecture slide data can only be set for assistants in Lecture Slides mode.",
            )
        if req.lecture_slide_deck_id is None:
            raise HTTPException(
                status_code=400,
                detail="Specifying a lecture_slide_deck_id is required when updating lecture slide data.",
            )
        if req.voice_id is None:
            raise HTTPException(
                status_code=400,
                detail="Specifying a voice_id is required when updating lecture slide data.",
            )
        lecture_slide_deck = await models.LectureSlideDeck.get_by_id_for_class(
            request.state["db"], req.lecture_slide_deck_id, int(class_id)
        )
        if not lecture_slide_deck:
            raise HTTPException(
                status_code=404,
                detail="Could not find the lecture slide deck you specified. Please try again.",
            )
        await lecture_slide_service.ensure_lecture_slide_deck_is_unassigned(
            request.state["db"], lecture_slide_deck.id, exclude_assistant_id=asst.id
        )
        lecture_slide_voice_id = req.voice_id
        lecture_slide_generation_prompt = req.generation_prompt
        lecture_slide_narration_prompt = req.narration_prompt
        try:
            await validate_lecture_video_voice_id_or_raise(
                int(class_id),
                request,
                lecture_slide_voice_id,
                profile=requested_elevenlabs_config.narration,
            )
        except (
            LectureVideoVoiceValidationError,
            ClassCredentialValidationSSLError,
            ClassCredentialValidationUnavailableError,
        ) as exc:
            _raise_http_for_lecture_video_voice_validation_error(exc)

    # Update (June 2026): Ignore assistant version change requests.
    # Support for Classic Assistants and Threads is deprecated,
    # as the OpenAI Assistants API service is shutting down on August 26, 2026.
    # It will be removed in PingPong 8.0.
    #
    # Previously:
    # convert_to_next_gen_requested = (
    #     "convert_to_next_gen" in req.model_fields_set
    #     and req.convert_to_next_gen is not None
    # )
    # convert_to_next_gen = (
    #     "convert_to_next_gen" in req.model_fields_set
    #     and req.convert_to_next_gen is True
    # )
    # if convert_to_next_gen_requested and interaction_mode in {
    #     schemas.InteractionMode.LECTURE_VIDEO,
    #     schemas.InteractionMode.LECTURE_SLIDES,
    # }:
    #     raise HTTPException(
    #         status_code=400,
    #         detail="Assistant version conversions are not supported in lecture lesson modes.",
    #     )
    #
    # Reinforce assistant version defaults:
    # 1. Existing classic assistants remain classic by default.
    # 2. Assistant version changes only happen when explicitly requested.
    # if is_video or is_slides:
    #     asst.version = 3
    # else:
    #     if convert_to_next_gen:
    #         asst.version = 3
    #     elif convert_to_next_gen_requested:
    #         asst.version = 2
    #     else:
    #         asst.version = 3 if asst.version == 3 else 2

    # If the interaction mode is changing, and the user did not specify a
    # temperature, set a default temperature based on the interaction mode
    # This is to ensure that the temperature is set appropriately for the mode.
    if interaction_mode != asst.interaction_mode and (
        "temperature" not in req.model_fields_set or req.temperature is None
    ):
        if uses_voice:
            openai_update["temperature"] = 0.8
            asst.temperature = 0.8
        else:
            openai_update["temperature"] = 0.2
            asst.temperature = 0.2

    # For now, allow chat mode models to be used in lecture video assistants
    # TODO: Introduce lecture_video type in AssistantModelDict.type
    _interaction_mode = (
        schemas.InteractionMode.CHAT
        if interaction_mode
        in {
            schemas.InteractionMode.LECTURE_VIDEO,
            schemas.InteractionMode.LECTURE_SLIDES,
        }
        else interaction_mode
    )

    # Check the effective model on every save, including unchanged selections
    # and partial updates that omit the model. Known legacy metadata alone does
    # not establish that the provider still serves the model.
    model_requested = "model" in req.model_fields_set and req.model is not None
    current_model = (
        get_original_model_name_by_azure_equivalent(asst.model)
        if isinstance(openai_client, openai.AsyncAzureOpenAI)
        else asst.model
    )
    selected_model = req.model if model_requested else current_model
    _model = current_model
    class_models_response = schemas.AssistantModels.model_validate(
        await list_class_models(
            class_id=class_id, request=request, openai_client=openai_client
        )
    )
    model_record = next(
        (model for model in class_models_response.models if model.id == selected_model),
        None,
    )
    if not model_record or not model_record.is_available:
        raise HTTPException(
            status_code=400,
            detail="The selected model is not available. Select an available model before saving the assistant.",
        )

    if selected_model != current_model:
        if model_record.hide_in_model_selector:
            raise HTTPException(
                status_code=400,
                detail=f"Model {selected_model} is not available for use.",
            )
        if not await request.state["authz"].test(
            f"user:{request.state['session'].user.id}",
            "admin",
            f"class:{class_id}",
        ):
            if model_record.id in ADMIN_ONLY_MODELS:
                raise HTTPException(
                    status_code=400,
                    detail=f"Model {selected_model} is not available for use.",
                )

    if model_record.type != _interaction_mode:
        raise HTTPException(
            status_code=400,
            detail=f"Model {selected_model} is not available for use in {interaction_mode} mode.",
        )

    if "lecture_generation_model" in req.model_fields_set:
        await _validate_lecture_generation_model(
            request,
            class_id,
            req.lecture_generation_model,
            class_models_response.models,
            current_model=asst.lecture_generation_model or current_model,
        )
    if is_video and "lecture_gemini_model" in req.model_fields_set:
        await _validate_lecture_gemini_model(
            request, class_id, req.lecture_gemini_model
        )
    if "lecture_check_instructions" in req.model_fields_set:
        asst.lecture_check_instructions = req.lecture_check_instructions
    if "lecture_generation_model" in req.model_fields_set:
        asst.lecture_generation_model = req.lecture_generation_model
    if req.lecture_gemini_model is not None:
        asst.lecture_gemini_model = req.lecture_gemini_model

    if "model" in req.model_fields_set and req.model is not None:
        _model = (
            get_azure_model_deployment_name_equivalent(req.model)
            if isinstance(openai_client, openai.AsyncAzureOpenAI)
            else req.model
        )
        # Classic voice assistants use a chat model for the provider record.
        if uses_voice:
            _model = "gpt-4o"
        openai_update["model"] = _model
        asst.model = req.model

    reasoning_effort_map = (
        get_reasoning_effort_map(model_record.id) if model_record else {}
    )
    supports_tools_with_none_reasoning_effort = bool(
        model_record and model_record.supports_tools_with_none_reasoning_effort
    )

    if "reasoning_effort" in req.model_fields_set:
        if (
            req.reasoning_effort is not None
            and req.reasoning_effort not in reasoning_effort_map
        ):
            raise HTTPException(
                400,
                "Reasoning effort is not supported for the selected model.",
            )
        reasoning_effort = (
            reasoning_effort_map.get(req.reasoning_effort)
            if req.reasoning_effort is not None
            else None
        )

        if (
            reasoning_effort == "minimal"
            or (
                reasoning_effort == "none"
                and not supports_tools_with_none_reasoning_effort
            )
        ) and (
            (
                "tools" in req.model_fields_set
                and req.tools is not None
                and len(req.tools) > 0
            )
            or (
                ("tools" not in req.model_fields_set or req.tools is None)
                and (asst.tools and json.loads(asst.tools))
            )
        ):
            raise HTTPException(
                400,
                (
                    "You cannot use tools when the reasoning effort is set to 'None'. Please select a higher reasoning effort level."
                    if reasoning_effort == "none"
                    and not supports_tools_with_none_reasoning_effort
                    else "You cannot use tools when the reasoning effort is set to 'Minimal'. Please select a higher reasoning effort level."
                ),
            )
        asst.reasoning_effort = req.reasoning_effort
    else:
        if (
            asst.reasoning_effort is not None
            and asst.reasoning_effort == -1
            and (
                "minimal" in reasoning_effort_map.values()
                or (
                    reasoning_effort_map.get(-1) == "none"
                    and not supports_tools_with_none_reasoning_effort
                )
            )
            and (
                (
                    "tools" in req.model_fields_set
                    and req.tools is not None
                    and len(req.tools) > 0
                )
                or (
                    ("tools" not in req.model_fields_set or req.tools is None)
                    and (asst.tools and json.loads(asst.tools))
                )
            )
        ):
            raise HTTPException(
                400,
                (
                    "You cannot use tools when the reasoning effort is set to 'None'. Please select a higher reasoning effort level."
                    if reasoning_effort_map.get(-1) == "none"
                    and not supports_tools_with_none_reasoning_effort
                    else "You cannot use tools when the reasoning effort is set to 'Minimal'. Please select a higher reasoning effort level."
                ),
            )

    if (
        model_record
        and "temperature" in req.model_fields_set
        and req.temperature is not None
        and not supports_temperature_for_reasoning(
            model_record.id, asst.reasoning_effort
        )
    ):
        raise HTTPException(
            400,
            "The selected model and reasoning effort do not support temperature settings. Please select a different model or reasoning effort, or remove the temperature setting.",
        )

    if model_record and not supports_temperature_for_reasoning(
        model_record.id, asst.reasoning_effort
    ):
        if "temperature" not in req.model_fields_set and asst.temperature is not None:
            openai_update["temperature"] = None
        asst.temperature = None

    uses_web_search = False
    if "tools" in req.model_fields_set:
        if req.tools is None or len(req.tools) == 0:
            uses_web_search = False
        else:
            uses_web_search = {"type": "web_search"} in req.tools
    else:
        uses_web_search = asst.tools is not None and {
            "type": "web_search"
        } in json.loads(asst.tools)

    if uses_web_search and asst.version <= 2:
        raise HTTPException(
            status_code=400,
            detail="Classic Assistants do not support Web Search capabilities. To use Web Search, create a Next-Gen Assistant.",
        )

    if uses_web_search and (model_record and not model_record.supports_web_search):
        raise HTTPException(
            400,
            "The selected model does not support Web Search. Please select a different model or remove the Web Search tool.",
        )

    uses_mcp_server = False
    if "tools" in req.model_fields_set:
        if req.tools is not None and len(req.tools) > 0:
            uses_mcp_server = {"type": "mcp_server"} in req.tools
    else:
        uses_mcp_server = asst.tools is not None and {
            "type": "mcp_server"
        } in json.loads(asst.tools)

    if uses_mcp_server and asst.version <= 2:
        raise HTTPException(
            400,
            "Classic Assistants do not support MCP Server tools. To use MCP Servers, create a Next-Gen Assistant.",
        )

    if uses_mcp_server and (model_record and not model_record.supports_mcp_server):
        raise HTTPException(
            400,
            "The selected model does not support MCP Servers. Please select a different model or remove the MCP Server tool.",
        )

    if uses_mcp_server and (is_video or is_slides):
        raise HTTPException(
            400,
            detail="Assistants in lecture lesson modes do not support MCP Server tools. Please remove the MCP Server tool or create a new assistant without a lecture lesson mode.",
        )

    existing_mcp_by_label = {}
    if "mcp_servers" in req.model_fields_set and req.mcp_servers:
        existing_mcp_by_label = {s.server_label: s for s in asst.mcp_server_tools}

        for mcp_input in req.mcp_servers:
            if not mcp_input.server_label:
                if (
                    mcp_input.auth_type == schemas.MCPAuthType.TOKEN
                    and not mcp_input.authorization_token
                ):
                    raise HTTPException(
                        status_code=400,
                        detail=f"MCP server '{mcp_input.server_url_str}' has auth_type 'token' but no authorization_token provided.",
                    )
                if (
                    mcp_input.auth_type == schemas.MCPAuthType.HEADER
                    and not mcp_input.headers
                ):
                    raise HTTPException(
                        status_code=400,
                        detail=f"MCP server '{mcp_input.server_url_str}' has auth_type 'header' but no headers provided.",
                    )
            else:
                existing_server = existing_mcp_by_label.get(mcp_input.server_label)
                if not existing_server:
                    raise HTTPException(
                        status_code=400,
                        detail=f"MCP server with label '{mcp_input.server_label}' not found.",
                    )

                if mcp_input.auth_type == schemas.MCPAuthType.TOKEN:
                    if (
                        not mcp_input.authorization_token
                        and not existing_server.authorization_token
                    ):
                        raise HTTPException(
                            status_code=400,
                            detail=f"MCP server '{mcp_input.server_label}' has auth_type 'token' but no authorization_token provided and none exists.",
                        )
                elif mcp_input.auth_type == schemas.MCPAuthType.HEADER:
                    if not mcp_input.headers:
                        raise HTTPException(
                            status_code=400,
                            detail=f"MCP server '{mcp_input.server_label}' has auth_type 'header' but no headers provided.",
                        )

    if "verbosity" in req.model_fields_set:
        if req.verbosity is not None and (
            model_record and not model_record.supports_verbosity
        ):
            raise HTTPException(
                400,
                "The selected model does not support verbosity settings. Please select a different model or remove the verbosity setting.",
            )
        asst.verbosity = req.verbosity
    else:
        if asst.verbosity is not None and (
            model_record and not model_record.supports_verbosity
        ):
            raise HTTPException(
                400,
                "The selected model does not support verbosity settings. Please remove the verbosity setting.",
            )

    if "realtime_eagerness" in req.model_fields_set:
        asst.realtime_eagerness = req.realtime_eagerness

    if "realtime_vad_mode" in req.model_fields_set:
        asst.realtime_vad_mode = req.realtime_vad_mode

    if "realtime_vad_threshold" in req.model_fields_set:
        asst.realtime_vad_threshold = req.realtime_vad_threshold

    if "realtime_vad_prefix_padding_ms" in req.model_fields_set:
        asst.realtime_vad_prefix_padding_ms = req.realtime_vad_prefix_padding_ms

    if "realtime_vad_silence_duration_ms" in req.model_fields_set:
        asst.realtime_vad_silence_duration_ms = req.realtime_vad_silence_duration_ms

    if "realtime_vad_idle_timeout_ms" in req.model_fields_set:
        asst.realtime_vad_idle_timeout_ms = req.realtime_vad_idle_timeout_ms

    if "realtime_voice" in req.model_fields_set:
        asst.realtime_voice = req.realtime_voice

    if "realtime_speed" in req.model_fields_set:
        asst.realtime_speed = req.realtime_speed

    if "realtime_noise_reduction" in req.model_fields_set:
        asst.realtime_noise_reduction = req.realtime_noise_reduction

    if not uses_voice:
        asst.realtime_transcription_model = None
    elif "realtime_transcription_model" in req.model_fields_set:
        asst.realtime_transcription_model = req.realtime_transcription_model

    if "elevenlabs_stability" in req.model_fields_set:
        asst.elevenlabs_stability = req.elevenlabs_stability

    if "elevenlabs_similarity_boost" in req.model_fields_set:
        asst.elevenlabs_similarity_boost = req.elevenlabs_similarity_boost

    if "elevenlabs_use_speaker_boost" in req.model_fields_set:
        asst.elevenlabs_use_speaker_boost = req.elevenlabs_use_speaker_boost

    if "elevenlabs_style" in req.model_fields_set:
        asst.elevenlabs_style = req.elevenlabs_style

    if "elevenlabs_speed" in req.model_fields_set:
        asst.elevenlabs_speed = req.elevenlabs_speed

    # Track whether we have an empty vector store to delete
    vector_store_id_to_delete = None
    lecture_video_id_to_delete = None
    lecture_slide_deck_id_to_delete = None

    try:
        # ------------------- Code Interpreter -------------------
        # Fetch all the code interpreter files associated with the assistant
        # based on the Update request and update the assistant's
        # code interpreter files
        if "code_interpreter_file_ids" in req.model_fields_set:
            update_tool_resources = True
            if (
                req.code_interpreter_file_ids is not None
                and req.code_interpreter_file_ids != []
            ):
                if uses_voice:
                    raise HTTPException(
                        status_code=400,
                        detail="Code interpreter is not supported in Voice mode.",
                    )
                if is_video or is_slides:
                    raise HTTPException(
                        status_code=400,
                        detail="Code interpreter is not supported in lecture lesson modes.",
                    )
                tool_resources["code_interpreter"] = {
                    "file_ids": req.code_interpreter_file_ids
                }
                asst.code_interpreter_files = await models.File.get_all_by_file_id(
                    request.state["db"],
                    req.code_interpreter_file_ids,
                    class_id=int(class_id),
                )
            else:
                asst.code_interpreter_files = []

        # --------------------- File Search ---------------------
        if "file_search_file_ids" in req.model_fields_set:
            update_tool_resources = True
            if req.file_search_file_ids is not None and req.file_search_file_ids != []:
                if len(req.file_search_file_ids) > 1000:
                    raise HTTPException(
                        status_code=400,
                        detail="You can only select up to 1000 files for File Search.",
                    )
                if uses_voice:
                    raise HTTPException(
                        status_code=400,
                        detail="File search is not supported in Voice mode.",
                    )
                if is_video or is_slides:
                    raise HTTPException(
                        status_code=400,
                        detail="File search is not supported in lecture lesson modes.",
                    )
                # Files will need to be stored in a vector store
                if asst.vector_store_id:
                    # Vector store already exists, update
                    vector_store_id = await sync_vector_store_files(
                        request.state["db"],
                        openai_client,
                        asst.vector_store_id,
                        req.file_search_file_ids,
                    )
                    tool_resources["file_search"] = {
                        "vector_store_ids": [vector_store_id]
                    }
                else:
                    # Store doesn't exist, create a new one
                    vector_store_id, vector_store_object_id = await create_vector_store(
                        request.state["db"],
                        openai_client,
                        class_id,
                        req.file_search_file_ids,
                        type=schemas.VectorStoreType.THREAD,
                    )
                    asst.vector_store_id = vector_store_object_id
                    tool_resources["file_search"] = {
                        "vector_store_ids": [vector_store_id]
                    }
            else:
                # No files stored in vector store, remove it
                if asst.vector_store_id:
                    id_to_delete = asst.vector_store_id
                    asst.vector_store_id = None
                    vector_store_id_to_delete = await delete_vector_store_db(
                        request.state["db"], id_to_delete
                    )
                    tool_resources["file_search"] = {}
    except ValueError as e:
        logger.exception("Error updating assistant files")
        raise HTTPException(
            400, f"Error updating assistant files: {e}. Please try saving again."
        )
    except Exception:
        logger.exception("Error updating assistant files")
        raise HTTPException(
            500, "Error updating assistant files. Please try saving again."
        )

    if update_tool_resources:
        openai_update["tool_resources"] = tool_resources

    if is_lesson_mode:
        if not asst.use_latex:
            update_instructions = True
            asst.use_latex = True
        if not asst.use_mermaid:
            update_instructions = True
            asst.use_mermaid = True
        if not asst.use_svg:
            update_instructions = True
            asst.use_svg = True
    else:
        if "use_latex" in req.model_fields_set and req.use_latex is not None:
            update_instructions = True
            asst.use_latex = req.use_latex
        if "use_mermaid" in req.model_fields_set and req.use_mermaid is not None:
            update_instructions = True
            asst.use_mermaid = req.use_mermaid
        if "use_svg" in req.model_fields_set and req.use_svg is not None:
            update_instructions = True
            asst.use_svg = req.use_svg

    if (
        "use_image_descriptions" in req.model_fields_set
        and req.use_image_descriptions is not None
        and asst.use_image_descriptions != req.use_image_descriptions
    ):
        update_instructions = True
        asst.use_image_descriptions = req.use_image_descriptions

    if "interaction_mode" in req.model_fields_set and req.interaction_mode is not None:
        asst.interaction_mode = req.interaction_mode

    if "hide_prompt" in req.model_fields_set and req.hide_prompt is not None:
        asst.hide_prompt = req.hide_prompt

    if (
        "assistant_should_message_first" in req.model_fields_set
        and req.assistant_should_message_first is not None
    ):
        asst.assistant_should_message_first = req.assistant_should_message_first

    if "instructions" in req.model_fields_set and req.instructions is not None:
        update_instructions = True
        if not req.instructions:
            raise HTTPException(400, "Instructions cannot be empty.")
        asst.instructions = req.instructions

    if "description" in req.model_fields_set and req.description is not None:
        asst.description = req.description

    if "notes" in req.model_fields_set and req.notes is not None:
        asst.notes = req.notes

    if "tools" in req.model_fields_set and req.tools is not None:
        openai_update["tools"] = req.tools
        asst.tools = json.dumps(req.tools)

    if "mcp_servers" in req.model_fields_set and req.mcp_servers is not None:

        async def upsert_mcp_server(mcp_input: schemas.MCPServerToolInput) -> int:
            headers_json = None
            authorization_token = None

            if mcp_input.auth_type == schemas.MCPAuthType.HEADER:
                headers_json = (
                    json.dumps(mcp_input.headers) if mcp_input.headers else None
                )
            elif mcp_input.auth_type == schemas.MCPAuthType.TOKEN:
                authorization_token = mcp_input.authorization_token

            if (
                mcp_input.server_label
                and mcp_input.server_label in existing_mcp_by_label
            ):
                existing_server = existing_mcp_by_label[mcp_input.server_label]
                safe_user_id = sanitize_for_log(request.state["session"].user.id)
                safe_server_label = sanitize_for_log(existing_server.server_label)
                safe_assistant_id = sanitize_for_log(assistant_id)
                has_changes = False
                if existing_server.server_url != mcp_input.server_url_str:
                    logger.info(
                        "User %s updated MCP server tool URL for tool %s for assistant %s from %s to %s",
                        safe_user_id,
                        safe_server_label,
                        safe_assistant_id,
                        sanitize_for_log(existing_server.server_url),
                        sanitize_for_log(mcp_input.server_url_str),
                    )
                    existing_server.server_url = mcp_input.server_url_str
                    has_changes = True
                if existing_server.description != mcp_input.description:
                    existing_server.description = mcp_input.description
                    has_changes = True
                if existing_server.enabled != mcp_input.enabled:
                    logger.info(
                        "User %s updated MCP server tool enabled status for tool %s for assistant %s from %s to %s",
                        safe_user_id,
                        safe_server_label,
                        safe_assistant_id,
                        sanitize_for_log(existing_server.enabled),
                        sanitize_for_log(mcp_input.enabled),
                    )
                    existing_server.enabled = mcp_input.enabled
                    has_changes = True
                if existing_server.display_name != mcp_input.display_name:
                    logger.info(
                        "User %s updated MCP server tool display name for tool %s for assistant %s from '%s' to '%s'",
                        safe_user_id,
                        safe_server_label,
                        safe_assistant_id,
                        sanitize_for_log(existing_server.display_name),
                        sanitize_for_log(mcp_input.display_name),
                    )
                    existing_server.display_name = mcp_input.display_name
                    has_changes = True

                if mcp_input.auth_type == schemas.MCPAuthType.NONE:
                    if (
                        existing_server.headers is not None
                        or existing_server.authorization_token is not None
                    ):
                        logger.info(
                            "User %s removed authentication for MCP server tool %s for assistant %s",
                            safe_user_id,
                            safe_server_label,
                            safe_assistant_id,
                        )
                    if existing_server.headers is not None:
                        existing_server.headers = None
                        has_changes = True
                    if existing_server.authorization_token is not None:
                        existing_server.authorization_token = None
                        has_changes = True
                elif mcp_input.auth_type == schemas.MCPAuthType.HEADER:
                    if existing_server.headers != headers_json:
                        logger.info(
                            "User %s updated MCP server tool headers for tool %s for assistant %s",
                            safe_user_id,
                            safe_server_label,
                            safe_assistant_id,
                        )
                        existing_server.headers = headers_json
                        has_changes = True
                    if existing_server.authorization_token is not None:
                        logger.info(
                            "User %s switched MCP server tool %s for assistant %s to header-based authentication, removing existing authorization token",
                            safe_user_id,
                            safe_server_label,
                            safe_assistant_id,
                        )
                        existing_server.authorization_token = None
                        has_changes = True
                elif mcp_input.auth_type == schemas.MCPAuthType.TOKEN:
                    if existing_server.headers is not None:
                        logger.info(
                            "User %s switched MCP server tool %s for assistant %s to token-based authentication, removing existing headers",
                            safe_user_id,
                            safe_server_label,
                            safe_assistant_id,
                        )
                        existing_server.headers = None
                        has_changes = True
                    if authorization_token:
                        if existing_server.authorization_token != authorization_token:
                            logger.info(
                                "User %s updated MCP server tool authorization token for tool %s for assistant %s",
                                safe_user_id,
                                safe_server_label,
                                safe_assistant_id,
                            )
                            existing_server.authorization_token = authorization_token
                            has_changes = True

                if has_changes:
                    existing_server.updated_by_user_id = request.state[
                        "session"
                    ].user.id
                    request.state["db"].add(existing_server)
                return existing_server.id
            else:
                mcp_server = await models.MCPServerTool.create(
                    request.state["db"],
                    {
                        "display_name": mcp_input.display_name,
                        "server_url": mcp_input.server_url_str,
                        "headers": headers_json,
                        "authorization_token": authorization_token,
                        "description": mcp_input.description,
                        "enabled": mcp_input.enabled,
                        "created_by_user_id": request.state["session"].user.id,
                    },
                )
                logger.info(
                    "User %s created MCP server tool %s for assistant %s with URL %s and display name '%s'",
                    sanitize_for_log(request.state["session"].user.id),
                    sanitize_for_log(mcp_server.server_label),
                    sanitize_for_log(assistant_id),
                    sanitize_for_log(mcp_server.server_url),
                    sanitize_for_log(mcp_server.display_name),
                )
                return mcp_server.id

        mcp_server_ids = []
        for mcp_input in req.mcp_servers:
            mcp_server_ids.append(await upsert_mcp_server(mcp_input))
        await request.state["db"].flush()
        await models.Assistant.synchronize_assistant_mcp_server_tools(
            request.state["db"], asst.id, list(mcp_server_ids)
        )
        await models.Thread.update_mcp_server_tools_available(
            request.state["db"],
            asst.id,
            list(mcp_server_ids),
            asst.version,
            asst.interaction_mode,
        )
    elif "tools" in req.model_fields_set and (
        req.tools is None or {"type": "mcp_server"} not in req.tools
    ):
        await models.Assistant.synchronize_assistant_mcp_server_tools(
            request.state["db"], asst.id, []
        )
        await models.Thread.update_mcp_server_tools_available(
            request.state["db"],
            asst.id,
            [],
            asst.version,
            asst.interaction_mode,
        )

    if "temperature" in req.model_fields_set:
        openai_update["temperature"] = req.temperature
        asst.temperature = req.temperature

    if (
        "should_record_user_information" in req.model_fields_set
        and req.should_record_user_information is not None
    ):
        asst.should_record_user_information = req.should_record_user_information

    if (
        "prevent_user_thread_deletion" in req.model_fields_set
        and req.prevent_user_thread_deletion is not None
    ):
        asst.prevent_user_thread_deletion = req.prevent_user_thread_deletion
    if (
        "should_record_user_information" in req.model_fields_set
        and req.should_record_user_information is False
    ):
        asst.prevent_user_thread_deletion = False

    if (
        "allow_lesson_timeline_bypass" in req.model_fields_set
        and req.allow_lesson_timeline_bypass is not None
    ):
        asst.allow_lesson_timeline_bypass = req.allow_lesson_timeline_bypass

    if (
        "allow_user_file_uploads" in req.model_fields_set
        and req.allow_user_file_uploads is not None
    ):
        asst.allow_user_file_uploads = req.allow_user_file_uploads

    if (
        "allow_user_image_uploads" in req.model_fields_set
        and req.allow_user_image_uploads is not None
    ):
        asst.allow_user_image_uploads = req.allow_user_image_uploads

    if (
        "input_moderation_enabled" in req.model_fields_set
        and req.input_moderation_enabled is not None
    ):
        asst.input_moderation_enabled = req.input_moderation_enabled

    if (
        "disable_prompt_randomization" in req.model_fields_set
        and req.disable_prompt_randomization is not None
    ):
        asst.disable_prompt_randomization = req.disable_prompt_randomization

    if (
        "hide_reasoning_summaries" in req.model_fields_set
        and req.hide_reasoning_summaries is not None
    ):
        asst.hide_reasoning_summaries = req.hide_reasoning_summaries

    if (
        "hide_file_search_result_quotes" in req.model_fields_set
        and req.hide_file_search_result_quotes is not None
    ):
        asst.hide_file_search_result_quotes = req.hide_file_search_result_quotes

    if (
        "hide_file_search_document_names" in req.model_fields_set
        and req.hide_file_search_document_names is not None
    ):
        # Validate before assignment
        # Determine what the value of hide_file_search_result_quotes will be after this request
        new_hide_file_search_result_quotes = (
            req.hide_file_search_result_quotes
            if "hide_file_search_result_quotes" in req.model_fields_set
            and req.hide_file_search_result_quotes is not None
            else asst.hide_file_search_result_quotes
        )
        if (
            req.hide_file_search_document_names
            and not new_hide_file_search_result_quotes
        ):
            raise HTTPException(
                status_code=400,
                detail="Cannot hide document names while showing result quotes. Please enable 'Hide File Search Result Quotes from Members' or disable 'Completely Hide File Search Results from Members'.",
            )
        asst.hide_file_search_document_names = req.hide_file_search_document_names

    if (
        "hide_file_search_queries" in req.model_fields_set
        and req.hide_file_search_queries is not None
    ):
        asst.hide_file_search_queries = req.hide_file_search_queries

    if (
        "hide_mcp_server_call_details" in req.model_fields_set
        and req.hide_mcp_server_call_details is not None
    ):
        asst.hide_mcp_server_call_details = req.hide_mcp_server_call_details

    if (
        "hide_code_interpreter_code" in req.model_fields_set
        and req.hide_code_interpreter_code is not None
    ):
        asst.hide_code_interpreter_code = req.hide_code_interpreter_code

    if (
        "hide_code_interpreter_output" in req.model_fields_set
        and req.hide_code_interpreter_output is not None
    ):
        asst.hide_code_interpreter_output = req.hide_code_interpreter_output

    if (
        "hide_web_search_sources" in req.model_fields_set
        and req.hide_web_search_sources is not None
    ):
        asst.hide_web_search_sources = req.hide_web_search_sources

    if (
        "hide_web_search_actions" in req.model_fields_set
        and req.hide_web_search_actions is not None
    ):
        # Validate before assignment
        # Determine what the value of hide_web_search_sources will be after this request
        new_hide_web_search_sources = (
            req.hide_web_search_sources
            if "hide_web_search_sources" in req.model_fields_set
            and req.hide_web_search_sources is not None
            else asst.hide_web_search_sources
        )
        if req.hide_web_search_actions and not new_hide_web_search_sources:
            raise HTTPException(
                status_code=400,
                detail="Cannot hide web search actions while showing sources. Please enable 'Hide Web Search Sources from Members' or disable 'Completely Hide Web Search Actions from Members'.",
            )
        asst.hide_web_search_actions = req.hide_web_search_actions

    if is_toggling_publish_status:
        ptuple = (f"class:{class_id}#member", "can_view", f"assistant:{asst.id}")
        if req.published:
            asst.published = func.now()
            grants.append(ptuple)
        else:
            asst.published = None
            revokes.append(ptuple)

    if "name" in req.model_fields_set and req.name is not None:
        asst.name = req.name

    try:
        if lecture_video_fields_present and lecture_video is not None:
            if lecture_video_voice_id is None:
                raise HTTPException(400, "Lecture video voice is required.")
            if not lecture_video_voice_id_validated:
                try:
                    await validate_lecture_video_voice_id_or_raise(
                        int(class_id),
                        request,
                        lecture_video_voice_id,
                        profile=requested_elevenlabs_config.knowledge_check,
                    )
                except (
                    LectureVideoVoiceValidationError,
                    ClassCredentialValidationSSLError,
                    ClassCredentialValidationUnavailableError,
                ) as exc:
                    _raise_http_for_lecture_video_voice_validation_error(exc)

            current_lecture_video = None
            if asst.lecture_video_id is not None:
                current_lecture_video = (
                    await models.LectureVideo.get_by_id_with_copy_context(
                        request.state["db"], asst.lecture_video_id
                    )
                )

            prompt_present = "generation_prompt" in req.model_fields_set
            video_description_duration_ms_present = (
                "video_description_duration_ms" in req.model_fields_set
            )
            # Manifest mode transitions:
            # - manual -> manual: persist the supplied manifest only when it changed.
            # - manual -> generated: clear manual mode and queue manifest generation.
            # - generated -> manual: cancel generation and persist the supplied manifest.
            # - generated -> generated: queue generation only for explicit retry,
            #   failed/missing output, or generation prompt changes.
            needs_manifest_generation = not overwrite_lecture_video_manifest and (
                regenerate_requested
                or lecture_video.manual_manifest
                or await lecture_video_service.should_regenerate_manifest(
                    request.state["db"],
                    lecture_video,
                    incoming_generation_prompt=lecture_video_generation_prompt,
                    generation_prompt_present=prompt_present,
                    incoming_video_description_duration_ms=(
                        lecture_video_video_description_duration_ms
                    ),
                    video_description_duration_ms_present=(
                        video_description_duration_ms_present
                    ),
                )
            )
            if needs_manifest_generation:
                await _ensure_lecture_video_manifest_generation_configured(
                    request.state["db"], int(class_id)
                )
            requested_voice_id = lecture_video_voice_id.strip()
            voice_changed = (lecture_video.voice_id or "").strip() != requested_voice_id
            manifest_changed = False
            if overwrite_lecture_video_manifest:
                if lecture_video_manifest is None:
                    raise HTTPException(400, "Lecture video manifest is required.")
                requested_video_description_duration_ms = (
                    lecture_video.video_description_duration_ms
                    if lecture_video_video_description_duration_ms is None
                    else lecture_video_video_description_duration_ms
                )
                manifest_changed = not (
                    current_lecture_video is not None
                    and lecture_video_service.lecture_video_config_matches(
                        current_lecture_video,
                        lecture_video,
                        lecture_video_manifest,
                        lecture_video_voice_id,
                        requested_video_description_duration_ms,
                    )
                )
            overwrite_manifest_changed = (
                current_lecture_video is not None
                and current_lecture_video.manual_manifest
                != overwrite_lecture_video_manifest
            )
            same_lecture_video = (
                current_lecture_video is not None
                and current_lecture_video.id == lecture_video.id
            )
            lecture_video_selection_changed = (
                current_lecture_video is None
                or current_lecture_video.id != lecture_video.id
            )
            lecture_video_content_changed = (
                manifest_changed
                or needs_manifest_generation
                or regenerate_requested
                or regenerate_audio_requested
                or voice_changed
                or knowledge_check_profile_changed
            )
            manual_manifest_takeover_only = (
                overwrite_lecture_video_manifest
                and overwrite_manifest_changed
                and same_lecture_video
                and not lecture_video_content_changed
            )
            should_touch_lecture_video = (
                lecture_video_content_changed
                or overwrite_manifest_changed
                or lecture_video_selection_changed
            )

            if manual_manifest_takeover_only:
                await lecture_video_processing.cancel_manifest_generation_processing_runs(
                    request.state["db"],
                    lecture_video.id,
                    schemas.LectureVideoProcessingCancelReason.MANUAL_MANIFEST_REPLACED,
                )
                lecture_video.manual_manifest = True
                if prompt_present:
                    lecture_video.generation_prompt = lecture_video_generation_prompt
                if video_description_duration_ms_present:
                    if lecture_video_video_description_duration_ms is None:
                        raise HTTPException(
                            400, "Lecture video description duration is required."
                        )
                    lecture_video.video_description_duration_ms = (
                        lecture_video_video_description_duration_ms
                    )
            elif should_touch_lecture_video:
                if needs_manifest_generation and current_lecture_video is not None:
                    await lecture_video_processing.cancel_manifest_generation_processing_runs(
                        request.state["db"],
                        current_lecture_video.id,
                        schemas.LectureVideoProcessingCancelReason.ASSISTANT_DETACHED,
                    )
                target_lecture_video = lecture_video
                if same_lecture_video:
                    assert current_lecture_video is not None
                    target_lecture_video = (
                        await lecture_video_service.clone_lecture_video_snapshot(
                            request.state["db"], current_lecture_video
                        )
                    )
                    await lecture_video_service.grant_lecture_video_permissions_or_cleanup(
                        request.state["db"],
                        request.state["authz"],
                        target_lecture_video,
                    )

                if asst.lecture_video_id != target_lecture_video.id:
                    lecture_video_id_to_delete = asst.lecture_video_id
                asst.lecture_video_id = target_lecture_video.id
                request.state["db"].add(asst)
                await request.state["db"].flush()
                target_lecture_video.voice_id = lecture_video_voice_id
                if prompt_present:
                    target_lecture_video.generation_prompt = (
                        lecture_video_generation_prompt
                    )
                if video_description_duration_ms_present:
                    if lecture_video_video_description_duration_ms is None:
                        raise HTTPException(
                            400, "Lecture video description duration is required."
                        )
                    target_lecture_video.video_description_duration_ms = (
                        lecture_video_video_description_duration_ms
                    )
                if overwrite_lecture_video_manifest:
                    manual_manifest = cast(
                        schemas.LectureVideoManifest, lecture_video_manifest
                    )
                    await lecture_video_processing.cancel_manifest_generation_processing_runs(
                        request.state["db"],
                        target_lecture_video.id,
                        schemas.LectureVideoProcessingCancelReason.MANUAL_MANIFEST_REPLACED,
                    )
                    await lecture_video_service.persist_manifest(
                        request.state["db"],
                        target_lecture_video,
                        manual_manifest,
                        voice_id=lecture_video_voice_id,
                        manual_manifest=True,
                    )
                if overwrite_lecture_video_manifest or (
                    (
                        voice_changed
                        or regenerate_audio_requested
                        or knowledge_check_profile_changed
                    )
                    and not needs_manifest_generation
                ):
                    if not overwrite_lecture_video_manifest:
                        if same_lecture_video:
                            assert current_lecture_video is not None
                            manifest_source_lecture_video = current_lecture_video
                        else:
                            loaded_lecture_video = (
                                await models.LectureVideo.get_by_id_with_copy_context(
                                    request.state["db"], target_lecture_video.id
                                )
                            )
                            if loaded_lecture_video is None:
                                raise HTTPException(
                                    status_code=404,
                                    detail="Could not find the lecture video you specified. Please try again.",
                                )
                            manifest_source_lecture_video = loaded_lecture_video
                        existing_manifest = (
                            lecture_video_service.lecture_video_manifest_from_model(
                                manifest_source_lecture_video
                            )
                        )
                        await lecture_video_service.persist_manifest(
                            request.state["db"],
                            target_lecture_video,
                            existing_manifest,
                            voice_id=lecture_video_voice_id,
                        )
                    await lecture_video_processing.queue_narration_processing_run(
                        request.state["db"],
                        target_lecture_video,
                        assistant_id_at_start=asst.id,
                    )
                elif needs_manifest_generation:
                    target_lecture_video.manual_manifest = False
                    if (
                        current_lecture_video is None
                        or target_lecture_video.id != current_lecture_video.id
                    ):
                        await lecture_video_processing.cancel_manifest_generation_processing_runs(
                            request.state["db"],
                            target_lecture_video.id,
                            schemas.LectureVideoProcessingCancelReason.ASSISTANT_DETACHED,
                        )
                    await lecture_video_processing.queue_manifest_generation_processing_run(
                        request.state["db"],
                        target_lecture_video,
                        assistant_id_at_start=asst.id,
                    )

        if lecture_slide_fields_present and lecture_slide_deck is not None:
            if lecture_slide_voice_id is None:
                raise HTTPException(400, "Lecture slide voice is required.")

            current_lecture_slide_deck = None
            if asst.lecture_slide_deck_id is not None:
                current_lecture_slide_deck = (
                    await models.LectureSlideDeck.get_by_id_with_processing_context(
                        request.state["db"], asst.lecture_slide_deck_id
                    )
                )

            same_lecture_slide_deck = (
                current_lecture_slide_deck is not None
                and current_lecture_slide_deck.id == lecture_slide_deck.id
            )
            prompt_present = "generation_prompt" in req.model_fields_set
            narration_prompt_present = "narration_prompt" in req.model_fields_set
            notes_present = "lecture_slide_page_notes" in req.model_fields_set
            content_items_present = (
                "lecture_slide_content_items" in req.model_fields_set
            )
            context_files_present = (
                "lecture_slide_additional_context_file_ids" in req.model_fields_set
            )
            questions_present = "lecture_slide_questions" in req.model_fields_set
            requested_voice_id = lecture_slide_voice_id.strip()
            voice_changed = (
                lecture_slide_deck.voice_id or ""
            ).strip() != requested_voice_id
            generation_prompt_changed = (
                prompt_present
                and lecture_slide_generation_prompt
                != lecture_slide_deck.generation_prompt
            )
            narration_prompt_changed = (
                narration_prompt_present
                and lecture_slide_narration_prompt
                != lecture_slide_deck.narration_prompt
            )
            regenerate_narration_requested = bool(req.regenerate_narration_requested)
            regenerate_questions_requested = bool(req.regenerate_questions_requested)

            target_lecture_slide_deck = lecture_slide_deck
            should_clone_current = same_lecture_slide_deck and (
                voice_changed
                or narration_profile_changed
                or knowledge_check_profile_changed
                or generation_prompt_changed
                or narration_prompt_changed
                or notes_present
                or content_items_present
                or context_files_present
                or questions_present
                or regenerate_narration_requested
                or regenerate_questions_requested
                or regenerate_audio_requested
            )
            pending_narration_identities = set()
            if should_clone_current:
                assert current_lecture_slide_deck is not None
                pending_narration_identities = await lecture_slide_service.pending_lecture_slide_narration_page_identities(
                    request.state["db"], current_lecture_slide_deck
                )
                await lecture_slide_processing.cancel_processing_runs(
                    request.state["db"],
                    current_lecture_slide_deck.id,
                    schemas.LectureSlideProcessingCancelReason.ASSISTANT_DETACHED,
                )
                target_lecture_slide_deck = (
                    await lecture_slide_service.clone_lecture_slide_deck_snapshot(
                        request.state["db"], current_lecture_slide_deck
                    )
                )

            if asst.lecture_slide_deck_id != target_lecture_slide_deck.id:
                lecture_slide_deck_id_to_delete = asst.lecture_slide_deck_id
            asst.lecture_slide_deck_id = target_lecture_slide_deck.id
            request.state["db"].add(asst)
            await request.state["db"].flush()

            target_lecture_slide_deck.voice_id = lecture_slide_voice_id
            if prompt_present:
                target_lecture_slide_deck.generation_prompt = (
                    lecture_slide_generation_prompt
                )
            if narration_prompt_present:
                target_lecture_slide_deck.narration_prompt = (
                    lecture_slide_narration_prompt
                )
            notes_changed_positions: set[int] = set()
            narration_changed_positions: set[int] = set()
            narration_text_changed = False
            content_items_changed = False
            narration_generation_positions: frozenset[int] = frozenset()
            question_audio_changed = False
            question_generation_requested_by_draft = False
            additional_context_files_changed = False
            if content_items_present:
                content_update_result = (
                    await lecture_slide_service.apply_lecture_slide_content_items(
                        request.state["db"],
                        target_lecture_slide_deck,
                        req.lecture_slide_content_items or [],
                        uploader_id=request.state["session"].user.id,
                    )
                )
                content_items_changed = content_update_result.structure_changed
                narration_generation_positions = (
                    content_update_result.narration_generation_positions
                )
                notes_changed_positions.update(
                    content_update_result.notes_changed_positions
                )
                narration_changed_positions.update(
                    content_update_result.narration_changed_positions
                )
                narration_text_changed = (
                    narration_text_changed or content_update_result.narration_changed
                )
            if notes_present:
                page_update_result = (
                    await lecture_slide_service.apply_lecture_slide_page_notes(
                        request.state["db"],
                        target_lecture_slide_deck,
                        req.lecture_slide_page_notes or [],
                    )
                )
                notes_changed_positions.update(
                    page_update_result.notes_changed_positions
                )
                narration_changed_positions.update(
                    page_update_result.narration_changed_positions
                )
                narration_text_changed = (
                    narration_text_changed or page_update_result.narration_changed
                )
            if context_files_present:
                additional_context_files_changed = await lecture_slide_service.apply_lecture_slide_additional_context_files(
                    request.state["db"],
                    target_lecture_slide_deck,
                    req.lecture_slide_additional_context_file_ids or [],
                    uploader_id=request.state["session"].user.id,
                    metadata=req.lecture_slide_additional_context_file_metadata,
                )
            if questions_present:
                question_update_result = (
                    await lecture_slide_service.apply_lecture_slide_question_drafts(
                        request.state["db"],
                        target_lecture_slide_deck,
                        req.lecture_slide_questions or [],
                    )
                )
                question_audio_changed = question_update_result.audio_changed
                question_generation_requested_by_draft = (
                    question_update_result.requires_question_generation
                )

            pending_narration_positions = await lecture_slide_service.lecture_slide_narration_positions_for_identities(
                request.state["db"],
                target_lecture_slide_deck.id,
                pending_narration_identities,
            )
            # Explicit script edits supersede pending work and changed notes on
            # that page, while unrelated note edits still request narration.
            narration_generation_positions = narration_generation_positions | (
                (notes_changed_positions | pending_narration_positions)
                - narration_changed_positions
            )
            content_requires_narration = bool(narration_generation_positions)

            needs_full_processing = target_lecture_slide_deck.status in {
                schemas.LectureSlideDeckStatus.UPLOADED,
                schemas.LectureSlideDeckStatus.FAILED,
            } or not await lecture_slide_service.lecture_slide_deck_has_pages(
                request.state["db"], target_lecture_slide_deck.id
            )
            needs_full_narration_text = (
                regenerate_narration_requested
                or narration_prompt_changed
                or additional_context_files_changed
            )
            needs_narration_text = (
                needs_full_narration_text or content_requires_narration
            )
            needs_questions = (
                regenerate_questions_requested
                or content_items_changed
                or generation_prompt_changed
                or additional_context_files_changed
                or question_generation_requested_by_draft
            )
            needs_audio = (
                regenerate_audio_requested
                or voice_changed
                or narration_profile_changed
                or knowledge_check_profile_changed
                or question_audio_changed
                or content_items_changed
            )
            if narration_text_changed:
                needs_audio = True
            if regenerate_audio_requested or voice_changed or narration_profile_changed:
                await lecture_slide_service.clear_lecture_slide_page_narrations(
                    request.state["db"], target_lecture_slide_deck.id
                )
            if regenerate_audio_requested or voice_changed or narration_profile_changed:
                await lecture_slide_service.reset_lecture_slide_question_narrations(
                    request.state["db"], target_lecture_slide_deck.id
                )
            if needs_questions:
                if questions_present:
                    manual_question_payload = (
                        lecture_slide_service.lecture_slide_question_context_payload(
                            req.lecture_slide_questions or []
                        )
                    )
                elif regenerate_questions_requested:
                    manual_question_payload = []
                else:
                    manual_question_payload = await lecture_slide_service.lecture_slide_deck_question_context_payload(
                        request.state["db"], target_lecture_slide_deck.id
                    )
                context_data = dict(target_lecture_slide_deck.context_data or {})
                if manual_question_payload:
                    context_data[schemas.LECTURE_SLIDE_MANUAL_QUESTIONS_CONTEXT_KEY] = (
                        manual_question_payload
                    )
                else:
                    context_data.pop(
                        schemas.LECTURE_SLIDE_MANUAL_QUESTIONS_CONTEXT_KEY, None
                    )
                if context_data != (target_lecture_slide_deck.context_data or {}):
                    target_lecture_slide_deck.context_data = context_data
                    request.state["db"].add(target_lecture_slide_deck)

            processing_stage = _lecture_slide_update_processing_stage(
                needs_full_processing=needs_full_processing,
                needs_narration_text=needs_narration_text,
                needs_audio=needs_audio,
                needs_questions=needs_questions,
            )
            queued_run = None
            if (
                processing_stage
                == schemas.LectureSlideProcessingStage.SLIDE_ASSET_EXTRACTION
            ):
                queued_run = (
                    await lecture_slide_processing.queue_lecture_slide_processing_run(
                        request.state["db"],
                        target_lecture_slide_deck,
                        requested_by_assistant_id=asst.id,
                    )
                )
            elif processing_stage == schemas.LectureSlideProcessingStage.NARRATION_TEXT:
                queued_run = (
                    await lecture_slide_processing.queue_narration_text_processing_run(
                        request.state["db"],
                        target_lecture_slide_deck,
                        requested_by_assistant_id=asst.id,
                        narration_positions=(
                            None
                            if needs_full_narration_text
                            else sorted(narration_generation_positions)
                        ),
                        force_manifest_generation=needs_questions,
                    )
                )
            elif (
                processing_stage == schemas.LectureSlideProcessingStage.NARRATION_AUDIO
            ):
                queued_run = await lecture_slide_processing.queue_audio_processing_run(
                    request.state["db"],
                    target_lecture_slide_deck,
                    requested_by_assistant_id=asst.id,
                    force_manifest_generation=needs_questions,
                )
            elif (
                processing_stage
                == schemas.LectureSlideProcessingStage.MANIFEST_GENERATION
            ):
                queued_run = await lecture_slide_processing.queue_manifest_generation_processing_run(
                    request.state["db"],
                    target_lecture_slide_deck,
                    requested_by_assistant_id=asst.id,
                )

            if queued_run is None and processing_stage is not None:
                raise HTTPException(
                    status_code=409,
                    detail="Lecture slide processing could not be queued for the current deck state.",
                )

        await models.Thread.update_tools_available(
            request.state["db"],
            asst.id,
            asst.tools,
            asst.version,
            asst.interaction_mode,
        )
        request.state["db"].add(asst)
        await request.state["db"].flush()
        await request.state["db"].refresh(asst)
    except IntegrityError as e:
        lecture_video_service.raise_if_lecture_video_assignment_conflict(e)
        lecture_slide_service.raise_if_lecture_slide_assignment_conflict(e)
        raise

    if not asst.instructions:
        raise HTTPException(400, "Instructions cannot be empty.")
    if update_instructions:
        openai_update["instructions"] = format_instructions(
            asst.instructions,
            use_latex=asst.use_latex,
            use_mermaid=asst.use_mermaid,
            use_svg=asst.use_svg,
            use_image_descriptions=asst.use_image_descriptions,
        )

    if openai_update:
        if asst.version == 3:
            responses_api_transition_logger.debug(
                "Updating a Version 3 assistant; skipping update of OpenAI Assistants API object."
            )
            # Delete vector store as late as possible to avoid orphaned assistant
            if vector_store_id_to_delete:
                await delete_vector_store_oai(openai_client, vector_store_id_to_delete)
        else:
            try:
                if not asst.assistant_id:
                    new_tool_resources = {}

                    if (
                        asst.code_interpreter_files
                        and asst.code_interpreter_files != []
                    ):
                        new_tool_resources["code_interpreter"] = {
                            "file_ids": [f.file_id for f in asst.code_interpreter_files]
                        }
                    if asst.vector_store_id:
                        new_tool_resources["file_search"] = {
                            "vector_store_ids": [asst.vector_store.id]
                        }
                    new_asst = await openai_client.beta.assistants.create(
                        instructions=format_instructions(
                            asst.instructions,
                            use_latex=asst.use_latex,
                            use_mermaid=asst.use_mermaid,
                            use_svg=asst.use_svg,
                            use_image_descriptions=asst.use_image_descriptions,
                        ),
                        model=_model,
                        tools=json.loads(asst.tools),
                        temperature=asst.temperature,
                        metadata={
                            "class_id": class_id,
                            "creator_id": str(request.state["session"].user.id),
                        },
                        tool_resources=new_tool_resources,
                    )
                    asst.assistant_id = new_asst.id
                    request.state["db"].add(asst)
                    await request.state["db"].flush()
                    await request.state["db"].refresh(asst)
                else:
                    await openai_client.beta.assistants.update(
                        assistant_id=asst.assistant_id, **openai_update
                    )
                # Delete vector store as late as possible to avoid orphaned assistant
                if vector_store_id_to_delete:
                    await delete_vector_store_oai(
                        openai_client, vector_store_id_to_delete
                    )
            except openai.BadRequestError as e:
                await record_model_error(openai_client, e)
                raise HTTPException(
                    400, get_details_from_api_error(e, "OpenAI rejected this request")
                )
            except openai.NotFoundError as e:
                await record_model_error(openai_client, e)
                if e.code == "DeploymentNotFound":
                    raise HTTPException(
                        404,
                        f"Deployment <b>{_model}</b> does not exist on Azure. Please make sure the <b>deployment name</b> matches the one in Azure. If you created the deployment within the last 5 minutes, please wait a moment and try again.",
                    )
                raise HTTPException(
                    404, get_details_from_api_error(e, "OpenAI rejected this request")
                )

    if (
        "deleted_private_files" in req.model_fields_set
        and req.deleted_private_files != []
    ):
        try:
            files_to_delete = await models.File.get_files_not_used_by_assistant(
                request.state["db"],
                asst.id,
                req.deleted_private_files,
            )
            # Delete any private files that were removed
            await handle_delete_files(
                request.state["db"],
                request.state["authz"],
                openai_client,
                files_to_delete,
                class_id=int(class_id),
                skip_in_use=True,
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.exception(
                "Error deleting private files while updating assistant: %s", e
            )

    await request.state["authz"].write_safe(grant=grants, revoke=revokes)
    if lecture_video_id_to_delete is not None:
        try:
            # Cancel first in case the old lecture video is still kept alive by threads.
            await lecture_video_processing.cancel_narration_processing_runs(
                request.state["db"],
                lecture_video_id_to_delete,
                schemas.LectureVideoProcessingCancelReason.ASSISTANT_DETACHED,
            )
            await lecture_video_processing.cancel_manifest_generation_processing_runs(
                request.state["db"],
                lecture_video_id_to_delete,
                schemas.LectureVideoProcessingCancelReason.ASSISTANT_DETACHED,
            )
            await lecture_video_service.delete_lecture_video_if_unused(
                request.state["db"],
                lecture_video_id_to_delete,
                authz=request.state["authz"],
            )
        except Exception:
            logger.exception(
                "Failed to delete old lecture video after assistant update. assistant_id=%s lecture_video_id=%s",
                asst.id,
                lecture_video_id_to_delete,
            )
    if lecture_slide_deck_id_to_delete is not None:
        try:
            await lecture_slide_processing.cancel_processing_runs(
                request.state["db"],
                lecture_slide_deck_id_to_delete,
                schemas.LectureSlideProcessingCancelReason.ASSISTANT_DETACHED,
            )
            context_file_ids_to_delete = (
                await lecture_slide_service.delete_lecture_slide_deck_if_unused(
                    request.state["db"],
                    lecture_slide_deck_id_to_delete,
                )
            )
            unused_context_file_ids_to_delete = (
                await models.File.get_files_not_used_by_assistant(
                    request.state["db"],
                    asst.id,
                    context_file_ids_to_delete,
                )
            )
            await handle_delete_files(
                request.state["db"],
                request.state["authz"],
                openai_client,
                unused_context_file_ids_to_delete,
                class_id=int(class_id),
                skip_in_use=True,
            )
        except Exception:
            logger.exception(
                "Failed to delete old lecture slide deck after assistant update. assistant_id=%s lecture_slide_deck_id=%s",
                asst.id,
                lecture_slide_deck_id_to_delete,
            )
    loaded_assistant = await models.Assistant.get_by_id_with_lecture_video(
        request.state["db"], asst.id
    )
    return await assistant_service.assistant_response_from_model(
        request.state["db"], loaded_assistant or asst
    )


def mcp_server_to_response(
    server: models.MCPServerTool,
) -> schemas.MCPServerToolResponse:
    """Convert an MCPServerTool to MCPServerToolResponse with inferred auth_type"""
    # Infer auth_type from stored data
    if server.authorization_token:
        auth_type = schemas.MCPAuthType.TOKEN
    elif server.headers:
        auth_type = schemas.MCPAuthType.HEADER
    else:
        auth_type = schemas.MCPAuthType.NONE

    # Parse headers JSON if present
    headers_dict = None
    if server.headers and auth_type == schemas.MCPAuthType.HEADER:
        headers_dict = json.loads(server.headers)

    return schemas.MCPServerToolResponse(
        display_name=server.display_name,
        server_label=server.server_label,
        server_url=server.server_url,
        auth_type=auth_type,
        headers=headers_dict,
        description=server.description,
        enabled=server.enabled,
    )


@v1.get(
    "/class/{class_id}/assistant/{assistant_id}/mcp_servers",
    dependencies=[Depends(Authz("can_edit", "assistant:{assistant_id}"))],
    response_model=schemas.MCPServerToolsResponse,
)
async def get_assistant_mcp_servers(
    class_id: str, assistant_id: str, request: StateRequest
):
    """Get MCP servers configured for an assistant"""
    asst = await get_assistant_for_class(
        request.state["db"], class_id, int(assistant_id)
    )

    mcp_servers = await models.MCPServerTool.get_for_assistant(
        request.state["db"], asst.id
    )

    return {"mcp_servers": [mcp_server_to_response(server) for server in mcp_servers]}


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/publish",
    dependencies=[
        Depends(Authz("can_publish", "assistant:{assistant_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.GenericStatus,
)
async def publish_assistant(class_id: str, assistant_id: str, request: StateRequest):
    asst = await get_assistant_for_class(
        request.state["db"], class_id, int(assistant_id)
    )
    asst.published = func.now()
    request.state["db"].add(asst)
    await request.state["authz"].write_safe(
        grant=[(f"class:{class_id}#member", "can_view", f"assistant:{assistant_id}")]
    )
    return {"status": "ok"}


@v1.delete(
    "/class/{class_id}/assistant/{assistant_id}/publish",
    dependencies=[
        Depends(Authz("can_publish", "assistant:{assistant_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.GenericStatus,
)
async def unpublish_assistant(class_id: str, assistant_id: str, request: StateRequest):
    asst = await get_assistant_for_class(
        request.state["db"], class_id, int(assistant_id)
    )
    asst.published = None
    request.state["db"].add(asst)
    await request.state["authz"].write_safe(
        revoke=[(f"class:{class_id}#member", "can_view", f"assistant:{assistant_id}")]
    )
    return {"status": "ok"}


@v1.post(
    "/class/{class_id}/assistant/{assistant_id}/lock",
    dependencies=[
        Depends(Authz("admin", "class:{class_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.GenericStatus,
)
async def lock_assistant(class_id: str, assistant_id: str, request: StateRequest):
    asst = await get_assistant_for_class(
        request.state["db"], class_id, int(assistant_id)
    )
    asst.locked = True
    request.state["db"].add(asst)
    return {"status": "ok"}


@v1.delete(
    "/class/{class_id}/assistant/{assistant_id}/lock",
    dependencies=[
        Depends(Authz("admin", "class:{class_id}")),
        Depends(ClassNotArchived()),
    ],
    response_model=schemas.GenericStatus,
)
async def unlock_assistant(class_id: str, assistant_id: str, request: StateRequest):
    asst = await get_assistant_for_class(
        request.state["db"], class_id, int(assistant_id)
    )
    asst.locked = False
    request.state["db"].add(asst)
    return {"status": "ok"}


@v1.delete(
    "/class/{class_id}/assistant/{assistant_id}",
    dependencies=[Depends(Authz("can_delete", "assistant:{assistant_id}"))],
    response_model=schemas.GenericStatus,
)
async def delete_assistant(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
    asst: BoundAssistant,
    openai_client: AssistantClient,
):
    # Detach the vector store from the assistant and delete it
    vector_store_obj_id = None
    private_file_candidates: set[int] = set()
    lecture_video_id_to_delete = asst.lecture_video_id
    lecture_slide_deck_id_to_delete = asst.lecture_slide_deck_id
    old_avatar_keys = await _delete_assistant_avatar(request.state["db"], asst)
    _schedule_avatar_store_deletion(request, old_avatar_keys, after_commit=True)
    if asst.vector_store_id:
        vector_store_id = asst.vector_store_id
        asst.vector_store_id = None
        # Keep the OAI vector store ID for deletion
        vector_store_result = await delete_vector_store_db_returning_file_ids(
            request.state["db"], vector_store_id
        )
        vector_store_obj_id = vector_store_result.vector_store_id
        private_file_candidates.update(vector_store_result.deleted_file_ids)

    # Remove any CI files associations with the assistant
    stmt = (
        delete(models.code_interpreter_file_assistant_association)
        .where(
            models.code_interpreter_file_assistant_association.c.assistant_id
            == int(asst.id)
        )
        .returning(models.code_interpreter_file_assistant_association.c.file_id)
    )
    deleted_ci_files = await request.state["db"].execute(stmt)
    private_file_candidates.update(row[0] for row in deleted_ci_files.fetchall())

    revokes = [
        (f"class:{class_id}", "parent", f"assistant:{asst.id}"),
        (f"user:{asst.creator_id}", "owner", f"assistant:{asst.id}"),
    ]

    if asst.published:
        revokes.append(
            (f"class:{class_id}#member", "can_view", f"assistant:{asst.id}"),
        )

    _stmt = (
        update(models.Thread)
        .where(models.Thread.assistant_id == int(asst.id))
        .values(assistant_id=None)
    )
    await request.state["db"].execute(_stmt)

    # Keep the OAI assistant ID for deletion
    assistant_id = asst.assistant_id
    await models.Assistant.delete(request.state["db"], asst.id)

    # Delete vector store as late as possible to avoid orphaned assistant
    if vector_store_obj_id:
        await delete_vector_store_oai(openai_client, vector_store_obj_id)

    if assistant_id:
        try:
            await openai_client.beta.assistants.delete(assistant_id)
        except openai.NotFoundError:
            # Assistant was already removed in OpenAI; local cleanup can continue.
            logger.debug(
                "OpenAI assistant %s already deleted or missing when attempting cleanup",
                assistant_id,
            )
        except openai.BadRequestError as e:
            raise HTTPException(
                400, get_details_from_api_error(e, "OpenAI rejected this request")
            )

    # clean up grants
    await request.state["authz"].write_safe(revoke=revokes)
    if private_file_candidates:
        candidate_files = await models.File.get_all_by_id(
            request.state["db"], list(private_file_candidates)
        )
        private_file_ids = [file.id for file in candidate_files if file.private]
        try:
            await handle_delete_files(
                request.state["db"],
                request.state["authz"],
                openai_client,
                private_file_ids,
                class_id=int(class_id),
                skip_in_use=True,
            )
        except Exception:
            logger.exception(
                "Failed to clean up private files after assistant delete. "
                "assistant_id=%s file_ids=%s",
                asst.id,
                sanitize_for_log(
                    ",".join(str(file_id) for file_id in private_file_ids)
                ),
            )
    if lecture_video_id_to_delete is not None:
        try:
            # Cancel first in case the lecture video is still kept alive by threads.
            await lecture_video_processing.cancel_narration_processing_runs(
                request.state["db"],
                lecture_video_id_to_delete,
                schemas.LectureVideoProcessingCancelReason.ASSISTANT_DELETED,
            )
            await lecture_video_processing.cancel_manifest_generation_processing_runs(
                request.state["db"],
                lecture_video_id_to_delete,
                schemas.LectureVideoProcessingCancelReason.ASSISTANT_DELETED,
            )
            await lecture_video_service.delete_lecture_video_if_unused(
                request.state["db"],
                lecture_video_id_to_delete,
                authz=request.state["authz"],
            )
        except Exception:
            logger.exception(
                "Failed to delete lecture video after assistant delete. assistant_id=%s lecture_video_id=%s",
                asst.id,
                lecture_video_id_to_delete,
            )
    if lecture_slide_deck_id_to_delete is not None:
        try:
            await lecture_slide_processing.cancel_processing_runs(
                request.state["db"],
                lecture_slide_deck_id_to_delete,
                schemas.LectureSlideProcessingCancelReason.ASSISTANT_DELETED,
            )
            context_file_ids_to_delete = (
                await lecture_slide_service.delete_lecture_slide_deck_if_unused(
                    request.state["db"],
                    lecture_slide_deck_id_to_delete,
                )
            )
            unused_context_file_ids_to_delete = (
                await models.File.get_files_not_used_by_assistant(
                    request.state["db"],
                    asst.id,
                    context_file_ids_to_delete,
                )
            )
            await handle_delete_files(
                request.state["db"],
                request.state["authz"],
                openai_client,
                unused_context_file_ids_to_delete,
                class_id=int(class_id),
                skip_in_use=True,
            )
        except Exception:
            logger.exception(
                "Failed to delete lecture slide deck after assistant delete. assistant_id=%s lecture_slide_deck_id=%s",
                asst.id,
                lecture_slide_deck_id_to_delete,
            )
    return {"status": "ok"}


@v1.get(
    "/class/{class_id}/assistant/{assistant_id}/files",
    dependencies=[Depends(Authz("can_view", "assistant:{assistant_id}"))],
    response_model=schemas.AssistantFilesResponse,
)
async def get_assistant_files(
    class_id: str,
    assistant_id: str,
    request: StateRequest,
):
    asst = await get_assistant_for_class(
        request.state["db"],
        class_id,
        int(assistant_id),
        loader=models.Assistant.get_by_id_with_ci_files,
    )
    file_search_files = []
    if asst.vector_store_id:
        file_search_files = await models.VectorStore.get_files_by_id(
            request.state["db"], asst.vector_store_id
        )
    code_interpreter_files = asst.code_interpreter_files
    return {
        "files": {
            "file_search_files": file_search_files,
            "code_interpreter_files": code_interpreter_files,
        }
    }


@v1.get(
    "/class/{class_id}/thread/{thread_id}/message/{message_id}/image/{file_id}",
    dependencies=[Depends(Authz("can_view", "thread:{thread_id}"))],
)
async def get_message_image(
    class_id: str,
    thread_id: str,
    message_id: str,
    file_id: str,
    request: StateRequest,
    thread: BoundImageThread,
    openai_client: ImageThreadClient,
    proof: str | None = None,
):
    if thread.version > 2:
        raise HTTPException(status_code=404, detail="Image not found")

    if proof:
        try:
            proof_claims = decode_streamed_message_image_proof(proof)
        except Exception:
            raise HTTPException(status_code=404, detail="Image not found")
        if (
            not proof_claims
            or proof_claims.get("class_id") != class_id
            or proof_claims.get("thread_id") != thread_id
            or proof_claims.get("message_id") != message_id
            or proof_claims.get("file_id") != file_id
            or proof_claims.get("viewer_auth")
            != (
                request.state["anonymous_session_token_auth"]
                or request.state["auth_user"]
            )
        ):
            raise HTTPException(status_code=404, detail="Image not found")

    else:
        message = await _get_assistants_api_message_by_id(
            openai_client,
            thread.thread_id,
            message_id,
        )
        if not message or not _assistants_api_message_references_image(
            message, file_id
        ):
            raise HTTPException(status_code=404, detail="Image not found")

    return await _proxy_openai_file_response(
        openai_client, file_id, detail="An error occurred fetching the requested image"
    )


@v1.get(
    "/class/{class_id}/thread/{thread_id}/ci_call/{ci_call_id}/image/{file_id}",
    dependencies=[Depends(Authz("can_view", "thread:{thread_id}"))],
)
async def get_ci_call_image(
    class_id: str,
    thread_id: str,
    ci_call_id: str,
    file_id: str,
    request: StateRequest,
    thread: BoundImageThread,
    openai_client: ImageThreadClient,
):
    if thread.version > 2:
        raise HTTPException(status_code=404, detail="Image not found")

    try:
        ci_call_obj_id = int(ci_call_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Image not found")

    ci_call = await models.CodeInterpreterCall.get_by_id(
        request.state["db"], ci_call_obj_id
    )
    if (
        not ci_call
        or ci_call.thread_id != thread.id
        or not ci_call.run_id
        or not ci_call.step_id
    ):
        raise HTTPException(status_code=404, detail="Image not found")

    if not await _assistants_api_ci_call_references_image(
        openai_client,
        thread.thread_id,
        ci_call.run_id,
        ci_call.step_id,
        file_id,
    ):
        raise HTTPException(status_code=404, detail="Image not found")

    return await _proxy_openai_file_response(
        openai_client, file_id, detail="An error occurred fetching the requested image"
    )


@v1.get(
    "/class/{class_id}/thread/{thread_id}/run/{run_id}/step/{step_id}/image/{file_id}",
    dependencies=[Depends(Authz("can_view", "thread:{thread_id}"))],
)
async def get_ci_call_image_by_step_id(
    class_id: str,
    thread_id: str,
    run_id: str,
    step_id: str,
    file_id: str,
    request: StateRequest,
    thread: BoundImageThread,
    openai_client: ImageThreadClient,
):
    if thread.version > 2:
        raise HTTPException(status_code=404, detail="Image not found")

    if not await _assistants_api_ci_call_references_image(
        openai_client,
        thread.thread_id,
        run_id,
        step_id,
        file_id,
    ):
        raise HTTPException(status_code=404, detail="Image not found")

    return await _proxy_openai_file_response(
        openai_client, file_id, detail="An error occurred fetching the requested image"
    )


@v1.get(
    "/class/{class_id}/thread/{thread_id}/image/{file_id}",
    dependencies=[Depends(Authz("can_view", "thread:{thread_id}"))],
)
async def get_image(
    class_id: str,
    thread_id: str,
    file_id: str,
    request: StateRequest,
):
    thread = await get_thread_for_class(
        request.state["db"], class_id, int(thread_id), detail="Image not found"
    )

    if thread.version <= 2:
        raise HTTPException(status_code=404, detail="Image not found")

    file = await models.Thread.get_image_file_by_thread_id_and_file_id(
        request.state["db"], thread.id, file_id
    )
    if not file or not file.s3_file or not _is_image_content_type(file.content_type):
        raise HTTPException(status_code=404, detail="Image not found")

    return StreamingResponse(
        config.file_store.store.get(name=file.s3_file.key),
        media_type=file.content_type,
        headers={"Content-Disposition": content_disposition("inline", file.name)},
    )


async def _get_assistants_api_message_by_id(
    openai_client: OpenAIClientType,
    thread_id: str,
    message_id: str,
):
    try:
        return await openai_client.beta.threads.messages.retrieve(
            message_id=message_id,
            thread_id=thread_id,
        )
    except openai.NotFoundError:
        return None


async def _proxy_openai_file_response(
    openai_client: OpenAIClientType, file_id: str, *, detail: str
) -> Response:
    response = await openai_client.files.with_raw_response.retrieve_content(file_id)
    if response.status_code != 200:
        raise HTTPException(
            status_code=response.status_code,
            detail=detail,
        )
    media_type = response.headers.get("content-type", "application/octet-stream")
    disposition = response.headers.get(
        "content-disposition", content_disposition("inline", file_id)
    )
    return Response(
        content=response.content,
        media_type=media_type,
        headers={"Content-Disposition": disposition},
    )


def _is_image_content_type(content_type: str | None) -> bool:
    return bool(content_type and content_type.startswith("image/"))


def _assistants_api_message_references_image(message: Any, file_id: str) -> bool:
    for content in getattr(message, "content", None) or []:
        if getattr(content, "type", None) != "image_file":
            continue
        image_file = getattr(content, "image_file", None)
        if getattr(image_file, "file_id", None) == file_id:
            return True
    return False


async def _assistants_api_ci_call_references_image(
    openai_client: OpenAIClientType,
    thread_id: str,
    run_id: str,
    step_id: str,
    file_id: str,
) -> bool:
    messages = await get_ci_messages_from_step(
        openai_client, thread_id, run_id, step_id
    )
    for message in messages:
        for content in message.content:
            if getattr(content, "type", None) != "code_output_image_file":
                continue
            image_file = getattr(content, "image_file", None)
            if getattr(image_file, "file_id", None) == file_id:
                return True
    return False


def _assistants_api_message_references_file(message: Any, file_id: str) -> bool:
    for content in getattr(message, "content", None) or []:
        if getattr(content, "type", None) != "text":
            continue
        text = getattr(content, "text", None)
        annotations = getattr(text, "annotations", None) or []
        for annotation in annotations:
            annotation_type = getattr(annotation, "type", None)
            if annotation_type == "file_path":
                file_path = getattr(annotation, "file_path", None)
                if getattr(file_path, "file_id", None) == file_id:
                    return True
    return False


def _assistants_api_message_attachment_tools(message: Any, file_id: str) -> set[str]:
    if not message or getattr(message, "role", None) != "user":
        return set()

    tool_types: set[str] = set()
    for attachment in getattr(message, "attachments", None) or []:
        if getattr(attachment, "file_id", None) != file_id:
            continue
        for tool in getattr(attachment, "tools", None) or []:
            tool_type = getattr(tool, "type", None)
            if tool_type in {"file_search", "code_interpreter"}:
                tool_types.add(tool_type)
    return tool_types


def _responses_api_message_references_file(
    message: models.Message, file_id: str
) -> bool:
    for part in message.content:
        for annotation in part.annotations:
            if annotation.type != schemas.AnnotationType.CONTAINER_FILE_CITATION:
                continue
            if (
                annotation.file_object_id is not None
                and str(annotation.file_object_id) == file_id
            ) or (
                annotation.vision_file_object_id is not None
                and str(annotation.vision_file_object_id) == file_id
            ):
                return True
    return False


def _request_session_owns_uploaded_file(
    request: StateRequest, file: models.File
) -> bool:
    if request.state["session"].status == schemas.SessionStatus.ANONYMOUS:
        anonymous_session_id = request.state["anonymous_session_id"]
        return (
            anonymous_session_id is not None
            and file.anonymous_session_id == anonymous_session_id
        )

    session_user = request.state["session"].user
    return session_user is not None and file.uploader_id == session_user.id


async def _delete_thread_attachment_file_if_unreferenced(
    request: StateRequest,
    openai_client: OpenAIClientType,
    file_id: int,
    class_id: int,
) -> None:
    # Lock the file row before checking references so concurrent detach requests
    # serialize on the same file and the last successful detach can clean it up.
    file = await models.File.get_by_id_with_delete_context(
        request.state["db"], file_id, for_update=True
    )
    if not file:
        return
    if await models.File.is_still_referenced_anywhere(request.state["db"], file_id):
        return

    target_type = "user_file" if file.private else "class_file"
    target = f"{target_type}:{file.id}"
    revokes: list[Relation] = [(f"class:{class_id}", "parent", target)]

    if file.anonymous_session_id is not None:
        anonymous_session = await models.AnonymousSession.get_by_id(
            request.state["db"], file.anonymous_session_id
        )
        if anonymous_session:
            revokes.append(
                (f"anonymous_user:{anonymous_session.session_token}", "owner", target)
            )
    if file.anonymous_link_id is not None:
        anonymous_link = await models.AnonymousLink.get_by_id(
            request.state["db"], file.anonymous_link_id
        )
        if anonymous_link:
            revokes.append(
                (
                    f"anonymous_link:{anonymous_link.share_token}",
                    "can_delete",
                    target,
                )
            )
    if file.uploader_id is not None:
        revokes.append((f"user:{file.uploader_id}", "owner", target))

    await models.File.delete(request.state["db"], file.id)
    try:
        await openai_client.files.delete(file.file_id)
    except openai.NotFoundError:
        logger.debug(
            "OpenAI file %s already deleted or missing when attempting cleanup",
            file.file_id,
        )

    await request.state["authz"].write_safe(revoke=revokes)


@v1.get(
    "/class/{class_id}/thread/{thread_id}/message/{message_id}/file/{file_id}",
    dependencies=[Depends(Authz("can_view", "thread:{thread_id}"))],
)
async def download_file(
    class_id: str,
    thread_id: str,
    message_id: str,
    file_id: str,
    request: StateRequest,
    thread: BoundThread,
    openai_client: ThreadClient,
):
    if thread.version <= 2:
        message = await _get_assistants_api_message_by_id(
            openai_client,
            thread.thread_id,
            message_id,
        )
        if not message or not _assistants_api_message_references_file(message, file_id):
            raise HTTPException(
                status_code=404,
                detail="File not found",
            )

        response = await openai_client.files.with_raw_response.retrieve_content(file_id)
        if response.status_code != 200:
            raise HTTPException(
                status_code=response.status_code,
                detail="An error occurred fetching the requested file",
            )
        # Usually we can just proxy headers from the OpenAI response, but make sure we have
        # defaults set just in case.
        media_type = response.headers.get("content-type", "application/octet-stream")
        disposition = response.headers.get(
            "content-disposition", content_disposition("attachment", file_id)
        )
        headers = {
            "Content-Type": media_type,
            "Content-Disposition": disposition,
        }
        return Response(content=response.content, headers=headers)
    elif thread.version == 3:
        try:
            v3_message_id = int(message_id)
            v3_file_id = int(file_id)
        except ValueError:
            raise HTTPException(
                status_code=404,
                detail="File not found",
            )

        message = await models.Message.get_by_id_with_annotations(
            request.state["db"], v3_message_id
        )
        if (
            not message
            or message.thread_id != thread.id
            or not _responses_api_message_references_file(message, file_id)
        ):
            raise HTTPException(
                status_code=404,
                detail="File not found",
            )

        file = await models.File.get_by_id_with_download(
            request.state["db"], v3_file_id
        )
        if not file or not file.s3_file:
            raise HTTPException(
                status_code=404,
                detail="File not found",
            )

        return StreamingResponse(
            config.file_store.store.get(name=file.s3_file.key),
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": content_disposition("attachment", file.name)
            },
        )
    else:
        raise HTTPException(
            status_code=400,
            detail="Unsupported thread version",
        )


@v1.get(
    "/me",
)
async def get_me(request: StateRequest):
    """Get the session information."""
    return request.state["session"]


@v1.put(
    "/me",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.User,
)
async def update_me(request: StateRequest, update: schemas.UpdateUserInfo):
    """Update the user profile."""
    return await models.User.update_info(
        request.state["db"], request.state["session"].user.id, update
    )


@v1.get(
    "/me/external-logins",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.ExternalLoginsResponse,
)
async def get_external_logins(request: StateRequest):
    """Get the user's external logins."""
    return {
        "external_logins": await models.User.get_external_logins_by_id(
            request.state["db"], request.state["session"].user.id
        )
    }


@v1.get(
    "/me/activity_summaries",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.ActivitySummarySubscriptions,
)
async def get_activity_summaries(request: StateRequest):
    """Get the user's activity summaries."""

    # Get all groups the user is a moderator of
    moderator_class_ids = await request.state["authz"].list(
        f"user:{request.state['session'].user.id}",
        "teacher",
        "class",
    )

    return await models.UserClassRole.get_activity_summary_subscriptions(
        request.state["db"], request.state["session"].user.id, moderator_class_ids
    )


@v1.post(
    "/me/activity_summaries",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.GenericStatus,
)
async def subscribe_to_all_summaries(
    request: StateRequest,
):
    """Subscribe to all activity summaries."""
    moderator_classes = await request.state["authz"].list(
        f"user:{request.state['session'].user.id}",
        "teacher",
        "class",
    )

    if not moderator_classes:
        raise HTTPException(
            403,
            "You must be a Moderator in at least one class to subscribe to activity summaries.",
        )

    await models.UserClassRole.subscribe_to_all_summaries(
        request.state["db"], request.state["session"].user.id
    )
    return {"status": "ok"}


@v1.delete(
    "/me/activity_summaries",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.GenericStatus,
)
async def unsubscribe_from_all_summaries(
    request: StateRequest,
):
    """Unsubscribe from all activity summaries."""
    moderator_classes = await request.state["authz"].list(
        f"user:{request.state['session'].user.id}",
        "teacher",
        "class",
    )

    if not moderator_classes:
        raise HTTPException(
            403,
            "You must be a Moderator in at least one class to subscribe to activity summaries.",
        )

    await models.UserClassRole.unsubscribe_from_all_summaries(
        request.state["db"], request.state["session"].user.id
    )
    return {"status": "ok"}


@v1.post(
    "/me/activity_summaries/create",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.GenericStatus,
)
async def enable_dna_as_create(
    request: StateRequest,
):
    """Enable DNA as create."""
    await models.User.update_dna_as_create(
        request.state["db"], request.state["session"].user.id, True
    )
    return {"status": "ok"}


@v1.delete(
    "/me/activity_summaries/create",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.GenericStatus,
)
async def disable_dna_as_create(
    request: StateRequest,
):
    """Disable DNA as create."""
    await models.User.update_dna_as_create(
        request.state["db"], request.state["session"].user.id, False
    )
    return {"status": "ok"}


@v1.post(
    "/me/activity_summaries/join",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.GenericStatus,
)
async def enable_dna_as_join(
    request: StateRequest,
):
    """Enable DNA as join."""
    await models.User.update_dna_as_join(
        request.state["db"], request.state["session"].user.id, True
    )
    return {"status": "ok"}


@v1.delete(
    "/me/activity_summaries/join",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.GenericStatus,
)
async def disable_dna_as_join(
    request: StateRequest,
):
    """Disable DNA as join."""
    await models.User.update_dna_as_join(
        request.state["db"], request.state["session"].user.id, False
    )
    return {"status": "ok"}


@v1.get(
    "/me/grants/list",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.GrantsList,
)
async def get_grants_list(rel: str, obj: str, request: StateRequest):
    """List objects for which user has a specific relation."""
    sub = f"user:{request.state['session'].user.id}"
    results = await request.state["authz"].list(
        sub,
        rel,
        obj,
    )
    return {
        "subject_type": "user",
        "subject_id": request.state["session"].user.id,
        "relation": rel,
        "target_type": obj,
        "target_ids": results,
    }


@v1.post(
    "/me/grants",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.Grants,
)
async def get_grants(query: schemas.GrantsQuery, request: StateRequest):
    checks = list[Relation]()
    user_names = list[str]()

    if request.state["is_anonymous"]:
        if request.state["anonymous_share_token_auth"] is not None:
            user_names.append(
                request.state["anonymous_share_token_auth"],
            )
        if request.state["anonymous_session_token_auth"] is not None:
            user_names.append(
                request.state["anonymous_session_token_auth"],
            )
    else:
        user_names.append(request.state["auth_user"])

    check_both_anonymous_tokens = len(user_names) == 2
    for grant in query.grants:
        target = f"{grant.target_type}:{grant.target_id}"
        checks.extend(
            [
                (
                    user_name,
                    grant.relation,
                    target,
                )
                for user_name in user_names
            ]
        )

    results = await request.state["authz"].check(checks)
    return {
        "grants": [
            schemas.GrantDetail(
                request=query.grants[i],
                verdict=any(results[i * 2 : i * 2 + 2])
                if check_both_anonymous_tokens
                else results[i],
            )
            for i in range(len(query.grants))
        ],
    }


@v1.get(
    "/me/terms/{policy_id}",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.AgreementBody,
)
async def get_user_agreement(
    policy_id: str,
    request: StateRequest,
):
    """Get the user agreement."""
    agreement = await models.Agreement.get_by_policy_id(
        request.state["db"], int(policy_id)
    )
    if not agreement:
        raise HTTPException(404, "Agreement not found.")
    return agreement


@v1.post(
    "/me/terms/{policy_id}",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.GenericStatus,
)
async def accept_user_agreement(policy_id: str, request: StateRequest):
    """Accept the user agreement."""
    policy = await models.AgreementPolicy.get_by_id_if_eligible(
        request.state["db"], int(policy_id), request.state["session"].user.id
    )
    if not policy:
        raise HTTPException(404, "Agreement not found.")

    await models.AgreementAcceptance.accept_agreement(
        request.state["db"],
        request.state["session"].user.id,
        policy.agreement_id,
        policy.id,
    )

    return {"status": "ok"}


@v1.get(
    "/admin/terms/agreement",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.Agreements,
)
async def list_user_agreements(request: StateRequest):
    """Get all user agreements."""
    agreements = await models.Agreement.get_all(request.state["db"])
    return {"agreements": agreements}


@v1.post(
    "/admin/terms/agreement",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def create_user_agreement(
    req: schemas.CreateAgreementRequest,
    request: StateRequest,
):
    """Create a user agreement."""
    await models.Agreement.create(request.state["db"], req)
    return {"status": "ok"}


@v1.get(
    "/admin/terms/agreement/{agreement_id}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.AgreementDetail,
)
async def get_user_agreement_detail(
    agreement_id: str,
    request: StateRequest,
):
    """Get a user agreement."""
    agreement = await models.Agreement.get_by_id_with_policies(
        request.state["db"], int(agreement_id)
    )
    if not agreement:
        raise HTTPException(404, "Agreement not found.")
    return agreement


@v1.put(
    "/admin/terms/agreement/{agreement_id}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def update_user_agreement(
    agreement_id: str,
    req: schemas.UpdateAgreementRequest,
    request: StateRequest,
):
    """Update a user agreement."""
    agreement = await models.Agreement.get_by_id_with_policies(
        request.state["db"], int(agreement_id)
    )

    if not agreement:
        raise HTTPException(404, "Agreement not found.")

    # If the agreement is already attached to a policy, updates are not allowed
    if agreement.policies:
        raise HTTPException(
            400, "Cannot update an agreement that is already attached to a policy."
        )

    if "name" in req.model_fields_set and req.name is not None:
        agreement.name = req.name

    if "body" in req.model_fields_set and req.body is not None:
        agreement.body = req.body

    request.state["db"].add(agreement)
    await request.state["db"].flush()
    return {"status": "ok"}


@v1.get(
    "/admin/terms/policy",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.AgreementPolicies,
)
async def list_user_agreement_policies(request: StateRequest):
    """Get all user agreement policies."""
    policies = await models.AgreementPolicy.get_all(request.state["db"])
    return {"policies": policies}


@v1.post(
    "/admin/terms/policy",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def create_user_agreement_policy(
    req: schemas.CreateAgreementPolicyRequest,
    request: StateRequest,
):
    """Create a user agreement policy."""
    if req.apply_to_all and req.limit_to_providers:
        raise HTTPException(
            400,
            "Cannot limit user agreement to specific users when Display to All is selected.",
        )
    if not req.apply_to_all and not req.limit_to_providers:
        raise HTTPException(
            400,
            "The user agreement must be limited to specific users or apply to all users.",
        )

    agreement = await models.Agreement.get_by_id(
        request.state["db"], int(req.agreement_id)
    )
    if not agreement:
        raise HTTPException(404, "Agreement not found.")

    providers = []
    if req.limit_to_providers:
        providers = await models.ExternalLoginProvider.get_by_ids(
            request.state["db"], req.limit_to_providers
        )

    policy = models.AgreementPolicy(
        agreement_id=agreement.id,
        name=req.name,
        apply_to_all=req.apply_to_all,
        limit_to_providers=providers,
    )
    request.state["db"].add(policy)
    await request.state["db"].flush()

    return {"status": "ok"}


@v1.get(
    "/admin/terms/policy/{policy_id}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.AgreementPolicyDetail,
)
async def get_user_agreement_policy(
    policy_id: str,
    request: StateRequest,
):
    """Get a user agreement policy."""
    policy = await models.AgreementPolicy.get_by_id_with_external_logins(
        request.state["db"], int(policy_id)
    )
    if not policy:
        raise HTTPException(404, "Policy not found.")
    return policy


@v1.put(
    "/admin/terms/policy/{policy_id}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def update_user_agreement_policy(
    policy_id: str,
    req: schemas.UpdateAgreementPolicyRequest,
    request: StateRequest,
):
    """Update a user agreement policy."""
    policy = await models.AgreementPolicy.get_by_id_with_external_logins(
        request.state["db"], int(policy_id)
    )
    if not policy:
        raise HTTPException(404, "Policy not found.")

    if "name" in req.model_fields_set and req.name is not None:
        policy.name = req.name

    if "agreement_id" in req.model_fields_set and req.agreement_id is not None:
        if policy.not_before:
            raise HTTPException(
                400,
                "Cannot change the agreement of a policy that has already been enabled.",
            )
        agreement = await models.Agreement.get_by_id(
            request.state["db"], int(req.agreement_id)
        )
        if not agreement:
            raise HTTPException(404, "Agreement not found.")
        policy.agreement_id = agreement.id

    if "apply_to_all" in req.model_fields_set and req.apply_to_all is not None:
        if req.apply_to_all and req.limit_to_providers:
            raise HTTPException(
                400,
                "Cannot limit user agreement to specific users when Display to All is selected.",
            )
        if not req.apply_to_all and not req.limit_to_providers:
            raise HTTPException(
                400,
                "The user agreement must be limited to specific users or apply to all users.",
            )
        policy.apply_to_all = req.apply_to_all

    if "limit_to_providers" in req.model_fields_set:
        if (
            policy.apply_to_all
            and req.limit_to_providers is not None
            and req.limit_to_providers != []
        ):
            raise HTTPException(
                400,
                "Cannot limit user agreement to specific users when Display to All is selected.",
            )
        if not policy.apply_to_all and (
            req.limit_to_providers is None or req.limit_to_providers == []
        ):
            raise HTTPException(
                400,
                "The user agreement must be limited to specific users or apply to all users.",
            )
        providers = []
        if req.limit_to_providers:
            providers = await models.ExternalLoginProvider.get_by_ids(
                request.state["db"], req.limit_to_providers
            )
        policy.limit_to_providers = providers

    request.state["db"].add(policy)
    await request.state["db"].flush()

    return {"status": "ok"}


@v1.patch(
    "/admin/terms/policy/{policy_id}/status",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def toggle_user_agreement_policy(
    policy_id: str,
    req: schemas.ToggleAgreementPolicyRequest,
    request: StateRequest,
):
    """Enable a user agreement policy."""
    policy = await models.AgreementPolicy.get_by_id(request.state["db"], int(policy_id))
    if not policy:
        raise HTTPException(404, "Policy not found.")

    match req.action:
        case "enable":
            if policy.not_before:
                raise HTTPException(
                    400, "Cannot enable a policy that has already been enabled."
                )
            policy.not_before = func.now()
        case "disable":
            if not policy.not_before:
                raise HTTPException(
                    400, "Cannot disable a policy that has not been enabled."
                )
            if policy.not_after:
                raise HTTPException(
                    400, "Cannot disable a policy that has already been disabled."
                )
            policy.not_after = func.now()
        case _:
            raise HTTPException(400, "Invalid action.")

    request.state["db"].add(policy)
    await request.state["db"].flush()
    return {"status": "ok"}


@v1.get(
    "/admin/providers",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.ExternalLoginProviders,
)
async def get_external_login_providers(request: StateRequest):
    """Get the external login providers."""
    providers = await models.ExternalLoginProvider.get_all(request.state["db"])
    return {"providers": providers}


@v1.put(
    "/admin/providers/{provider_id}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.GenericStatus,
)
async def update_external_login_provider(
    provider_id: str,
    req: schemas.UpdateExternalLoginProvider,
    request: StateRequest,
):
    """Update an external login provider."""
    provider = await models.ExternalLoginProvider.get_by_id(
        request.state["db"], int(provider_id)
    )
    if not provider:
        raise HTTPException(404, "Provider not found.")
    provider.description = req.description
    provider.display_name = req.display_name
    request.state["db"].add(provider)
    await request.state["db"].flush()
    return {"status": "ok"}


def _connector_validation_error_detail(
    err: ConnectorValidationError,
) -> dict[str, str]:
    return {
        "field": err.field,
        "message": err.message,
        "error_code": f"connector_validation_{err.field}",
    }


@v1.get(
    "/admin/connectors/services",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.ConnectorServices,
)
async def list_connector_services(request: StateRequest):
    services = [
        schemas.ConnectorService(
            slug=c.slug,
            display_name=c.display_name,
        )
        for c in all_connectors()
    ]
    return schemas.ConnectorServices(services=services)


@v1.get(
    "/admin/connectors",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.ConnectorConfigs,
)
async def list_connector_configs(request: StateRequest):
    configs = await models.ConnectorConfig.list_all(request.state["db"])
    return schemas.ConnectorConfigs(configs=configs)


@v1.post(
    "/admin/connectors",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.ConnectorConfigSchema,
)
async def create_connector_config(
    req: schemas.CreateConnectorConfig,
    request: StateRequest,
):
    try:
        connector = get_connector(req.service)
    except ConnectorNotRegistered as e:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown connector service '{req.service}'.",
        ) from e

    config_obj = models.ConnectorConfig(
        service=req.service,
        account_scope=req.account_scope,
        display_name=req.display_name,
        host=req.host,
        client_id=req.client_id,
        client_secret=req.client_secret,
        enabled=req.enabled,
    )

    try:
        await connector.validate_config(config_obj)
    except ConnectorValidationError as e:
        raise HTTPException(
            status_code=400,
            detail=_connector_validation_error_detail(e),
        ) from e

    existing_config = await models.ConnectorConfig.get_by_service_and_account_scope(
        request.state["db"], req.service, req.account_scope
    )
    if existing_config:
        raise HTTPException(
            status_code=409,
            detail="A connector configuration already exists for this service and account scope.",
        )

    request.state["db"].add(config_obj)
    try:
        await request.state["db"].flush()
    except IntegrityError as e:
        raise HTTPException(
            status_code=409,
            detail=(
                "A connector configuration already exists for this service and "
                "account scope."
            ),
        ) from e
    await request.state["db"].refresh(config_obj)
    return config_obj


@v1.put(
    "/admin/connectors/{connector_config_id}",
    dependencies=[Depends(Authz("admin"))],
    response_model=schemas.ConnectorConfigSchema,
)
async def update_connector_config(
    connector_config_id: int,
    req: schemas.UpdateConnectorConfig,
    request: StateRequest,
):
    config_obj = await models.ConnectorConfig.get_by_id(
        request.state["db"], connector_config_id
    )
    if not config_obj:
        raise HTTPException(404, "Connector configuration not found.")

    host_changed = config_obj.host != req.host
    scope_changed = config_obj.account_scope != req.account_scope
    client_id_changed = config_obj.client_id != req.client_id
    secret_provided = bool(req.client_secret)
    enabling_connector = not config_obj.enabled and req.enabled
    new_secret = req.client_secret if secret_provided else config_obj.client_secret

    if (
        host_changed
        or scope_changed
        or client_id_changed
        or secret_provided
        or enabling_connector
    ):
        try:
            connector = get_connector(config_obj.service)
        except ConnectorNotRegistered as e:
            raise HTTPException(
                status_code=400,
                detail=f"Unknown connector service '{config_obj.service}'.",
            ) from e
        probe = models.ConnectorConfig(
            service=config_obj.service,
            account_scope=req.account_scope,
            display_name=req.display_name,
            host=req.host,
            client_id=req.client_id,
            client_secret=new_secret,
            enabled=req.enabled,
        )
        try:
            await connector.validate_config(probe)
        except ConnectorValidationError as e:
            raise HTTPException(
                status_code=400,
                detail=_connector_validation_error_detail(e),
            ) from e

    config_obj.account_scope = req.account_scope
    config_obj.display_name = req.display_name
    config_obj.host = req.host
    config_obj.client_id = req.client_id
    if secret_provided:
        config_obj.client_secret = new_secret
    config_obj.enabled = req.enabled

    request.state["db"].add(config_obj)
    try:
        await request.state["db"].flush()
    except IntegrityError as e:
        raise HTTPException(
            status_code=409,
            detail=(
                "A connector configuration already exists for this service and "
                "account scope."
            ),
        ) from e
    await request.state["db"].refresh(config_obj)
    return config_obj


@v1.get(
    "/support",
    response_model=schemas.Support,
)
async def get_support(request: StateRequest):
    """Get the support information."""
    return {
        "blurb": config.support.blurb(),
        "can_post": bool(config.support.driver),
    }


@v1.post(
    "/support",
    dependencies=[Depends(LoggedIn())],
    response_model=schemas.GenericStatus,
)
async def post_support(
    req: schemas.SupportRequest,
    request: StateRequest,
):
    """Post a support request."""
    if not config.support.driver:
        raise HTTPException(status_code=403, detail="Support is not available.")

    try:
        await config.support.driver.post(
            req, env=config.public_url, ts=datetime.utcnow()
        )
        return {"status": "ok"}
    except Exception as e:
        logger.exception(e)
        raise HTTPException(status_code=500, detail="Failed to post support request.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Run services in the background."""
    async with async_sentry():
        with metrics.metrics():
            if not await config.db.driver.exists():
                logger.warning("Creating a new database since none exists.")
                await config.db.driver.create()
                await config.db.driver.init(models.Base)

            logger.info("Configuring authorization ...")
            await config.authz.driver.init()

            async with saml_login_exchange.lifespan():
                try:
                    yield
                finally:
                    await close_model_catalog_cache()
                    await open_access_store.close_redis_clients()


app = FastAPI(
    lifespan=lifespan,
    openapi_url=None,
    docs_url=None,
    redoc_url=None,
    swagger_ui_oauth2_redirect_url=None,
)


@app.exception_handler(Exception)
async def handle_exception(request: StateRequest, exc: Exception):
    """Handle exceptions."""
    if isinstance(exc, HTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
        )
    else:
        return JSONResponse(
            status_code=500,
            content={"detail": "Internal server error."},
        )


app.mount("/api/v1", v1)

v1.include_router(open_access_router, prefix="/oa")

try:
    if config.lti:
        from pingpong.lti.server import lti_router

        v1.include_router(lti_router, prefix="/lti")
        logger.info("Mounted CourseBridge routes")
except Exception:
    # If LTI is not configured or import fails, skip mounting
    logger.exception("Failed to mount CourseBridge routes.")


@app.get("/health")
async def health():
    """Health check."""
    return {"status": "ok"}


async def _ensure_thread_accepts_turn(request: StateRequest, thread_id: int) -> None:
    if await models.Thread.has_flagged_moderation(request.state["db"], thread_id):
        raise HTTPException(
            status_code=403,
            detail={
                "message": moderation.CONVERSATION_CLOSED_DETAIL,
                "error_code": "conversation_closed",
            },
        )


async def _moderate_run_input(
    request: StateRequest, client: openai.AsyncClient, run: models.Run
) -> StreamingResponse | None:
    if not run.input_moderation_enabled:
        return None

    # Reserve the turn and commit its input before the separate check reads it.
    # QUEUED also prevents another request from starting during moderation.
    run.status = schemas.RunStatus.QUEUED
    await request.state["db"].commit()
    try:
        if await moderation.check_run_input(client, run.id):
            return None
    except Exception:
        # Audit-write failures also fail open, including a failed FLAGGED write.
        logger.exception("Input moderation failed for run %s; continuing", run.id)
        return None
    except BaseException:
        # No generation handler exists yet to settle an interrupted run.
        await models.Run.mark_as_status(
            request.state["db"],
            run.id,
            status=schemas.RunStatus.INCOMPLETE,
            error_code=None,
            error_message=None,
            incomplete_reason="Input moderation interrupted before generation.",
        )
        await request.state["db"].commit()
        raise

    await models.Run.mark_as_status(
        request.state["db"],
        run.id,
        status=schemas.RunStatus.INCOMPLETE,
        error_code=None,
        error_message=None,
        incomplete_reason="Input flagged by moderation.",
    )
    await request.state["db"].commit()

    async def blocked_stream():
        yield (
            json.dumps(
                {
                    "type": "error",
                    "detail": moderation.CONVERSATION_CLOSED_DETAIL,
                    "read_only": True,
                }
            ).encode()
            + b"\n"
        )
        yield b'{"type":"done"}\n'

    return StreamingResponse(blocked_stream(), media_type="text/event-stream")


OPEN_ACCESS_PAUSE_CHECK_SECONDS = 2


def require_open_access_settings() -> OpenAccessSettings:
    if config.open_access is None:
        raise OpenAccessError(404, "open_access_disabled", "Not found.")
    return config.open_access


class TTSUsage:
    def __init__(self, model: str | None = None):
        self.characters = 0
        self.model = model

    def add(self, text: str) -> None:
        self.characters += len(text)


async def open_access_history_start(
    db: AsyncSession,
    thread_id: int,
    recent_exchanges: int,
    check_attempt_id: int | None,
) -> int | None:
    start = await db.scalar(
        select(models.Message.output_index)
        .where(
            models.Message.thread_id == thread_id,
            models.Message.role == schemas.MessageRole.USER,
        )
        .order_by(models.Message.output_index.desc())
        .offset(recent_exchanges - 1)
        .limit(1)
    )
    if start is not None and check_attempt_id is not None:
        question = await db.get(models.Message, check_attempt_id)
        if question is not None:
            start = min(start, question.output_index)
    return start


async def _stream_open_access_usage(
    stream,
    settings: OpenAccessSettings,
    principal: models.ExternalPrincipal,
    run_id: int,
    tts_usage: TTSUsage,
    nowfn: NowFn,
):
    anonymous = principal.tier == schemas.ExternalPrincipalTier.ANONYMOUS
    checked_at = time.monotonic()
    try:
        async for chunk in stream:
            if time.monotonic() - checked_at >= OPEN_ACCESS_PAUSE_CHECK_SECONDS:
                checked_at = time.monotonic()
                if await open_access_limits.is_paused(settings, anonymous=anonymous):
                    await stream.aclose()
                    return
            yield chunk
    finally:
        await asyncio.shield(
            _record_open_access_usage(settings, principal, run_id, tts_usage, nowfn)
        )


async def _record_open_access_usage(
    settings: OpenAccessSettings,
    principal: models.ExternalPrincipal,
    run_id: int,
    tts_usage: TTSUsage,
    nowfn: NowFn,
):
    principal_id = principal.id
    openai_cost = speech_cost = 0.0
    try:
        async with config.db.driver.async_session() as session:
            run = await session.get(models.Run, run_id)
            if run is not None:
                run.tts_characters = tts_usage.characters
                entry = open_access_usage.ledger_row(
                    run,
                    principal_id,
                    principal.tier,
                    tts_usage.characters,
                    tts_usage.model,
                )
                openai_cost, speech_cost = open_access_usage.cost(
                    settings,
                    entry.model,
                    entry.service_tier,
                    entry.tts_model,
                    entry.input_tokens,
                    entry.cached_input_tokens,
                    entry.output_tokens,
                    entry.tts_characters,
                    nowfn(),
                )
                session.add(entry)
                await session.commit()
                audit.audit(
                    "oa.usage",
                    principal_id=principal_id,
                    tier=principal.tier,
                    run_id=run_id,
                    thread_id=run.thread_id,
                    assistant_id=run.assistant_id,
                    model=run.model,
                    status=entry.status,
                    metered=entry.metered,
                    input_tokens=entry.input_tokens,
                    cached_input_tokens=entry.cached_input_tokens,
                    output_tokens=entry.output_tokens,
                    tts_model=entry.tts_model,
                    tts_characters=entry.tts_characters,
                    openai_cost=openai_cost,
                    speech_cost=speech_cost,
                )
    except Exception:
        logger.exception("Failed to record Open Access usage for run %s", run_id)
    try:
        await open_access_limits.record_usage(
            settings,
            principal_id,
            nowfn(),
            openai_cost=openai_cost,
            speech_cost=speech_cost,
        )
    except Exception:
        logger.exception("Failed to record Open Access spend for run %s", run_id)


async def _stream_lesson_check(stream, run_id: int, attempt_id: int):
    async with aclosing(stream):
        async for chunk in stream:
            if chunk == b'{"type":"done"}\n':
                try:
                    async with config.db.driver.async_session() as session:
                        await lesson_checks.complete_run(session, run_id, attempt_id)
                        await session.commit()
                except Exception:
                    logger.exception(
                        "Failed to record lesson check result for run %s", run_id
                    )
            yield chunk
