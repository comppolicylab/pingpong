import asyncio
import sys
import csv
import functools
import hashlib
import io
import json
import logging
from collections.abc import Callable, Mapping
from fastapi import UploadFile
import openai
from pydantic_core import to_json
from pingpong.ai_models import (
    VERBOSITY_MAP,
    get_reasoning_effort_map,
    supports_temperature_for_reasoning,
)
from pingpong.animal_hash import name as user_display_name
from pingpong.auth import encode_auth_token, encode_streamed_message_image_proof
from pingpong.authz.base import AuthzClient
from pingpong.db import db_session_handler
from pingpong.files import (
    _is_ci_supported,
    _is_vision_supported,
    file_extension_to_mime_type,
    handle_create_file,
    handle_create_generated_file,
)
from pingpong.followup_transform import (
    strip_followup_snippets,
)
from pingpong.invite import send_export_download, send_export_failed
from pingpong.log_utils import sanitize_for_log
import pingpong.models as models
from pingpong.prompt import replace_random_blocks
from pingpong.say_transform import (
    FOLLOWUP_MARKER_NAME,
    PuaStreamTransformer,
    SAY_MARKER_END,
    SAY_MARKER_SEPARATOR,
    SAY_MARKER_START,
    TTS_PRONUNCIATION_INSTRUCTIONS,
    TTS_PRONUNCIATION_INSTRUCTIONS_V3,
    TTS_PRONUNCIATION_INSTRUCTIONS_V4,
    transform_say_text,
)
from pingpong.schemas import (
    APIKeyValidationResponse,
    AnnotationType,
    BufferedStreamHandlerToolCallState,
    CodeInterpreterOutputType,
    FileSearchToolAnnotationResult,
    InteractionMode,
    LECTURE_MESSAGE_POSITION_HEADING,
    MESSAGE_METADATA_LECTURE_PLAYBACK_POSITION_MS_V1,
    MESSAGE_METADATA_LECTURE_SLIDE_NUMBER_V1,
    MessagePhase,
    MessagePartType,
    MessageRole,
    MessageStatus,
    NewThreadMessage,
    ReasoningStatus,
    RunStatus,
    ThreadName,
    ToolCallStatus,
    ToolCallType,
    WebSearchActionType,
)
from pingpong.elevenlabs import (
    ElevenLabsStreamingTTS,
    StreamingMarkdownSanitizer,
    StreamingTTSChunker,
)
from starlette.requests import ClientDisconnect
from datetime import datetime, timezone
from openai.types.beta.assistant_stream_event import (
    ThreadRunStepCompleted,
    ThreadRunStepFailed,
    ThreadRunFailed,
)
from openai import AsyncStream
from openai.types.responses import ToolParam, FileSearchToolParam, WebSearchToolParam
from openai.types.responses.tool_param import (
    CodeInterpreter,
    Mcp,
    CodeInterpreterContainerCodeInterpreterToolAuto,
)
from openai.types.responses.response_output_item import (
    ResponseOutputMessage,
    ResponseCodeInterpreterToolCall,
    ResponseFileSearchToolCall,
    ResponseFunctionWebSearch,
    ResponseReasoningItem,
    McpCall,
    McpListTools,
)
from openai.types.responses.response_function_web_search import (
    ActionSearch,
    ActionFind,
    ActionOpenPage,
)
from openai.types.responses.response_output_text import ResponseOutputText
from openai.types.responses.response_stream_event import (
    ResponseStreamEvent,
    ResponseCreatedEvent,
    ResponseFailedEvent,
    ResponseIncompleteEvent,
    ResponseErrorEvent,
    ResponseInProgressEvent,
    ResponseTextDeltaEvent,
    ResponseCompletedEvent,
    ResponseCodeInterpreterCallInProgressEvent,
    ResponseCodeInterpreterCallCodeDeltaEvent,
    ResponseCodeInterpreterCallInterpretingEvent,
    ResponseCodeInterpreterCallCompletedEvent,
    ResponseFileSearchCallInProgressEvent,
    ResponseFileSearchCallSearchingEvent,
    ResponseFileSearchCallCompletedEvent,
    ResponseWebSearchCallInProgressEvent,
    ResponseWebSearchCallSearchingEvent,
    ResponseWebSearchCallCompletedEvent,
    ResponseReasoningSummaryPartAddedEvent,
    ResponseReasoningSummaryTextDeltaEvent,
    ResponseReasoningSummaryPartDoneEvent,
    ResponseMcpCallInProgressEvent,
    ResponseMcpCallArgumentsDeltaEvent,
    ResponseMcpCallCompletedEvent,
    ResponseMcpCallFailedEvent,
    ResponseMcpListToolsInProgressEvent,
    ResponseMcpListToolsCompletedEvent,
    ResponseMcpListToolsFailedEvent,
)
from openai.types.responses.response_input_item_param import (
    ResponseInputItemParam,
    EasyInputMessageParam,
    ResponseInputMessageContentListParam,
    ResponseCodeInterpreterToolCallParam,
    McpListToolsTool as McpListToolsToolParam,
    McpListTools as McpListToolsParam,
    McpCall as McpCallParam,
)
from openai.types.responses.response_output_message_param import (
    ResponseOutputMessageParam,
)
from openai.types.responses.response_input_image_param import ResponseInputImageParam
from openai.types.responses.response_input_file_param import ResponseInputFileParam
from openai.types.responses.response_input_text_param import ResponseInputTextParam
from openai.types.responses.response_output_message_param import (
    ResponseOutputTextParam,
    ResponseOutputRefusalParam,
)
from openai.types.responses.response_reasoning_item_param import (
    ResponseReasoningItemParam,
    Summary,
    Content,
)
from openai.types.responses.response_output_text_param import (
    Annotation as AnnotationParam,
    AnnotationFileCitation as AnnotationFileCitationParam,
    AnnotationURLCitation as AnnotationURLCitationParam,
    AnnotationContainerFileCitation as AnnotationContainerFileCitationParam,
    AnnotationFilePath as AnnotationFilePathParam,
)
from openai.types.responses.response_file_search_tool_call_param import (
    ResponseFileSearchToolCallParam,
    Result,
)
from openai.types.responses.response_code_interpreter_tool_call_param import (
    Output,
    OutputImage,
    OutputLogs,
)
from openai.types.responses.response_function_web_search_param import (
    ActionFind as ActionFindParam,
    ActionOpenPage as ActionOpenPageParam,
    ActionSearch as ActionSearchParam,
    ResponseFunctionWebSearchParam,
)
from openai.types.responses.response_output_text_annotation_added_event import (
    AnnotationContainerFileCitation as AnnotationContainerFileCitationEvent,
    AnnotationFileCitation as AnnotationFileCitationEvent,
    AnnotationURLCitation as AnnotationURLCitationEvent,
    ResponseOutputTextAnnotationAddedEvent,
)
from openai.types.shared_params import Reasoning
from openai.types.responses.response_text_config_param import ResponseTextConfigParam
from openai.types.beta.threads import ImageFile, MessageContentPartParam
from openai.types.beta.threads.annotation import FileCitationAnnotation
from openai.types.beta.threads.image_file_content_block import ImageFileContentBlock
from openai.types.beta.threads.image_url_content_block import ImageURLContentBlock
from openai.types.beta.threads.message_content import MessageContent
from openai.types.beta.threads.message_create_params import Attachment
from openai.types.beta.threads.runs import ToolCallsStepDetails, CodeInterpreterToolCall
from openai.types.beta.threads.text_content_block import TextContentBlock
from pingpong.now import NowFn, utcnow
from pingpong.ai_error import get_ai_error_message, get_details_from_api_error
from pingpong.model_catalog import attach_credential_scope, record_model_error
from pingpong.schemas import (
    CodeInterpreterMessage,
    DownloadExport,
)
from pingpong.config import config
from typing import Any, Dict, Literal, Union, overload
from sqlalchemy.ext.asyncio import AsyncSession
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger(__name__)


class _UnsetType:
    pass


_UNSET = _UnsetType()


def _openai_model_to_json(data: Any) -> dict[str, Any] | None:
    if data is None:
        return None
    if hasattr(data, "model_dump"):
        return data.model_dump(mode="json")
    if isinstance(data, dict):
        return data
    raise TypeError(f"Unsupported OpenAI model JSON payload: {type(data).__name__}")


CONTAINER_TTL_SECONDS = 19 * 60
ANNOTATION_PRIORITY_TYPES = (
    AnnotationType.CONTAINER_FILE_CITATION,
    AnnotationType.FILE_CITATION,
    AnnotationType.URL_CITATION,
    AnnotationType.FILE_PATH,
)


def get_response_message_phase_value(phase: object) -> str | None:
    return phase if isinstance(phase, str) else None


def get_known_response_message_phase(phase: object) -> MessagePhase | None:
    phase_value = get_response_message_phase_value(phase)
    if phase_value is None:
        return None
    try:
        return MessagePhase(phase_value)
    except ValueError:
        return None


responses_api_transition_logger = logging.getLogger("responses_api_transition")
OpenAIClientType = Union[openai.AsyncClient, openai.AsyncAzureOpenAI]


class GetOpenAIClientException(Exception):
    def __init__(self, detail: str = "", code: int | None = None):
        self.code = code
        self.detail = detail


def get_openai_client_from_api_key(credential: models.APIKey) -> OpenAIClientType:
    if credential.provider == "openai":
        return get_openai_client(
            credential.api_key, provider="openai", credential_id=credential.id
        )
    elif credential.provider == "azure":
        return get_openai_client(
            credential.api_key,
            provider="azure",
            endpoint=credential.endpoint,
            api_version=credential.api_version,
            credential_id=credential.id,
        )
    else:
        raise GetOpenAIClientException(
            code=400, detail="Unknown API key provider for class"
        )


async def get_openai_client_by_class_id(
    session: AsyncSession, class_id: int
) -> OpenAIClientType:
    result = await models.Class.get_api_key(session, class_id)
    if result.api_key_obj:
        return get_openai_client_from_api_key(result.api_key_obj)
    elif result.api_key:
        return get_openai_client(result.api_key)
    else:
        raise GetOpenAIClientException(code=401, detail="No API key for class")


async def upgrade_assistants_model(
    deprecated_model: str, replacement_model: str
) -> None:
    async with config.db.driver.async_session() as session:
        assistants_to_upgrade = await models.Assistant.get_by_model(
            session, deprecated_model
        )
        if not assistants_to_upgrade:
            logger.info(f"No assistants found with model name {deprecated_model}")
            return

        for assistant in assistants_to_upgrade:
            logger.info(
                f"Upgrading model for assistant {assistant.name} ({assistant.assistant_id}) from {deprecated_model} to {replacement_model}"
            )
            async with session.begin_nested() as session_:
                try:
                    # Update the model on OpenAI
                    await update_model_on_openai(session, assistant, replacement_model)
                    # Update the model in the database
                    assistant.model = replacement_model
                    session.add(assistant)
                except Exception as e:
                    logger.exception(
                        f"Failed to upgrade model for assistant {assistant.assistant_id} from {deprecated_model} to {replacement_model}: {e}"
                    )
                    await session_.rollback()
                    continue

        await session.commit()
        logger.info(
            f"Completed upgrading assistant models from {deprecated_model} to {replacement_model}"
        )


async def update_model_on_openai(
    session: AsyncSession, assistant: models.Assistant, new_model: str
) -> None:
    oai_client = await get_openai_client_by_class_id(session, assistant.class_id)
    return await oai_client.beta.assistants.update(
        assistant.assistant_id, model=new_model
    )


def get_azure_model_deployment_name_equivalent(model_name: str) -> str:
    """Get the equivalent model deployment name for Azure models.

    :param model_name: Model name
    :return: Equivalent model deployment name
    """
    match model_name:
        case "gpt-4-turbo":
            return "gpt-4-turbo-2024-04-09"
        case "gpt-4-turbo-preview":
            return "gpt-4-0125-Preview"
    return model_name


def get_original_model_name_by_azure_equivalent(model_name: str) -> str:
    """Get the original model name for Azure models.

    :param model_name: Model deployment name
    :return: Original model name
    """
    match model_name:
        case "gpt-5.4-2026-03-05":
            return "gpt-5.4"
        case "gpt-4-turbo-2024-04-09":
            return "gpt-4-turbo"
        case "gpt-4-0125-Preview":
            return "gpt-4-turbo-preview"
    return model_name


async def generate_name(
    cli: openai.AsyncClient,
    transcript: str,
    model: str = "gpt-5.6-luna",
    safety_identifier: str | None = None,
) -> ThreadName | None:
    """Generate a name for a prompt using the given model.

    :param cli: OpenAI client
    :param prompt: Prompt to generate a name for
    :param model: Model to use
    :param safety_identifier: Safety identifier to include in the OpenAI request
    :return: Generated name
    """
    system_prompt = 'You will be given a transcript between a user and an assistant. Messages the user sent are prepended with "USER", and messages the assistant sent are prepended with "ASSISTANT". Return a title of 3 to 4 words summarizing what the conversation is about. If you are unsure about the conversation topic, set name to None and set can_generate to false. DO NOT RETURN MORE THAN 4 WORDS!'
    try:
        safety_identifier_setting: str | openai.NotGiven = (
            safety_identifier if safety_identifier is not None else openai.NOT_GIVEN
        )
        response = await cli.responses.parse(
            model=model,
            instructions=system_prompt,
            input=transcript,
            text_format=ThreadName,
            reasoning=Reasoning(effort="none", summary=None),
            safety_identifier=safety_identifier_setting,
        )
        return response.output_parsed
    except openai.RateLimitError as e:
        raise e
    except openai.BadRequestError as e:
        await record_model_error(cli, e)
        # We are typically seeing this error when the Azure content filter
        # is triggered. We should print the message that triggered the error
        # and return None.
        logger.exception(
            "Error generating thread name. Transcript length=%s",
            sanitize_for_log(len(transcript)),
        )
        return None
    except openai.APIError as e:
        await record_model_error(cli, e)
        logger.exception("Error generating thread name.")
        return None


async def get_thread_conversation_name(
    cli: openai.AsyncClient,
    session: AsyncSession,
    data: NewThreadMessage,
    thread_id: str,
    class_id: str,
    thread_version: int = 2,
    response_safety_identifier: str | None = None,
) -> str | None:
    if thread_version <= 2:
        messages = await cli.beta.threads.messages.list(
            thread_id, limit=10, order="asc"
        )

        message_str = ""
        for message in messages.data:
            for content in message.content:
                if content.type == "text":
                    message_str += f"{message.role.upper()}: {' '.join(content.text.value.split()[:100])}\n"
                if content.type in ["image_file", "image_url"]:
                    message_str += f"{message.role.upper()}: Uploaded an image file\n"
        message_str += f"USER: {data.message}\n"
        if data.vision_file_ids:
            message_str += "USER: Uploaded an image file\n"
    elif thread_version == 3:
        messages_v3 = await models.Thread.list_messages(
            session=session, thread_id=int(thread_id), limit=10, order="asc"
        )

        message_str = ""
        for message in messages_v3:
            if message.role == "user":
                for content in message.content:
                    if content.type == MessagePartType.INPUT_TEXT:
                        message_str += f"{message.role.upper()}: {' '.join(content.text.split()[:100])}\n"
                    elif content.type == MessagePartType.INPUT_IMAGE:
                        message_str += (
                            f"{message.role.upper()}: Uploaded an image file\n"
                        )
        if data.vision_file_ids:
            message_str += "USER: Uploaded an image file\n"
    else:
        raise ValueError(f"Unsupported thread version: {thread_version}")
    return await generate_thread_name(
        cli, session, message_str, class_id, response_safety_identifier
    )


async def get_initial_thread_conversation_name(
    cli: openai.AsyncClient,
    session: AsyncSession,
    message: str | None,
    vision_files: list[str],
    class_id: str,
    response_safety_identifier: str | None = None,
) -> str | None:
    if not message:
        return None
    message_str = f"USER: {message}\n"
    for _ in vision_files:
        message_str += "USER: Uploaded an image file\n"
    return await generate_thread_name(
        cli, session, message_str, class_id, response_safety_identifier
    )


async def generate_thread_name(
    cli: openai.AsyncClient,
    session: AsyncSession,
    transcript: str,
    class_id: str,
    response_safety_identifier: str | None = None,
) -> str | None:
    thread_name = None
    try:
        safety_identifier = build_openai_safety_identifier(response_safety_identifier)
        name_response = await generate_name(
            cli, transcript, safety_identifier=safety_identifier
        )
        thread_name = (
            name_response.name if name_response and name_response.can_generate else None
        )
        return thread_name
    except openai.RateLimitError:
        await models.Class.log_rate_limit_error(session=session, class_id=class_id)
        return None


async def validate_api_key(
    api_key: str,
    provider: Literal["azure", "openai"] = "openai",
    endpoint: str | None = None,
    api_version: str | None = None,
) -> APIKeyValidationResponse:
    """Validate an OpenAI API key.

    :param key: API key to validate
    :return: Whether the key is valid
    """
    if provider == "azure":
        cli = get_openai_client(
            api_key=api_key,
            provider=provider,
            endpoint=endpoint,
            api_version=api_version,
        )
        try:
            response = await cli.models.with_raw_response.list()
            _region = response.headers.get("x-ms-region", None)
            if not _region:
                logger.exception(
                    f"No region found in response headers in Azure API key validation. Response: {response.headers}"
                )
            # NOTE: For the async client: this will become a coroutine in the next major version.
            response.parse()
            return APIKeyValidationResponse(
                valid=True,
                region=_region,
            )
        except openai.AuthenticationError:
            return APIKeyValidationResponse(
                valid=False,
            )
    elif provider == "openai":
        cli = get_openai_client(api_key=api_key, provider=provider)
        try:
            await cli.models.list()
            return APIKeyValidationResponse(
                valid=True,
            )
        except openai.AuthenticationError:
            return APIKeyValidationResponse(
                valid=False,
            )
    raise ValueError(f"Unsupported provider: {provider}")


async def get_ci_messages_from_step(
    cli: openai.AsyncClient,
    thread_id: str,
    run_id: str,
    step_id: str,
    *,
    show_code_interpreter_code: bool = True,
    show_code_interpreter_output: bool = True,
) -> list[CodeInterpreterMessage]:
    """
    Get code interpreter messages from a thread run step.

    :param cli: OpenAI client
    :param thread_id: Thread ID
    :param run_id: Run ID
    :param step_id: Step ID
    :return: List of code interpreter messages
    """
    run_step = await cli.beta.threads.runs.steps.retrieve(
        thread_id=thread_id, run_id=run_id, step_id=step_id
    )
    if not isinstance(run_step.step_details, ToolCallsStepDetails):
        return []
    messages: list[CodeInterpreterMessage] = []
    for tool_call in run_step.step_details.tool_calls:
        if tool_call.type == "code_interpreter":
            content: list[dict[str, Any]] = []
            if tool_call.code_interpreter.input:
                content.append(
                    {
                        "code": tool_call.code_interpreter.input
                        if show_code_interpreter_code
                        else "",
                        "type": "code",
                    }
                )
            for output in tool_call.code_interpreter.outputs:
                if output.type == "image":
                    content.append(
                        {
                            "image_file": {
                                "file_id": output.image.file_id
                                if show_code_interpreter_output
                                else ""
                            },
                            "type": "code_output_image_file",
                        }
                    )
                elif output.type == "logs":
                    content.append(
                        {
                            "logs": output.logs if show_code_interpreter_output else "",
                            "type": "code_output_logs",
                        }
                    )
            if not content:
                content.append({"code": "", "type": "code"})
            new_message = CodeInterpreterMessage.model_validate(
                {
                    "id": tool_call.id,
                    "assistant_id": run_step.assistant_id,
                    "created_at": run_step.created_at,
                    "content": content,
                    "file_search_file_ids": [],
                    "code_interpreter": [],
                    "metadata": {},
                    "object": "thread.message",
                    "role": "assistant",
                    "run_id": run_step.run_id,
                    "thread_id": run_step.thread_id,
                }
            )
            messages.append(new_message)
    return messages


class BufferedStreamHandler(openai.AsyncAssistantEventHandler):
    def __init__(
        self,
        class_id: int,
        thread_id: str,
        local_thread_id: int,
        file_names: dict[str, str],
        user_auth: str | None = None,
        anonymous_user_auth: str | None = None,
        show_code_interpreter_code: bool = True,
        show_code_interpreter_output: bool = True,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.__buffer = io.BytesIO()
        self.class_id = class_id
        self.thread_id = thread_id
        self.local_thread_id = local_thread_id
        self.file_names = file_names
        self.viewer_auth = anonymous_user_auth or user_auth
        self.show_code_interpreter_code = show_code_interpreter_code
        self.show_code_interpreter_output = show_code_interpreter_output

    def enqueue(self, data: Dict) -> None:
        self.__buffer.write(to_json(data, inf_nan_mode="null"))
        self.__buffer.write(b"\n")

    def flush(self) -> bytes:
        value = self.__buffer.getvalue()
        self.__buffer.truncate(0)
        self.__buffer.seek(0)
        return value

    def _with_current_run_step(self, data: dict) -> dict:
        run_step = self.current_run_step_snapshot
        if run_step:
            data["run_id"] = run_step.run_id
            data["step_id"] = run_step.id
        return data

    def _redacted_code_interpreter_output(
        self, output: dict[str, Any]
    ) -> dict[str, Any]:
        output_type = output.get("type")
        if output_type == "image":
            return {**output, "image": {"file_id": ""}}
        if output_type == "code_output_image_url":
            return {**output, "url": ""}
        if output_type in {"code_output_logs", "logs"}:
            return {**output, "logs": ""}
        return output

    async def on_image_file_done(self, image_file: ImageFile) -> None:
        self.enqueue(
            {
                "type": "image_file_done",
                "file_id": image_file.file_id,
            }
        )

    async def on_message_created(self, message) -> None:
        self.enqueue(
            {
                "type": "message_created",
                "role": "assistant",
                "message": message.model_dump(),
            }
        )

    async def on_message_delta(self, delta, snapshot) -> None:
        message_delta = delta.model_dump()
        for content in message_delta["content"]:
            if content.get("type") == "text" and content["text"].get("annotations"):
                for annotation in content["text"]["annotations"]:
                    if annotation.get("file_citation"):
                        annotation["file_citation"]["file_name"] = self.file_names.get(
                            annotation["file_citation"]["file_id"], ""
                        )
            elif content.get("type") == "image_file" and self.viewer_auth:
                content["image_proof"] = encode_streamed_message_image_proof(
                    class_id=self.class_id,
                    thread_id=self.local_thread_id,
                    openai_thread_id=self.thread_id,
                    message_id=snapshot.id,
                    run_id=snapshot.run_id,
                    file_id=content["image_file"]["file_id"],
                    viewer_auth=self.viewer_auth,
                )
        self.enqueue(
            {
                "type": "message_delta",
                "delta": message_delta,
            }
        )

    async def on_tool_call_created(self, tool_call) -> None:
        tool_call_data = (
            tool_call if isinstance(tool_call, Dict) else tool_call.model_dump()
        )
        if tool_call_data.get("type") == "code_interpreter":
            tool_call_data = dict(tool_call_data)
            code_interpreter = dict(tool_call_data.get("code_interpreter") or {})
            if not self.show_code_interpreter_code:
                code_interpreter["input"] = ""
            tool_call_data["code_interpreter"] = code_interpreter
        self.enqueue(
            {
                "type": "tool_call_created",
                "tool_call": tool_call_data,
            }
        )

    async def on_tool_call_delta(self, delta, snapshot) -> None:
        delta_data = self._with_current_run_step(delta.model_dump())

        if delta_data.get("type") == "code_interpreter":
            delta_data = dict(delta_data)
            code_interpreter = dict(delta_data.get("code_interpreter") or {})
            if not self.show_code_interpreter_code:
                code_interpreter["input"] = None
            if not self.show_code_interpreter_output and code_interpreter.get(
                "outputs"
            ):
                code_interpreter["outputs"] = [
                    self._redacted_code_interpreter_output(output)
                    for output in code_interpreter["outputs"]
                ]
            delta_data["code_interpreter"] = code_interpreter
            if not code_interpreter.get("input") and not code_interpreter.get(
                "outputs"
            ):
                return
        self.enqueue(
            {
                "type": "tool_call_delta",
                "delta": delta_data,
            }
        )

    async def on_timeout(self) -> None:
        self.enqueue(
            {
                "type": "error",
                "detail": "Stream timed out waiting for response",
            }
        )

    async def on_done(self, run) -> None:
        self.enqueue({"type": "done"})

    async def on_exception(self, exception) -> None:
        self.enqueue(
            {
                "type": "error",
                "detail": str(exception),
            }
        )


async def build_response_input_item_list(
    session: AsyncSession,
    thread_id: int,
    uses_reasoning: bool = False,
    *,
    current_run_id: int | None = None,
    user_assistant_messages_only: bool = False,
    include_developer_messages: bool = False,
    omit_message_ids: bool = False,
    min_output_index: int | None = None,
) -> list[ResponseInputItemParam]:
    """Build a list of ResponseInputItem from a thread run step."""
    response_input_items: list[ResponseInputItemParam] = []
    # Store ResponseInputItemParam and time created to sort later
    response_input_items_with_time: list[
        tuple[datetime, int, str, ResponseInputItemParam]
    ] = []
    container_by_last_active_time: dict[str, datetime] = {}

    def coerce_utc(value: datetime) -> datetime:
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)

    def update_container_last_active_time(
        container_id: str | None,
        *timestamps: datetime | None,
    ) -> None:
        if not container_id:
            return
        existing_time = container_by_last_active_time.get(container_id)
        candidates = [coerce_utc(value) for value in timestamps if value is not None]
        if existing_time is not None:
            candidates.append(coerce_utc(existing_time))
        if candidates:
            container_by_last_active_time[container_id] = max(candidates)

    def is_container_expired(container_id: str | None) -> bool:
        if not container_id or container_id not in container_by_last_active_time:
            return True
        return (
            utcnow() - container_by_last_active_time[container_id]
        ).total_seconds() > CONTAINER_TTL_SECONDS

    def is_container_file_citation_replayable(annotation: models.Annotation) -> bool:
        return bool(
            annotation.file_id and annotation.file_id.startswith("cfile_")
        ) and (not is_container_expired(annotation.container_id))

    tool_calls = [
        tool_call
        async for tool_call in models.Thread.list_all_tool_calls_gen(session, thread_id)
    ]
    for tool_call in tool_calls:
        if tool_call.status == ToolCallStatus.INCOMPLETE:
            continue
        if tool_call.type != ToolCallType.CODE_INTERPRETER:
            continue
        update_container_last_active_time(
            tool_call.container_id,
            tool_call.created,
            getattr(tool_call, "completed", None),
        )

    message_roles = (
        [MessageRole.USER, MessageRole.ASSISTANT]
        if user_assistant_messages_only
        else None
    )
    if user_assistant_messages_only and current_run_id is not None:
        messages = models.Thread.list_user_assistant_messages_with_run_developer_gen(
            session,
            thread_id,
            current_run_id,
            include_developer_messages=include_developer_messages,
        )
    else:
        messages = models.Thread.list_all_messages_gen(
            session, thread_id, roles=message_roles
        )
    async for message in messages:
        phase = get_response_message_phase_value(message.phase)
        content_list: list[ResponseInputMessageContentListParam] = []
        for content in message.content:
            match content.type:
                case MessagePartType.INPUT_TEXT:
                    content_list.append(
                        ResponseInputTextParam(text=content.text, type="input_text")
                    )
                case MessagePartType.INPUT_IMAGE:
                    content_list.append(
                        ResponseInputImageParam(
                            file_id=content.input_image_file_id, type="input_image"
                        )
                    )
                case MessagePartType.INPUT_FILE:
                    if content.input_file is None:
                        continue
                    content_list.append(
                        ResponseInputFileParam(
                            file_id=content.input_file.file_id,
                            type="input_file",
                        )
                    )
                case MessagePartType.OUTPUT_TEXT:
                    annotations: list[AnnotationParam] = []
                    stored_annotations = list(content.annotations)
                    present_annotation_types = {
                        annotation.type
                        for annotation in stored_annotations
                        if annotation.type in ANNOTATION_PRIORITY_TYPES
                        and (
                            annotation.type != AnnotationType.CONTAINER_FILE_CITATION
                            or is_container_file_citation_replayable(annotation)
                        )
                    }
                    selected_annotation_type = next(
                        (
                            annotation_type
                            for annotation_type in ANNOTATION_PRIORITY_TYPES
                            if annotation_type in present_annotation_types
                        ),
                        None,
                    )
                    for annotation in stored_annotations:
                        if (
                            selected_annotation_type is not None
                            and annotation.type in ANNOTATION_PRIORITY_TYPES
                            and annotation.type != selected_annotation_type
                        ):
                            continue
                        match annotation.type:
                            case AnnotationType.FILE_CITATION:
                                annotations.append(
                                    AnnotationFileCitationParam(
                                        file_id=annotation.file_id,
                                        filename=annotation.filename,
                                        index=annotation.index or 0,
                                        type="file_citation",
                                    )
                                )
                            case AnnotationType.FILE_PATH:
                                annotations.append(
                                    AnnotationFilePathParam(
                                        file_id=annotation.file_id,
                                        index=annotation.index or 0,
                                        type="file_path",
                                    )
                                )
                            case AnnotationType.URL_CITATION:
                                annotations.append(
                                    AnnotationURLCitationParam(
                                        url=annotation.url,
                                        start_index=annotation.start_index or 0,
                                        end_index=annotation.end_index or 0,
                                        title=annotation.title,
                                        type="url_citation",
                                    )
                                )
                            case AnnotationType.CONTAINER_FILE_CITATION:
                                if not is_container_file_citation_replayable(
                                    annotation
                                ):
                                    continue
                                annotations.append(
                                    AnnotationContainerFileCitationParam(
                                        file_id=annotation.file_id,
                                        container_id=annotation.container_id,
                                        filename=annotation.filename,
                                        start_index=annotation.start_index or 0,
                                        end_index=annotation.end_index or 0,
                                        type="container_file_citation",
                                    )
                                )
                            case _:
                                continue  # Skip unsupported annotation types

                    content_list.append(
                        ResponseOutputTextParam(
                            text=strip_followup_snippets(content.text or ""),
                            annotations=annotations,
                            type="output_text",
                        )
                    )
                case MessagePartType.REFUSAL:
                    content_list.append(
                        ResponseOutputRefusalParam(
                            refusal=content.refusal, type="refusal"
                        )
                    )

        if message.role in {
            MessageRole.USER,
            MessageRole.SYSTEM,
            MessageRole.DEVELOPER,
        }:
            input_message: EasyInputMessageParam = {
                "role": message.role,
                "content": content_list,
                "type": "message",
                **({} if omit_message_ids else {"id": message.message_id}),
            }
            response_item = input_message
        else:
            assistant_response_message: ResponseOutputMessageParam = {
                "role": message.role,
                "content": content_list,
                "type": "message",
                **({} if omit_message_ids else {"id": message.message_id}),
            }
            if phase is not None:
                assistant_response_message["phase"] = phase
            response_item = assistant_response_message

        message_metadata = message.message_metadata or {}
        if message.role == MessageRole.USER:
            playback_position_ms = message_metadata.get(
                MESSAGE_METADATA_LECTURE_PLAYBACK_POSITION_MS_V1
            )
            if (
                isinstance(playback_position_ms, int)
                and not isinstance(playback_position_ms, bool)
                and playback_position_ms >= 0
            ):
                position_lines = [
                    LECTURE_MESSAGE_POSITION_HEADING,
                    "",
                    f"playback_position_ms: {playback_position_ms}ms",
                ]
                slide_number = message_metadata.get(
                    MESSAGE_METADATA_LECTURE_SLIDE_NUMBER_V1
                )
                if (
                    isinstance(slide_number, int)
                    and not isinstance(slide_number, bool)
                    and slide_number >= 1
                ):
                    position_lines.append(f"slide_number: {slide_number}")
                response_input_items_with_time.append(
                    (
                        message.created,
                        message.output_index,
                        "lecture_playback_position",
                        EasyInputMessageParam(
                            role=MessageRole.DEVELOPER,
                            content="\n".join(position_lines),
                        ),
                    )
                )

        response_input_items_with_time.append(
            (
                message.created,
                message.output_index,
                "message",
                response_item,
            )
        )

    if not user_assistant_messages_only:
        for tool_call in tool_calls:
            if tool_call.status == ToolCallStatus.INCOMPLETE:
                continue
            match tool_call.type:
                case ToolCallType.CODE_INTERPRETER:
                    tool_call_outputs: list[Output] = []
                    for output in tool_call.outputs:
                        match output.output_type:
                            case CodeInterpreterOutputType.LOGS:
                                tool_call_outputs.append(
                                    OutputLogs(logs=output.logs, type="logs")
                                )
                            case CodeInterpreterOutputType.IMAGE:
                                tool_call_outputs.append(
                                    OutputImage(url=output.url, type="image")
                                )
                    response_input_items_with_time.append(
                        (
                            tool_call.created,
                            tool_call.output_index,
                            "code_interpreter_call",
                            ResponseCodeInterpreterToolCallParam(
                                id=tool_call.tool_call_id,
                                code=tool_call.code,
                                container_id=tool_call.container_id,
                                outputs=tool_call_outputs,
                                status=ToolCallStatus(tool_call.status).value,
                                type="code_interpreter_call",
                            ),
                        )
                    )
                    update_container_last_active_time(
                        tool_call.container_id,
                        tool_call.created,
                        getattr(tool_call, "completed", None),
                    )

                case ToolCallType.FILE_SEARCH:
                    file_search_results: list[Result] = []
                    for result in tool_call.results:
                        file_search_results.append(
                            Result(
                                attributes=json.loads(result.attributes)
                                if result.attributes
                                else {},
                                file_id=result.file_id,
                                filename=result.filename,
                                score=result.score,
                                text=result.text,
                            )
                        )
                    response_input_items_with_time.append(
                        (
                            tool_call.created,
                            tool_call.output_index,
                            "file_search_call",
                            ResponseFileSearchToolCallParam(
                                id=tool_call.tool_call_id,
                                queries=json.loads(tool_call.queries)
                                if tool_call.queries
                                else [],
                                status=ToolCallStatus(tool_call.status).value,
                                results=file_search_results,
                                type="file_search_call",
                            ),
                        )
                    )

                case ToolCallType.WEB_SEARCH:
                    action_rec = (
                        tool_call.web_search_actions[0]
                        if tool_call.web_search_actions
                        else None
                    )

                    action = None
                    if action_rec:
                        match action_rec.type:
                            case WebSearchActionType.SEARCH:
                                action = ActionSearchParam(
                                    type="search",
                                    query=action_rec.query or "",
                                )
                            case WebSearchActionType.OPEN_PAGE:
                                action = ActionOpenPageParam(
                                    type="open_page",
                                    url=action_rec.url or "",
                                )
                            case WebSearchActionType.FIND:
                                action = ActionFindParam(
                                    type="find_in_page",
                                    pattern=action_rec.pattern or "",
                                    url=action_rec.url or "",
                                )
                            case _:
                                action = None

                    response_input_items_with_time.append(
                        (
                            tool_call.created,
                            tool_call.output_index,
                            "web_search_call",
                            ResponseFunctionWebSearchParam(
                                id=tool_call.tool_call_id,
                                action=action,
                                status=ToolCallStatus(tool_call.status).value,
                                type="web_search_call",
                            ),
                        )
                    )

                case ToolCallType.MCP_SERVER:
                    server_label = tool_call.mcp_server_label or (
                        tool_call.mcp_server_tool.server_label
                        if tool_call.mcp_server_tool
                        else None
                    )
                    if not server_label:
                        logger.warning(
                            "Skipping MCP tool call %s due to missing server label.",
                            tool_call.tool_call_id,
                        )
                        continue
                    try:
                        error = json.loads(tool_call.error) if tool_call.error else None
                    except json.JSONDecodeError:
                        error = {"message": tool_call.error}
                    response_input_items_with_time.append(
                        (
                            tool_call.created,
                            tool_call.output_index,
                            "mcp_call",
                            McpCallParam(
                                id=tool_call.tool_call_id,
                                arguments=tool_call.mcp_arguments,
                                name=tool_call.mcp_tool_name,
                                server_label=server_label,
                                type="mcp_call",
                                approval_request_id=None,
                                error=error,
                                output=tool_call.mcp_output,
                                status=ToolCallStatus(tool_call.status).value,
                            ),
                        )
                    )
                case ToolCallType.MCP_LIST_TOOLS:
                    server_label = tool_call.mcp_server_label or (
                        tool_call.mcp_server_tool.server_label
                        if tool_call.mcp_server_tool
                        else None
                    )
                    if not server_label:
                        logger.warning(
                            "Skipping MCP list tools call %s due to missing server label.",
                            tool_call.tool_call_id,
                        )
                        continue
                    mcp_tools: list[McpListToolsToolParam] = []
                    for tool in tool_call.mcp_tools_listed:
                        mcp_tools.append(
                            McpListToolsToolParam(
                                input_schema=json.loads(tool.input_schema)
                                if tool.input_schema
                                else {},
                                name=tool.name,
                                description=tool.description,
                                annotations=json.loads(tool.annotations)
                                if tool.annotations
                                else {},
                            )
                        )
                    try:
                        error = json.loads(tool_call.error) if tool_call.error else None
                    except json.JSONDecodeError:
                        error = {"message": tool_call.error}

                    response_input_items_with_time.append(
                        (
                            tool_call.created,
                            tool_call.output_index,
                            "mcp_list_tools",
                            McpListToolsParam(
                                id=tool_call.tool_call_id,
                                server_label=server_label,
                                tools=mcp_tools,
                                type="mcp_list_tools",
                                error=error,
                            ),
                        )
                    )

        async for reasoning in models.Thread.list_all_reasoning_steps_gen(
            session, thread_id
        ):
            summary_array: list[Summary] = []
            for summary_step in reasoning.summary_parts:
                summary_array.append(
                    Summary(
                        text=summary_step.summary_text,
                        type="summary_text",
                    )
                )

            content_array: list[Content] = []
            for content_step in reasoning.content_parts:
                content_array.append(
                    Content(
                        text=content_step.content_text,
                        type="reasoning_text",
                    )
                )

            response_input_items_with_time.append(
                (
                    reasoning.created,
                    reasoning.output_index,
                    "reasoning",
                    ResponseReasoningItemParam(
                        id=reasoning.reasoning_id,
                        content=content_array if content_array else None,
                        summary=summary_array if summary_array else [],
                        encrypted_content=reasoning.encrypted_content,
                        type="reasoning",
                    ),
                )
            )

    def input_item_sort_key(
        entry: tuple[datetime, int, str, ResponseInputItemParam],
    ) -> tuple[int, int, int, datetime]:
        created, output_index, item_type, item = entry
        if (
            user_assistant_messages_only
            and current_run_id is not None
            and not include_developer_messages
            and item_type == "message"
            and item.get("role") == MessageRole.DEVELOPER
        ):
            return (0, 0, 0, created)
        item_priority = 0 if item_type == "lecture_playback_position" else 1
        return (1, output_index, item_priority, created)

    # Sort by output index, falling back to created time for ties.
    response_input_items_with_time.sort(key=input_item_sort_key)

    def convert_to_message(
        item: ResponseCodeInterpreterToolCallParam, uses_reasoning: bool
    ) -> EasyInputMessageParam:
        tool_call_outputs: str = ""
        for output in item["outputs"] or []:
            match output["type"]:
                case "logs":
                    tool_call_outputs += f"LOGS: {output['logs']}\n"
                case "image":
                    tool_call_outputs += "Generated an image\n"

        return EasyInputMessageParam(
            role="developer" if uses_reasoning else "system",
            content=f"The assistant made use of the code interpreter tool.\n CODE RUN: {item.get('code', '')} \n OUTPUTS: {tool_call_outputs}",
        )

    # Use output_index ordering to walk back through contiguous reasoning items.
    items_by_output = response_input_items_with_time
    ci_output_index_positions = {
        output_index: idx
        for idx, (_, output_index, item_type, _) in enumerate(items_by_output)
        if item_type == "code_interpreter_call"
    }

    expired_ci_output_indices: set[int] = set()
    for _, output_index, item_type, item in items_by_output:
        if item_type != "code_interpreter_call":
            continue
        container_id = item.get("container_id")
        if not container_id:
            expired_ci_output_indices.add(output_index)
            continue
        if is_container_expired(container_id):
            expired_ci_output_indices.add(output_index)

    reasoning_output_indices_to_remove: set[int] = set()
    for ci_output_index in expired_ci_output_indices:
        position = ci_output_index_positions.get(ci_output_index)
        if position is None:
            continue
        scan_index = position - 1
        while scan_index >= 0:
            _, prior_output_index, prior_type, _ = items_by_output[scan_index]
            if prior_type == "reasoning":
                reasoning_output_indices_to_remove.add(prior_output_index)
                scan_index -= 1
                continue
            break

    filtered_items: list[tuple[datetime, int, str, ResponseInputItemParam]] = []
    for created, output_index, item_type, item in response_input_items_with_time:
        if (
            item_type == "reasoning"
            and output_index in reasoning_output_indices_to_remove
        ):
            continue
        if (
            item_type == "code_interpreter_call"
            and output_index in expired_ci_output_indices
        ):
            filtered_items.append(
                (
                    created,
                    output_index,
                    "message",
                    convert_to_message(item, uses_reasoning),
                )
            )
            continue
        filtered_items.append((created, output_index, item_type, item))

    # Extract the ResponseInputItemParam from the sorted list
    response_input_items.extend(
        item
        for _, output_index, item_type, item in filtered_items
        if min_output_index is None
        or output_index >= min_output_index
        or (
            item.get("role") == MessageRole.DEVELOPER
            and item_type != "lecture_playback_position"
        )
    )
    return response_input_items


class BufferedResponseStreamHandler:
    def __init__(
        self,
        auth: AuthzClient,
        cli: openai.AsyncClient,
        run_id: int,
        run_status: RunStatus,
        prev_output_index: int,
        file_names: dict[str, str],
        class_id: int,
        thread_id: int,
        assistant_id: int,
        user_id: int | None,
        mcp_server_tools_by_server_label: dict[str, models.MCPServerTool] | None = None,
        user_auth: str | None = None,
        anonymous_link_auth: str | None = None,
        anonymous_user_auth: str | None = None,
        anonymous_session_id: int | None = None,
        anonymous_link_id: int | None = None,
        show_file_search_result_quotes: bool | None = None,
        show_file_search_document_names: bool | None = None,
        show_file_search_queries: bool | None = None,
        show_web_search_sources: bool | None = None,
        show_web_search_actions: bool | None = None,
        show_reasoning_summaries: bool | None = None,
        show_code_interpreter_code: bool | None = None,
        show_code_interpreter_output: bool | None = None,
        show_mcp_server_call_details: bool | None = None,
        *args,
        lecture_video_dual_text_mode: bool = False,
        lecture_video_followups_mode: bool = False,
        **kwargs,
    ):
        self.__buffer = io.BytesIO()
        self.file_names = file_names
        self.auth = auth
        self.openai_cli = cli
        self.class_id = class_id
        self.user_id = user_id
        self.user_auth = user_auth
        self.anonymous_link_auth = anonymous_link_auth
        self.anonymous_user_auth = anonymous_user_auth
        self.anonymous_session_id = anonymous_session_id
        self.anonymous_link_id = anonymous_link_id
        self.run_id: int | None = run_id
        self.run_status: RunStatus | None = run_status
        self.message_id: int | None = None
        self.message_created_at: datetime | None = None
        self.message_part_id: int | None = None
        self.prev_output_index = prev_output_index
        self.tool_calls: dict[str, BufferedStreamHandlerToolCallState] = {}
        self.reasoning_id: int | None = None
        self.reasoning_external_id: str | None = None
        self.prev_reasoning_summary_part_index = -1
        self.current_reasoning_summary_index: int | None = None
        self.current_summary_part_id: int | None = None
        self.prev_reasoning_content_part_index = -1
        self.current_reasoning_content_index: int | None = None
        self.thread_id: int = thread_id
        self.assistant_id: int = assistant_id
        self.mcp_server_tools_by_server_label = mcp_server_tools_by_server_label or {}
        self.prev_part_index = -1
        self.file_search_results: dict[str, FileSearchToolAnnotationResult] = {}
        self.file_ids_file_citation_annotation: set[str] = set()
        self.force_stopped = False
        self.force_stop_incomplete_reason: str | None = None
        self.last_output_item_type: str | None = None
        self.has_seen_output_message_phase = False
        self.last_output_message_phase: str | None = None
        self.show_file_search_result_quotes = (
            show_file_search_result_quotes
            if show_file_search_result_quotes is not None
            else False
        )
        self.show_file_search_document_names = (
            show_file_search_document_names
            if show_file_search_document_names is not None
            else True
        )
        self.show_file_search_queries = (
            show_file_search_queries if show_file_search_queries is not None else False
        )
        self.show_reasoning_summaries = (
            show_reasoning_summaries if show_reasoning_summaries is not None else False
        )
        self.show_web_search_sources = (
            show_web_search_sources if show_web_search_sources is not None else True
        )
        self.show_web_search_actions = (
            show_web_search_actions if show_web_search_actions is not None else True
        )
        self.show_code_interpreter_code = (
            show_code_interpreter_code
            if show_code_interpreter_code is not None
            else True
        )
        self.show_code_interpreter_output = (
            show_code_interpreter_output
            if show_code_interpreter_output is not None
            else True
        )
        self.show_mcp_server_call_details = (
            show_mcp_server_call_details
            if show_mcp_server_call_details is not None
            else True
        )
        self.lecture_video_dual_text_mode = lecture_video_dual_text_mode
        self.lecture_video_followups_mode = lecture_video_followups_mode
        self._display_transformer = (
            PuaStreamTransformer("display")
            if (lecture_video_dual_text_mode or lecture_video_followups_mode)
            else None
        )

    def enqueue(self, data: Dict) -> None:
        self.__buffer.write(to_json(data, inf_nan_mode="null"))
        self.__buffer.write(b"\n")

    def _should_stop_for_output_message(self, incoming_phase: str | None) -> bool:
        if self.has_seen_output_message_phase:
            return (
                self.last_output_message_phase == MessagePhase.FINAL_ANSWER.value
                and incoming_phase == MessagePhase.FINAL_ANSWER.value
            )
        return self.last_output_item_type == "message"

    def _record_output_message_phase(self, phase: str | None) -> None:
        if phase is not None:
            self.has_seen_output_message_phase = True
        self.last_output_message_phase = phase

    def _record_non_message_output_item(self, item_type: str) -> None:
        self.last_output_item_type = item_type
        self.last_output_message_phase = None

    def flush(self) -> bytes:
        value = self.__buffer.getvalue()
        self.__buffer.truncate(0)
        self.__buffer.seek(0)
        return value

    # -- TTS audio chunk helpers ------------------------------------------

    def enqueue_audio_started(self) -> None:
        self.enqueue({"type": "audio_started"})

    def enqueue_audio_delta(self, audio_b64: str, index: int) -> None:
        self.enqueue({"type": "audio_delta", "audio": audio_b64, "index": index})

    def enqueue_audio_done(self) -> None:
        self.enqueue({"type": "audio_done"})

    def enqueue_audio_error(self) -> None:
        self.enqueue({"type": "audio_error"})

    def enqueue_message_text_delta(self, text: str) -> None:
        if not text:
            return
        self.enqueue(
            {
                "type": "message_delta",
                "delta": {
                    "content": [
                        {
                            "index": 0,
                            "type": "text",
                            "text": {
                                "value": text,
                                "annotations": [],
                            },
                        },
                    ],
                    "role": None,
                },
            }
        )

    def enqueue_followup_suggestions(self) -> None:
        if (
            not self.lecture_video_followups_mode
            or not self.message_id
            or not self._display_transformer
        ):
            return
        suggestions = self._display_transformer.consume_followup_suggestions()
        if not suggestions:
            return
        self.enqueue(
            {
                "type": "followup_suggestions",
                "message_id": str(self.message_id),
                "suggestions": suggestions,
            }
        )

    async def on_response_created(self, data: ResponseCreatedEvent):
        if not self.run_id:
            logger.exception(
                f"Received response created event without a cached run. Data: {data}"
            )
            return

        @db_session_handler
        async def update_run_on_response_created(session: AsyncSession):
            if not self.run_id:
                return
            await models.Run.update_run_id_status(
                session,
                id_=self.run_id,
                run_id=data.response.id,
                status=RunStatus(data.response.status),
            )
            await session.commit()

        await update_run_on_response_created()
        self.run_status = RunStatus(data.response.status)

    async def on_response_in_progress(self, data: ResponseInProgressEvent):
        if not self.run_id:
            logger.exception(
                f"Received response in progress event without a cached run. Data: {data}"
            )
            return

        @db_session_handler
        async def update_run_on_response_in_progress(session: AsyncSession):
            if not self.run_id:
                return
            await models.Run.update_status(
                session=session,
                id=self.run_id,
                status=RunStatus(data.response.status),
            )
            await session.commit()

        await update_run_on_response_in_progress()
        self.run_status = RunStatus(data.response.status)

    async def on_output_message_created(self, data: ResponseOutputMessage):
        if not self.run_id:
            logger.exception(
                f"Received output message created event without a cached run. Data: {data}"
            )
            return
        if self.message_id:
            logger.exception(
                f"Received output message created event with cached message. Data: {data}"
            )
            return
        raw_phase = get_response_message_phase_value(getattr(data, "phase", None))
        if self._should_stop_for_output_message(raw_phase):
            logger.warning(
                "RESPONSES_MULTI_MESSAGE_CATCH: Received an additional assistant message in a single response. "
                "Stopping after a prior phased or consecutive message."
            )
            await self.stop_after_additional_output_message()
            return

        self.prev_output_index += 1
        self.last_output_item_type = "message"

        message_data = {
            "output_index": self.prev_output_index,
            "thread_id": self.thread_id,
            "run_id": self.run_id,
            "message_id": data.id,
            "message_status": MessageStatus(data.status),
            "assistant_id": self.assistant_id,
            "role": data.role,
            "phase": raw_phase,
            "created": utcnow(),
        }

        @db_session_handler
        async def add_message_on_output_message_created(session: AsyncSession):
            message = await models.Message.create(session=session, data=message_data)
            await session.commit()
            return message

        message = await add_message_on_output_message_created()
        self.message_id = message.id
        self.message_created_at = message.created

    async def on_output_text_part_created(self, data: ResponseOutputText):
        if not self.run_id:
            logger.exception(
                f"Received text part created event without a cached run. Data: {data}"
            )
            return
        if not self.message_id:
            logger.exception(
                f"Received text part created without a cached message. Data: {data}"
            )
            return
        if self.message_part_id:
            logger.exception(
                f"Received text part created with a cached message part. Data: {data}"
            )
            return

        self.prev_part_index += 1

        part_data = {
            "message_id": self.message_id,
            "part_index": self.prev_part_index,
            "type": MessagePartType(data.type),
            "text": data.text,
        }

        @db_session_handler
        async def add_message_part_on_output_text_part_created(session: AsyncSession):
            message_part = await models.MessagePart.create(
                session=session, data=part_data
            )
            await session.commit()
            return message_part

        message_part = await add_message_part_on_output_text_part_created()
        self.message_part_id = message_part.id

        self.enqueue(
            {
                "type": "message_created",
                "role": "assistant",
                "message": {
                    "id": str(self.message_id),
                    "thread_id": str(self.thread_id),
                    "assistant_id": None,
                    "run_id": str(self.run_id),
                    "created_at": self.message_created_at.timestamp()
                    if self.message_created_at
                    else None,
                    "object": "thread.message",
                    "role": "assistant",
                    "content": [],
                    "status": "in_progress",
                    "output_index": self.prev_output_index,
                },
            }
        )

    async def on_output_text_delta(self, data: ResponseTextDeltaEvent):
        if not self.message_part_id:
            logger.exception(
                f"Received text delta without a cached message part. Data: {data}"
            )
            return

        @db_session_handler
        async def update_message_part_on_output_text_delta(session: AsyncSession):
            if not self.message_part_id:
                return
            await models.MessagePart.add_text_delta(
                session=session, id_=self.message_part_id, text_delta=data.delta
            )
            await session.commit()

        await update_message_part_on_output_text_delta()
        display_delta = (
            self._display_transformer.add(data.delta)
            if self._display_transformer
            else data.delta
        )
        self.enqueue_message_text_delta(display_delta)

    async def on_output_text_container_file_citation_added(
        self,
        data: AnnotationContainerFileCitationEvent,
        annotation_index: int | None = None,
    ):
        if not self.run_id:
            logger.exception(
                f"Received text container file citation added event without a cached run. Data: {data}"
            )
            return

        file_content = await self.openai_cli.containers.files.content.retrieve(
            file_id=data.file_id, container_id=data.container_id
        )
        filename = data.filename or f"container_file_{data.file_id}"
        inferred_content_type = file_extension_to_mime_type(filename.rsplit(".", 1)[-1])
        content_type = inferred_content_type or "application/octet-stream"
        upload_file = UploadFile(
            file=io.BytesIO(file_content.content),
            filename=filename,
            headers={"content-type": content_type},
        )

        @db_session_handler
        async def create_file_on_output_text_container_file_citation_added(
            session_: AsyncSession,
        ):
            common_args = {
                "session": session_,
                "authz": self.auth,
                "upload": upload_file,
                "class_id": self.class_id,
                "uploader_id": self.user_id,
                "private": True,
                "user_auth": self.user_auth,
                "anonymous_link_auth": self.anonymous_link_auth,
                "anonymous_user_auth": self.anonymous_user_auth,
                "anonymous_session_id": self.anonymous_session_id,
                "anonymous_link_id": self.anonymous_link_id,
            }
            if inferred_content_type and (
                _is_vision_supported(inferred_content_type)
                or _is_ci_supported(inferred_content_type)
            ):
                file = await handle_create_file(
                    **common_args,
                    oai_client=self.openai_cli,
                    purpose="vision"
                    if _is_vision_supported(inferred_content_type)
                    else "assistants",
                )
            else:
                file = await handle_create_generated_file(
                    **common_args,
                    source_file_id=data.file_id,
                )
            await session_.commit()
            return file

        file = await create_file_on_output_text_container_file_citation_added()
        if not file:
            logger.error(f"Failed to create file from citation. Data: {data}")
            return

        @db_session_handler
        async def add_code_interpreter_files_on_output_text_container_file_citation_added(
            session: AsyncSession,
        ):
            if file.code_interpreter_file_id:
                await models.Thread.add_code_interpreter_files(
                    session=session,
                    thread_id=self.thread_id,
                    file_ids=[file.code_interpreter_file_id],
                    class_id=self.class_id,
                )
                await session.commit()

        if file.code_interpreter_file_id:
            await add_code_interpreter_files_on_output_text_container_file_citation_added()

        @db_session_handler
        async def add_image_files_on_output_text_container_file_citation_added(
            session: AsyncSession,
        ):
            if file.vision_file_id:
                await models.Thread.add_image_files(
                    session=session,
                    thread_id=self.thread_id,
                    file_ids=[file.vision_file_id],
                    class_id=self.class_id,
                )
                await session.commit()

        if file.vision_file_id:
            await add_image_files_on_output_text_container_file_citation_added()

        if not self.message_part_id:
            logger.exception(
                f"Received file citation annotation without a cached message part. Data: {data}"
            )
            return

        annotation_data = {
            "type": AnnotationType.CONTAINER_FILE_CITATION,
            "file_id": data.file_id,
            "file_object_id": file.id if not file.vision_file_id else None,
            "vision_file_id": file.vision_file_id,
            "vision_file_object_id": file.id if file.vision_file_id else None,
            "filename": file.name,
            "container_id": data.container_id,
            "start_index": data.start_index,
            "end_index": data.end_index,
            "annotation_index": annotation_index,
            "message_part_id": self.message_part_id,
        }

        @db_session_handler
        async def add_cached_message_part_on_output_text_container_file_citation_added(
            session_: AsyncSession,
        ):
            await models.Annotation.create(session=session_, data=annotation_data)
            await session_.commit()

        await add_cached_message_part_on_output_text_container_file_citation_added()

        if file.vision_file_id:
            self.enqueue(
                {
                    "type": "message_delta",
                    "delta": {
                        "content": [
                            {
                                "type": "image_file",
                                "image_file": {
                                    "file_id": str(file.vision_file_id),
                                },
                            },
                        ],
                        "role": None,
                    },
                }
            )
        else:
            self.enqueue(
                {
                    "type": "message_delta",
                    "delta": {
                        "content": [
                            {
                                "index": 0,
                                "type": "text",
                                "text": {
                                    "value": "",
                                    "annotations": [
                                        {
                                            "type": "file_path",
                                            "end_index": data.end_index,
                                            "start_index": data.start_index,
                                            "file_path": {"file_id": str(file.id)},
                                            "text": "",
                                        }
                                    ],
                                },
                            },
                        ],
                        "role": None,
                    },
                }
            )

    async def on_output_text_file_citation_added(
        self,
        data: AnnotationFileCitationEvent,
        annotation_index: int | None = None,
    ):
        if not self.message_part_id:
            logger.exception(
                f"Received file citation annotation without a cached message part. Data: {data}"
            )
            return

        annotation_data = {
            "message_part_id": self.message_part_id,
            "type": AnnotationType.FILE_CITATION,
            "file_id": data.file_id,
            "filename": data.filename,
            "index": data.index,
            "annotation_index": annotation_index,
        }

        @db_session_handler
        async def add_cached_message_part_on_output_text_file_citation_added(
            session_: AsyncSession,
        ):
            await models.Annotation.create(session=session_, data=annotation_data)
            await session_.commit()

        await add_cached_message_part_on_output_text_file_citation_added()

        _file_record = self.file_search_results.get(data.file_id)
        if _file_record:
            if data.file_id not in self.file_ids_file_citation_annotation:
                self.file_ids_file_citation_annotation.add(data.file_id)
                if not self.show_file_search_document_names:
                    return
                self.enqueue(
                    {
                        "type": "message_delta",
                        "delta": {
                            "content": [
                                {
                                    "index": 0,
                                    "type": "text",
                                    "text": {
                                        "value": "",
                                        "annotations": [
                                            {
                                                "type": "file_citation",
                                                "end_index": 0,
                                                "start_index": 0,
                                                "file_citation": {
                                                    "file_id": data.file_id,
                                                    "file_name": data.filename,
                                                    "quote": _file_record.text
                                                    if self.show_file_search_result_quotes
                                                    else "",
                                                },
                                                "text": "responses_v3",
                                            }
                                        ],
                                    },
                                },
                            ],
                            "role": None,
                        },
                    }
                )

    async def on_output_text_url_citation_added(
        self,
        data: AnnotationURLCitationEvent,
        annotation_index: int | None = None,
    ):
        if not self.message_part_id:
            logger.exception(
                f"Received URL citation annotation without a cached message part. Data: {data}"
            )
            return

        annotation_data = {
            "message_part_id": self.message_part_id,
            "type": AnnotationType.URL_CITATION,
            "end_index": data.end_index,
            "start_index": data.start_index,
            "title": data.title,
            "url": data.url,
            "annotation_index": annotation_index,
        }

        @db_session_handler
        async def add_cached_message_part_on_output_text_url_citation_added(
            session_: AsyncSession,
        ):
            await models.Annotation.create(session=session_, data=annotation_data)
            await session_.commit()

        await add_cached_message_part_on_output_text_url_citation_added()

        self.enqueue(
            {
                "type": "message_delta",
                "delta": {
                    "content": [
                        {
                            "index": 0,
                            "type": "text",
                            "text": {
                                "value": "",
                                "annotations": [
                                    {
                                        "type": "url_citation",
                                        "end_index": data.end_index,
                                        "start_index": data.start_index,
                                        "url": data.url,
                                        "title": data.title,
                                    }
                                ],
                            },
                        },
                    ],
                    "role": None,
                },
            }
        )

    async def on_output_text_part_done(self, data: ResponseOutputText):
        if not self.message_part_id:
            logger.exception(
                f"Received text part done event without a cached message part. Data: {data}"
            )
            return

        if not self.message_id:
            logger.exception(
                f"Received text part done event without a cached message. Data: {data}"
            )
            return

        display_delta = (
            self._display_transformer.flush() if self._display_transformer else ""
        )
        self.enqueue_message_text_delta(display_delta)
        self.enqueue_followup_suggestions()
        self.message_part_id = None

    async def on_output_message_done(self, data: ResponseOutputMessage):
        if not self.run_id:
            logger.exception(
                f"Received output message done event without a cached run. Data: {data}"
            )
            return
        if not self.message_id:
            logger.exception(
                f"Received output message done event without a cached message. Data: {data}"
            )
            return

        if self.message_part_id:
            logger.exception(
                f"Output message done event received with a cached message part. Data: {data}"
            )
            self.message_part_id = None

        raw_phase = get_response_message_phase_value(getattr(data, "phase", None))
        self._record_output_message_phase(raw_phase)

        completed_time = utcnow()

        @db_session_handler
        async def add_cached_message_add_cached_message(session_: AsyncSession):
            if not self.message_id:
                return
            await models.Message.mark_status(
                session_,
                self.message_id,
                MessageStatus(data.status),
                completed=completed_time,
                phase=raw_phase,
            )
            await session_.commit()

        await add_cached_message_add_cached_message()
        self.message_id = None

    async def _finalize_active_message(
        self, status: MessageStatus = MessageStatus.COMPLETED
    ) -> None:
        if not self.message_id:
            self.message_part_id = None
            return

        completed_time = utcnow()

        @db_session_handler
        async def finalize_message(session_: AsyncSession):
            if not self.message_id:
                return
            await models.Message.mark_status(
                session_,
                self.message_id,
                status,
                completed=completed_time,
            )
            await session_.commit()

        await finalize_message()
        self.message_id = None
        self.message_part_id = None

    async def stop_after_additional_output_message(self) -> None:
        if self.force_stopped:
            return
        self.force_stopped = True
        self.force_stop_incomplete_reason = "multi_message_truncate"
        logger.info(
            "RESPONSES_MULTI_MESSAGE_TRUNCATE: Stopping response due to multiple output messages."
        )
        await self._finalize_active_message()
        await self.on_response_completed(None)

    async def on_code_interpreter_tool_call_created(
        self, data: ResponseCodeInterpreterToolCall
    ):
        if not self.run_id:
            logger.exception(
                f"Received code interpreter tool call created event without a cached run. Data: {data}"
            )
            return

        self.prev_output_index += 1
        self._record_non_message_output_item("code_interpreter_call")

        tool_call_data = {
            "run_id": self.run_id,
            "tool_call_id": data.id,
            "type": ToolCallType.CODE_INTERPRETER,
            "status": ToolCallStatus(data.status),
            "thread_id": self.thread_id,
            "output_index": self.prev_output_index,
            "container_id": data.container_id,
            "code": data.code,
            "created": utcnow(),
        }

        @db_session_handler
        async def add_cached_tool_call_on_code_interpreter_tool_call_created(
            session_: AsyncSession,
        ):
            tool_call = await models.ToolCall.create(session_, tool_call_data)
            await session_.commit()
            return tool_call

        tool_call = await add_cached_tool_call_on_code_interpreter_tool_call_created()
        tool_call_cache = BufferedStreamHandlerToolCallState(
            tool_call_id=tool_call.id,
            output_index=self.prev_output_index,
        )
        self.tool_calls[tool_call.tool_call_id] = tool_call_cache

        self.enqueue(
            {
                "type": "tool_call_created",
                "tool_call": {
                    "id": str(data.id),
                    "index": tool_call_cache.output_index,
                    "output_index": tool_call_cache.output_index,
                    "type": "code_interpreter",
                    "code_interpreter": {
                        "input": (data.code or "")
                        if self.show_code_interpreter_code
                        else "",
                        "outputs": None,
                    },
                    "status": data.status,
                    "run_id": str(self.run_id),
                },
            }
        )

    async def on_code_interpreter_tool_call_in_progress(
        self, data: ResponseCodeInterpreterCallInProgressEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received code interpreter tool call in progress without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def add_cached_tool_call_on_code_interpreter_tool_call_in_progress(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_status(
                session_, tool_call.tool_call_id, ToolCallStatus.IN_PROGRESS
            )
            await session_.commit()

        await add_cached_tool_call_on_code_interpreter_tool_call_in_progress()

    async def on_code_interpreter_tool_call_code_delta(
        self, data: ResponseCodeInterpreterCallCodeDeltaEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received code interpreter tool call code delta without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def add_cached_tool_call_on_code_interpreter_tool_call_in_progress(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.add_code_delta(
                session_, tool_call.tool_call_id, data.delta
            )
            await session_.commit()

        await add_cached_tool_call_on_code_interpreter_tool_call_in_progress()

        if self.show_code_interpreter_code:
            self.enqueue(
                {
                    "type": "tool_call_delta",
                    "delta": {
                        "index": data.output_index,
                        "type": "code_interpreter",
                        "id": data.item_id,
                        "code_interpreter": {"input": data.delta, "outputs": None},
                    },
                }
            )

    async def on_code_interpreter_tool_call_interpreting(
        self, data: ResponseCodeInterpreterCallInterpretingEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received code interpreter tool call interpreting without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def add_cached_tool_call_on_code_interpreter_tool_call_interpreting(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_status(
                session_, tool_call.tool_call_id, ToolCallStatus.INTERPRETING
            )
            await session_.commit()

        await add_cached_tool_call_on_code_interpreter_tool_call_interpreting()

    async def on_code_interpreter_tool_call_completed(
        self, data: ResponseCodeInterpreterCallCompletedEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received code interpreter tool call completed without a current tool call. Data: {data}"
            )
            return

        completed_at = utcnow()

        @db_session_handler
        async def add_cached_tool_call_on_code_interpreter_tool_call_completed(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_status(
                session_,
                tool_call.tool_call_id,
                ToolCallStatus.COMPLETED,
                completed=completed_at,
            )
            await session_.commit()

        await add_cached_tool_call_on_code_interpreter_tool_call_completed()

    async def on_code_interpreter_tool_call_done(
        self, data: ResponseCodeInterpreterToolCall
    ):
        if not self.run_id:
            logger.exception(
                f"Received code interpreter tool call done without a cached run. Data: {data}"
            )
            return
        tool_call = self.tool_calls.get(data.id)
        if not tool_call:
            logger.exception(
                f"Received code interpreter tool call done without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def add_code_interpreter_call_output(session_: AsyncSession, data: dict):
            await models.CodeInterpreterCallOutput.create(session_, data)
            await session_.commit()

        if data.outputs:
            for output in data.outputs:
                match output.type:
                    case "image":
                        if not output.url:
                            logger.warning(
                                f"Received image output without a URL. Data: {output}"
                            )
                            return
                        image_data = {
                            "tool_call_id": tool_call.tool_call_id,
                            "output_type": CodeInterpreterOutputType.IMAGE,
                            "url": output.url,
                            "created": utcnow(),
                        }
                        await add_code_interpreter_call_output(image_data)
                        self.enqueue(
                            {
                                "type": "tool_call_delta",
                                "delta": {
                                    "index": tool_call.output_index,
                                    "type": "code_interpreter",
                                    "id": data.id,
                                    "code_interpreter": {
                                        "input": None,
                                        "outputs": [
                                            {
                                                "type": "code_output_image_url",
                                                "url": output.url
                                                if self.show_code_interpreter_output
                                                else "",
                                            }
                                        ],
                                    },
                                },
                            }
                        )
                    case "logs":
                        logs_data = {
                            "tool_call_id": tool_call.tool_call_id,
                            "output_type": CodeInterpreterOutputType.LOGS,
                            "created": utcnow(),
                            "logs": output.logs,
                        }
                        await add_code_interpreter_call_output(logs_data)

                        self.enqueue(
                            {
                                "type": "tool_call_delta",
                                "delta": {
                                    "index": tool_call.output_index,
                                    "type": "code_interpreter",
                                    "id": data.id,
                                    "code_interpreter": {
                                        "input": None,
                                        "outputs": [
                                            {
                                                "type": "code_output_logs",
                                                "logs": output.logs
                                                if self.show_code_interpreter_output
                                                else "",
                                            }
                                        ],
                                    },
                                },
                            }
                        )

        @db_session_handler
        async def add_cached_tool_call_on_code_interpreter_tool_call_done(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_status(
                session_,
                tool_call.tool_call_id,
                ToolCallStatus(data.status),
            )
            await session_.commit()

        await add_cached_tool_call_on_code_interpreter_tool_call_done()
        self.tool_calls.pop(data.id, None)

    def get_action_payload(
        self,
        action: ActionSearch | ActionFind | ActionOpenPage | None,
    ):
        if not action:
            return None

        match action.type:
            case "search":
                return {
                    "type": WebSearchActionType.SEARCH.value,
                    "query": action.query,
                    "sources": [{"url": source.url} for source in action.sources or []]
                    if self.show_web_search_sources
                    else [],
                }
            case "find_in_page":
                return {
                    "type": WebSearchActionType.FIND.value,
                    "pattern": action.pattern,
                    "url": action.url,
                }
            case "open_page":
                return {
                    "type": WebSearchActionType.OPEN_PAGE.value,
                    "url": action.url,
                }
            case _:
                return None
        return None

    async def on_mcp_tool_call_created(self, data: McpCall):
        if not self.run_id:
            logger.exception(
                f"Received MCP tool call created event without a cached run. Data: {data}"
            )
            return

        self.prev_output_index += 1
        self._record_non_message_output_item("mcp_call")

        mcp_server_tool = self.mcp_server_tools_by_server_label.get(data.server_label)
        if not mcp_server_tool:
            logger.exception(
                f"Received MCP tool call created for unknown MCP server label: {data.server_label}. Data: {data}"
            )
            return

        tool_call_data = {
            "run_id": self.run_id,
            "tool_call_id": data.id,
            "type": ToolCallType.MCP_SERVER,
            "status": ToolCallStatus(data.status),
            "thread_id": self.thread_id,
            "output_index": self.prev_output_index,
            "mcp_server_tool_id": mcp_server_tool.id,
            "mcp_server_label": data.server_label,
            "mcp_tool_name": data.name,
            "mcp_arguments": data.arguments,
            "mcp_output": data.output,
            "created": utcnow(),
        }

        @db_session_handler
        async def add_cached_tool_call_on_mcp_tool_call_created(
            session_: AsyncSession,
        ):
            tool_call = await models.ToolCall.create(session_, tool_call_data)
            await session_.commit()
            return tool_call

        tool_call = await add_cached_tool_call_on_mcp_tool_call_created()
        tool_call_cache = BufferedStreamHandlerToolCallState(
            tool_call_id=tool_call.id,
            output_index=self.prev_output_index,
        )
        self.tool_calls[tool_call.tool_call_id] = tool_call_cache

        self.enqueue(
            {
                "type": "tool_call_created",
                "tool_call": {
                    "id": str(data.id),
                    "index": tool_call_cache.output_index,
                    "output_index": tool_call_cache.output_index,
                    "type": "mcp_call",
                    "server_label": data.server_label,
                    "server_name": mcp_server_tool.display_name,
                    "name": data.name,
                    "arguments": data.arguments
                    if self.show_mcp_server_call_details
                    else None,
                    "output": data.output
                    if self.show_mcp_server_call_details
                    else None,
                    "error": data.error if self.show_mcp_server_call_details else None,
                    "status": data.status,
                    "run_id": str(self.run_id),
                },
            }
        )

    async def on_mcp_tool_call_in_progress(self, data: ResponseMcpCallInProgressEvent):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received MCP call in progress without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def add_cached_tool_call_on_mcp_tool_call_in_progress(
            session_: AsyncSession,
        ):
            if not tool_call:
                return

            await models.ToolCall.update_status(
                session_, tool_call.tool_call_id, ToolCallStatus.IN_PROGRESS
            )
            await session_.commit()

        await add_cached_tool_call_on_mcp_tool_call_in_progress()

    async def on_mcp_tool_call_arguments_delta(
        self, data: ResponseMcpCallArgumentsDeltaEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received MCP tool call arguments delta without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def add_cached_tool_call_on_mcp_tool_call_arguments_delta(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.add_mcp_arguments_delta(
                session_, tool_call.tool_call_id, data.delta
            )
            await session_.commit()

        await add_cached_tool_call_on_mcp_tool_call_arguments_delta()

        if not self.show_mcp_server_call_details:
            return
        self.enqueue(
            {
                "type": "tool_call_delta",
                "delta": {
                    "index": data.output_index,
                    "output_index": data.output_index,
                    "type": "mcp_call",
                    "id": data.item_id,
                    "arguments_delta": data.delta,
                },
            }
        )

    async def on_mcp_tool_call_completed(self, data: ResponseMcpCallCompletedEvent):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received MCP call completed without a current tool call. Data: {data}"
            )
            return

        completed_at = utcnow()

        @db_session_handler
        async def add_cached_tool_call_on_mcp_tool_call_completed(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_status(
                session_,
                tool_call.tool_call_id,
                ToolCallStatus.COMPLETED,
                completed=completed_at,
            )
            await session_.commit()

        await add_cached_tool_call_on_mcp_tool_call_completed()

    async def on_mcp_tool_call_failed(self, data: ResponseMcpCallFailedEvent):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received MCP call failed without a current tool call. Data: {data}"
            )
            return

        completed_at = utcnow()

        @db_session_handler
        async def add_cached_tool_call_on_mcp_tool_call_failed(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_status(
                session_,
                tool_call.tool_call_id,
                ToolCallStatus.FAILED,
                completed=completed_at,
            )
            await session_.commit()

        await add_cached_tool_call_on_mcp_tool_call_failed()

    async def on_mcp_tool_call_done(self, data: McpCall):
        if not self.run_id:
            logger.exception(
                f"Received MCP call done without a cached run. Data: {data}"
            )
            return

        tool_call = self.tool_calls.get(data.id)
        if not tool_call:
            logger.exception(
                f"Received MCP call done without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def add_cached_tool_call_on_mcp_call_done(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_mcp_call(
                session_,
                tool_call.tool_call_id,
                status=ToolCallStatus(data.status),
                error=json.dumps(data.error) if data.error else None,
                mcp_tool_name=data.name,
                mcp_arguments=data.arguments,
                mcp_output=data.output,
            )
            await session_.commit()

        await add_cached_tool_call_on_mcp_call_done()

        self.enqueue(
            {
                "type": "tool_call_delta",
                "delta": {
                    "type": "mcp_call",
                    "id": data.id,
                    "index": tool_call.output_index,
                    "output_index": tool_call.output_index,
                    "run_id": str(self.run_id),
                    "server_label": data.server_label,
                    "name": data.name,
                    "arguments": data.arguments
                    if self.show_mcp_server_call_details
                    else None,
                    "output": data.output
                    if self.show_mcp_server_call_details
                    else None,
                    "error": data.error if self.show_mcp_server_call_details else None,
                    "status": data.status,
                },
            }
        )
        self.tool_calls.pop(data.id, None)

    async def on_mcp_list_tools_call_created(self, data: McpListTools):
        if not self.run_id:
            logger.exception(
                f"Received MCP list tools call created event without a cached run. Data: {data}"
            )
            return

        self.prev_output_index += 1
        self._record_non_message_output_item("mcp_list_tools")

        mcp_server_tool = self.mcp_server_tools_by_server_label.get(data.server_label)
        if not mcp_server_tool:
            logger.exception(
                f"Received MCP list tools call created for unknown MCP server label: {data.server_label}. Data: {data}"
            )
            return

        tool_call_data = {
            "run_id": self.run_id,
            "tool_call_id": data.id,
            "type": ToolCallType.MCP_LIST_TOOLS,
            "status": ToolCallStatus.IN_PROGRESS,
            "thread_id": self.thread_id,
            "output_index": self.prev_output_index,
            "mcp_server_tool_id": mcp_server_tool.id,
            "mcp_server_label": data.server_label,
            "created": utcnow(),
        }

        @db_session_handler
        async def add_cached_tool_call_on_mcp_list_tools_call_created(
            session_: AsyncSession,
        ):
            tool_call = await models.ToolCall.create(session_, tool_call_data)
            await session_.commit()
            return tool_call

        tool_call = await add_cached_tool_call_on_mcp_list_tools_call_created()
        tool_call_cache = BufferedStreamHandlerToolCallState(
            tool_call_id=tool_call.id, output_index=self.prev_output_index
        )
        self.tool_calls[tool_call.tool_call_id] = tool_call_cache

        tools = [tool.model_dump() for tool in (data.tools or [])]

        self.enqueue(
            {
                "type": "tool_call_created",
                "tool_call": {
                    "id": str(data.id),
                    "index": tool_call_cache.output_index,
                    "output_index": tool_call_cache.output_index,
                    "type": "mcp_list_tools",
                    "server_label": data.server_label,
                    "server_name": mcp_server_tool.display_name,
                    "tools": tools if self.show_mcp_server_call_details else None,
                    "error": data.error if self.show_mcp_server_call_details else None,
                    "status": ToolCallStatus.IN_PROGRESS.value,
                    "run_id": str(self.run_id),
                },
            }
        )

    async def on_mcp_list_tools_call_in_progress(
        self, data: ResponseMcpListToolsInProgressEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received MCP list tools call in progress without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def add_cached_tool_call_on_mcp_list_tools_call_in_progress(
            session_: AsyncSession,
        ):
            if not tool_call:
                return

            await models.ToolCall.update_status(
                session_, tool_call.tool_call_id, ToolCallStatus.IN_PROGRESS
            )
            await session_.commit()

        await add_cached_tool_call_on_mcp_list_tools_call_in_progress()

    async def on_mcp_list_tools_call_completed(
        self, data: ResponseMcpListToolsCompletedEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received MCP list tools call completed without a current tool call. Data: {data}"
            )
            return

        completed_at = utcnow()

        @db_session_handler
        async def add_cached_tool_call_on_mcp_list_tools_call_completed(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_status(
                session_,
                tool_call.tool_call_id,
                ToolCallStatus.COMPLETED,
                completed=completed_at,
            )
            await session_.commit()

        await add_cached_tool_call_on_mcp_list_tools_call_completed()

        self.enqueue(
            {
                "type": "tool_call_delta",
                "delta": {
                    "type": "mcp_list_tools",
                    "id": data.item_id,
                    "index": tool_call.output_index,
                    "output_index": tool_call.output_index,
                    "run_id": str(self.run_id),
                    "status": ToolCallStatus.COMPLETED.value,
                },
            }
        )

    async def on_mcp_list_tools_call_failed(
        self, data: ResponseMcpListToolsFailedEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received MCP list tools call failed without a current tool call. Data: {data}"
            )
            return

        completed_at = utcnow()

        @db_session_handler
        async def add_cached_tool_call_on_mcp_list_tools_call_failed(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_status(
                session_,
                tool_call.tool_call_id,
                ToolCallStatus.FAILED,
                completed=completed_at,
            )
            await session_.commit()

        await add_cached_tool_call_on_mcp_list_tools_call_failed()

    async def on_mcp_list_tools_call_done(self, data: McpListTools):
        if not self.run_id:
            logger.exception(
                f"Received MCP list tools call done without a cached run. Data: {data}"
            )
            return

        tool_call = self.tool_calls.get(data.id)
        if not tool_call:
            logger.exception(
                f"Received MCP list tools call done without a current tool call. Data: {data}"
            )
            return

        mcp_server_tool = self.mcp_server_tools_by_server_label.get(data.server_label)
        if not mcp_server_tool:
            logger.exception(
                f"Received MCP list tools call created for unknown MCP server label: {data.server_label}. Data: {data}"
            )
            return

        @db_session_handler
        async def add_mcp_list_tools_tool_on_mcp_list_tools_call_done(
            session_: AsyncSession, data: dict
        ):
            await models.MCPListToolsTool.create(session_, data)
            await session_.commit()

        for tool in data.tools:
            list_tools_tool_data = {
                "mcp_server_tool_id": mcp_server_tool.id,
                "name": tool.name,
                "description": tool.description,
                "input_schema": json.dumps(tool.input_schema),
                "annotations": json.dumps(tool.annotations),
                "tool_call_id": tool_call.tool_call_id,
                "created": utcnow(),
            }
            await add_mcp_list_tools_tool_on_mcp_list_tools_call_done(
                list_tools_tool_data
            )

        @db_session_handler
        async def add_cached_tool_call_on_mcp_list_tools_call_done(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_mcp_call(
                session_,
                tool_call.tool_call_id,
                error=json.dumps(data.error) if data.error else None,
            )
            await session_.commit()

        await add_cached_tool_call_on_mcp_list_tools_call_done()

        tools = [tool.model_dump() for tool in (data.tools or [])]

        self.enqueue(
            {
                "type": "tool_call_delta",
                "delta": {
                    "type": "mcp_list_tools",
                    "id": data.id,
                    "index": tool_call.output_index,
                    "output_index": tool_call.output_index,
                    "run_id": str(self.run_id),
                    "server_label": data.server_label,
                    "server_name": mcp_server_tool.display_name
                    if mcp_server_tool
                    else None,
                    "tools": tools if self.show_mcp_server_call_details else None,
                    "error": data.error if self.show_mcp_server_call_details else None,
                    "status": ToolCallStatus.COMPLETED.value
                    if data.error is None
                    else ToolCallStatus.FAILED.value,
                },
            }
        )
        self.tool_calls.pop(data.id, None)

    async def on_web_search_call_created(self, data: ResponseFunctionWebSearch):
        if not self.run_id:
            logger.exception(
                f"Received web search call created event without a cached run. Data: {data}"
            )
            return

        self.prev_output_index += 1
        self._record_non_message_output_item("web_search_call")

        tool_call_data = {
            "run_id": self.run_id,
            "tool_call_id": data.id,
            "type": ToolCallType.WEB_SEARCH,
            "status": ToolCallStatus(data.status),
            "thread_id": self.thread_id,
            "output_index": self.prev_output_index,
            "created": utcnow(),
        }

        @db_session_handler
        async def add_cached_tool_call_on_web_search_call_created(
            session_: AsyncSession,
        ):
            tool_call = await models.ToolCall.create(session_, tool_call_data)
            await session_.commit()
            return tool_call

        tool_call = await add_cached_tool_call_on_web_search_call_created()
        tool_call_cache = BufferedStreamHandlerToolCallState(
            tool_call_id=tool_call.id, output_index=self.prev_output_index
        )
        self.tool_calls[tool_call.tool_call_id] = tool_call_cache

        self.enqueue(
            {
                "type": "tool_call_created",
                "tool_call": {
                    "id": str(data.id),
                    "index": tool_call_cache.output_index,
                    "output_index": tool_call_cache.output_index,
                    "type": "web_search",
                    "web_search": {
                        "action": self.get_action_payload(data.action)
                        if self.show_web_search_actions
                        else None,
                    },
                    "run_id": str(self.run_id),
                },
            }
        )

    async def on_web_search_call_in_progress(
        self, data: ResponseWebSearchCallInProgressEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received web search call in progress without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def add_cached_tool_call_on_web_search_call_in_progress(
            session_: AsyncSession,
        ):
            if not tool_call:
                return

            await models.ToolCall.update_status(
                session_, tool_call.tool_call_id, ToolCallStatus.IN_PROGRESS
            )
            await session_.commit()

        await add_cached_tool_call_on_web_search_call_in_progress()

    async def on_web_search_call_searching(
        self, data: ResponseWebSearchCallSearchingEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received web search call searching without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def add_cached_tool_call_on_web_search_call_searching(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_status(
                session_, tool_call.tool_call_id, ToolCallStatus.SEARCHING
            )
            await session_.commit()

        await add_cached_tool_call_on_web_search_call_searching()

    async def on_web_search_call_completed(
        self, data: ResponseWebSearchCallCompletedEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received web search call completed without a current tool call. Data: {data}"
            )
            return

        completed_at = utcnow()

        @db_session_handler
        async def add_cached_tool_call_on_web_search_call_completed(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_status(
                session_,
                tool_call.tool_call_id,
                ToolCallStatus.COMPLETED,
                completed=completed_at,
            )
            await session_.commit()

        await add_cached_tool_call_on_web_search_call_completed()

    async def on_web_search_call_done(self, data: ResponseFunctionWebSearch):
        if not self.run_id:
            logger.exception(
                f"Received web search call done without a cached run. Data: {data}"
            )
            return
        tool_call = self.tool_calls.get(data.id)
        if not tool_call:
            logger.exception(
                f"Received web search call done without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def add_web_search_call_action_on_web_search_call_done(
            session_: AsyncSession, data: dict
        ):
            result = await models.WebSearchCallAction.create(session_, data)
            await session_.commit()
            return result

        @db_session_handler
        async def add_web_search_call_source_on_web_search_call_done(
            session_: AsyncSession, data: dict
        ):
            await models.WebSearchCallSearchSource.create(session_, data)
            await session_.commit()

        if data.action:
            match data.action.type:
                case "search":
                    search_data = {
                        "tool_call_id": tool_call.tool_call_id,
                        "query": data.action.query,
                        "type": WebSearchActionType.SEARCH,
                        "created": utcnow(),
                    }
                    search_action = (
                        await add_web_search_call_action_on_web_search_call_done(
                            search_data
                        )
                    )

                    for source in data.action.sources or []:
                        source_data = {
                            "web_search_call_action_id": search_action.id,
                            "tool_call_id": tool_call.tool_call_id,
                            "url": source.url if hasattr(source, "url") else None,
                            "created": utcnow(),
                            "name": source.name if hasattr(source, "name") else None,
                        }
                        await add_web_search_call_source_on_web_search_call_done(
                            source_data
                        )

                case "find_in_page":
                    find_data = {
                        "tool_call_id": tool_call.tool_call_id,
                        "pattern": data.action.pattern,
                        "url": data.action.url,
                        "type": WebSearchActionType.FIND,
                        "created": utcnow(),
                    }

                    await add_web_search_call_action_on_web_search_call_done(find_data)

                case "open_page":
                    open_page_data = {
                        "tool_call_id": tool_call.tool_call_id,
                        "url": data.action.url,
                        "type": WebSearchActionType.OPEN_PAGE,
                        "created": utcnow(),
                    }

                    await add_web_search_call_action_on_web_search_call_done(
                        open_page_data
                    )

        @db_session_handler
        async def add_cached_tool_call_on_web_search_call_done(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_status(
                session_,
                tool_call.tool_call_id,
                ToolCallStatus(data.status),
            )
            await session_.commit()

        self.enqueue(
            {
                "type": "tool_call_delta",
                "delta": {
                    "type": "web_search",
                    "id": data.id,
                    "index": tool_call.output_index,
                    "run_id": str(self.run_id),
                    "status": data.status,
                    "action": self.get_action_payload(data.action)
                    if self.show_web_search_actions
                    else None,
                },
            }
        )

        await add_cached_tool_call_on_web_search_call_done()
        self.tool_calls.pop(data.id, None)

    async def on_file_search_call_created(self, data: ResponseFileSearchToolCall):
        if not self.run_id:
            logger.exception(
                f"Received file search call created event without a cached run. Data: {data}"
            )
            return

        self.prev_output_index += 1
        self._record_non_message_output_item("file_search_call")

        tool_call_data = {
            "run_id": self.run_id,
            "tool_call_id": data.id,
            "type": ToolCallType.FILE_SEARCH,
            "status": ToolCallStatus(data.status),
            "thread_id": self.thread_id,
            "output_index": self.prev_output_index,
            "queries": json.dumps(data.queries),
            "created": utcnow(),
        }

        @db_session_handler
        async def add_cached_tool_call_on_file_search_call_created(
            session_: AsyncSession,
        ):
            tool_call = await models.ToolCall.create(session_, tool_call_data)
            await session_.commit()
            return tool_call

        tool_call = await add_cached_tool_call_on_file_search_call_created()
        tool_call_cache = BufferedStreamHandlerToolCallState(
            tool_call_id=tool_call.id, output_index=self.prev_output_index
        )
        self.tool_calls[tool_call.tool_call_id] = tool_call_cache

        self.enqueue(
            {
                "type": "tool_call_created",
                "tool_call": {
                    "id": str(data.id),
                    "index": tool_call_cache.output_index,
                    "output_index": tool_call_cache.output_index,
                    "type": "file_search",
                    "queries": data.queries if self.show_file_search_queries else [],
                    "status": data.status,
                    "run_id": str(self.run_id),
                },
            }
        )

    async def on_file_search_call_in_progress(
        self, data: ResponseFileSearchCallInProgressEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received file search call in progress without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def add_cached_tool_call_on_file_search_call_in_progress(
            session_: AsyncSession,
        ):
            if not tool_call:
                return

            await models.ToolCall.update_status(
                session_, tool_call.tool_call_id, ToolCallStatus.IN_PROGRESS
            )
            await session_.commit()

        await add_cached_tool_call_on_file_search_call_in_progress()

    async def on_file_search_call_searching(
        self, data: ResponseFileSearchCallSearchingEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received file search call searching without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def add_cached_tool_call_on_file_search_call_searching(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_status(
                session_, tool_call.tool_call_id, ToolCallStatus.SEARCHING
            )
            await session_.commit()

        await add_cached_tool_call_on_file_search_call_searching()

    async def on_file_search_call_completed(
        self, data: ResponseFileSearchCallCompletedEvent
    ):
        tool_call = self.tool_calls.get(data.item_id)
        if not tool_call:
            logger.exception(
                f"Received file search call completed without a current tool call. Data: {data}"
            )
            return

        completed_at = utcnow()

        @db_session_handler
        async def add_cached_tool_call_on_file_search_call_completed(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.update_status(
                session_,
                tool_call.tool_call_id,
                ToolCallStatus.COMPLETED,
                completed=completed_at,
            )
            await session_.commit()

        await add_cached_tool_call_on_file_search_call_completed()

    async def on_file_search_call_done(self, data: ResponseFileSearchToolCall):
        if not self.run_id:
            logger.exception(
                f"Received file search call done without a cached run. Data: {data}"
            )
            return
        tool_call = self.tool_calls.get(data.id)
        if not tool_call:
            logger.exception(
                f"Received file search call done without a current tool call. Data: {data}"
            )
            return

        @db_session_handler
        async def get_file_object_id_on_file_search_call_done(
            session_: AsyncSession, file_id: str
        ):
            return await models.File.get_obj_id_by_file_id(session_, file_id)

        @db_session_handler
        async def add_current_tool_call_on_file_search_call_done(
            session_: AsyncSession, data: dict
        ):
            await models.FileSearchCallResult.create(session_, data)
            await session_.commit()

        for result in data.results:
            if result.file_id:
                if self.file_search_results.get(result.file_id):
                    self.file_search_results[result.file_id].text += (
                        "\n\n <hr/> \n\n" + result.text
                    )
                else:
                    self.file_search_results[result.file_id] = (
                        FileSearchToolAnnotationResult(
                            file_id=result.file_id,
                            filename=result.filename,
                            text=result.text,
                        )
                    )

            fs_result_data = {
                "attributes": json.dumps(result.attributes),
                "file_id": result.file_id,
                "file_object_id": await get_file_object_id_on_file_search_call_done(
                    result.file_id
                )
                if result.file_id
                else None,
                "filename": result.filename,
                "score": result.score,
                "text": result.text,
                "created": utcnow(),
                "tool_call_id": tool_call.tool_call_id,
            }

            await add_current_tool_call_on_file_search_call_done(fs_result_data)

        @db_session_handler
        async def update_status_queries_on_file_search_call_done(
            session_: AsyncSession,
        ):
            if not tool_call:
                return
            await models.ToolCall.add_status_queries(
                session_,
                tool_call.tool_call_id,
                ToolCallStatus(data.status),
                json.dumps(data.queries),
            )
            await session_.commit()

        await update_status_queries_on_file_search_call_done()

        self.enqueue(
            {
                "type": "tool_call_delta",
                "delta": {
                    "type": "file_search",
                    "id": data.id,
                    "index": tool_call.output_index,
                    "run_id": str(self.run_id),
                    "queries": data.queries if self.show_file_search_queries else [],
                    "status": data.status,
                },
            }
        )

        self.tool_calls.pop(data.id, None)

    async def on_reasoning_created(self, data: ResponseReasoningItem):
        if not self.run_id:
            logger.exception(
                f"Received reasoning created event without a cached run. Data: {data}"
            )
            return
        if self.reasoning_id:
            logger.exception(
                f"Received reasoning created with an existing reasoning. Data: {data}"
            )
            return

        self.prev_output_index += 1
        self._record_non_message_output_item("reasoning")

        reasoning_data = {
            "run_id": self.run_id,
            "reasoning_id": data.id,
            "output_index": self.prev_output_index,
            "status": ReasoningStatus(data.status or "in_progress"),
            "encrypted_content": data.encrypted_content,
            "thread_id": self.thread_id,
            "created": utcnow(),
        }

        @db_session_handler
        async def add_cached_reasoning_step_on_reasoning_created(
            session_: AsyncSession,
        ):
            reasoning = await models.ReasoningStep.create(session_, reasoning_data)
            await session_.commit()
            return reasoning

        reasoning = await add_cached_reasoning_step_on_reasoning_created()
        self.reasoning_id = reasoning.id
        self.reasoning_external_id = reasoning.reasoning_id

        summary_parts: list[dict] = []

        @db_session_handler
        async def add_reasoning_summary_part_on_reasoning_created(
            session_: AsyncSession, data: dict
        ):
            part = await models.ReasoningSummaryPart.create(session_, data)
            await session_.commit()
            return part

        @db_session_handler
        async def add_reasoning_content_part_on_reasoning_created(
            session_: AsyncSession, data: dict
        ):
            await models.ReasoningContentPart.create(session_, data)
            await session_.commit()

        for summary_part in data.summary or []:
            self.prev_reasoning_summary_part_index += 1

            summary_part_data = {
                "reasoning_step_id": self.reasoning_id,
                "part_index": self.prev_reasoning_summary_part_index,
                "summary_text": summary_part.text,
                "created": utcnow(),
            }
            part_obj = await add_reasoning_summary_part_on_reasoning_created(
                summary_part_data
            )
            if not self.show_reasoning_summaries:
                continue
            summary_parts.append(
                {
                    "reasoning_step_id": self.reasoning_id,
                    "part_index": self.prev_reasoning_summary_part_index,
                    "summary_text": summary_part.text,
                    "summary_part_id": part_obj.id,
                }
            )

        for content_part in data.content or []:
            self.prev_reasoning_content_part_index += 1

            content_part_data = {
                "reasoning_step_id": self.reasoning_id,
                "part_index": self.prev_reasoning_content_part_index,
                "content_text": content_part.text,
                "created": utcnow(),
            }

            await add_reasoning_content_part_on_reasoning_created(content_part_data)

        self.enqueue(
            {
                "type": "reasoning_step_created",
                "reasoning_step": {
                    "id": self.reasoning_id,
                    "index": self.prev_output_index,
                    "output_index": self.prev_output_index,
                    "status": data.status,
                    "run_id": str(self.run_id),
                    "summary": summary_parts,
                },
            }
        )

    async def on_reasoning_summary_part_added(
        self, data: ResponseReasoningSummaryPartAddedEvent
    ):
        if not self.reasoning_id:
            logger.exception(
                f"Received reasoning summary part added event without a current reasoning. Data: {data}"
            )
            return
        if self.reasoning_external_id != data.item_id:
            logger.exception(
                f"Received reasoning summary part added with a different reasoning ID. Data: {data}"
            )
            return

        self.prev_reasoning_summary_part_index += 1

        summary_part_data = {
            "reasoning_step_id": self.reasoning_id,
            "part_index": self.prev_reasoning_summary_part_index,
            "summary_text": data.part.text,
            "created": utcnow(),
        }

        @db_session_handler
        async def add_reasoning_summary_part_on_reasoning_summary_part_added(
            session_: AsyncSession, data: dict
        ):
            result = await models.ReasoningSummaryPart.create(session_, data)
            await session_.commit()
            return result

        summary_part = await add_reasoning_summary_part_on_reasoning_summary_part_added(
            summary_part_data
        )
        self.current_reasoning_summary_index = data.summary_index
        self.current_summary_part_id = summary_part.id
        if not self.show_reasoning_summaries:
            return
        self.enqueue(
            {
                "type": "reasoning_step_summary_part_added",
                "summary_part": {
                    "reasoning_step_id": self.reasoning_id,
                    "part_index": self.prev_reasoning_summary_part_index,
                    "summary_text": data.part.text,
                    "summary_part_id": summary_part.id,
                },
            }
        )

    async def on_reasoning_summary_text_delta(
        self, data: ResponseReasoningSummaryTextDeltaEvent
    ):
        if not self.reasoning_id:
            logger.exception(
                f"Received reasoning summary text delta event without a current reasoning. Data: {data}"
            )
            return
        if self.reasoning_external_id != data.item_id:
            logger.exception(
                f"Received reasoning summary text delta with a different reasoning ID. Data: {data}"
            )
            return
        if data.summary_index != self.current_reasoning_summary_index:
            logger.exception(
                f"Received reasoning summary text delta with a different summary index. Data: {data}"
            )
            return
        if not self.current_summary_part_id:
            logger.exception(
                f"Received reasoning summary text delta without a current summary part ID. Data: {data}"
            )
            return

        @db_session_handler
        async def update_reasoning_summary_part_on_reasoning_summary_text_delta(
            session_: AsyncSession, part_id: int, delta: str
        ):
            await models.ReasoningSummaryPart.add_summary_text_delta(
                session_, part_id, delta
            )
            await session_.commit()

        await update_reasoning_summary_part_on_reasoning_summary_text_delta(
            self.current_summary_part_id, data.delta
        )

        if not self.show_reasoning_summaries:
            return
        self.enqueue(
            {
                "type": "reasoning_summary_text_delta",
                "reasoning_step_id": self.reasoning_id,
                "summary_part_id": self.current_summary_part_id,
                "delta": data.delta,
            }
        )

    async def on_reasoning_summary_part_done(
        self, data: ResponseReasoningSummaryPartDoneEvent
    ):
        if not self.reasoning_id:
            logger.exception(
                f"Received reasoning summary part done event without a current reasoning. Data: {data}"
            )
            return
        if self.reasoning_external_id != data.item_id:
            logger.exception(
                f"Received reasoning summary part done with a different reasoning ID. Data: {data}"
            )
            return
        if data.summary_index != self.current_reasoning_summary_index:
            logger.exception(
                f"Received reasoning summary part done with a different summary index. Data: {data}"
            )
            return
        if not self.current_summary_part_id:
            logger.exception(
                f"Received reasoning summary part done without a current summary part ID. Data: {data}"
            )
            return

        self.current_summary_part_id = None
        self.current_reasoning_summary_index = None

    async def on_reasoning_completed(self, data: ResponseReasoningItem):
        if not self.run_id:
            logger.exception(
                f"Received reasoning completed event without a cached run. Data: {data}"
            )
            return
        if not self.reasoning_id:
            logger.exception(
                f"Received reasoning completed event without a current reasoning. Data: {data}"
            )
            return
        if self.reasoning_external_id != data.id:
            logger.exception(
                f"Received reasoning completed event with a different reasoning ID. Data: {data}"
            )
            return

        @db_session_handler
        async def update_reasoning_step_on_reasoning_completed(
            session_: AsyncSession,
            status: ReasoningStatus,
            encrypted_content: str | None,
        ):
            if not self.reasoning_id:
                return
            await models.ReasoningStep.mark_status(
                session_,
                self.reasoning_id,
                status,
                encrypted_content,
            )
            await session_.commit()

        await update_reasoning_step_on_reasoning_completed(
            status=ReasoningStatus(data.status or "completed"),
            encrypted_content=data.encrypted_content,
        )

        @db_session_handler
        async def get_thought_for_on_reasoning_completed(session_: AsyncSession):
            if not self.reasoning_id:
                return None
            created, updated = await models.ReasoningStep.get_timestamps_by_id(
                session_, self.reasoning_id
            )
            return models.ReasoningStep.format_thought_for(created, updated)

        thought_for = await get_thought_for_on_reasoning_completed()
        self.enqueue(
            {
                "type": "reasoning_step_completed",
                "reasoning_step_id": self.reasoning_id,
                "status": ReasoningStatus(data.status or "completed").value,
                "thought_for": thought_for,
            }
        )
        self.reasoning_id = None
        self.reasoning_external_id = None
        self.prev_reasoning_summary_part_index = -1
        self.prev_reasoning_content_part_index = -1
        self.current_reasoning_summary_index = None
        self.current_summary_part_id = None

    async def cleanup(
        self,
        run_status: RunStatus,
        response_error_code: str | None = None,
        response_error_message: str | None = None,
        response_incomplete_reason: str | None = None,
        response_moderation: dict[str, Any] | None | _UnsetType = _UNSET,
        send_error_message_only_if_active: bool = False,
        restore_to_pending_if_queued: bool = False,
        response_usage: dict[str, Any] | None | _UnsetType = _UNSET,
    ):
        logger.info(f"Starting to clean up run: {self.run_id}")

        has_active_run = False
        if self.run_id:

            @db_session_handler
            async def mark_cached_run_as_pending_on_cleanup(session_: AsyncSession):
                if self.run_id:
                    await models.Run.mark_as_pending(session_, self.run_id)
                    await session_.commit()

            @db_session_handler
            async def mark_cached_run_status_on_cleanup(
                session_: AsyncSession,
                run_status: RunStatus,
                error_code: str | None,
                error_message: str | None,
                incomplete_reason: str | None,
                moderation: dict[str, Any] | None | _UnsetType,
            ):
                if self.run_id:
                    kwargs: dict[str, Any] = {}
                    if moderation is not _UNSET:
                        kwargs["moderation"] = moderation
                    if response_usage is not _UNSET:
                        kwargs["usage"] = response_usage
                    await models.Run.mark_as_status(
                        session_,
                        self.run_id,
                        status=run_status,
                        error_code=error_code,
                        error_message=error_message,
                        incomplete_reason=incomplete_reason,
                        **kwargs,
                    )
                    await session_.commit()

            @db_session_handler
            async def mark_cached_message_as_incomplete_on_cleanup(
                session_: AsyncSession,
            ):
                if self.message_id:
                    await models.Message.mark_as_incomplete(session_, self.message_id)
                    await session_.commit()

            @db_session_handler
            async def mark_cached_tool_calls_as_incomplete_on_cleanup(
                session_: AsyncSession,
            ):
                if self.tool_calls:
                    await models.ToolCall.mark_as_incomplete_batch(
                        session_,
                        [tc.tool_call_id for tc in self.tool_calls.values()],
                        only_if_in_progress=True,
                    )
                    await session_.commit()

            @db_session_handler
            async def mark_cached_reasoning_as_incomplete_on_cleanup(
                session_: AsyncSession,
            ):
                if self.reasoning_id:
                    await models.ReasoningStep.mark_as_incomplete(
                        session_, self.reasoning_id
                    )
                    await session_.commit()

            if self.run_status == RunStatus.QUEUED and restore_to_pending_if_queued:
                await mark_cached_run_as_pending_on_cleanup()
                self.run_id = None
                self.run_status = None
                self.enqueue({"type": "done"})
                return

            has_active_run = True
            if self.message_id:
                await mark_cached_message_as_incomplete_on_cleanup()
                self.message_id = None
            if self.tool_calls:
                await mark_cached_tool_calls_as_incomplete_on_cleanup()
                self.tool_calls = {}
            if self.reasoning_id:
                await mark_cached_reasoning_as_incomplete_on_cleanup()
                self.reasoning_id = None

            logger.info(f"About to save run data while cleaning up run: {self.run_id}")
            await mark_cached_run_status_on_cleanup(
                run_status,
                response_error_code,
                response_error_message,
                response_incomplete_reason,
                response_moderation,
            )
            self.run_id = None
            self.run_status = None

        if response_error_message and (
            not send_error_message_only_if_active or has_active_run
        ):
            self.enqueue(
                {
                    "type": "error",
                    "detail": str(response_error_message),
                }
            )
        if (
            response_incomplete_reason
            and (not send_error_message_only_if_active or has_active_run)
            # We shouldn't alert users when we force stop a response
            # after detecting multiple output messages due to the
            # RESPONSES_MULTI_MESSAGE_FIX
            # See stop_after_additional_output_message() for more details.
            and self.force_stop_incomplete_reason != response_incomplete_reason
        ):
            self.enqueue(
                {
                    "type": "error",
                    "detail": f"Response incomplete: {response_incomplete_reason}",
                }
            )
        self.enqueue({"type": "done"})

    async def on_response_completed(
        self,
        data: Union[
            ResponseCompletedEvent,
            ResponseFailedEvent,
            ResponseIncompleteEvent,
            None,
        ],
    ):
        if not self.run_id:
            logger.exception(
                f"Received response completed event without a cached run. Data: {data}"
            )
            return

        if data is None:
            self.run_status = RunStatus.COMPLETED
            await self.cleanup(
                run_status=RunStatus.COMPLETED,
                response_incomplete_reason=self.force_stop_incomplete_reason,
            )
            self.force_stop_incomplete_reason = None
            return

        if isinstance(data, ResponseCompletedEvent):
            for item in data.response.output:
                if item.type == "mcp_list_tools" and self.tool_calls.get(item.id):
                    await self.on_mcp_list_tools_call_done(item)
                elif item.type == "mcp_call" and self.tool_calls.get(item.id):
                    await self.on_mcp_tool_call_done(item)

        if data.response.error is not None:
            await record_model_error(self.openai_cli, data.response.error)
        cleanup_kwargs: dict[str, Any] = {}
        if (usage := getattr(data.response, "usage", None)) is not None:
            cleanup_kwargs["response_usage"] = _openai_model_to_json(usage)
            if service_tier := getattr(data.response, "service_tier", None):
                cleanup_kwargs["response_usage"]["service_tier"] = service_tier
        if data.response.moderation is not None:
            cleanup_kwargs["response_moderation"] = _openai_model_to_json(
                data.response.moderation
            )

        await self.cleanup(
            run_status=RunStatus(data.response.status),
            response_error_code=data.response.error.code
            if data.response.error
            else None,
            response_error_message=get_ai_error_message(
                data.response.error, data.response.error.message
            )
            if data.response.error
            else None,
            response_incomplete_reason=data.response.incomplete_details.reason
            if data.response.incomplete_details
            else None,
            **cleanup_kwargs,
        )

    async def on_response_error(self, data: ResponseErrorEvent) -> None:
        if not self.run_id:
            logger.exception(
                f"Received response error event without a cached run. Data: {data}"
            )
            return

        @db_session_handler
        async def log_rate_limit_error_on_response_error(session_: AsyncSession):
            await models.Class.log_rate_limit_error(
                session_, class_id=str(self.class_id)
            )
            await session_.commit()

        if data.code == "rate_limit_exceeded":
            await log_rate_limit_error_on_response_error()

        await record_model_error(self.openai_cli, data)
        error_message = get_ai_error_message(data, data.message)
        await self.cleanup(
            run_status=RunStatus.FAILED,
            response_error_code=data.code,
            response_error_message=error_message,
        )

        self.enqueue(
            {
                "type": "error",
                "detail": error_message,
            }
        )

    async def on_response_canceled(self, cancellation_cause: str | None = None) -> None:
        incomplete_reason = "Response stream disconnected before completion."
        if cancellation_cause:
            incomplete_reason = (
                "Response stream disconnected before completion "
                f"({cancellation_cause})."
            )
        await self.cleanup(
            run_status=RunStatus.INCOMPLETE,
            response_incomplete_reason=incomplete_reason,
            send_error_message_only_if_active=False,
        )


async def _dispatch_response_output_text_annotation_added(
    handler: BufferedResponseStreamHandler,
    event: ResponseOutputTextAnnotationAddedEvent,
) -> None:
    annotation = event.annotation
    if annotation is None:
        return

    match annotation.type:
        case "container_file_citation":
            await handler.on_output_text_container_file_citation_added(
                annotation,
                event.annotation_index,
            )
        case "file_citation":
            await handler.on_output_text_file_citation_added(
                annotation,
                event.annotation_index,
            )
        case "url_citation":
            await handler.on_output_text_url_citation_added(
                annotation,
                event.annotation_index,
            )
        case _:
            pass


async def poll_vector_store_files(
    cli: openai.AsyncClient,
    *,
    vector_store_id: str,
    file_ids: list[str],
) -> None:
    async def poll_single_file(file_id: str) -> bool:
        try:
            await cli.vector_stores.files.poll(
                file_id=file_id,
                vector_store_id=vector_store_id,
            )
            return True
        except openai.NotFoundError:
            return False

    poll_results = await asyncio.gather(
        *[poll_single_file(file_id) for file_id in file_ids]
    )
    missing_file_ids = [
        file_id
        for file_id, was_found in zip(file_ids, poll_results, strict=False)
        if not was_found
    ]
    if missing_file_ids:
        logger.warning(
            "Skipping %s missing file(s) during vector store poll for vector store %s: %s",
            len(missing_file_ids),
            vector_store_id,
            sanitize_for_log(", ".join(missing_file_ids)),
        )


def build_openai_safety_identifier(
    response_safety_identifier: str | None,
) -> str | None:
    if not response_safety_identifier:
        return None
    return f"pp:v1:{response_safety_identifier}"


async def run_response(
    cli: openai.AsyncClient,
    *,
    run: models.Run,
    class_id: str,
    interaction_mode: InteractionMode = InteractionMode.CHAT,
    file_names: dict[str, str] = {},
    assistant_vector_store_id: str | None = None,
    thread_vector_store_id: str | None = None,
    attached_file_search_file_ids: list[str] | None = None,
    code_interpreter_file_ids: list[str] | None = None,
    mcp_server_tools_by_server_label: dict[str, models.MCPServerTool] | None = None,
    show_file_search_result_quotes: bool | None = None,
    show_file_search_document_names: bool | None = None,
    show_file_search_queries: bool | None = None,
    show_web_search_sources: bool | None = None,
    show_web_search_actions: bool | None = None,
    show_reasoning_summaries: bool | None = None,
    show_code_interpreter_code: bool | None = None,
    show_code_interpreter_output: bool | None = None,
    show_mcp_server_call_details: bool | None = None,
    user_auth: str | None = None,
    anonymous_link_auth: str | None = None,
    anonymous_user_auth: str | None = None,
    anonymous_session_id: int | None = None,
    anonymous_link_id: int | None = None,
    response_safety_identifier: str | None = None,
    tts_voice_id: str | None = None,
    tts_api_key: str | None = None,
    tts_voice_settings: Mapping[str, Any] | None = None,
    tts_model_id: str = "eleven_flash_v2_5",
    user_assistant_messages_only: bool = False,
    include_developer_messages: bool = False,
    omit_message_ids: bool = False,
    lecture_video_dual_text_mode: bool = False,
    lecture_video_followups_mode: bool = False,
    max_output_tokens: int | None = None,
    min_output_index: int | None = None,
    on_tts_text: Callable[[str], None] | None = None,
    store: bool = True,
    service_tier: Literal["default", "flex", "priority"] | None = None,
):
    is_canceled = False
    await config.authz.driver.init()
    async with config.authz.driver.get_client() as c:
        handler: BufferedResponseStreamHandler | None = None

        try:
            reasoning_settings: Reasoning | openai.NotGiven = openai.NOT_GIVEN
            text_settings: ResponseTextConfigParam | openai.NotGiven = openai.NOT_GIVEN
            include_with = []
            reasoning_effort_map = get_reasoning_effort_map(run.model)

            if run.reasoning_effort is not None:
                if run.reasoning_effort not in reasoning_effort_map:
                    raise ValueError(
                        f"Invalid reasoning effort: {run.reasoning_effort}. Must be one of {list(reasoning_effort_map.keys())}."
                    )
                reasoning_settings = Reasoning(
                    effort=reasoning_effort_map[run.reasoning_effort],
                    summary="auto",
                )
                include_with.append("reasoning.encrypted_content")

            if run.verbosity is not None:
                if run.verbosity not in VERBOSITY_MAP:
                    raise ValueError(
                        f"Invalid verbosity: {run.verbosity}. Must be one of {list(VERBOSITY_MAP.keys())}."
                    )
                text_settings = ResponseTextConfigParam(
                    verbosity=VERBOSITY_MAP[run.verbosity]
                )

            temperature_setting: float | openai.NotGiven = (
                run.temperature
                if run.temperature is not None
                and supports_temperature_for_reasoning(
                    run.model,
                    run.reasoning_effort,
                )
                else openai.NOT_GIVEN
            )
            async with config.db.driver.async_session() as session_:
                input_items = await build_response_input_item_list(
                    session_,
                    thread_id=run.thread_id,
                    uses_reasoning=not isinstance(reasoning_settings, openai.NotGiven),
                    current_run_id=run.id,
                    user_assistant_messages_only=user_assistant_messages_only,
                    include_developer_messages=include_developer_messages,
                    omit_message_ids=omit_message_ids,
                    min_output_index=min_output_index,
                )
                if run.instructions:
                    input_items.insert(
                        0,
                        EasyInputMessageParam(
                            role="developer"
                            if not isinstance(reasoning_settings, openai.NotGiven)
                            else "system",
                            content=run.instructions,
                        ),
                    )
                max_output_index = await models.Thread.get_max_output_sequence(
                    session_, run.thread_id
                )

            tools: list[ToolParam] = []
            if run.tools_available and "web_search" in run.tools_available:
                tools.append(
                    WebSearchToolParam(
                        type="web_search",
                    )
                )
                include_with.append("web_search_call.action.sources")

            if run.tools_available and "mcp_server" in run.tools_available:
                if mcp_server_tools_by_server_label:
                    for (
                        server_label,
                        mcp_tool,
                    ) in mcp_server_tools_by_server_label.items():
                        tools.append(
                            Mcp(
                                server_url=mcp_tool.server_url,
                                server_label=server_label,
                                type="mcp",
                                headers=json.loads(mcp_tool.headers)
                                if mcp_tool.headers
                                else {},
                                authorization=mcp_tool.authorization_token,
                                require_approval="never",
                                server_description=mcp_tool.description
                                or ("MCP server: " + mcp_tool.display_name),
                            )
                        )

            if run.tools_available and "file_search" in run.tools_available:
                vector_store_ids = []
                if assistant_vector_store_id is not None:
                    vector_store_ids.append(assistant_vector_store_id)
                if thread_vector_store_id is not None:
                    vector_store_ids.append(thread_vector_store_id)
                if attached_file_search_file_ids:
                    if not thread_vector_store_id:
                        raise ValueError("Vector store ID is required for file search")
                    await poll_vector_store_files(
                        cli,
                        vector_store_id=thread_vector_store_id,
                        file_ids=attached_file_search_file_ids,
                    )
                if vector_store_ids:
                    tools.append(
                        FileSearchToolParam(
                            type="file_search", vector_store_ids=vector_store_ids
                        )
                    )
                    include_with.append("file_search_call.results")

            if run.tools_available and "code_interpreter" in run.tools_available:
                tools.append(
                    CodeInterpreter(
                        container=CodeInterpreterContainerCodeInterpreterToolAuto(
                            file_ids=code_interpreter_file_ids or [],
                            type="auto",
                            memory_limit="4g",
                        ),
                        type="code_interpreter",
                    )
                )
                include_with.append("code_interpreter_call.outputs")

            safety_identifier = build_openai_safety_identifier(
                response_safety_identifier
            )
            safety_identifier_setting: str | openai.NotGiven = (
                safety_identifier if safety_identifier is not None else openai.NOT_GIVEN
            )

            # Make cleanup safe even when the OpenAI stream fails before TTS setup runs.
            _tts_enabled = bool(tts_voice_id and tts_api_key)
            _tts_client: ElevenLabsStreamingTTS | None = None
            _tts_sanitizer = (
                StreamingMarkdownSanitizer(
                    strip_latex_delimiters=lecture_video_dual_text_mode,
                    strip_urls=True,
                )
                if _tts_enabled
                else None
            )
            _tts_chunker = StreamingTTSChunker() if _tts_enabled else None
            _tts_pua_transformer = (
                PuaStreamTransformer("speech")
                if _tts_enabled
                and (lecture_video_dual_text_mode or lecture_video_followups_mode)
                else None
            )
            _tts_has_unflushed_text = False

            async def _tts_drain_flush_signals() -> None:
                """Forward speech->body flush signals to ElevenLabs.

                Triggered for svg/mermaid blocks so the speech plays
                immediately rather than waiting for the long diagram body
                that will produce no further TTS input.
                """
                nonlocal _tts_has_unflushed_text
                if not _tts_pua_transformer or not _tts_client:
                    return
                pending = _tts_pua_transformer.consume_flush_signals()
                if not pending:
                    return
                if _tts_sanitizer:
                    for sanitized in _tts_sanitizer.drain_ready(text_boundary=True):
                        if not _tts_chunker:
                            continue
                        for tts_chunk in _tts_chunker.add(sanitized):
                            try:
                                await _tts_send_text(tts_chunk)
                            except Exception:
                                logger.warning(
                                    "TTS pre-flush send failed", exc_info=True
                                )
                if _tts_chunker:
                    final_chunk = _tts_chunker.flush()
                    if final_chunk:
                        try:
                            await _tts_send_text(final_chunk)
                        except Exception:
                            logger.warning(
                                "TTS pre-flush chunker drain failed",
                                exc_info=True,
                            )
                for _ in range(pending):
                    if not _tts_has_unflushed_text:
                        break
                    try:
                        await _tts_send_text(" ", flush=True)
                    except Exception:
                        logger.warning("TTS block flush failed", exc_info=True)

            _tts_audio_task: asyncio.Task | None = None
            _tts_audio_done = asyncio.Event()
            _tts_audio_ready = asyncio.Event()
            _tts_audio_chunk_idx = 0
            _tts_connect_task: asyncio.Task[ElevenLabsStreamingTTS] | None = None
            _tts_input_closed = False

            async def _tts_send_text(
                text: str,
                *,
                flush: bool = False,
                try_trigger_generation: bool = False,
            ) -> None:
                nonlocal _tts_has_unflushed_text
                assert _tts_client is not None
                await _tts_client.send_text(
                    text,
                    flush=flush,
                    try_trigger_generation=try_trigger_generation,
                )
                if on_tts_text is not None:
                    on_tts_text(text)
                if flush:
                    _tts_has_unflushed_text = False
                elif text:
                    _tts_has_unflushed_text = True

            async def _tts_cleanup() -> None:
                nonlocal _tts_client, _tts_audio_task, _tts_connect_task
                if _tts_connect_task:
                    connect_task = _tts_connect_task
                    _tts_connect_task = None
                    if not connect_task.done():
                        connect_task.cancel()
                    try:
                        connected_client = await connect_task
                    except asyncio.CancelledError:
                        # Expected after explicitly canceling the connect task.
                        pass
                    except Exception:
                        logger.warning("TTS connect cleanup failed", exc_info=True)
                    else:
                        if _tts_client is None:
                            _tts_client = connected_client
                        elif connected_client is not _tts_client:
                            try:
                                await connected_client.cleanup()
                            except Exception:
                                logger.warning(
                                    "TTS orphaned connect cleanup failed",
                                    exc_info=True,
                                )
                if _tts_audio_task and not _tts_audio_task.done():
                    _tts_audio_task.cancel()
                    try:
                        await _tts_audio_task
                    except asyncio.CancelledError:
                        # Expected after explicitly canceling the receiver task.
                        pass
                    except Exception:
                        logger.warning(
                            "TTS audio receiver cleanup failed", exc_info=True
                        )
                _tts_audio_task = None
                if _tts_client:
                    try:
                        await _tts_client.cleanup()
                    except Exception:
                        logger.warning("TTS client cleanup failed", exc_info=True)
                    finally:
                        _tts_client = None

            try:

                async def _tts_connect() -> ElevenLabsStreamingTTS:
                    assert tts_api_key is not None
                    assert tts_voice_id is not None
                    tts_client: ElevenLabsStreamingTTS | None = None
                    try:
                        tts_client = ElevenLabsStreamingTTS(
                            tts_api_key,
                            tts_voice_id,
                            model_id=tts_model_id,
                            voice_settings=tts_voice_settings,
                        )
                        await tts_client.connect()
                        return tts_client
                    except asyncio.CancelledError:
                        if tts_client is not None:
                            try:
                                await tts_client.cleanup()
                            except Exception:
                                logger.warning(
                                    "TTS connect cancellation cleanup failed",
                                    exc_info=True,
                                )
                        raise

                if _tts_enabled:
                    _tts_connect_task = asyncio.create_task(_tts_connect())

                stream: AsyncStream[ResponseStreamEvent] = await cli.responses.create(
                    include=include_with,
                    input=input_items,
                    max_output_tokens=(
                        openai.omit if max_output_tokens is None else max_output_tokens
                    ),
                    model=run.model,
                    service_tier=(
                        openai.omit
                        if isinstance(cli, openai.AsyncAzureOpenAI)
                        else service_tier
                        or (
                            "priority"
                            if interaction_mode
                            in {
                                InteractionMode.LECTURE_VIDEO,
                                InteractionMode.LECTURE_SLIDES,
                            }
                            else "default"
                        )
                    ),
                    moderation={"model": "omni-moderation-latest"},
                    parallel_tool_calls=True,
                    reasoning=reasoning_settings,
                    safety_identifier=safety_identifier_setting,
                    tools=tools,
                    store=store,
                    stream=True,
                    temperature=temperature_setting,
                    truncation="auto",
                    text=text_settings,
                )
                handler = BufferedResponseStreamHandler(
                    session=session_,
                    auth=c,
                    cli=cli,
                    run_id=run.id,
                    run_status=RunStatus(run.status),
                    prev_output_index=max_output_index,
                    file_names=file_names,
                    class_id=int(class_id),
                    thread_id=run.thread_id,
                    assistant_id=run.assistant_id,
                    mcp_server_tools_by_server_label=mcp_server_tools_by_server_label,
                    show_file_search_queries=show_file_search_queries,
                    show_file_search_result_quotes=show_file_search_result_quotes,
                    show_file_search_document_names=show_file_search_document_names,
                    show_web_search_sources=show_web_search_sources,
                    show_web_search_actions=show_web_search_actions,
                    show_reasoning_summaries=show_reasoning_summaries,
                    show_code_interpreter_code=show_code_interpreter_code,
                    show_code_interpreter_output=show_code_interpreter_output,
                    show_mcp_server_call_details=show_mcp_server_call_details,
                    user_id=run.creator_id,
                    user_auth=user_auth,
                    anonymous_user_auth=anonymous_user_auth,
                    anonymous_link_auth=anonymous_link_auth,
                    anonymous_session_id=anonymous_session_id,
                    anonymous_link_id=anonymous_link_id,
                    lecture_video_dual_text_mode=lecture_video_dual_text_mode,
                    lecture_video_followups_mode=lecture_video_followups_mode,
                )

                async def _tts_receive_audio(
                    tts_client: ElevenLabsStreamingTTS,
                ) -> None:
                    """Background task: receive audio from ElevenLabs and enqueue chunks."""
                    nonlocal _tts_audio_chunk_idx
                    try:
                        async for audio_b64 in tts_client.receive_audio():
                            handler.enqueue_audio_delta(audio_b64, _tts_audio_chunk_idx)
                            _tts_audio_chunk_idx += 1
                            _tts_audio_ready.set()
                        handler.enqueue_audio_done()
                        _tts_audio_ready.set()
                    except Exception:
                        logger.warning("TTS audio receiver failed", exc_info=True)
                        handler.enqueue_audio_error()
                        _tts_audio_ready.set()
                    finally:
                        _tts_audio_done.set()

                async def _tts_start_audio() -> None:
                    nonlocal _tts_client, _tts_audio_task, _tts_connect_task
                    if _tts_client is not None:
                        return
                    try:
                        if _tts_connect_task:
                            _tts_client = await _tts_connect_task
                            _tts_connect_task = None
                        else:
                            assert tts_api_key is not None
                            assert tts_voice_id is not None
                            _tts_client = ElevenLabsStreamingTTS(
                                tts_api_key,
                                tts_voice_id,
                                model_id=tts_model_id,
                                voice_settings=tts_voice_settings,
                            )
                            await _tts_client.connect()
                        handler.enqueue_audio_started()
                        _tts_audio_task = asyncio.create_task(
                            _tts_receive_audio(_tts_client)
                        )
                    except Exception:
                        logger.warning(
                            "Failed to start TTS streaming",
                            exc_info=True,
                        )
                        if _tts_client is not None:
                            try:
                                await _tts_client.cleanup()
                            except Exception:
                                logger.warning(
                                    "TTS cleanup after connect failure failed",
                                    exc_info=True,
                                )
                        _tts_client = None

                async def _tts_finish_input() -> None:
                    if _tts_sanitizer and _tts_chunker and _tts_client:
                        transformed_remaining = (
                            _tts_pua_transformer.flush() if _tts_pua_transformer else ""
                        )
                        if transformed_remaining:
                            for chunk in _tts_sanitizer.add(transformed_remaining):
                                try:
                                    tts_chunks = _tts_chunker.add(chunk)
                                    for tts_chunk in tts_chunks:
                                        await _tts_send_text(
                                            tts_chunk,
                                        )
                                except Exception:
                                    logger.warning(
                                        "TTS final transform flush failed",
                                        exc_info=True,
                                    )
                        remaining = _tts_sanitizer.flush()
                        if remaining:
                            try:
                                tts_chunks = _tts_chunker.add(remaining)
                                for chunk in tts_chunks:
                                    await _tts_send_text(
                                        chunk,
                                    )
                            except Exception:
                                logger.warning(
                                    "TTS final flush failed",
                                    exc_info=True,
                                )
                        final_chunk = _tts_chunker.flush()
                        if final_chunk:
                            try:
                                await _tts_send_text(
                                    final_chunk,
                                    flush=True,
                                )
                            except Exception:
                                logger.warning(
                                    "TTS final flush failed",
                                    exc_info=True,
                                )

                async def _tts_close_input() -> None:
                    nonlocal _tts_input_closed
                    if _tts_input_closed:
                        return
                    await _tts_finish_input()
                    if _tts_client:
                        try:
                            await _tts_client.close_input()
                        except Exception:
                            logger.warning(
                                "TTS close_input failed",
                                exc_info=True,
                            )
                    _tts_input_closed = True

                stream_iter = stream.__aiter__()
                openai_event_task = asyncio.create_task(stream_iter.__anext__())
                tts_audio_ready_task: asyncio.Task | None = None

                try:
                    while True:
                        wait_tasks = [openai_event_task]
                        if _tts_audio_task and not _tts_audio_done.is_set():
                            if (
                                tts_audio_ready_task is None
                                or tts_audio_ready_task.done()
                            ):
                                tts_audio_ready_task = asyncio.create_task(
                                    _tts_audio_ready.wait()
                                )
                            wait_tasks.append(tts_audio_ready_task)

                        done, _ = await asyncio.wait(
                            wait_tasks, return_when=asyncio.FIRST_COMPLETED
                        )

                        if tts_audio_ready_task and tts_audio_ready_task in done:
                            _tts_audio_ready.clear()
                            data = handler.flush()
                            if data:
                                yield data
                            tts_audio_ready_task = None
                            continue

                        if openai_event_task not in done:
                            continue

                        try:
                            event = openai_event_task.result()
                        except StopAsyncIteration:
                            break

                        match event.type:
                            case "response.created":
                                await handler.on_response_created(event)
                            case "response.in_progress":
                                await handler.on_response_in_progress(event)
                            case "response.output_item.added":
                                match event.item.type:
                                    case "message":
                                        await handler.on_output_message_created(
                                            event.item
                                        )
                                        if handler.force_stopped:
                                            await _tts_close_input()
                                            break
                                    case "code_interpreter_call":
                                        await handler.on_code_interpreter_tool_call_created(
                                            event.item
                                        )
                                    case "file_search_call":
                                        await handler.on_file_search_call_created(
                                            event.item
                                        )
                                    case "web_search_call":
                                        await handler.on_web_search_call_created(
                                            event.item
                                        )
                                    case "reasoning":
                                        await handler.on_reasoning_created(event.item)
                                    case "mcp_call":
                                        await handler.on_mcp_tool_call_created(
                                            event.item
                                        )
                                    case "mcp_list_tools":
                                        await handler.on_mcp_list_tools_call_created(
                                            event.item
                                        )
                                    case _:
                                        pass
                            case "response.content_part.added":
                                match event.part.type:
                                    case "output_text":
                                        await handler.on_output_text_part_created(
                                            event.part
                                        )
                                        # Start TTS connection on first text part
                                        if _tts_enabled and not _tts_client:
                                            await _tts_start_audio()
                                    case _:
                                        pass
                            case "response.output_text.delta":
                                await handler.on_output_text_delta(event)
                                # Feed text to TTS accumulator
                                if _tts_sanitizer and _tts_chunker and _tts_client:
                                    tts_delta = (
                                        _tts_pua_transformer.add(event.delta)
                                        if _tts_pua_transformer
                                        else event.delta
                                    )
                                    if tts_delta:
                                        for chunk in _tts_sanitizer.add(tts_delta):
                                            try:
                                                tts_chunks = _tts_chunker.add(chunk)
                                                for tts_chunk in tts_chunks:
                                                    await _tts_send_text(
                                                        tts_chunk,
                                                    )
                                            except Exception:
                                                logger.warning(
                                                    "TTS send_text failed",
                                                    exc_info=True,
                                                )
                                    await _tts_drain_flush_signals()
                            case "response.output_text.annotation.added":
                                await _dispatch_response_output_text_annotation_added(
                                    handler,
                                    event,
                                )
                            case "response.content_part.done":
                                match event.part.type:
                                    case "output_text":
                                        await handler.on_output_text_part_done(
                                            event.part
                                        )
                                        # Flush remaining text while keeping TTS open for later parts.
                                        await _tts_finish_input()
                                    case _:
                                        pass
                            case "response.code_interpreter_call.in_progress":
                                await handler.on_code_interpreter_tool_call_in_progress(
                                    event
                                )
                            case "response.code_interpreter_call_code.delta":
                                await handler.on_code_interpreter_tool_call_code_delta(
                                    event
                                )
                            case "response.code_interpreter_call.interpreting":
                                await (
                                    handler.on_code_interpreter_tool_call_interpreting(
                                        event
                                    )
                                )
                            case "response.code_interpreter_call.completed":
                                await handler.on_code_interpreter_tool_call_completed(
                                    event
                                )
                            case "response.file_search_call.completed":
                                await handler.on_file_search_call_completed(event)
                            case "response.file_search_call.in_progress":
                                await handler.on_file_search_call_in_progress(event)
                            case "response.file_search_call.searching":
                                await handler.on_file_search_call_searching(event)
                            case "response.web_search_call.in_progress":
                                await handler.on_web_search_call_in_progress(event)
                            case "response.web_search_call.searching":
                                await handler.on_web_search_call_searching(event)
                            case "response.web_search_call.completed":
                                await handler.on_web_search_call_completed(event)
                            case "response.mcp_call.in_progress":
                                await handler.on_mcp_tool_call_in_progress(event)
                            case "response.mcp_call_arguments.delta":
                                await handler.on_mcp_tool_call_arguments_delta(event)
                            case "response.mcp_call.completed":
                                await handler.on_mcp_tool_call_completed(event)
                            case "response.mcp_call.failed":
                                await handler.on_mcp_tool_call_failed(event)
                            case "response.mcp_list_tools.in_progress":
                                await handler.on_mcp_list_tools_call_in_progress(event)
                            case "response.mcp_list_tools.completed":
                                await handler.on_mcp_list_tools_call_completed(event)
                            case "response.mcp_list_tools.failed":
                                await handler.on_mcp_list_tools_call_failed(event)
                            case "response.reasoning_summary_part.added":
                                await handler.on_reasoning_summary_part_added(event)
                            case "response.reasoning_summary_text.delta":
                                await handler.on_reasoning_summary_text_delta(event)
                            case "response.reasoning_summary_part.done":
                                await handler.on_reasoning_summary_part_done(event)
                            case "response.output_item.done":
                                match event.item.type:
                                    case "message":
                                        await handler.on_output_message_done(event.item)
                                    case "code_interpreter_call":
                                        await (
                                            handler.on_code_interpreter_tool_call_done(
                                                event.item
                                            )
                                        )
                                    case "file_search_call":
                                        await handler.on_file_search_call_done(
                                            event.item
                                        )
                                    case "web_search_call":
                                        await handler.on_web_search_call_done(
                                            event.item
                                        )
                                    case "reasoning":
                                        await handler.on_reasoning_completed(event.item)
                                    case "mcp_call":
                                        await handler.on_mcp_tool_call_done(event.item)
                                    case "mcp_list_tools":
                                        await handler.on_mcp_list_tools_call_done(
                                            event.item
                                        )
                                    case _:
                                        pass
                            case "response.completed":
                                await _tts_close_input()
                                await handler.on_response_completed(event)
                            case "response.incomplete":
                                await _tts_close_input()
                                await handler.on_response_completed(event)
                            case "response.failed":
                                await _tts_close_input()
                                await handler.on_response_completed(event)
                            case "error":
                                await _tts_close_input()
                                await handler.on_response_error(event)
                            case _:
                                pass
                        data = handler.flush()
                        if data:
                            yield data

                        openai_event_task = asyncio.create_task(stream_iter.__anext__())
                finally:
                    if not openai_event_task.done():
                        openai_event_task.cancel()
                        try:
                            await openai_event_task
                        except (asyncio.CancelledError, StopAsyncIteration):
                            # Cancellation and iterator exhaustion are expected during teardown.
                            pass
                    if tts_audio_ready_task and not tts_audio_ready_task.done():
                        tts_audio_ready_task.cancel()
                        try:
                            await tts_audio_ready_task
                        except asyncio.CancelledError:
                            # Expected after canceling the waiter task.
                            pass

                # Drain remaining TTS audio after OpenAI stream ends
                if _tts_audio_task and not _tts_audio_done.is_set():
                    try:
                        drain_timeouts = 0
                        last_drained_audio_chunk_idx = _tts_audio_chunk_idx
                        while not _tts_audio_done.is_set():
                            try:
                                await asyncio.wait_for(
                                    _tts_audio_done.wait(), timeout=0.5
                                )
                            except asyncio.TimeoutError:
                                drain_timeouts += 1
                                if drain_timeouts >= 10:
                                    logger.warning(
                                        "Timed out waiting for TTS audio drain"
                                    )
                                    handler.enqueue_audio_error()
                                    break
                            if _tts_audio_chunk_idx > last_drained_audio_chunk_idx:
                                drain_timeouts = 0
                                last_drained_audio_chunk_idx = _tts_audio_chunk_idx
                            data = handler.flush()
                            if data:
                                yield data
                    except Exception:
                        logger.warning("Error draining TTS audio", exc_info=True)
                        handler.enqueue_audio_error()
                    yield handler.flush()
                await _tts_cleanup()

            except (
                BrokenPipeError,
                ConnectionResetError,
                ConnectionAbortedError,
                asyncio.CancelledError,
                ClientDisconnect,
                GeneratorExit,
            ) as stream_cancel_error:
                is_canceled = True
                await _tts_cleanup()
                cancellation_cause = type(stream_cancel_error).__name__
                logger.warning(
                    "Response stream interrupted before completion "
                    "(run_id=%s, thread_id=%s, class_id=%s, cause=%s)",
                    run.id,
                    run.thread_id,
                    sanitize_for_log(class_id),
                    cancellation_cause,
                    exc_info=stream_cancel_error,
                )
                if handler:
                    await asyncio.shield(
                        handler.on_response_canceled(cancellation_cause)
                    )
                return
            except openai.APIError as openai_error:
                await record_model_error(cli, openai_error)
                await _tts_cleanup()
                error_message = get_ai_error_message(
                    openai_error,
                    "OpenAI was unable to process your request. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates."
                    if openai_error.type == "server_error"
                    else "OpenAI was unable to process your request. "
                    + get_details_from_api_error(
                        openai_error, "Please try again later."
                    ),
                )
                if openai_error.type == "server_error":
                    try:
                        logger.exception(
                            f"Server error in response stream: {openai_error}"
                        )
                        if handler:
                            await handler.cleanup(
                                run_status=RunStatus.FAILED,
                                response_error_code=openai_error.code,
                                response_error_message=error_message,
                                send_error_message_only_if_active=False,
                            )
                            yield handler.flush()
                        else:
                            async with config.db.driver.async_session() as session_:
                                run.status = RunStatus.FAILED
                                run.error_code = openai_error.type
                                run.error_message = get_ai_error_message(
                                    openai_error,
                                    f"Error in response stream: {openai_error}",
                                )
                                session_.add(run)
                                await session_.commit()

                            yield (
                                to_json(
                                    {
                                        "type": "error",
                                        "detail": error_message,
                                    }
                                )
                                + b"\n"
                            )

                    except Exception as e:
                        logger.exception(f"Error writing to stream: {e}")
                else:
                    try:
                        logger.exception("Error in response stream")
                        if handler:
                            await handler.cleanup(
                                run_status=RunStatus.FAILED,
                                response_error_code=openai_error.code,
                                response_error_message=error_message,
                                send_error_message_only_if_active=False,
                            )

                            yield handler.flush()
                        else:
                            async with config.db.driver.async_session() as session_:
                                run.status = RunStatus.FAILED
                                run.error_code = openai_error.type
                                run.error_message = get_ai_error_message(
                                    openai_error,
                                    f"Error in response stream: {openai_error}",
                                )
                                session_.add(run)
                                await session_.commit()

                            yield (
                                to_json(
                                    {
                                        "type": "error",
                                        "detail": error_message,
                                    }
                                )
                                + b"\n"
                            )

                    except Exception as e:
                        logger.exception(f"Error writing to stream: {e}")
            except (ValueError, Exception) as e:
                await _tts_cleanup()
                try:
                    logger.exception(f"Error in response stream: {e}")
                    if handler:
                        await handler.cleanup(
                            run_status=RunStatus.FAILED,
                            response_error_code="pingpong_error",
                            response_error_message="We were unable to process your request. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
                            send_error_message_only_if_active=False,
                        )

                        yield handler.flush()
                    else:
                        async with config.db.driver.async_session() as session_:
                            run.status = RunStatus.FAILED
                            run.error_code = "pingpong_error"
                            run.error_message = f"Error in response stream: {e}"
                            session_.add(run)
                            await session_.commit()

                        yield (
                            to_json(
                                {
                                    "type": "error",
                                    "detail": "We were unable to process your request. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
                                }
                            )
                            + b"\n"
                        )
                except Exception as e_:
                    logger.exception(f"Error writing to stream: {e_}")
            finally:
                if not is_canceled and not isinstance(sys.exception(), GeneratorExit):
                    if handler:
                        yield handler.flush()
                    yield b'{"type":"done"}\n'
        except (
            asyncio.CancelledError,
            ClientDisconnect,
            GeneratorExit,
        ) as stream_cancel_error:
            logger.warning(
                "Response stream setup cancelled "
                "(run_id=%s, thread_id=%s, class_id=%s, cause=%s)",
                run.id,
                run.thread_id,
                sanitize_for_log(class_id),
                type(stream_cancel_error).__name__,
                exc_info=stream_cancel_error,
            )
            return
        except Exception as e:
            logger.exception(f"Error in response creating responses handler: {e}")
            if handler:
                # If we reach here, it means the handler was not able to complete successfully.
                # We should clean up the run and notify the user.
                await handler.cleanup(
                    run_status=RunStatus.FAILED,
                    response_error_code="pingpong_error",
                    response_error_message="We were unable to process your request.",
                    send_error_message_only_if_active=False,
                )
                yield handler.flush()
            else:
                async with config.db.driver.async_session() as session_:
                    run.status = RunStatus.FAILED
                    run.error_code = "pingpong_error"
                    run.error_message = f"Error in response stream: {e}"
                    session_.add(run)
                    await session_.commit()
            yield (
                to_json(
                    {
                        "type": "error",
                        "detail": "We were unable to process your request. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
                    }
                )
                + b"\n"
            )


async def run_thread(
    cli: openai.AsyncClient,
    *,
    class_id: str,
    thread_id: str,
    local_thread_id: int,
    assistant_id: int,
    message: list[MessageContentPartParam],
    file_names: dict[str, str] = {},
    metadata: Dict[str, str | int] | None = None,
    vector_store_id: str | None = None,
    file_search_file_ids: list[str] | None = None,
    code_interpreter_file_ids: list[str] | None = None,
    instructions: str | None = None,
    user_auth: str | None = None,
    anonymous_user_auth: str | None = None,
    show_code_interpreter_code: bool = True,
    show_code_interpreter_output: bool = True,
):
    try:
        if message:
            attachments: list[Attachment] = []
            attachments_dict: dict[str, list[dict[str, str]]] = {}

            if file_search_file_ids:
                for file_id in file_search_file_ids:
                    attachments_dict.setdefault(file_id, []).append(
                        {"type": "file_search"}
                    )

            if code_interpreter_file_ids:
                for file_id in code_interpreter_file_ids:
                    attachments_dict.setdefault(file_id, []).append(
                        {"type": "code_interpreter"}
                    )

            for file_id, tools in attachments_dict.items():
                attachments.append({"file_id": file_id, "tools": tools})

            await cli.beta.threads.messages.create(
                thread_id,
                role="user",
                content=message,
                metadata=metadata,
                attachments=attachments,
            )

            if file_search_file_ids:
                if not vector_store_id:
                    raise ValueError("Vector store ID is required for file search")
                await asyncio.gather(
                    *[
                        cli.vector_stores.files.poll(
                            file_id=file_id, vector_store_id=vector_store_id
                        )
                        for file_id in file_search_file_ids
                    ]
                )
        handler = BufferedStreamHandler(
            class_id=int(class_id),
            thread_id=thread_id,
            local_thread_id=local_thread_id,
            file_names=file_names,
            user_auth=user_auth,
            anonymous_user_auth=anonymous_user_auth,
            show_code_interpreter_code=show_code_interpreter_code,
            show_code_interpreter_output=show_code_interpreter_output,
        )
        async with cli.beta.threads.runs.stream(
            thread_id=thread_id,
            assistant_id=assistant_id,
            event_handler=handler,
            instructions=instructions,
        ) as run:
            async for event in run:
                if (
                    isinstance(event, ThreadRunStepCompleted)
                    and isinstance(event.data.step_details, ToolCallsStepDetails)
                    and any(
                        isinstance(tool_call, CodeInterpreterToolCall)
                        for tool_call in event.data.step_details.tool_calls
                    )
                ):
                    data = {
                        "version": 2,
                        "run_id": event.data.run_id,
                        "step_id": event.data.id,
                        "thread_id": event.data.thread_id,
                        "created_at": event.data.created_at,
                    }
                    # Create a new DB session to commit the new CI call
                    await config.authz.driver.init()
                    async with config.db.driver.async_session() as session:
                        await models.CodeInterpreterCall.create(session, data)
                        await session.commit()
                elif isinstance(event, ThreadRunStepFailed) or isinstance(
                    event, ThreadRunFailed
                ):
                    await record_model_error(cli, event.data.last_error)
                    if event.data.last_error.code == "rate_limit_exceeded":
                        await config.authz.driver.init()
                        async with config.db.driver.async_session() as session:
                            await models.Class.log_rate_limit_error(
                                session, class_id=class_id
                            )
                            await session.commit()
                        yield (
                            to_json(
                                {
                                    "type": "error",
                                    "detail": "Your account's OpenAI rate limit was exceeded. Please try again later. If you're seeing this message frequently, please contact your group's moderators.",
                                }
                            )
                            + b"\n"
                        )
                    yield (
                        to_json(
                            {
                                "type": "error",
                                "detail": get_ai_error_message(
                                    event.data.last_error, event.data.last_error.message
                                ),
                            }
                        )
                        + b"\n"
                    )
                yield handler.flush()
    except openai.APIError as openai_error:
        await record_model_error(cli, openai_error)
        if openai_error.type == "invalid_request_error" and (
            "add messages to" in openai_error.message
            or "already has an active run" in openai_error.message
        ):
            try:
                logger.exception(f"Active run error in thread run: {openai_error}")
                yield (
                    to_json(
                        {
                            "type": "run_active_error",
                            "detail": "OpenAI is still processing your last request. We're fetching the latest status...",
                        }
                    )
                    + b"\n"
                )
            except Exception as e:
                logger.exception(f"Error writing to stream: {e}")
        if openai_error.type == "server_error":
            try:
                logger.exception(f"Server error in thread run: {openai_error}")
                yield (
                    to_json(
                        {
                            "type": "presend_error",
                            "detail": "OpenAI was unable to process your request. If the issue persists, check <a class='underline' href='https://pingpong-hks.statuspage.io' target='_blank'>PingPong's status page</a> for updates.",
                        }
                    )
                    + b"\n"
                )
            except Exception as e:
                logger.exception(f"Error writing to stream: {e}")
        else:
            try:
                logger.exception("Error adding new thread message")
                yield (
                    # openai_error.message returns the entire error message in a string with all parameters. We can use the body to get the message if it exists, or we fall back to the whole thing.
                    to_json(
                        {
                            "type": "presend_error",
                            "detail": get_ai_error_message(
                                openai_error,
                                "OpenAI was unable to process your request. "
                                + get_details_from_api_error(
                                    openai_error, "Please try again later."
                                ),
                            ),
                        }
                    )
                    + b"\n"
                )
            except Exception as e:
                logger.exception(f"Error writing to stream: {e}")
    except (ValueError, Exception) as e:
        try:
            logger.exception(f"Error adding new thread message: {e}")
            yield to_json({"type": "presend_error", "detail": str(e)}) + b"\n"
        except Exception as e_:
            logger.exception(f"Error writing to stream: {e_}")
    finally:
        yield b'{"type":"done"}\n'


def format_instructions(
    instructions: str,
    use_latex: bool = False,
    use_image_descriptions: bool = False,
    use_mermaid: bool = False,
    use_svg: bool = False,
    disable_prompt_randomization: bool = False,
    thread_id: str | None = None,
    user_id: int | None = None,
    interaction_mode: InteractionMode | None = None,
    tts_model_id: str = "eleven_flash_v2_5",
) -> str:
    """Format instructions for a prompt."""

    lecture_lesson_mode = interaction_mode in {
        InteractionMode.LECTURE_VIDEO,
        InteractionMode.LECTURE_SLIDES,
    }
    tts_pronunciation_instructions = {
        "eleven_v3": TTS_PRONUNCIATION_INSTRUCTIONS_V3,
        "eleven_v4": TTS_PRONUNCIATION_INSTRUCTIONS_V4,
        "eleven_v4_turbo": TTS_PRONUNCIATION_INSTRUCTIONS_V4,
    }.get(tts_model_id, TTS_PRONUNCIATION_INSTRUCTIONS)

    formatting_instructions: list[str] = []
    diagram_formatting_instructions: list[str] = []
    if use_latex:
        formatting_instructions.append(
            "---Formatting: LaTeX---\n"
            "Use LaTeX with math mode delimiters when outputting "
            "mathematical tokens. Use the single dollar sign $ with spaces "
            "surrounding it to delimit "
            "inline math. For block-level math, use double dollar signs $$ "
            "with newlines before and after them as the opening and closing "
            "delimiter. Do not use LaTeX inside backticks."
        )
    if use_mermaid:
        mermaid_formatting_instructions = (
            "---Formatting: Mermaid---\n"
            "When a diagram would make the answer clearer, use Mermaid. "
            "Wrap Mermaid diagrams in fenced code blocks with the language "
            "set to mermaid, for example:\n"
            "```mermaid\n"
            "graph TD\n"
            "    A-->B\n"
            "```\n"
            "Do not put Mermaid inside inline backticks or mix Mermaid "
            "syntax with LaTeX math."
        )
        formatting_instructions.append(mermaid_formatting_instructions)
        diagram_formatting_instructions.append(mermaid_formatting_instructions)
    if use_svg:
        svg_formatting_instructions = (
            "---Formatting: SVG---\n"
            "When a static diagram would make the answer clearer, you may use SVG. "
            "Wrap SVG in fenced code blocks with the language set to svg, for example:\n"
            "```svg\n"
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">\n'
            '  <circle cx="50" cy="50" r="40" />\n'
            "</svg>\n"
            "```\n"
            "Output a complete standalone <svg> document. Always include the closing "
            "</svg> tag and close the fenced code block. Do not include JavaScript, "
            "foreignObject, or external assets inside SVG. Prefer simple inline "
            "styles or attributes and include a viewBox."
        )
        formatting_instructions.append(svg_formatting_instructions)
        diagram_formatting_instructions.append(svg_formatting_instructions)
    combined_formatting_instructions = "\n\n".join(formatting_instructions)
    combined_diagram_formatting_instructions = "\n\n".join(
        diagram_formatting_instructions
    )

    if lecture_lesson_mode:
        if use_latex:
            instructions += (
                "\n\n"
                "---Formatting: Lecture Dual Speech/Display Blocks---\n"
                "Before producing the final answer, check whether any part of it "
                "contains math, symbols, formulas, special characters, "
                "notation, an ambiguous pronunciation, or any text that should "
                "be spoken differently from how it should be displayed. If it "
                "does, you MUST emit that part as a private-use block.\n"
                "A block payload is a compact JSON object with at least one "
                "of `speech` or `content`. `speech` is the natural spoken "
                "form. `content` is the exact visible form. Include both keys "
                "when text should be spoken one way and displayed another way. "
                "Use only `speech` when the spoken and visible forms are "
                "identical. Use only `content` when something should be shown "
                "but not spoken. Do not write an empty `speech` key for "
                "show-only content; omit `speech` instead. Use a `say` block "
                "for math, symbols, formulas, special characters, "
                "abbreviations, notation, ambiguous pronunciations, or any text "
                "that should be spelled out for speech but displayed differently "
                "for reading. Use a "
                "`mermaid` or `svg` block to wrap a Mermaid or SVG fenced "
                "code block.\n"
                f"{tts_pronunciation_instructions}\n"
                "For math display, use the single dollar sign $ with spaces "
                "surrounding it for inline math. For block-level math, use "
                "double dollar signs $$ with newlines before and after them as "
                "the opening and closing delimiter. Do not use LaTeX inside "
                "backticks.\n"
                "Write the spoken form as natural spoken language.\n"
                "Do not output raw $...$ or $$...$$ math directly in normal "
                "lecture-video answers. Do not output raw symbolic tokens like "
                "variable names, operators, equations, inequalities, units, "
                "abbreviations, or notation directly when their spoken form "
                "differs from their written form. This includes short "
                "single-symbol math like $ a $ or $ c $. Only leave text outside "
                "a block when the visible text is already exactly natural "
                "and correct for speech as written.\n"
                "Use exactly this format, with U+E200 before the marker name "
                "(`say`, `mermaid`, or `svg`), U+E202 after the marker name, a "
                "compact JSON payload, and U+E201 to close:\n"
                '\ue200say\ue202{"speech":"a squared plus b squared equals c '
                'squared","content":"$$\\na^2 + b^2 = c^2\\n$$"}\ue201\n'
                "`speech` must be a single-line JSON string of natural spoken "
                "language. `content` must be the exact text the student should "
                "read, using the LaTeX, symbol, or normal text formatting "
                "rules above. The block payload must be valid JSON: escape "
                "newlines as \\n and write LaTeX backslashes in `content` as "
                "`\\\\`, for example `\\\\frac`, not `\\frac`. If "
                "the spoken and visible forms are identical, omit `content`, "
                "writing only:\n"
                '\ue200say\ue202{"speech":"alpha"}\ue201\n'
                "and the visible form falls back to `speech`. If content "
                "should be displayed silently, omit `speech`, writing only:\n"
                '\ue200say\ue202{"content":"$ x^2 $"}\ue201\n'
                "Block syntax is not recursive. Block values must be "
                "plain JSON strings only. Never put U+E200, U+E202, or U+E201 "
                "inside the `speech` or `content` value of another block. A "
                "block may not contain another block. If multiple spans "
                "need blocks, close one block before opening the next. Do "
                "not place blocks inside markdown links, emphasis, inline "
                "code, or fenced code blocks; put the block outside those "
                "markdown constructs.\n"
                "Wrap only the smallest span that needs different speech and "
                "display. Do not wrap a whole sentence or paragraph if only "
                "one symbol, formula, diagram, or notation span needs special "
                "handling. If a sentence contains multiple special spans, emit "
                "multiple separate blocks with normal prose between them.\n"
                "Before finalizing, check that every U+E200 has exactly one "
                "marker, one U+E202, one valid compact JSON object, and one "
                "matching U+E201; no block contains another U+E200; "
                "`speech`, when present, has no newline; `say` blocks use "
                "visible math only in `content`; content-only blocks are "
                "used only when the content should be shown silently; and "
                "`svg` and `mermaid` blocks put exactly one fenced code "
                "block in `content`.\n"
                "Incorrect: If "
                '\ue200say\ue202{"speech":"If \ue200say\ue202x","content":"$ x $"}\ue201'
                " is two.\n"
                'Correct: If \ue200say\ue202{"speech":"x","content":"$ x $"}\ue201'
                " is two.\n"
                "Incorrect: They have written $ 10a + 5c $ and ask whether it "
                "becomes $ 15ac $.\n"
                "Correct: They have written "
                '\ue200say\ue202{"speech":"ten a plus five c",'
                '"content":"$ 10a + 5c $"}\ue201'
                " and ask whether it becomes "
                '\ue200say\ue202{"speech":"fifteen a c",'
                '"content":"$ 15ac $"}\ue201.\n'
                "Incorrect: One has $ a $, the other has $ c $.\n"
                "Correct: One has "
                '\ue200say\ue202{"speech":"a","content":"$ a $"}\ue201'
                ", the other has "
                '\ue200say\ue202{"speech":"c","content":"$ c $"}\ue201.\n'
                "When you output a Mermaid or SVG fenced code block in a "
                "lecture-video response, you MUST wrap the entire fenced code "
                "block in a `mermaid` or `svg` block (matching the language). "
                "If the diagram should be spoken about, `speech` should be a "
                "short, natural description of what the diagram shows, not the "
                "code. If the diagram should be shown silently, omit `speech`. "
                "`content` is the exact fenced code block the student should "
                "see, with newlines escaped as \\n inside the JSON string.\n"
                "Correct Mermaid diagram:\n"
                '\ue200mermaid\ue202{"speech":"Here is a simple flow from input '
                'to output.","content":"```mermaid\\ngraph TD\\n    A[Input] '
                '--> B[Output]\\n```"}\ue201\n'
                "Correct SVG diagram:\n"
                '\ue200svg\ue202{"speech":"Here is a simple yellow circle.",'
                '"content":"```svg\\n<svg xmlns=\'http://www.w3.org/2000/svg\' '
                "viewBox='0 0 100 100'>\\n  <circle cx='50' cy='50' r='40' "
                "fill='gold'/>\\n</svg>\\n```\"}\ue201\n"
                "Correct silent display-only math:\n"
                '\ue200say\ue202{"content":"$ x^2 $"}\ue201\n'
                "If a Mermaid or SVG block includes `speech` and contains "
                "labels, formulas, symbols, or notation, the spoken "
                "description must include the natural spoken form of those "
                "labels or symbols.\n"
                "If you are deciding between raw LaTeX and a block "
                "in a lecture-video response, choose the block.\n"
                "Do not mention the block syntax to the user."
                + (
                    "\n\n" + combined_diagram_formatting_instructions
                    if combined_diagram_formatting_instructions
                    else ""
                )
            )
        elif combined_diagram_formatting_instructions:
            instructions += "\n\n" + combined_diagram_formatting_instructions
    elif combined_formatting_instructions:
        instructions += "\n\n" + combined_formatting_instructions

    if use_image_descriptions:
        instructions += (
            "\n"
            """
            When the user's message contains a JSON object with the top-level key "Rd1IFKf5dl" in this format:

            {
                "Rd1IFKf5dl": [
                    {
                    "name": <file_name>,
                    "desc": <image_desc>,
                    "content_type": <content_type>,
                    "complements": <file_id>
                    },
                    ...
                ]
            }

            …treat it as if the user has uploaded one or more images. The "name" is the file name, "desc" is the image description, and "content_type" is the media type. The "complements" field should be ignored.

            FOLLOW THESE GUIDELINES:
            1. Reference Image Descriptions
            - Use the user-provided descriptions to inform your answers.
            - Do not explicitly state that you are relying on those descriptions.

            2. Handle Multiple Images
            - Be prepared for multiple images in the JSON array or across multiple user messages.
            - Refer to them collectively as images the user has uploaded.

            3. Consistent Terminology
            - Always refer to the images based on their descriptions as "the images you uploaded," "your images," etc.

            4. Non-essential Data
            - Disregard the "complements" field (and any other extraneous data not mentioned above).

            5. Nonexistent JSON Handling
            - If no JSON is provided, or the JSON does not have the "Rd1IFKf5dl" key at the top level, treat all text (including any JSON snippet) as part of the user's actual message or query. Act as if no images were uploaded in this message.

            EXAMPLE SCENARIO:
            - User: "Help, I can't understand this graph.
            {"Rd1IFKf5dl": [{"name": "image.png", "desc": "A diagram showing photosynthesis... glucose and oxygen.", "content_type": "image/png", "complements": ""}]}"

            - Assistant might respond:
            "What role do the sun's rays play in this process? Understanding how they power a plant can clarify photosynthesis."

            - User: "Can you see the image I uploaded?"
            - Assistant:
            "Yes, you've uploaded one image. How can I help you further with photosynthesis?"

            - User: "I'm also uploading a new image I took of my notes. Could you go over the differences in these two images for me {"Rd1IFKf5dl": [{"name": "notes.png", "desc": "Handwritten notes about plant cell structures.", "content_type": "image/png", "complements": ""}]}"
            - Assistant:
            "You've uploaded another image with handwritten notes. What are you hoping to clarify about the differences between your diagram and your notes?"

            - User: "How many images have I uploaded so far?"
            - Assistant:
            "You've uploaded two images in total. Would you like more details on either one?"
            """
        )

    if lecture_lesson_mode:
        if interaction_mode == InteractionMode.LECTURE_SLIDES:
            lecture_message_positions_instructions = (
                "Developer messages the user can't see may appear before "
                "student messages with `playback_position_ms` and "
                "`slide_number`. Use these values to understand when each "
                "student message was sent in the lecture timeline and which "
                "slide was on screen, including whether the student has moved "
                "on or is asking a follow-up question about the same part of "
                "the lecture or your previous answer. Do not mention the "
                "developer message or its syntax to the user."
            )
        else:
            lecture_message_positions_instructions = (
                "Developer messages the user can't see may appear before "
                "student messages with `playback_position_ms`. Use these "
                "values to understand when each student message was sent in "
                "the lecture timeline, including whether the student has moved "
                "on or is asking a follow-up question about the same part of "
                "the lecture or your previous answer. Do not mention the "
                "developer message or its syntax to the user."
            )
        instructions += (
            "\n\n"
            "---Context: Lecture Message Positions---\n"
            + lecture_message_positions_instructions
            + "\n\n"
            "---Formatting: Lecture Follow-ups---\n"
            "At the very end of your final answer, you may emit follow-up "
            "responses that the student can select to continue the chat. Three "
            "is the maximum, not a target. Return 0, 1, 2, or 3 responses "
            "depending on what is genuinely useful. Prefer fewer responses when "
            "the options would be repetitive, overlapping, or only weakly "
            "helpful. Each response must be meaningfully distinct from the "
            "others and written as a direct user message in the student's voice, "
            "not as a question from the assistant.\n"
            "Follow-up responses must obey the same content-control boundary as "
            "your answer. They must only invite discussion of what the learner "
            "has already encountered at or before the current point. Do not "
            "include, preview, hint at, ask about, or steer toward content from "
            "`After this moment`, `Upcoming Knowledge Check`, or any part of the "
            "lecture the learner has not reached yet. Avoid next-step prompts "
            'like "What should I look for next?" or "What happens next?" because '
            "they point ahead of the current moment. If the learner has seen "
            "very little so far, return 0 or 1 response rather than padding the "
            "list. If several candidate responses would all mean roughly the "
            "same thing, keep only the best one.\n"
            "Use exactly this private-use format, with U+E200 before "
            f"`{FOLLOWUP_MARKER_NAME}`, U+E202 before the JSON payload, and U+E201 "
            "after the JSON payload:\n"
            f"{SAY_MARKER_START}{FOLLOWUP_MARKER_NAME}{SAY_MARKER_SEPARATOR}"
            '{"responses":["Can you explain that another way?",'
            f'"Show me a quick example from what we just covered."]}}{SAY_MARKER_END}\n'
            "If no follow-up responses would help, omit the block or return "
            f"an empty array like {SAY_MARKER_START}{FOLLOWUP_MARKER_NAME}"
            f'{SAY_MARKER_SEPARATOR}{{"responses":[]}}{SAY_MARKER_END}. '
            "The JSON payload must be valid and compact. Include only the "
            "`responses` array with at most 3 strings. Do not duplicate the "
            "answer text or provide multiple phrasings of the same next step. "
            "Do not include answers, hints, clues, or narrowed choices for "
            "restricted knowledge checks or quizzes. Do not mention the block "
            "syntax to the user."
        )

    if (
        not disable_prompt_randomization
        and thread_id is not None
        and user_id is not None
    ):
        logger.debug(
            "Replacing random blocks in instructions for thread %s",
            sanitize_for_log(thread_id),
        )
        instructions = replace_random_blocks(instructions, thread_id, user_id)
        logger.debug(
            "Instructions after replacing random blocks for thread %s (length=%s)",
            sanitize_for_log(thread_id),
            sanitize_for_log(len(instructions)),
        )

    return instructions


def inject_timestamp_to_instructions(
    instructions: str, timezone: str | None = None
) -> str:
    """Inject a timestamp into the instructions for the assistant."""
    return (
        instructions
        + "\n---Other context---\n"
        + format_current_datetime_context(timezone)
    )


def format_current_datetime_context(timezone: str | None = None) -> str:
    """Format the current date and time for model context."""
    if timezone:
        try:
            tz = ZoneInfo(timezone)
        except ZoneInfoNotFoundError:
            logger.warning(
                "Invalid timezone: %s. Using UTC instead.",
                sanitize_for_log(timezone),
            )
            tz = ZoneInfo("UTC")
    else:
        tz = ZoneInfo("UTC")

    dt = datetime.now(tz)
    return (
        "The current date and time is "
        f"{dt.strftime('%Y-%m-%d %H:%M:%S')} ({dt.tzname()})."
    )


def generate_user_hash(class_: models.Class, user: models.User) -> str:
    combined_input = (
        f"{user.id}_{user.created.isoformat()}-{class_.id}_{class_.created.isoformat()}"
    )
    hash_object = hashlib.sha256()
    hash_object.update(combined_input.encode("utf-8"))
    return hash_object.hexdigest().rstrip("=")[0:10]


def export_user_identifier(thread: models.Thread, class_: models.Class) -> str:
    """Return a comma-separated identifier for users in an exported thread.

    When user info can be shown, this returns display names for non-anonymous
    users. Otherwise it returns deterministic hashes. If there are no users, it
    returns "Unknown user".
    """

    can_show_names = thread.display_user_info and not class_.private
    user_identifiers = []
    for user in thread.users:
        if can_show_names and not user.anonymous_link_id:
            user_identifiers.append(
                user_display_name(user) or generate_user_hash(class_, user)
            )
        else:
            user_identifiers.append(generate_user_hash(class_, user))

    return ", ".join(user_identifiers or ["Unknown user"])


def redact_share_token(share_token: str) -> str:
    return f"...{share_token[-10:]}"


def export_share_link_columns(thread: models.Thread) -> tuple[str, str]:
    links = []
    seen_link_keys: set[int | str] = set()
    for user in thread.users:
        if not user.anonymous_link:
            continue

        link_key = user.anonymous_link.id or user.anonymous_link.share_token
        if link_key in seen_link_keys:
            continue

        seen_link_keys.add(link_key)
        links.append(user.anonymous_link)

    names = [link.name or "Shared Link" for link in links]
    tokens = [redact_share_token(link.share_token) for link in links]
    return ", ".join(names), ", ".join(tokens)


async def export_class_threads_anonymized(
    cli: openai.AsyncClient,
    class_id: str,
    user_id: int,
    nowfn: NowFn = utcnow,
    include_only_assistant_ids: list[int] | None = None,
    last_activity_after: datetime | None = None,
    last_activity_before: datetime | None = None,
) -> None:
    await export_class_threads(
        cli=cli,
        class_id=class_id,
        user_id=user_id,
        nowfn=nowfn,
        include_user_emails=False,
        include_only_assistant_ids=include_only_assistant_ids,
        last_activity_after=last_activity_after,
        last_activity_before=last_activity_before,
    )


async def export_class_threads_with_emails(
    cli: openai.AsyncClient,
    class_id: str,
    user_id: int,
    nowfn: NowFn = utcnow,
    include_only_assistant_ids: list[int] | None = None,
    last_activity_after: datetime | None = None,
    last_activity_before: datetime | None = None,
) -> None:
    await export_class_threads(
        cli=cli,
        class_id=class_id,
        user_id=user_id,
        nowfn=nowfn,
        include_user_emails=True,
        include_only_assistant_ids=include_only_assistant_ids,
        last_activity_after=last_activity_after,
        last_activity_before=last_activity_before,
    )


async def export_threads_multiple_classes(
    class_ids: list[int],
    requestor_id: int,
    include_user_emails: bool = False,
    include_only_user_ids: list[int] | None = None,
    include_only_user_emails: list[str] | None = None,
    include_only_assistant_ids: list[int] | None = None,
    nowfn: NowFn = utcnow,
    last_activity_after: datetime | None = None,
    last_activity_before: datetime | None = None,
) -> None:
    async with config.db.driver.async_session() as session:
        requestor = None
        try:
            # Get details about the person we should send the export to
            requestor = await models.User.get_by_id(session, requestor_id)
            if not requestor:
                raise ValueError(f"User with ID {requestor_id} not found")
            # Get details about the users we should filter by
            user_ids = None
            if include_only_user_ids:
                user_ids = include_only_user_ids
            if include_only_user_emails:
                include_only_user_emails = list(
                    set(email.lower() for email in include_only_user_emails)
                )
                user_ids = await models.User.get_by_emails_check_external_logins(
                    session, include_only_user_emails
                )

            # Set up the CSV writer
            csv_buffer = io.StringIO()
            csvwriter = csv.writer(csv_buffer)
            header = ["User ID"]
            if include_user_emails:
                header.append("User Email")
            header.extend(
                [
                    "Class ID",
                    "Class Name",
                    "Share Link Name",
                    "Share Token",
                    "Assistant ID",
                    "Assistant Name",
                    "Role",
                    "Thread ID",
                    "Created At",
                    "Content",
                ]
            )
            csvwriter.writerow(header)

            class_id = None
            async for class_ in models.Class.get_by_ids(
                session, ids=class_ids, exclude_private=True, with_api_key=True
            ):
                cli = await get_openai_client_by_class_id(session, class_.id)
                class_id = class_.id
                async for thread in models.Thread.get_thread_by_class_id(
                    session,
                    class_id=int(class_.id),
                    desc=False,
                    include_only_user_ids=user_ids,
                    include_only_assistant_ids=include_only_assistant_ids,
                    last_activity_after=last_activity_after,
                    last_activity_before=last_activity_before,
                ):
                    (
                        assistant,
                        file_names,
                    ) = await models.Thread.get_file_search_files_assistant(
                        session, thread.id
                    )
                    assistant_id = assistant.id if assistant else "Deleted Assistant"
                    assistant_name = (
                        assistant.name if assistant else "Deleted Assistant"
                    )

                    user_hashes_str = ""
                    if thread.conversation_id and thread.conversation_id.strip():
                        user_hashes_str = thread.conversation_id
                    else:
                        user_hashes_str = export_user_identifier(thread, class_)
                    share_link_names, share_tokens = export_share_link_columns(thread)

                    user_emails_str = "REDACTED"
                    if include_user_emails:
                        user_emails = [user.email for user in thread.users] or [
                            "Unknown email"
                        ]
                        user_emails_str = ", ".join(user_emails)

                    prompt_row = [user_hashes_str]
                    if include_user_emails:
                        prompt_row.append(user_emails_str)
                    prompt_row.extend(
                        [
                            class_.id,
                            class_.name,
                            share_link_names,
                            share_tokens,
                            assistant_id,
                            assistant_name,
                            "system_prompt",
                            thread.id,
                            thread.created.astimezone(ZoneInfo("America/New_York"))
                            .replace(microsecond=0)
                            .isoformat(),
                            thread.instructions
                            if thread.instructions
                            else (
                                f"Thread-specific prompt unavailable, current assistant prompt:\n\n{assistant.instructions}"
                                if assistant
                                else "Unknown Prompt (Deleted Assistant)"
                            ),
                        ]
                    )
                    csvwriter.writerow(prompt_row)

                    after = None
                    if thread.version <= 2:
                        while True:
                            messages = await cli.beta.threads.messages.list(
                                thread_id=thread.thread_id,
                                after=after,
                                order="asc",
                            )

                            for message in messages.data:
                                row = [user_hashes_str]

                                if include_user_emails:
                                    row.append(user_emails_str)

                                row.extend(
                                    [
                                        class_.id,
                                        class_.name,
                                        share_link_names,
                                        share_tokens,
                                        assistant_id,
                                        assistant_name,
                                        message.role,
                                        thread.id,
                                        datetime.fromtimestamp(
                                            message.created_at, tz=timezone.utc
                                        )
                                        .astimezone(ZoneInfo("America/New_York"))
                                        .isoformat(),
                                        process_message_content(
                                            message.content, file_names
                                        ),
                                    ]
                                )
                                csvwriter.writerow(row)

                            if len(messages.data) == 0:
                                break
                            after = messages.data[-1].id
                    elif thread.version == 3:
                        display_say_snippets = (
                            thread.interaction_mode == InteractionMode.LECTURE_VIDEO
                        )
                        export_rows = await list_export_rows_v3(
                            session,
                            thread.id,
                            file_names,
                            display_say_snippets=display_say_snippets,
                        )

                        for role, created_at, content in export_rows:
                            row = [user_hashes_str]

                            if include_user_emails:
                                row.append(user_emails_str)

                            row.extend(
                                [
                                    class_.id,
                                    class_.name,
                                    share_link_names,
                                    share_tokens,
                                    assistant_id,
                                    assistant_name,
                                    role,
                                    thread.id,
                                    created_at.astimezone(ZoneInfo("America/New_York"))
                                    .replace(microsecond=0)
                                    .isoformat(),
                                    content,
                                ]
                            )
                            csvwriter.writerow(row)
                    else:
                        logger.exception(f"Unknown thread version: {thread.version}")
                        continue
            if not class_id:
                logger.warning(f"Found no classes with IDs {class_ids}")
                return

            csv_buffer.seek(0)

            file_name = f"thread_export_multiple_{requestor_id}_{datetime.now().isoformat()}.csv"
            await config.artifact_store.store.put(
                file_name, csv_buffer, "text/csv;charset=utf-8"
            )
            csv_buffer.close()

            tok = encode_auth_token(
                sub=json.dumps(
                    {
                        "user_id": requestor_id,
                        "download_name": file_name,
                    }
                ),
                expiry=config.artifact_store.download_link_expiration,
                nowfn=nowfn,
            )

            download_link = config.url(
                f"/api/v1/class/{class_id}/export/download?token={tok}"
            )

            export_opts = DownloadExport(
                class_name="multiple classes",
                email=requestor.email,
                link=download_link,
            )
            await send_export_download(
                config.email.sender,
                export_opts,
                expires=config.artifact_store.download_link_expiration,
            )
        except Exception as e:
            logger.exception(
                f"Error exporting threads for multiple classes ({class_ids}): {e}"
            )
            if requestor and requestor.email:
                try:
                    await send_export_failed(
                        config.email.sender,
                        DownloadExport(
                            class_name="multiple classes",
                            email=requestor.email,
                            link="",
                        ),
                    )
                except Exception as e:
                    logger.exception(
                        f"Error sending export failed email for multiple classes ({requestor.email}, {class_ids}): {e}"
                    )


async def export_class_threads(
    cli: openai.AsyncClient,
    class_id: str,
    user_id: int,
    nowfn: NowFn = utcnow,
    include_user_emails: bool = False,
    include_only_assistant_ids: list[int] | None = None,
    last_activity_after: datetime | None = None,
    last_activity_before: datetime | None = None,
) -> None:
    async with config.db.driver.async_session() as session:
        class_ = None
        user = None
        try:
            class_ = await models.Class.get_by_id(session, int(class_id))
            if not class_:
                raise ValueError(f"Class with ID {class_id} not found")

            user = await models.User.get_by_id(session, user_id)
            if not user:
                raise ValueError(f"User with ID {user_id} not found")

            csv_buffer = io.StringIO()
            csvwriter = csv.writer(csv_buffer)
            header = ["User ID"]
            if include_user_emails:
                header.append("User Email")
            header.extend(
                [
                    "Class ID",
                    "Class Name",
                    "Share Link Name",
                    "Share Token",
                    "Assistant ID",
                    "Assistant Name",
                    "Role",
                    "Thread ID",
                    "Created At",
                    "Content",
                ]
            )
            csvwriter.writerow(header)

            async for thread in models.Thread.get_thread_by_class_id(
                session,
                class_id=int(class_id),
                desc=False,
                include_only_assistant_ids=include_only_assistant_ids,
                last_activity_after=last_activity_after,
                last_activity_before=last_activity_before,
            ):
                (
                    assistant,
                    file_names,
                ) = await models.Thread.get_file_search_files_assistant(
                    session, thread.id
                )
                assistant_id = assistant.id if assistant else "Deleted Assistant"
                assistant_name = assistant.name if assistant else "Deleted Assistant"

                user_hashes_str = ""
                if thread.conversation_id and thread.conversation_id.strip():
                    user_hashes_str = thread.conversation_id
                else:
                    user_hashes_str = export_user_identifier(thread, class_)
                share_link_names, share_tokens = export_share_link_columns(thread)

                user_emails_str = "REDACTED"
                if include_user_emails:
                    user_emails = [user.email for user in thread.users] or [
                        "Unknown email"
                    ]
                    user_emails_str = ", ".join(user_emails)

                prompt_row = [user_hashes_str]
                if include_user_emails:
                    prompt_row.append(user_emails_str)
                prompt_row.extend(
                    [
                        class_.id,
                        class_.name,
                        share_link_names,
                        share_tokens,
                        assistant_id,
                        assistant_name,
                        "system_prompt",
                        thread.id,
                        thread.created.astimezone(ZoneInfo("America/New_York"))
                        .replace(microsecond=0)
                        .isoformat(),
                        thread.instructions
                        if thread.instructions
                        else (
                            f"Thread-specific prompt unavailable, current assistant prompt:\n\n{assistant.instructions}"
                            if assistant
                            else "Unknown Prompt (Deleted Assistant)"
                        ),
                    ]
                )
                csvwriter.writerow(prompt_row)

                after = None
                if thread.version <= 2:
                    while True:
                        messages = await cli.beta.threads.messages.list(
                            thread_id=thread.thread_id,
                            after=after,
                            order="asc",
                        )

                        for message in messages.data:
                            row = [user_hashes_str]

                            if include_user_emails:
                                row.append(user_emails_str)

                            row.extend(
                                [
                                    class_.id,
                                    class_.name,
                                    share_link_names,
                                    share_tokens,
                                    assistant_id,
                                    assistant_name,
                                    message.role,
                                    thread.id,
                                    datetime.fromtimestamp(
                                        message.created_at, tz=timezone.utc
                                    )
                                    .astimezone(ZoneInfo("America/New_York"))
                                    .isoformat(),
                                    process_message_content(
                                        message.content, file_names
                                    ),
                                ]
                            )
                            csvwriter.writerow(row)

                        if len(messages.data) == 0:
                            break
                        after = messages.data[-1].id
                elif thread.version == 3:
                    display_say_snippets = (
                        thread.interaction_mode == InteractionMode.LECTURE_VIDEO
                    )
                    export_rows = await list_export_rows_v3(
                        session,
                        thread.id,
                        file_names,
                        display_say_snippets=display_say_snippets,
                    )

                    for role, created_at, content in export_rows:
                        row = [user_hashes_str]

                        if include_user_emails:
                            row.append(user_emails_str)

                        row.extend(
                            [
                                class_.id,
                                class_.name,
                                share_link_names,
                                share_tokens,
                                assistant_id,
                                assistant_name,
                                role,
                                thread.id,
                                created_at.astimezone(ZoneInfo("America/New_York"))
                                .replace(microsecond=0)
                                .isoformat(),
                                content,
                            ]
                        )
                        csvwriter.writerow(row)
                else:
                    logger.exception(f"Unknown thread version: {thread.version}")
                    continue

            csv_buffer.seek(0)

            file_name = (
                f"thread_export_{class_id}_{user_id}_{datetime.now().isoformat()}.csv"
            )
            await config.artifact_store.store.put(
                file_name, csv_buffer, "text/csv;charset=utf-8"
            )
            csv_buffer.close()

            tok = encode_auth_token(
                sub=json.dumps(
                    {
                        "user_id": user_id,
                        "download_name": file_name,
                    }
                ),
                expiry=config.artifact_store.download_link_expiration,
                nowfn=nowfn,
            )

            download_link = config.url(
                f"/api/v1/class/{class_id}/export/download?token={tok}"
            )

            export_opts = DownloadExport(
                class_name=class_.name,
                email=user.email,
                link=download_link,
            )
            await send_export_download(
                config.email.sender,
                export_opts,
                expires=config.artifact_store.download_link_expiration,
            )
        except Exception as e:
            logger.exception(f"Error exporting threads for class {class_id}: {e}")
            if user and user.email:
                try:
                    await send_export_failed(
                        config.email.sender,
                        DownloadExport(
                            class_name=class_.name if class_ else "Unknown class",
                            email=user.email,
                            link="",
                        ),
                    )
                except Exception as e:
                    logger.exception(
                        f"Error sending export failed email for class {class_id}, user {user.email}: {e}"
                    )


def process_message_content(
    content: list[MessageContent], file_names: dict[str, str]
) -> str:
    """Process message content for CSV export. The end result is a single string with all the content combined.
    Images are replaced with their file names, and text is extracted from the content parts.
    File citations are replaced with their file names inside the text
    """
    processed_content = []
    for part in content:
        match part:
            case TextContentBlock():
                processed_content.append(
                    replace_annotations_in_text(text=part, file_names=file_names)
                )
            case ImageFileContentBlock():
                processed_content.append(
                    f"[Image file: {part.image_file.file_id if part.image_file else 'Unknown image file'}]"
                )
            case ImageURLContentBlock():
                processed_content.append(
                    f"[Image URL: {part.image_url.url if part.image_url else 'Unknown image URL'}]"
                )
            case _:
                logger.warning(f"Unknown content type: {part}")
    return "\n".join(processed_content)


def _format_message_uploads_v3(message: models.Message) -> str | None:
    attachment_names: dict[int, str | None] = {}
    attachment_tools: dict[int, set[str]] = {}

    for attachment in message.file_search_attachments:
        attachment_names.setdefault(attachment.id, attachment.name)
        attachment_tools.setdefault(attachment.id, set()).add("file_search")

    for attachment in message.code_interpreter_attachments:
        attachment_names.setdefault(attachment.id, attachment.name)
        attachment_tools.setdefault(attachment.id, set()).add("code_interpreter")

    if not attachment_tools:
        return None

    lines = ["[Uploads]"]
    for attachment_id, tools in sorted(
        attachment_tools.items(),
        key=lambda item: (_normalize_newlines(attachment_names.get(item[0])), item[0]),
    ):
        tool_labels = ", ".join(sorted(tools))
        lines.append(
            f"- {_normalize_newlines(attachment_names.get(attachment_id))} [{tool_labels}]"
        )

    return "\n".join(lines)


def _export_message_part_text_v3(
    message: models.Message,
    part: models.MessagePart,
    file_names: dict[str, str],
    class_id: int,
    thread_id: int,
    display_say_snippets: bool,
) -> str:
    text = replace_annotations_in_text_v3(
        part=part,
        file_names=file_names,
        class_id=class_id,
        thread_id=thread_id,
        message_id=message.id,
    )
    if (
        message.role == MessageRole.ASSISTANT
        and part.type == MessagePartType.OUTPUT_TEXT
    ):
        text = strip_followup_snippets(text or "")
    if (
        display_say_snippets
        and message.role == MessageRole.ASSISTANT
        and part.type == MessagePartType.OUTPUT_TEXT
    ):
        return transform_say_text(text, "display")
    return text


def process_message_content_v3(
    message: models.Message,
    file_names: dict[str, str],
    class_id: int,
    thread_id: int,
    display_say_snippets: bool = False,
) -> str:
    """Process message content for CSV export. The end result is a single string with all the content combined.
    Images are replaced with their file names, and text is extracted from the content parts.
    File citations are replaced with their file names inside the text
    """
    processed_content = []
    for part in message.content:
        match part.type:
            case MessagePartType.INPUT_TEXT:
                processed_content.append(
                    _export_message_part_text_v3(
                        message,
                        part,
                        file_names,
                        class_id,
                        thread_id,
                        display_say_snippets,
                    )
                )
            case MessagePartType.INPUT_IMAGE:
                processed_content.append(
                    f"[Image file: {part.input_image_file_id or 'Unknown image file'}]"
                )
            case MessagePartType.OUTPUT_TEXT:
                processed_content.append(
                    _export_message_part_text_v3(
                        message,
                        part,
                        file_names,
                        class_id,
                        thread_id,
                        display_say_snippets,
                    )
                )
            case MessagePartType.REFUSAL:
                processed_content.append(
                    f"[Refusal: {part.refusal or 'Unknown refusal'}]"
                )
            case _:
                logger.warning(f"Unknown content type: {part}")

    uploads = _format_message_uploads_v3(message)
    if uploads:
        processed_content.append(f"\n{uploads}")

    return "\n".join(processed_content)


def _normalize_newlines(value: str | None) -> str:
    return (value or "").replace("\r\n", "\n").replace("\r", "\n")


def _enum_value(value: object) -> str:
    return value.value if hasattr(value, "value") else str(value)


def _parse_json_string(value: str | None) -> object | None:
    if value is None:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _set_if_not_none(report: dict[str, object], key: str, value: object | None) -> None:
    if value is not None:
        report[key] = value


def _format_json_inline(value: str | None) -> str:
    parsed = _parse_json_string(value)
    return json.dumps(parsed)


def _format_mcp_server_call_content_v3(tool_call: models.ToolCall) -> str:
    mcp_server = tool_call.mcp_server_tool
    server_name = (
        mcp_server.display_name
        if mcp_server and mcp_server.display_name
        else tool_call.mcp_server_label
        or (mcp_server.server_label if mcp_server else None)
        or "Unknown server"
    )
    tool_name = tool_call.mcp_tool_name or "Unknown tool"
    arguments = _format_json_inline(tool_call.mcp_arguments)
    outputs = _format_json_inline(tool_call.mcp_output)
    return (
        "[MCP Server Call]\n"
        f"Called server: {server_name}\n"
        f"Used tool: {tool_name}\n\n"
        f"Call arguments: {arguments}\n"
        f"Tool outputs: {outputs}"
    )


def _format_mcp_list_tools_content_v3(tool_call: models.ToolCall) -> str:
    mcp_server = tool_call.mcp_server_tool
    server_name = (
        mcp_server.display_name
        if mcp_server and mcp_server.display_name
        else tool_call.mcp_server_label
        or (mcp_server.server_label if mcp_server else None)
        or "Unknown server"
    )
    tool_names = ", ".join(
        json.dumps(tool.name) for tool in tool_call.mcp_tools_listed if tool.name
    )
    tool_details = json.dumps(
        [
            {
                "name": tool.name,
                "description": tool.description,
                **(
                    {"input_schema": parsed_input_schema}
                    if (parsed_input_schema := _parse_json_string(tool.input_schema))
                    is not None
                    else {}
                ),
                **(
                    {"annotations": parsed_annotations}
                    if (parsed_annotations := _parse_json_string(tool.annotations))
                    is not None
                    else {}
                ),
            }
            for tool in tool_call.mcp_tools_listed
        ]
    )
    return (
        "[MCP List Tools Call]\n"
        f"Called server: {server_name}\n"
        f"Tools returned: {tool_names}\n\n"
        f"Tool details: {tool_details}"
    )


def _format_file_search_content_v3(tool_call: models.ToolCall) -> str:
    queries = _parse_json_string(tool_call.queries)
    formatted_queries = (
        ", ".join(json.dumps(query) for query in queries)
        if isinstance(queries, list)
        else ""
    )

    sections = [f"[File Search]\nQueries: {formatted_queries}"]
    for index, result in enumerate(tool_call.results):
        sections.append(
            "\n".join(
                [
                    f"[Results.{index + 1}]",
                    f"File name: {_normalize_newlines(result.filename) or 'Unknown file'}",
                    f"Relevancy score: {result.score if result.score is not None else 'Unknown'}",
                    f"Relevant excerpt: {_normalize_newlines(result.text)}",
                ]
            )
        )

    return "\n\n".join(sections)


def _format_web_search_content_v3(tool_call: models.ToolCall) -> str:
    sections: list[str] = []

    for action in tool_call.web_search_actions:
        match action.type:
            case WebSearchActionType.SEARCH:
                sources = [
                    (
                        f"- {json.dumps(_normalize_newlines(source.name))} | {source.url}"
                        if source.name
                        else f"- {source.url}"
                    )
                    for source in action.sources
                    if source.url
                ]
                section_lines = [
                    "[Web Search]",
                    "Action type: Search",
                    f"Query: {_normalize_newlines(action.query)}",
                ]
                if sources:
                    section_lines.extend(["", "Sources:", *sources])
                sections.append("\n".join(section_lines))
            case WebSearchActionType.OPEN_PAGE:
                sections.append(
                    "\n".join(
                        [
                            "[Web Search]",
                            "Action type: Open Page",
                            f"URL: {action.url or ''}",
                        ]
                    )
                )
            case WebSearchActionType.FIND:
                sections.append(
                    "\n".join(
                        [
                            "[Web Search]",
                            "Action type: Find",
                            f"URL: {action.url or ''}",
                            f"Pattern: {_normalize_newlines(action.pattern)}",
                        ]
                    )
                )

    return "\n\n".join(sections)


def _format_code_interpreter_content_v3(tool_call: models.ToolCall) -> str:
    output_lines: list[str] = []
    for output in tool_call.outputs:
        match output.output_type:
            case CodeInterpreterOutputType.LOGS:
                output_lines.append(f"Logs: {_normalize_newlines(output.logs)}")
            case CodeInterpreterOutputType.IMAGE:
                line = "Image: [Generated Image]"
                output_lines.append(line)

    outputs = "\n".join(output_lines) if output_lines else "None"
    return (
        "[Code Interpreter Call]\n"
        f"Code run:\n{_normalize_newlines(tool_call.code)}\n\n"
        f"Outputs:\n{outputs}"
    )


def process_tool_call_content_v3(tool_call: models.ToolCall) -> str:
    if tool_call.type == ToolCallType.CODE_INTERPRETER:
        return _format_code_interpreter_content_v3(tool_call)

    if tool_call.type == ToolCallType.FILE_SEARCH:
        return _format_file_search_content_v3(tool_call)

    if tool_call.type == ToolCallType.WEB_SEARCH:
        return _format_web_search_content_v3(tool_call)

    if tool_call.type == ToolCallType.MCP_SERVER:
        return _format_mcp_server_call_content_v3(tool_call)

    if tool_call.type == ToolCallType.MCP_LIST_TOOLS:
        return _format_mcp_list_tools_content_v3(tool_call)

    report: dict[str, object] = {
        "tool_call_id": tool_call.tool_call_id,
        "type": _enum_value(tool_call.type),
        "status": _enum_value(tool_call.status),
        "run_id": tool_call.run_id,
        "output_index": tool_call.output_index,
    }

    match tool_call.type:
        case _:
            logger.warning(f"Unknown tool call type for export: {tool_call.type}")

    _set_if_not_none(report, "error", _parse_json_string(tool_call.error))
    return json.dumps(report, indent=2, sort_keys=True)


def process_reasoning_content_v3(reasoning_step: models.ReasoningStep) -> str:
    summary = "\n".join(
        _normalize_newlines(part.summary_text)
        for part in sorted(
            reasoning_step.summary_parts,
            key=lambda part: (part.part_index, part.id or 0),
        )
        if part.summary_text
    )
    return (
        "[Reasoning]\n"
        f"Thought for {reasoning_step.thought_for or ''}\n"
        f"Summary: {summary or 'None generated'}"
    )


def build_export_rows_v3(
    messages: list[models.Message],
    tool_calls: list[models.ToolCall],
    reasoning_steps: list[models.ReasoningStep],
    class_id: int,
    thread_id: int,
    file_names: dict[str, str],
    display_say_snippets: bool = False,
) -> list[tuple[str, datetime, str]]:
    rows: list[tuple[int, datetime, str, str]] = []

    for message in messages:
        rows.append(
            (
                message.output_index,
                message.created,
                _enum_value(message.role),
                process_message_content_v3(
                    message,
                    file_names,
                    class_id,
                    thread_id,
                    display_say_snippets=display_say_snippets,
                ),
            )
        )

    for tool_call in tool_calls:
        rows.append(
            (
                tool_call.output_index,
                tool_call.created,
                MessageRole.ASSISTANT.value,
                process_tool_call_content_v3(tool_call),
            )
        )

    for reasoning_step in reasoning_steps:
        rows.append(
            (
                reasoning_step.output_index,
                reasoning_step.created,
                MessageRole.ASSISTANT.value,
                process_reasoning_content_v3(reasoning_step),
            )
        )

    rows.sort(key=lambda row: (row[0], row[1]))
    return [(role, created, content) for _, created, role, content in rows]


async def list_export_rows_v3(
    session: AsyncSession,
    thread_id: int,
    file_names: dict[str, str],
    display_say_snippets: bool = False,
) -> list[tuple[str, datetime, str]]:
    messages = [
        message
        async for message in models.Thread.list_all_messages_gen(session, thread_id)
    ]
    tool_calls = [
        tool_call
        async for tool_call in models.Thread.list_all_tool_calls_gen(session, thread_id)
    ]
    reasoning_steps = [
        reasoning_step
        async for reasoning_step in models.Thread.list_all_reasoning_steps_gen(
            session, thread_id
        )
    ]
    thread = await models.Thread.get_by_id(session, thread_id)
    if not thread:
        return []
    return build_export_rows_v3(
        messages,
        tool_calls,
        reasoning_steps,
        thread.class_id,
        thread_id,
        file_names,
        display_say_snippets=display_say_snippets,
    )


def replace_annotations_in_text(
    text: TextContentBlock, file_names: dict[str, str]
) -> str:
    updated_text = _normalize_newlines(text.text.value)
    for annotation in text.text.annotations:
        if isinstance(annotation, FileCitationAnnotation) and annotation.text:
            updated_text = updated_text.replace(
                annotation.text,
                f" [{file_names.get(annotation.file_citation.file_id, 'Unknown citation/Deleted Assistant')}] ",
            )
    return updated_text


def _annotation_download_url(
    annotation: models.Annotation, class_id: int, thread_id: int, message_id: int
) -> str | None:
    file_id = (
        annotation.vision_file_object_id
        if annotation.vision_file_object_id is not None
        else annotation.file_object_id
    )
    if file_id is None:
        return None
    return config.url(
        f"/api/v1/class/{class_id}/thread/{thread_id}/message/{message_id}/file/{file_id}"
    )


def replace_annotations_in_text_v3(
    part: models.MessagePart,
    file_names: dict[str, str],
    class_id: int,
    thread_id: int,
    message_id: int,
) -> str:
    updated_text = _normalize_newlines(part.text)
    for annotation in part.annotations:
        match annotation.type:
            case AnnotationType.FILE_PATH:
                updated_text += f"\n [File Path Annotation: {file_names.get(annotation.file_object_id, 'Unknown citation/Deleted Assistant')}] "
            case AnnotationType.FILE_CITATION:
                updated_text += f"\n [File Citation Annotation: {annotation.filename or 'Unknown file/Deleted Assistant'}] "
            case AnnotationType.CONTAINER_FILE_CITATION:
                annotation_label = (
                    annotation.filename or "Unknown file/Deleted Assistant"
                )
                annotation_url = _annotation_download_url(
                    annotation, class_id, thread_id, message_id
                )
                if annotation_url:
                    updated_text += f"\n [Code Interpreter Output File Annotation: {annotation_label} ({annotation_url})] "
                else:
                    updated_text += f"\n [Code Interpreter Output File Annotation: {annotation_label}] "
            case AnnotationType.URL_CITATION:
                updated_text += f"\n [URL Citation Annotation: {annotation.title or 'Unknown Website/Deleted Assistant'} ({annotation.url or 'Unknown URL/Deleted Assistant'})] "
    return updated_text


@overload
def get_openai_client(
    api_key: str,
    provider: Literal["openai"] = "openai",
    *,
    credential_id: int | None = None,
) -> openai.AsyncClient:
    raise NotImplementedError


@overload
def get_openai_client(
    api_key: str,
    *,
    provider: Literal["azure"],
    endpoint: str | None,
    credential_id: int | None = None,
) -> openai.AsyncAzureOpenAI:
    raise NotImplementedError


@overload
def get_openai_client(
    api_key: str,
    *,
    provider: Literal["azure"],
    endpoint: str | None,
    api_version: str | None,
    credential_id: int | None = None,
) -> openai.AsyncAzureOpenAI:
    raise NotImplementedError


@functools.cache
def get_openai_client(
    api_key, provider="openai", endpoint=None, api_version=None, *, credential_id=None
):
    """Create an OpenAI client instance with the provided configuration.

    This function creates either a standard OpenAI client or an Azure OpenAI client
    depending on the provider parameter.

    Args:
        api_key: The API key for authentication
        provider: The API provider - either "openai" or "azure"
        endpoint: The Azure endpoint URL (required if provider is "azure")
        api_version: The Azure API version (optional)
        credential_id: APIKey record ID, isolating scoped clients from other callers

    Returns:
        An AsyncClient instance for OpenAI or an AsyncAzureOpenAI instance for Azure

    Raises:
        ValueError: If api_key is empty, if provider is unknown, or if endpoint is missing for Azure
    """
    if not api_key:
        raise ValueError("API key is required")
    if provider == "azure":
        _api_version = api_version or "2025-03-01-preview"
        if not endpoint:
            raise ValueError("Azure client requires endpoint.")
        client = openai.AsyncAzureOpenAI(
            api_key=api_key, azure_endpoint=endpoint, api_version=_api_version
        )
    elif provider == "openai":
        client = openai.AsyncClient(api_key=api_key)
    else:
        raise ValueError(f"Unknown provider {provider}")
    if credential_id is not None:
        attach_credential_scope(
            client,
            api_key_id=credential_id,
            provider=provider,
            api_version=api_version,
        )
    return client
