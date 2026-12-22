from datetime import date, datetime
from enum import Enum, StrEnum, auto
from typing import Any, Generic, Literal, NotRequired, TypeVar, Union
from urllib.parse import urlparse
from typing_extensions import TypedDict, Annotated, TypeAlias

from openai.types.beta.threads import (
    ImageFileContentBlock,
    TextContentBlock,
    RefusalContentBlock,
    ImageURLContentBlock,
)
from openai.types.beta.threads.text import Text as OpenAIText
from openai.types.beta.threads.annotation import (
    FileCitationAnnotation,
    FilePathAnnotation,
)
from openai.types.beta.assistant_tool import AssistantTool as Tool
from openai.types.beta.threads import Message as OpenAIMessage
from openai.types.responses.response_output_text import AnnotationURLCitation
from openai.types.responses.response_function_web_search import (
    Action as WebSearchAction,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    SecretStr,
    ValidationError,
    computed_field,
    field_validator,
    model_serializer,
    model_validator,
)

from pingpong.authz.base import Relation
from pingpong.elevenlabs_defaults import (
    DEFAULT_ELEVENLABS_SIMILARITY_BOOST,
    DEFAULT_ELEVENLABS_SPEED,
    DEFAULT_ELEVENLABS_STABILITY,
    DEFAULT_ELEVENLABS_STYLE,
    DEFAULT_ELEVENLABS_USE_SPEAKER_BOOST,
)
from .gravatar import get_email_hash, get_gravatar_image
from .say_transform import split_manual_tts_pronunciation_text


LECTURE_MESSAGE_POSITION_HEADING = "## Lecture Message Position"
MESSAGE_METADATA_LECTURE_PLAYBACK_POSITION_MS_V1 = "lecture_playback_position_ms_v1"
MESSAGE_METADATA_LECTURE_SLIDE_NUMBER_V1 = "lecture_slide_number_v1"


class ElevenLabsTTSModel(StrEnum):
    FLASH_V2_5 = "eleven_flash_v2_5"
    V3 = "eleven_v3"
    MULTILINGUAL_V2 = "eleven_multilingual_v2"
    V3_CONVERSATIONAL = "eleven_v3_conversational"
    V4 = "eleven_v4"
    V4_TURBO = "eleven_v4_turbo"


class ElevenLabsTTSProfile(BaseModel):
    model: ElevenLabsTTSModel = ElevenLabsTTSModel.V3
    stability: float = Field(DEFAULT_ELEVENLABS_STABILITY, ge=0.0, le=1.0)
    similarity_boost: float = Field(DEFAULT_ELEVENLABS_SIMILARITY_BOOST, ge=0.0, le=1.0)
    clone_strength: float = Field(
        0.0, ge=0.0, le=1.0, exclude_if=lambda value: value == 0
    )
    use_speaker_boost: bool = DEFAULT_ELEVENLABS_USE_SPEAKER_BOOST
    style: float = Field(DEFAULT_ELEVENLABS_STYLE, ge=0.0, le=1.0)
    speed: float = Field(DEFAULT_ELEVENLABS_SPEED, ge=0.7, le=1.2)


class ElevenLabsConfig(BaseModel):
    version: Literal[1] = 1
    narration: ElevenLabsTTSProfile = Field(default_factory=ElevenLabsTTSProfile)
    knowledge_check: ElevenLabsTTSProfile = Field(default_factory=ElevenLabsTTSProfile)
    live_chat: ElevenLabsTTSProfile = Field(
        default_factory=lambda: ElevenLabsTTSProfile(
            model=ElevenLabsTTSModel.FLASH_V2_5
        )
    )


class Statistics(BaseModel):
    """Statistics about the system."""

    institutions: int
    classes: int
    users: int
    enrollments: int
    assistants: int
    threads: int
    files: int


class StatisticsResponse(BaseModel):
    """Statistics response."""

    statistics: Statistics


class ClassThreadCount(BaseModel):
    class_id: int
    class_name: str | None = None
    thread_count: int


class InstitutionClassThreadCountsResponse(BaseModel):
    institution_id: int
    classes: list[ClassThreadCount]


class ModelStatistics(BaseModel):
    model: str
    assistant_count: int


class ModelStatisticsResponse(BaseModel):
    statistics: list[ModelStatistics]


class RunDailyAssistantMessageModelStats(BaseModel):
    model: str | None
    total_runs: int
    runs_with_multiple_assistant_messages: int
    percentage: float


class RunDailyAssistantMessageAssistantStats(BaseModel):
    assistant_id: int | None
    assistant_name: str | None = None
    class_id: int | None = None
    class_name: str | None = None
    total_runs: int
    runs_with_multiple_assistant_messages: int
    percentage: float


class RunDailyAssistantMessageStats(BaseModel):
    date: date
    total_runs: int
    runs_with_multiple_assistant_messages: int
    percentage: float
    models: list[RunDailyAssistantMessageModelStats] | None = None
    assistants: list[RunDailyAssistantMessageAssistantStats] | None = None


class RunDailyAssistantMessageSummary(BaseModel):
    total_runs: int
    runs_with_multiple_assistant_messages: int
    percentage: float
    models: list[RunDailyAssistantMessageModelStats] | None = None
    assistants: list[RunDailyAssistantMessageAssistantStats] | None = None


class RunDailyAssistantMessageStatsResponse(BaseModel):
    statistics: list[RunDailyAssistantMessageStats]
    summary: RunDailyAssistantMessageSummary | None = None


class AssistantModelInfo(BaseModel):
    class_id: int
    class_name: str
    assistant_id: int
    assistant_name: str
    last_edited: datetime
    last_user_activity: datetime | None


class AssistantModelInfoResponse(BaseModel):
    model: str
    assistants: list[AssistantModelInfo]


class AssistantModelUpgradeRequest(BaseModel):
    deprecated_model: str
    replacement_model: str


class GenericStatus(BaseModel):
    status: str


class ManageAuthzRequest(BaseModel):
    grant: list[tuple[str, str, str]] = []
    revoke: list[tuple[str, str, str]] = []


class AuthzEntity(BaseModel):
    id: str | int | None = None
    type: str


class InspectAuthzTestResult(BaseModel):
    test: Literal["test"] = "test"
    verdict: bool


class InspectAuthzListResult(BaseModel):
    test: Literal["list"] = "list"
    list: list[int]


class InspectAuthzListResultPermissive(BaseModel):
    test: Literal["list"] = "list"
    list: list[int | str]


class InspectAuthzErrorResult(BaseModel):
    test: Literal["error"] = "error"
    error: str


InspectAuthzResult = Union[
    InspectAuthzTestResult,
    InspectAuthzListResult,
    InspectAuthzListResultPermissive,
    InspectAuthzErrorResult,
]


class InspectAuthz(BaseModel):
    subject: AuthzEntity
    relation: str
    object: AuthzEntity
    result: InspectAuthzResult


class InspectAuthzAllResult(BaseModel):
    result: list[Relation]


class AddEmailToUserRequest(BaseModel):
    current_email: str
    new_email: str


class MagicLoginRequest(BaseModel):
    email: str
    forward: str = "/"


class Profile(BaseModel):
    name: str | None
    email: str
    gravatar_id: str
    image_url: str

    @classmethod
    def from_email(cls, email: str) -> "Profile":
        """Return a profile from an email address."""
        hashed = get_email_hash(email)
        return cls(
            name=None,
            email=email,
            gravatar_id=hashed,
            image_url=get_gravatar_image(email) if email else "",
        )

    @classmethod
    def from_user(cls, user: "User") -> "Profile":
        """Return a profile from an email address and name."""
        hashed = get_email_hash(user.email) if user.email else ""
        name = (
            user.display_name
            if user.display_name
            else " ".join(filter(None, [user.first_name, user.last_name])) or user.email
        )
        return cls(
            name=name,
            email=user.email,
            gravatar_id=hashed,
            image_url=get_gravatar_image(user.email) if user.email else "",
        )


class UserState(Enum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    BANNED = "banned"


class UserNameMixin:
    email: str | None
    first_name: str | None
    last_name: str | None
    display_name: str | None

    @computed_field  # type: ignore
    @property
    def name(self) -> str | None:
        """Return some kind of name for the user."""
        if self.display_name:
            return self.display_name
        parts = [name for name in [self.first_name, self.last_name] if name]
        if not parts:
            return self.email
        return " ".join(parts)

    @computed_field  # type: ignore
    @property
    def has_real_name(self) -> bool:
        """Return whether we have a name to display for a user."""
        return bool(self.display_name or self.first_name or self.last_name)


class MergedUserTuple(BaseModel):
    current_user_id: int
    merged_user_id: int


class ExternalLoginProvider(BaseModel):
    id: int
    name: str
    display_name: str | None
    description: str | None

    model_config = ConfigDict(
        from_attributes=True,
    )


class ExternalLoginProviders(BaseModel):
    providers: list[ExternalLoginProvider]

    model_config = ConfigDict(
        from_attributes=True,
    )


class ExternalLoginLookupItem(BaseModel):
    identifier: str = Field(..., min_length=1)
    provider: str | None = None
    provider_id: int | None = None

    @model_validator(mode="after")
    def _validate_provider_fields(self) -> "ExternalLoginLookupItem":
        has_provider = bool(self.provider and self.provider.strip())
        has_provider_id = self.provider_id is not None
        if not has_provider and not has_provider_id:
            raise ValueError("provider or provider_id is required")
        return self


class UpdateExternalLoginProvider(BaseModel):
    display_name: str | None
    description: str | None

    model_config = ConfigDict(
        from_attributes=True,
    )


class ExternalLogin(BaseModel):
    id: int
    provider: str
    identifier: str
    provider_obj: ExternalLoginProvider

    model_config = ConfigDict(
        from_attributes=True,
    )


class ExternalLogins(BaseModel):
    user_id: int
    external_logins: list[ExternalLogin]


class User(BaseModel, UserNameMixin):
    id: int
    state: UserState
    created: datetime
    updated: datetime | None

    model_config = ConfigDict(
        from_attributes=True,
    )


class File(BaseModel):
    id: int
    name: str
    content_type: str
    file_id: str
    vision_obj_id: int | None = None
    file_search_file_id: str | None = None
    code_interpreter_file_id: str | None = None
    vision_file_id: str | None = None
    private: bool | None
    uploader_id: int | None
    created: datetime
    updated: datetime | None
    image_description: str | None = None

    model_config = ConfigDict(
        from_attributes=True,
    )


class Files(BaseModel):
    files: list[File]

    model_config = ConfigDict(
        from_attributes=True,
    )


class AssistantFiles(BaseModel):
    code_interpreter_files: list[File]
    file_search_files: list[File]

    model_config = ConfigDict(
        from_attributes=True,
    )


class AssistantFilesResponse(BaseModel):
    files: AssistantFiles

    model_config = ConfigDict(
        from_attributes=True,
    )


FileUploadPurpose = Union[
    Literal["assistants"],
    Literal["vision"],
    Literal["fs_ci_multimodal"],
    Literal["fs_multimodal"],
    Literal["ci_multimodal"],
]


class VectorStore(BaseModel):
    id: int
    vector_store_id: str
    type: str
    class_id: int
    uploader_id: int
    expires_at: datetime | None
    created: datetime
    updated: datetime | None

    model_config = ConfigDict(
        from_attributes=True,
    )


class VectorStoreDeleteResponse(BaseModel):
    vector_store_id: str
    deleted_file_ids: list[int]

    model_config = ConfigDict(
        from_attributes=True,
    )


class VectorStoreType(Enum):
    ASSISTANT = "assistant"
    THREAD = "thread"


class ModerationCheckStatus(StrEnum):
    PENDING = "pending"
    PASSED = "passed"
    FLAGGED = "flagged"
    ERRORED = "errored"
    CANCELLED = "cancelled"


class ExternalPrincipalTier(StrEnum):
    ANONYMOUS = "anonymous"
    REGISTERED = "registered"


class InteractionMode(StrEnum):
    CHAT = "chat"
    VOICE = "voice"
    LECTURE_VIDEO = "lecture_video"
    LECTURE_SLIDES = "lecture_slides"


class RealtimeEagerness(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    AUTO = "auto"


class RealtimeVadMode(StrEnum):
    SEMANTIC_VAD = "semantic_vad"
    SERVER_VAD = "server_vad"


class RealtimeNoiseReduction(StrEnum):
    NEAR_FIELD = "near_field"
    FAR_FIELD = "far_field"
    NONE = "none"


class RealtimeTranscriptionModel(StrEnum):
    WHISPER_1 = "whisper-1"
    GPT_REALTIME_WHISPER = "gpt-realtime-whisper"


class RealtimeVoice(StrEnum):
    ALLOY = "alloy"
    ASH = "ash"
    BALLAD = "ballad"
    CORAL = "coral"
    ECHO = "echo"
    SAGE = "sage"
    SHIMMER = "shimmer"
    VERSE = "verse"
    MARIN = "marin"
    CEDAR = "cedar"


class LectureVideoStatus(StrEnum):
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class LectureVideoQuestionType(StrEnum):
    SINGLE_SELECT = "single_select"
    OPEN_ENDED = "open_ended"


class LectureSlideQuestionType(StrEnum):
    SINGLE_SELECT = "single_select"
    OPEN_ENDED = "open_ended"


class LectureSlideQuestionDraftMode(StrEnum):
    COMPLETE = "complete"
    PARTIAL = "partial"
    MARKER = "marker"


class LectureVideoNarrationStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class LectureSlideDeckStatus(StrEnum):
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class LectureSlideNarrationStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class LectureSlideContentKind(StrEnum):
    SLIDE = "slide"
    IMAGE = "image"
    GIF = "gif"
    VIDEO = "video"


class LectureVideoProcessingStage(StrEnum):
    MANIFEST_GENERATION = "manifest_generation"
    NARRATION = "narration"


class LectureSlideProcessingStage(StrEnum):
    SLIDE_ASSET_EXTRACTION = "slide_asset_extraction"
    NARRATION_TEXT = "narration_text"
    NARRATION_AUDIO = "narration_audio"
    NARRATION_TRANSCRIPTION = "narration_transcription"
    MANIFEST_GENERATION = "manifest_generation"
    COMPOSITE_ARTIFACTS = "composite_artifacts"


class LectureSlideTranslationStage(StrEnum):
    TRANSLATION_TEXT = "translation_text"
    NARRATION_AUDIO = "narration_audio"
    COMPOSITE_ARTIFACTS = "composite_artifacts"


class LectureSlideTranslationStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


class LectureVideoProcessingRunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class LectureSlideProcessingRunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class LectureSlideTranslationRunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class LectureVideoProcessingCancelReason(StrEnum):
    ASSISTANT_DETACHED = "assistant_detached"
    ASSISTANT_DELETED = "assistant_deleted"
    LECTURE_VIDEO_DELETED = "lecture_video_deleted"
    MANUAL_MANIFEST_REPLACED = "manual_manifest_replaced"


class LectureSlideProcessingCancelReason(StrEnum):
    ASSISTANT_DETACHED = "assistant_detached"
    ASSISTANT_DELETED = "assistant_deleted"
    LECTURE_SLIDE_DECK_DELETED = "lecture_slide_deck_deleted"
    SUPERSEDED_BY_EARLIER_STAGE = "superseded_by_earlier_stage"


class LectureVideoSessionState(StrEnum):
    PLAYING = "playing"
    AWAITING_ANSWER = "awaiting_answer"
    AWAITING_POST_ANSWER_RESUME = "awaiting_post_answer_resume"
    COMPLETED = "completed"


class LectureVideoInteractionEventType(StrEnum):
    SESSION_INITIALIZED = "session_initialized"
    QUESTION_PRESENTED = "question_presented"
    ANSWER_SUBMITTED = "answer_submitted"
    VIDEO_RESUMED = "video_resumed"
    VIDEO_PAUSED = "video_paused"
    VIDEO_SEEKED = "video_seeked"
    VIDEO_ENDED = "video_ended"
    SESSION_COMPLETED = "session_completed"


class InteractiveLessonSessionState(StrEnum):
    PLAYING = "playing"
    AWAITING_ANSWER = "awaiting_answer"
    AWAITING_POST_ANSWER_RESUME = "awaiting_post_answer_resume"
    COMPLETED = "completed"


class InteractiveLessonInteractionEventType(StrEnum):
    SESSION_INITIALIZED = "session_initialized"
    QUESTION_PRESENTED = "question_presented"
    ANSWER_SUBMITTED = "answer_submitted"
    LESSON_RESUMED = "lesson_resumed"
    LESSON_PAUSED = "lesson_paused"
    LESSON_SEEKED = "lesson_seeked"
    LESSON_ENDED = "lesson_ended"
    SESSION_COMPLETED = "session_completed"
    LANGUAGE_CHANGED = "language_changed"


class InteractiveLessonOptionPrompt(BaseModel):
    id: int
    option_text: str


class InteractiveLessonQuestionPrompt(BaseModel):
    id: int
    type: str
    allow_skip: bool = False
    question_text: str
    intro_text: str
    stop_offset_ms: int = Field(..., ge=0)
    intro_narration_id: int | None = None
    options: list[InteractiveLessonOptionPrompt]


class InteractiveLessonQuestionMarker(BaseModel):
    id: int
    stop_offset_ms: int = Field(..., ge=0)


class InteractiveLessonContinuation(BaseModel):
    option_id: int | None = None
    correct_option_id: int | None = None
    post_answer_text: str | None = None
    post_answer_narration_id: int | None = None
    resume_offset_ms: int
    next_question: InteractiveLessonQuestionPrompt | None = None
    complete: bool = False


class InteractiveLessonSessionController(BaseModel):
    has_control: bool = False
    has_active_controller: bool = False
    lease_expires_at: datetime | None = None
    lease_duration_ms: int | None = Field(None, ge=0)

    @model_validator(mode="after")
    def validate_controller_state(self) -> "InteractiveLessonSessionController":
        if not self.has_active_controller:
            if self.has_control:
                raise ValueError(
                    "has_control must be false when there is no active controller"
                )
            if self.lease_expires_at is not None:
                raise ValueError(
                    "lease_expires_at must be null when there is no active controller"
                )
            if self.lease_duration_ms is not None:
                raise ValueError(
                    "lease_duration_ms must be null when there is no active controller"
                )
            return self

        if self.lease_expires_at is None:
            raise ValueError(
                "lease_expires_at is required when there is an active controller"
            )
        if self.lease_duration_ms is None:
            raise ValueError(
                "lease_duration_ms is required when there is an active controller"
            )
        return self


class InteractiveLessonSession(BaseModel):
    check_attempt_id: int | None = None
    check_outcome: str | None = None
    state: InteractiveLessonSessionState
    lesson_chat_available: bool = False
    playback_rate_min: float = Field(..., gt=0)
    playback_rate_max: float = Field(..., gt=0)
    playback_rate_step: float = Field(..., gt=0)
    timeline_bypass_enabled: bool = False
    last_known_offset_ms: int | None = None
    furthest_offset_ms: int | None = Field(None, ge=0)
    latest_interaction_at: datetime | None = None
    current_question: InteractiveLessonQuestionPrompt | None = None
    current_continuation: InteractiveLessonContinuation | None = None
    question_markers: list[InteractiveLessonQuestionMarker] = Field(
        default_factory=list
    )
    state_version: int = Field(..., ge=1)
    controller: InteractiveLessonSessionController


class InteractiveLessonControlAcquireResponse(BaseModel):
    controller_session_id: str
    interactive_lesson_session: InteractiveLessonSession


class InteractiveLessonControlReleaseRequest(BaseModel):
    controller_session_id: str = Field(..., min_length=1)


class InteractiveLessonControlReleaseResponse(BaseModel):
    interactive_lesson_session: InteractiveLessonSession


class InteractiveLessonControlRenewRequest(BaseModel):
    controller_session_id: str = Field(..., min_length=1)


class InteractiveLessonControlRenewResponse(BaseModel):
    lease_expires_at: datetime
    lease_duration_ms: int = Field(..., ge=0)


class InteractiveLessonInteractionRequestBase(BaseModel):
    controller_session_id: str = Field(..., min_length=1)
    expected_state_version: int = Field(..., ge=1)
    idempotency_key: str = Field(..., min_length=1, max_length=255)

    @field_validator("idempotency_key")
    @classmethod
    def validate_idempotency_key(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("idempotency_key must not be empty")
        return value


class InteractiveLessonQuestionPresentedRequest(
    InteractiveLessonInteractionRequestBase
):
    type: Literal["question_presented"]
    question_id: int
    offset_ms: int = Field(..., ge=0)


class InteractiveLessonAnswerSubmittedRequest(InteractiveLessonInteractionRequestBase):
    type: Literal["answer_submitted"]
    question_id: int
    option_id: int | None = None
    skip: bool = False


class InteractiveLessonResumedRequest(InteractiveLessonInteractionRequestBase):
    type: Literal["lesson_resumed"]
    offset_ms: int = Field(..., ge=0)


class InteractiveLessonPausedRequest(InteractiveLessonInteractionRequestBase):
    type: Literal["lesson_paused"]
    offset_ms: int = Field(..., ge=0)


class InteractiveLessonSeekedRequest(InteractiveLessonInteractionRequestBase):
    type: Literal["lesson_seeked"]
    from_offset_ms: int = Field(..., ge=0)
    to_offset_ms: int = Field(..., ge=0)


class InteractiveLessonEndedRequest(InteractiveLessonInteractionRequestBase):
    type: Literal["lesson_ended"]
    offset_ms: int = Field(..., ge=0)


class InteractiveLessonLanguageChangedRequest(InteractiveLessonInteractionRequestBase):
    type: Literal["language_changed"]
    language_code: str = Field(..., min_length=1, max_length=16)


InteractiveLessonInteractionRequest: TypeAlias = Annotated[
    Union[
        InteractiveLessonQuestionPresentedRequest,
        InteractiveLessonAnswerSubmittedRequest,
        InteractiveLessonResumedRequest,
        InteractiveLessonPausedRequest,
        InteractiveLessonSeekedRequest,
        InteractiveLessonEndedRequest,
        InteractiveLessonLanguageChangedRequest,
    ],
    Field(discriminator="type"),
]


class InteractiveLessonInteractionResponse(BaseModel):
    interactive_lesson_session: InteractiveLessonSession


class LectureSlidePageView(BaseModel):
    id: int
    position: int
    content_kind: LectureSlideContentKind = LectureSlideContentKind.SLIDE
    video_muted: bool = False
    source_page_number: int | None = Field(None, ge=0)
    start_offset_ms: int | None = Field(None, ge=0)
    end_offset_ms: int | None = Field(None, ge=0)
    image_url: str | None = None
    image_stored_object_id: int | None = None
    media_stored_object_id: int | None = None
    media_url: str | None = None
    media_content_type: str | None = None
    media_filename: str | None = None
    media_has_audio: bool | None = None
    media_duration_ms: int | None = Field(None, ge=0)
    media_width_px: int | None = Field(None, ge=1)
    media_height_px: int | None = Field(None, ge=1)
    narration_url: str | None = None
    narration_duration_ms: int | None = Field(None, ge=0)
    user_notes: str | None = None
    narration_text: str | None = None


class LectureSlideEditorPageView(LectureSlidePageView):
    title: str | None = None
    extracted_text: str | None = None
    image_description: str | None = None


class LectureSlideQuestionOptionView(BaseModel):
    id: int
    option_text: str
    post_answer_text: str | None = None
    continue_slide_position: int | None = Field(None, ge=0)
    continue_slide_offset_ms: int | None = Field(None, ge=0)
    continue_offset_ms: int | None = Field(None, ge=0)
    correct: bool = False


class LectureSlideQuestionView(BaseModel):
    id: int
    position: int
    slide_position: int = Field(..., ge=0)
    slide_offset_ms: int = Field(..., ge=0)
    stop_offset_ms: int = Field(..., ge=0)
    type: LectureSlideQuestionType
    passing_criteria: str | None = Field(None, max_length=5000)
    allow_skip: bool = False
    question_text: str
    intro_text: str
    options: list[LectureSlideQuestionOptionView] = Field(default_factory=list)


class LectureSlideDeckView(BaseModel):
    id: int
    display_name: str
    total_duration_ms: int | None = Field(None, ge=0)
    pages: list[LectureSlidePageView] = Field(default_factory=list)
    continuous_narration_url: str | None = None
    captions_url: str | None = None


class AnonymousLink(BaseModel):
    id: int
    name: str | None
    share_token: str
    active: bool
    activated_at: datetime | None
    revoked_at: datetime | None


class AnonymousLinkResponse(BaseModel):
    link: AnonymousLink

    model_config = ConfigDict(
        from_attributes=True,
    )


class LectureVideoManifestOptionV1(BaseModel):
    option_text: str = Field(..., min_length=1)
    post_answer_text: str
    post_answer_tts_text: str | None = Field(None, exclude=True)
    continue_offset_ms: int = Field(..., ge=0)
    correct: bool

    @field_validator("post_answer_text")
    @classmethod
    def validate_post_answer_pronunciation(cls, value: str) -> str:
        split_manual_tts_pronunciation_text(value)
        return value


class LectureVideoManifestQuestionV1(BaseModel):
    type: LectureVideoQuestionType
    passing_criteria: str | None = Field(None, max_length=5000)
    allow_skip: bool = False
    question_text: str = Field(..., min_length=1)
    intro_text: str
    intro_tts_text: str | None = Field(None, exclude=True)
    stop_offset_ms: int = Field(..., ge=0)
    options: list[LectureVideoManifestOptionV1] = Field(default_factory=list)

    @field_validator("intro_text")
    @classmethod
    def validate_intro_pronunciation(cls, value: str) -> str:
        split_manual_tts_pronunciation_text(value)
        return value

    @model_validator(mode="after")
    def validate_options(self):
        if self.type.value == "open_ended":
            if (
                not (self.passing_criteria or "").strip()
                or not self.question_text.strip()
            ):
                raise ValueError(
                    "Open-ended checks need a question and passing criteria."
                )
            if self.options:
                raise ValueError("Open-ended checks cannot have answer options.")
            if not self.intro_text.strip():
                self.intro_text = self.question_text
            return self
        if not self.options:
            raise ValueError("Single-select questions need at least one option.")
        if len(self.options) == 1:
            self.options[0].correct = False
        correct_count = sum(1 for option in self.options if option.correct)
        if correct_count > 1:
            raise ValueError(
                "Single-select questions must have at most one correct option."
            )
        return self

    @model_serializer(mode="wrap")
    def serialize_question(self, handler):
        data = handler(self)
        if self.type != LectureVideoQuestionType.OPEN_ENDED:
            data.pop("passing_criteria", None)
            data.pop("allow_skip", None)
        return data


class LectureVideoManifestBase(BaseModel):
    questions: list[LectureVideoManifestQuestionV1] = Field(..., min_length=1)


class LectureVideoManifestV1(LectureVideoManifestBase):
    version: Literal[1] = 1

    @model_validator(mode="after")
    def validate_no_open_ended_questions(self):
        if any(
            question.type == LectureVideoQuestionType.OPEN_ENDED
            for question in self.questions
        ):
            raise ValueError(
                "Open-ended checks need lesson chat, which version 1 manifests do not support."
            )
        return self


class LectureVideoManifestWordV2(BaseModel):
    id: str = Field(..., min_length=1)
    word: str = Field(..., min_length=1)
    start: int | float = Field(..., ge=0)
    end: int | float = Field(..., ge=0)

    @model_validator(mode="after")
    def validate_range(self) -> "LectureVideoManifestWordV2":
        if self.end < self.start:
            raise ValueError("end must be greater than or equal to start")
        return self


class LectureVideoManifestV2(LectureVideoManifestBase):
    version: Literal[2] = 2
    word_level_transcription: list[LectureVideoManifestWordV2] = Field(
        ..., min_length=1
    )


class LectureVideoManifestWordV3(BaseModel):
    join_left: bool = Field(default=False, exclude_if=lambda value: not value)
    id: str = Field(..., min_length=1)
    word: str = Field(..., min_length=1)
    start_offset_ms: int = Field(..., ge=0)
    end_offset_ms: int = Field(..., ge=0)

    @model_validator(mode="after")
    def validate_range(self) -> "LectureVideoManifestWordV3":
        if self.end_offset_ms < self.start_offset_ms:
            raise ValueError(
                "end_offset_ms must be greater than or equal to start_offset_ms"
            )
        return self


class LectureVideoManifestVideoDescriptionV3(BaseModel):
    start_offset_ms: int = Field(..., ge=0)
    end_offset_ms: int = Field(..., ge=0)
    description: str = Field(..., min_length=1)

    @model_validator(mode="after")
    def validate_range(self) -> "LectureVideoManifestVideoDescriptionV3":
        if self.end_offset_ms < self.start_offset_ms:
            raise ValueError(
                "end_offset_ms must be greater than or equal to start_offset_ms"
            )
        return self


class LectureVideoManifestSummaryCheckpointV4(BaseModel):
    end_offset_ms: int = Field(..., ge=0)
    summary: str = Field(..., min_length=1)

    @field_validator("summary")
    @classmethod
    def strip_summary(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("summary must not be empty")
        return value


class LectureVideoManifestMomentContextV4(BaseModel):
    center_offset_ms: int = Field(..., ge=0)
    start_offset_ms: int = Field(..., ge=0)
    end_offset_ms: int = Field(..., ge=0)
    before: str = Field(..., min_length=1)
    at: str = Field(..., min_length=1)
    after: str = Field(..., min_length=1)

    @field_validator("before", "at", "after")
    @classmethod
    def strip_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("context text must not be empty")
        return value

    @model_validator(mode="after")
    def validate_range(self) -> "LectureVideoManifestMomentContextV4":
        if not self.start_offset_ms <= self.center_offset_ms <= self.end_offset_ms:
            raise ValueError(
                "start_offset_ms <= center_offset_ms <= end_offset_ms is required"
            )
        return self


class LectureSlideContextSlideV5(BaseModel):
    slide_position: int = Field(..., ge=0)
    title: str = ""
    start_offset_ms: int | None = Field(None, ge=0)
    end_offset_ms: int | None = Field(None, ge=0)
    visible_text: str = ""
    visual_context: str = ""
    narration_summary: str = ""
    key_points: list[str] = Field(default_factory=list)
    diagrams: list[str] = Field(default_factory=list)
    equations_or_symbols: list[str] = Field(default_factory=list)

    @field_validator(
        "title",
        "visible_text",
        "visual_context",
        "narration_summary",
        mode="after",
    )
    @classmethod
    def strip_text_field(cls, value: str) -> str:
        return value.strip()

    @field_validator("key_points", "diagrams", "equations_or_symbols", mode="after")
    @classmethod
    def strip_text_list(cls, value: list[str]) -> list[str]:
        return [item.strip() for item in value if item.strip()]

    @model_validator(mode="after")
    def validate_range(self) -> "LectureSlideContextSlideV5":
        if (
            self.start_offset_ms is not None
            and self.end_offset_ms is not None
            and self.end_offset_ms < self.start_offset_ms
        ):
            raise ValueError(
                "end_offset_ms must be greater than or equal to start_offset_ms"
            )
        return self


class LectureSlideContextSummaryCheckpointV5(BaseModel):
    end_offset_ms: int = Field(..., ge=0)
    end_slide_position: int = Field(..., ge=0)
    summary: str = Field(..., min_length=1)

    @field_validator("summary")
    @classmethod
    def strip_summary(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("summary must not be empty")
        return value


class LectureSlideContextMomentV5(BaseModel):
    start_offset_ms: int = Field(..., ge=0)
    center_offset_ms: int = Field(..., ge=0)
    end_offset_ms: int = Field(..., ge=0)
    slide_position: int = Field(..., ge=0)
    before: str = Field(..., min_length=1)
    at: str = Field(..., min_length=1)
    after: str = Field(..., min_length=1)

    @field_validator("before", "at", "after")
    @classmethod
    def strip_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("context text must not be empty")
        return value

    @model_validator(mode="after")
    def validate_range(self) -> "LectureSlideContextMomentV5":
        if not self.start_offset_ms <= self.center_offset_ms <= self.end_offset_ms:
            raise ValueError(
                "start_offset_ms <= center_offset_ms <= end_offset_ms is required"
            )
        return self


class LectureSlideContextV5(BaseModel):
    version: Literal[5] = 5
    deck_summary: str = Field(..., min_length=1)
    slides: list[LectureSlideContextSlideV5] = Field(..., min_length=1)
    summary_checkpoints: list[LectureSlideContextSummaryCheckpointV5] = Field(
        ..., min_length=1
    )
    moment_contexts: list[LectureSlideContextMomentV5] = Field(..., min_length=1)

    @field_validator("deck_summary")
    @classmethod
    def strip_deck_summary(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("deck_summary must not be empty")
        return value

    @model_validator(mode="after")
    def normalize_context_arrays(self) -> "LectureSlideContextV5":
        self.slides = sorted(
            {slide.slide_position: slide for slide in self.slides}.values(),
            key=lambda item: item.slide_position,
        )
        self.summary_checkpoints = sorted(
            {
                checkpoint.end_offset_ms: checkpoint
                for checkpoint in self.summary_checkpoints
            }.values(),
            key=lambda item: item.end_offset_ms,
        )
        self.moment_contexts = sorted(
            {
                moment.center_offset_ms: moment for moment in self.moment_contexts
            }.values(),
            key=lambda item: item.center_offset_ms,
        )
        return self


def normalize_lecture_video_manifest_v4_context_arrays(
    summary_checkpoints: list[LectureVideoManifestSummaryCheckpointV4],
    moment_contexts: list[LectureVideoManifestMomentContextV4],
) -> tuple[
    list[LectureVideoManifestSummaryCheckpointV4],
    list[LectureVideoManifestMomentContextV4],
]:
    summary_checkpoints = sorted(
        {
            checkpoint.end_offset_ms: checkpoint for checkpoint in summary_checkpoints
        }.values(),
        key=lambda item: item.end_offset_ms,
    )
    moment_contexts = sorted(
        {moment.center_offset_ms: moment for moment in moment_contexts}.values(),
        key=lambda item: item.center_offset_ms,
    )
    if not summary_checkpoints:
        raise ValueError("summary_checkpoints must not be empty")
    if not moment_contexts:
        raise ValueError("moment_contexts must not be empty")
    return summary_checkpoints, moment_contexts


class LectureVideoManifestV3(LectureVideoManifestBase):
    version: Literal[3] = 3
    word_level_transcription: list[LectureVideoManifestWordV3] = Field(
        ..., min_length=1
    )
    video_descriptions: list[LectureVideoManifestVideoDescriptionV3] = Field(
        ..., min_length=1
    )

    @model_validator(mode="after")
    def order_video_descriptions(self) -> "LectureVideoManifestV3":
        self.video_descriptions = sorted(
            self.video_descriptions,
            key=lambda item: (item.start_offset_ms, item.end_offset_ms),
        )
        return self


class LectureVideoManifestV4(LectureVideoManifestBase):
    version: Literal[4] = 4
    word_level_transcription: list[LectureVideoManifestWordV3] = Field(
        ..., min_length=1
    )
    summary_checkpoints: list[LectureVideoManifestSummaryCheckpointV4] = Field(
        ..., min_length=1
    )
    moment_contexts: list[LectureVideoManifestMomentContextV4] = Field(
        ..., min_length=1
    )

    @model_validator(mode="after")
    def normalize_context_arrays(self) -> "LectureVideoManifestV4":
        self.summary_checkpoints, self.moment_contexts = (
            normalize_lecture_video_manifest_v4_context_arrays(
                self.summary_checkpoints,
                self.moment_contexts,
            )
        )
        return self


LectureVideoManifest: TypeAlias = (
    LectureVideoManifestV1
    | LectureVideoManifestV2
    | LectureVideoManifestV3
    | LectureVideoManifestV4
)


def _looks_like_lecture_video_manifest_v4(value: dict[str, Any]) -> bool:
    return "summary_checkpoints" in value or "moment_contexts" in value


def _looks_like_lecture_video_manifest_v3(value: dict[str, Any]) -> bool:
    # video_descriptions is V3-only, so prefer that explicit marker before
    # checking transcript word shape.
    if "video_descriptions" in value:
        return True
    words = value.get("word_level_transcription")
    if not isinstance(words, list):
        return False
    return any(
        isinstance(word, dict)
        and ("start_offset_ms" in word and "end_offset_ms" in word)
        for word in words
    )


def _lecture_video_manifest_error_detail(exc: ValidationError) -> str:
    errors = []
    for error in exc.errors():
        loc = ".".join(str(part) for part in error["loc"])
        errors.append(f"{loc}: {error['msg']}")
    return "; ".join(errors)


def validate_lecture_video_manifest(
    lecture_video_manifest: LectureVideoManifest | Any | None,
) -> LectureVideoManifest | None:
    if lecture_video_manifest is None or isinstance(
        lecture_video_manifest,
        (
            LectureVideoManifestV1,
            LectureVideoManifestV2,
            LectureVideoManifestV3,
            LectureVideoManifestV4,
        ),
    ):
        return lecture_video_manifest
    try:
        version = (
            lecture_video_manifest.get("version")
            if isinstance(lecture_video_manifest, dict)
            else None
        )
        if version == 4 or (
            version is None
            # V4 is inferred only from V4-only context fields. Explicit
            # versioned payloads still validate against their own contract.
            and isinstance(lecture_video_manifest, dict)
            and _looks_like_lecture_video_manifest_v4(lecture_video_manifest)
        ):
            return LectureVideoManifestV4.model_validate(lecture_video_manifest)
        if version == 3 or (
            version is None
            # Only infer V3 for legacy manifests without an explicit version;
            # explicit versioned payloads should validate against that contract.
            and isinstance(lecture_video_manifest, dict)
            and _looks_like_lecture_video_manifest_v3(lecture_video_manifest)
        ):
            return LectureVideoManifestV3.model_validate(lecture_video_manifest)
        if version == 2 or (
            version is None
            and isinstance(lecture_video_manifest, dict)
            and "word_level_transcription" in lecture_video_manifest
        ):
            return LectureVideoManifestV2.model_validate(lecture_video_manifest)
        return LectureVideoManifestV1.model_validate(lecture_video_manifest)
    except ValidationError as exc:
        raise ValueError(
            "Invalid lecture video manifest. "
            f"{_lecture_video_manifest_error_detail(exc)}"
        ) from exc


def _validate_lecture_video_manifest(
    lecture_video_manifest: LectureVideoManifest | Any | None,
) -> LectureVideoManifest | None:
    return validate_lecture_video_manifest(lecture_video_manifest)


class LectureVideoSummary(BaseModel):
    id: int
    filename: str
    size: int
    content_type: str
    status: LectureVideoStatus
    error_message: str | None = None


LectureSlideContextFileKind: TypeAlias = Literal["transcript", "other"]
LectureSlideContextFileUsageMode: TypeAlias = Literal["faithful", "guide"]
LECTURE_SLIDE_CONTEXT_FILE_KIND_TRANSCRIPT: LectureSlideContextFileKind = "transcript"
LECTURE_SLIDE_CONTEXT_FILE_KIND_OTHER: LectureSlideContextFileKind = "other"
LECTURE_SLIDE_CONTEXT_FILE_USAGE_FAITHFUL: LectureSlideContextFileUsageMode = "faithful"
LECTURE_SLIDE_CONTEXT_FILE_USAGE_GUIDE: LectureSlideContextFileUsageMode = "guide"


class LectureSlideAdditionalContextFileSummary(BaseModel):
    id: int
    filename: str
    size: int = Field(..., ge=0)
    content_type: str
    file_object_id: int
    file_kind: str = LECTURE_SLIDE_CONTEXT_FILE_KIND_OTHER
    usage_mode: str = LECTURE_SLIDE_CONTEXT_FILE_USAGE_GUIDE
    usage_note: str | None = None


class LectureSlideAdditionalContextFileMetadataInput(BaseModel):
    """Metadata edited in the assistant editor and saved with the assistant.

    Uploading a context file only stages it; the instructor can retag it in the
    file row afterwards, so the tags that matter are the ones submitted here.
    """

    id: int
    file_kind: LectureSlideContextFileKind = LECTURE_SLIDE_CONTEXT_FILE_KIND_OTHER
    usage_mode: LectureSlideContextFileUsageMode = (
        LECTURE_SLIDE_CONTEXT_FILE_USAGE_GUIDE
    )
    usage_note: str | None = Field(None, max_length=4000)

    @field_validator("file_kind", "usage_mode", mode="before")
    @classmethod
    def strip_metadata_values(cls, value: str) -> str:
        return value.strip()


class LectureSlideSummary(BaseModel):
    id: int
    filename: str
    size: int
    content_type: str
    status: LectureSlideDeckStatus
    error_message: str | None = None
    slide_count: int
    additional_context_files: list[LectureSlideAdditionalContextFileSummary] = Field(
        default_factory=list
    )


class LectureSlidePageNotes(BaseModel):
    position: int = Field(..., ge=0)
    user_notes: str | None = Field(None, max_length=20000)
    narration_text: str | None = Field(None, max_length=20000)

    @field_validator("narration_text")
    @classmethod
    def validate_narration_pronunciation(cls, value: str | None) -> str | None:
        if value is not None:
            split_manual_tts_pronunciation_text(value)
        return value


class LectureSlideContentItemInput(BaseModel):
    content_kind: LectureSlideContentKind
    video_muted: bool = False
    source_page_number: int | None = Field(None, ge=0)
    media_stored_object_id: int | None = None
    user_notes: str | None = Field(None, max_length=20000)
    narration_text: str | None = Field(None, max_length=20000)

    @field_validator("narration_text")
    @classmethod
    def validate_narration_pronunciation(cls, value: str | None) -> str | None:
        if value is not None:
            split_manual_tts_pronunciation_text(value)
        return value

    @model_validator(mode="after")
    def validate_source(self):
        if self.content_kind == LectureSlideContentKind.SLIDE:
            if (
                self.source_page_number is None
                or self.media_stored_object_id is not None
            ):
                raise ValueError("PDF slide content requires source_page_number only.")
        elif self.media_stored_object_id is None or self.source_page_number is not None:
            raise ValueError(
                "Inserted media content requires media_stored_object_id only."
            )
        if (
            self.content_kind == LectureSlideContentKind.VIDEO
            and not self.video_muted
            and (self.narration_text or "").strip()
        ):
            raise ValueError(
                "Inserted videos use their original audio and cannot have generated narration."
            )
        if self.video_muted and self.content_kind != LectureSlideContentKind.VIDEO:
            raise ValueError("Only inserted videos can mute original audio.")
        return self


class LectureSlideMediaUpload(BaseModel):
    id: int
    content_kind: LectureSlideContentKind
    filename: str
    content_type: str
    size: int
    has_audio: bool = True
    duration_ms: int | None = Field(None, ge=0)
    width_px: int | None = Field(None, ge=1)
    height_px: int | None = Field(None, ge=1)


class LectureSlidePdfUpload(BaseModel):
    pages: list[LectureSlideMediaUpload]


LECTURE_SLIDE_MANUAL_QUESTIONS_CONTEXT_KEY = "manual_questions"


class LectureSlideQuestionOptionInput(BaseModel):
    id: int | None = None
    option_text: str = Field("", max_length=2000)
    post_answer_text: str = Field("", max_length=5000)
    post_answer_tts_text: str | None = Field(None, exclude=True)
    correct: bool

    @field_validator("post_answer_text")
    @classmethod
    def validate_post_answer_pronunciation(cls, value: str) -> str:
        split_manual_tts_pronunciation_text(value)
        return value


class LectureSlideQuestionInput(BaseModel):
    id: int | None = None
    type: LectureSlideQuestionType = LectureSlideQuestionType.SINGLE_SELECT
    mode: LectureSlideQuestionDraftMode = LectureSlideQuestionDraftMode.COMPLETE
    slide_position: int = Field(..., ge=0)
    passing_criteria: str | None = Field(None, max_length=5000)
    allow_skip: bool = False
    question_text: str = Field("", max_length=5000)
    intro_text: str = Field("", max_length=5000)
    intro_tts_text: str | None = Field(None, exclude=True)
    options: list[LectureSlideQuestionOptionInput] = Field(default_factory=list)

    @field_validator("intro_text")
    @classmethod
    def validate_intro_pronunciation(cls, value: str) -> str:
        split_manual_tts_pronunciation_text(value)
        return value

    @model_validator(mode="after")
    def validate_options(self):
        if self.type.value == "open_ended":
            if (
                not (self.passing_criteria or "").strip()
                or not self.question_text.strip()
            ):
                raise ValueError(
                    "Open-ended checks need a question and passing criteria."
                )
            if self.mode != LectureSlideQuestionDraftMode.COMPLETE:
                raise ValueError(
                    "Open-ended checks must be instructor-authored complete questions."
                )
            if self.options:
                raise ValueError("Open-ended checks cannot have answer options.")
            if not self.intro_text.strip():
                self.intro_text = self.question_text
            return self
        if self.mode == LectureSlideQuestionDraftMode.MARKER:
            return self
        if self.mode == LectureSlideQuestionDraftMode.PARTIAL:
            return self
        if not self.question_text.strip():
            raise ValueError("Complete lecture slide questions need question text.")
        if len(self.options) < 1:
            raise ValueError(
                "Complete lecture slide questions need at least one answer option."
            )
        if any(not option.option_text.strip() for option in self.options):
            raise ValueError("Complete lecture slide question options need text.")
        if len(self.options) == 1:
            self.options[0].correct = False
        correct_count = sum(1 for option in self.options if option.correct)
        if correct_count > 1:
            raise ValueError(
                "Single-select lecture slide questions must have at most one correct option."
            )
        return self


class LectureVideoAssistantEditorPolicy(BaseModel):
    show_mode_in_assistant_editor: bool = False
    can_select_mode_in_assistant_editor: bool = False
    message: str | None = None


class LectureVideoProcessingRunSummary(BaseModel):
    state: LectureVideoProcessingRunStatus
    error_message: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class LectureVideoConfigResponse(BaseModel):
    lecture_video: LectureVideoSummary
    lecture_video_manifest: LectureVideoManifest | None = None
    voice_id: str
    lecture_video_chat_available: bool = False
    generation_prompt: str | None = None
    # The API intentionally allows non-UI-step values; only the editor slider
    # snaps to 5-second increments.
    video_description_duration_ms: int = Field(30000, ge=5000, le=300000)
    overwrite_manifest: bool = False
    manifest_generation_status: LectureVideoProcessingRunSummary | None = None


class LectureSlideConfigResponse(BaseModel):
    lecture_slide_deck: LectureSlideSummary
    voice_id: str
    generation_prompt: str | None = None
    narration_prompt: str | None = None
    pages: list["LectureSlideEditorPageView"] = Field(default_factory=list)
    questions: list["LectureSlideQuestionView"] = Field(default_factory=list)
    question_drafts: list["LectureSlideQuestionInput"] = Field(default_factory=list)
    processing_status: LectureVideoProcessingRunSummary | None = None


class LectureSlideLanguage(BaseModel):
    code: str
    name: str


class LectureSlideLanguagesResponse(BaseModel):
    languages: list[LectureSlideLanguage]
    can_prepare: bool = False


class LectureSlideThreadLanguagesResponse(BaseModel):
    languages: list[LectureSlideLanguage]
    current_language_code: str


class PrepareLectureSlideTranslationRequest(BaseModel):
    language_code: str = Field(..., min_length=2, max_length=16)


class PrepareLectureSlideTranslationsRequest(BaseModel):
    language_codes: list[str] = Field(..., min_length=1, max_length=50)


class LectureSlideTranslationStatusResponse(BaseModel):
    language_code: str
    status: Literal["not_started", "queued", "processing", "ready", "failed"]
    stage: LectureSlideTranslationStage | None = None
    completed_parts: int = Field(0, ge=0)
    total_parts: int = Field(0, ge=0)
    error_message: str | None = None


class LectureSlideTranslationStatusesResponse(BaseModel):
    translations: list[LectureSlideTranslationStatusResponse]


class LectureGenerationModel(BaseModel):
    id: str
    name: str


class LectureGenerationModels(BaseModel):
    models: list[LectureGenerationModel]
    default_model: LectureGenerationModel


class LectureLessonEditorConfig(BaseModel):
    lecture_check_instructions: str
    lecture_lesson_available: bool
    instructions: str
    generation_prompt: str
    can_generate_manifest: bool = False
    lecture_slides_instructions: str
    lecture_slide_generation_prompt: str
    lecture_slide_narration_prompt: str


class ValidateLectureVideoVoiceRequest(BaseModel):
    voice_id: str
    elevenlabs_profile: ElevenLabsTTSProfile = Field(
        default_factory=lambda: ElevenLabsTTSProfile(
            model=ElevenLabsTTSModel.FLASH_V2_5
        )
    )
    elevenlabs_stability: float = Field(DEFAULT_ELEVENLABS_STABILITY, ge=0.0, le=1.0)
    elevenlabs_similarity_boost: float = Field(
        DEFAULT_ELEVENLABS_SIMILARITY_BOOST, ge=0.0, le=1.0
    )
    elevenlabs_use_speaker_boost: bool = DEFAULT_ELEVENLABS_USE_SPEAKER_BOOST
    elevenlabs_style: float = Field(DEFAULT_ELEVENLABS_STYLE, ge=0.0, le=1.0)
    elevenlabs_speed: float = Field(DEFAULT_ELEVENLABS_SPEED, ge=0.7, le=1.2)

    @field_validator("voice_id")
    @classmethod
    def strip_voice_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("voice_id must not be empty")
        return value


class LectureVideoOptionPrompt(BaseModel):
    id: int
    option_text: str
    post_answer_text: str | None = None


class LectureVideoQuestionPrompt(BaseModel):
    id: int
    type: LectureVideoQuestionType
    allow_skip: bool = False
    question_text: str
    intro_text: str
    stop_offset_ms: int = Field(..., ge=0)
    intro_narration_id: int | None = None
    options: list[LectureVideoOptionPrompt]


class LectureVideoQuestionMarker(BaseModel):
    id: int
    stop_offset_ms: int = Field(..., ge=0)


class LectureVideoContinuation(BaseModel):
    option_id: int | None = None
    correct_option_id: int | None = None
    post_answer_text: str | None = None
    post_answer_narration_id: int | None = None
    resume_offset_ms: int
    next_question: LectureVideoQuestionPrompt | None = None
    complete: bool = False


class LectureVideoSessionController(BaseModel):
    has_control: bool = False
    has_active_controller: bool = False
    lease_expires_at: datetime | None = None
    lease_duration_ms: int | None = Field(None, ge=0)

    @model_validator(mode="after")
    def validate_controller_state(self) -> "LectureVideoSessionController":
        if not self.has_active_controller:
            if self.has_control:
                raise ValueError(
                    "has_control must be false when there is no active controller"
                )
            if self.lease_expires_at is not None:
                raise ValueError(
                    "lease_expires_at must be null when there is no active controller"
                )
            if self.lease_duration_ms is not None:
                raise ValueError(
                    "lease_duration_ms must be null when there is no active controller"
                )
            return self

        if self.lease_expires_at is None:
            raise ValueError(
                "lease_expires_at is required when there is an active controller"
            )
        if self.lease_duration_ms is None:
            raise ValueError(
                "lease_duration_ms is required when there is an active controller"
            )
        return self


class LectureVideoSession(BaseModel):
    check_attempt_id: int | None = None
    check_outcome: str | None = None
    state: LectureVideoSessionState
    lecture_video_chat_available: bool = False
    playback_rate_min: float = Field(..., gt=0)
    playback_rate_max: float = Field(..., gt=0)
    playback_rate_step: float = Field(..., gt=0)
    timeline_bypass_enabled: bool = False
    last_known_offset_ms: int | None = None
    furthest_offset_ms: int | None = Field(None, ge=0)
    latest_interaction_at: datetime | None = None
    current_question: LectureVideoQuestionPrompt | None = None
    current_continuation: LectureVideoContinuation | None = None
    question_markers: list[LectureVideoQuestionMarker] = Field(default_factory=list)
    state_version: int = Field(..., ge=1)
    controller: LectureVideoSessionController


class LectureVideoControlAcquireResponse(BaseModel):
    controller_session_id: str
    lecture_video_session: LectureVideoSession


class LectureVideoControlReleaseRequest(BaseModel):
    controller_session_id: str = Field(..., min_length=1)


class LectureVideoControlReleaseResponse(BaseModel):
    lecture_video_session: LectureVideoSession


class LectureVideoControlRenewRequest(BaseModel):
    controller_session_id: str = Field(..., min_length=1)


class LectureVideoControlRenewResponse(BaseModel):
    lease_expires_at: datetime
    lease_duration_ms: int = Field(..., ge=0)


class LectureVideoInteractionRequestBase(BaseModel):
    controller_session_id: str = Field(..., min_length=1)
    expected_state_version: int = Field(..., ge=1)
    idempotency_key: str = Field(..., min_length=1, max_length=255)

    @field_validator("idempotency_key")
    @classmethod
    def validate_idempotency_key(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("idempotency_key must not be empty")
        return value


class LectureVideoQuestionPresentedRequest(LectureVideoInteractionRequestBase):
    type: Literal["question_presented"]
    question_id: int
    offset_ms: int = Field(..., ge=0)


class LectureVideoAnswerSubmittedRequest(LectureVideoInteractionRequestBase):
    type: Literal["answer_submitted"]
    question_id: int
    option_id: int | None = None
    skip: bool = False


class LectureVideoResumedRequest(LectureVideoInteractionRequestBase):
    type: Literal["video_resumed"]
    offset_ms: int = Field(..., ge=0)


class LectureVideoPausedRequest(LectureVideoInteractionRequestBase):
    type: Literal["video_paused"]
    offset_ms: int = Field(..., ge=0)


class LectureVideoSeekedRequest(LectureVideoInteractionRequestBase):
    type: Literal["video_seeked"]
    from_offset_ms: int = Field(..., ge=0)
    to_offset_ms: int = Field(..., ge=0)


class LectureVideoEndedRequest(LectureVideoInteractionRequestBase):
    type: Literal["video_ended"]
    offset_ms: int = Field(..., ge=0)


LectureVideoInteractionRequest: TypeAlias = Annotated[
    Union[
        LectureVideoQuestionPresentedRequest,
        LectureVideoAnswerSubmittedRequest,
        LectureVideoResumedRequest,
        LectureVideoPausedRequest,
        LectureVideoSeekedRequest,
        LectureVideoEndedRequest,
    ],
    Field(discriminator="type"),
]


class LectureVideoInteractionResponse(BaseModel):
    lecture_video_session: LectureVideoSession


class LessonInteractionHistoryOption(BaseModel):
    id: int
    option_text: str
    post_answer_text: str | None = None


class LessonInteractionHistoryItem(BaseModel):
    event_index: int
    event_type: Literal["question_presented", "answer_submitted"]
    actor_name: str | None = None
    question_id: int | None = None
    question_text: str | None = None
    question_options: list[LessonInteractionHistoryOption] | None = None
    correct_option_id: int | None = None
    option_id: int | None = None
    option_text: str | None = None
    offset_ms: int | None = None
    from_offset_ms: int | None = None
    to_offset_ms: int | None = None
    check_outcome: str | None = None
    created: datetime


class LessonInteractionHistory(BaseModel):
    interactions: list[LessonInteractionHistoryItem]


class Assistant(BaseModel):
    id: int
    name: str
    version: int | None = None
    instructions: str
    description: str | None
    notes: str | None = None
    interaction_mode: InteractionMode
    tools: str
    model: str
    lecture_check_instructions: str | None = Field(None, max_length=20000)
    lecture_generation_model: str | None = Field(None, min_length=2, max_length=200)
    lecture_gemini_model: str | None = Field(
        None, min_length=2, max_length=200, pattern=r"^gemini-[A-Za-z0-9._-]+$"
    )
    temperature: float | None
    verbosity: int | None
    reasoning_effort: int | None
    realtime_vad_mode: RealtimeVadMode | None = None
    realtime_eagerness: RealtimeEagerness | None = None
    realtime_vad_threshold: float | None = None
    realtime_vad_prefix_padding_ms: int | None = None
    realtime_vad_silence_duration_ms: int | None = None
    realtime_vad_idle_timeout_ms: int | None = None
    realtime_voice: RealtimeVoice | None = None
    realtime_speed: float | None = None
    realtime_noise_reduction: RealtimeNoiseReduction | None = None
    realtime_transcription_model: RealtimeTranscriptionModel | None = None
    elevenlabs_stability: float | None = None
    elevenlabs_similarity_boost: float | None = None
    elevenlabs_use_speaker_boost: bool | None = None
    elevenlabs_style: float | None = None
    elevenlabs_speed: float | None = None
    elevenlabs_config: ElevenLabsConfig | None = None
    class_id: int
    creator_id: int
    avatar_url: str | None = None
    locked: bool = False
    assistant_should_message_first: bool | None = None
    allow_lesson_timeline_bypass: bool = False
    should_record_user_information: bool | None = None
    prevent_user_thread_deletion: bool = False
    disable_prompt_randomization: bool | None = None
    allow_user_file_uploads: bool | None = None
    allow_user_image_uploads: bool | None = None
    input_moderation_enabled: bool = False
    hide_reasoning_summaries: bool | None = None
    hide_file_search_result_quotes: bool | None = None
    hide_file_search_document_names: bool | None = None
    hide_file_search_queries: bool | None = None
    hide_web_search_sources: bool | None = None
    hide_web_search_actions: bool | None = None
    hide_code_interpreter_code: bool | None = None
    hide_code_interpreter_output: bool | None = None
    hide_mcp_server_call_details: bool | None = None
    use_latex: bool | None
    use_mermaid: bool
    use_svg: bool
    use_image_descriptions: bool | None
    hide_prompt: bool | None
    published: datetime | None
    endorsed: bool | None = None
    created: datetime
    updated: datetime | None
    lecture_video: LectureVideoSummary | None = None
    lecture_slide_deck: LectureSlideSummary | None = None
    share_links: list[AnonymousLink] | None = None

    model_config = ConfigDict(
        from_attributes=True,
    )


def temperature_validator(self):
    if (
        self.temperature is not None
        and self.interaction_mode == InteractionMode.VOICE
        and (self.temperature < 0.6 or self.temperature > 1.2)
    ):
        raise ValueError("Temperature must be between 0.6 and 1.2 for Voice mode.")
    return self


def validate_lecture_slide_context_file_metadata(self):
    """Metadata is only meaningful for files that the same save also attaches."""
    metadata = self.lecture_slide_additional_context_file_metadata or []
    if not metadata:
        return self
    submitted_ids = set(self.lecture_slide_additional_context_file_ids or [])
    if not submitted_ids >= {item.id for item in metadata}:
        raise ValueError(
            "lecture_slide_additional_context_file_metadata can only describe files "
            "listed in lecture_slide_additional_context_file_ids."
        )
    return self


def lecture_video_validator_create_assistant(self):
    overwrite_manifest = (
        self.overwrite_manifest
        if "overwrite_manifest" in self.model_fields_set
        else False
    )
    if self.allow_lesson_timeline_bypass and self.interaction_mode not in {
        InteractionMode.LECTURE_VIDEO,
        InteractionMode.LECTURE_SLIDES,
    }:
        raise ValueError(
            "allow_lesson_timeline_bypass can only be set for lecture lesson assistants."
        )
    if self.interaction_mode == InteractionMode.LECTURE_VIDEO:
        if self.lecture_video_id is None:
            raise ValueError(
                "Specifying a lecture_video_id is required for lecture video assistants."
            )
        if overwrite_manifest and self.lecture_video_manifest is None:
            raise ValueError(
                "Specifying a lecture_video_manifest is required when overwriting a lecture video manifest."
            )
        if not overwrite_manifest and self.lecture_video_manifest is not None:
            raise ValueError(
                "lecture_video_manifest cannot be supplied when overwrite_manifest is false."
            )
        if not self.voice_id:
            raise ValueError(
                "Specifying a voice_id is required for lecture video assistants."
            )
        if (
            self.lecture_slide_deck_id is not None
            or self.lecture_slide_questions
            or self.lecture_slide_additional_context_file_ids
            or self.lecture_slide_additional_context_file_metadata
            or self.lecture_slide_content_items
        ):
            raise ValueError(
                "Lecture slide data cannot be set for assistants in Lecture Video mode."
            )
    elif self.interaction_mode == InteractionMode.LECTURE_SLIDES:
        if self.lecture_slide_deck_id is None:
            raise ValueError(
                "Specifying a lecture_slide_deck_id is required for lecture slide assistants."
            )
        if not self.voice_id:
            raise ValueError(
                "Specifying a voice_id is required for lecture slide assistants."
            )
        if self.lecture_video_id is not None or self.lecture_video_manifest is not None:
            raise ValueError(
                "Lecture video data cannot be set for assistants in Lecture Slides mode."
            )
        if (
            self.video_description_duration_ms is not None
            or self.overwrite_manifest is not None
        ):
            raise ValueError(
                "Lecture video manifest controls cannot be set for assistants in Lecture Slides mode."
            )
    elif (
        self.lecture_video_id is not None
        or self.lecture_video_manifest is not None
        or self.lecture_slide_deck_id is not None
        or self.lecture_slide_page_notes
        or self.lecture_slide_content_items
        or self.lecture_slide_additional_context_file_ids
        or self.lecture_slide_additional_context_file_metadata
        or self.lecture_slide_questions
        or self.voice_id is not None
        or self.generation_prompt is not None
        or self.narration_prompt is not None
        or self.video_description_duration_ms is not None
        or self.overwrite_manifest is not None
    ):
        raise ValueError(
            "Lecture lesson data can only be set for assistants in Lecture Video or Lecture Slides mode."
        )
    if self.interaction_mode in {
        InteractionMode.LECTURE_VIDEO,
        InteractionMode.LECTURE_SLIDES,
    } and (
        (self.code_interpreter_file_ids and len(self.code_interpreter_file_ids) > 0)
        or (self.file_search_file_ids and len(self.file_search_file_ids) > 0)
        or any(tool["type"] != "web_search" for tool in (self.tools or []))
        or (len(self.mcp_servers) > 0)
    ):
        raise ValueError(
            "Lecture lesson assistants only support the Web Search tool. "
            "Please remove other tools and their files or select a different interaction mode."
        )
    if (
        self.interaction_mode
        in {InteractionMode.LECTURE_VIDEO, InteractionMode.LECTURE_SLIDES}
        and self.create_classic_assistant
    ):
        raise ValueError("Lecture lesson assistants should be next-gen")
    return self


def lecture_video_validator_update_assistant(self):
    lecture_video_id_present = "lecture_video_id" in self.model_fields_set
    lecture_video_manifest_present = "lecture_video_manifest" in self.model_fields_set
    voice_id_present = "voice_id" in self.model_fields_set
    generation_prompt_present = "generation_prompt" in self.model_fields_set
    video_description_duration_ms_present = (
        "video_description_duration_ms" in self.model_fields_set
    )
    regenerate_requested_present = "regenerate_requested" in self.model_fields_set
    regenerate_audio_requested_present = (
        "regenerate_audio_requested" in self.model_fields_set
    )
    overwrite_manifest_present = "overwrite_manifest" in self.model_fields_set
    lecture_slide_deck_id_present = "lecture_slide_deck_id" in self.model_fields_set
    narration_prompt_present = "narration_prompt" in self.model_fields_set
    lecture_slide_page_notes_present = (
        "lecture_slide_page_notes" in self.model_fields_set
    )
    lecture_slide_content_items_present = (
        "lecture_slide_content_items" in self.model_fields_set
    )
    lecture_slide_additional_context_files_present = (
        "lecture_slide_additional_context_file_ids" in self.model_fields_set
        or "lecture_slide_additional_context_file_metadata" in self.model_fields_set
    )
    lecture_slide_questions_present = "lecture_slide_questions" in self.model_fields_set
    regenerate_narration_requested_present = (
        "regenerate_narration_requested" in self.model_fields_set
    )
    regenerate_questions_requested_present = (
        "regenerate_questions_requested" in self.model_fields_set
    )
    if self.regenerate_requested and self.regenerate_audio_requested:
        raise ValueError(
            "regenerate_requested and regenerate_audio_requested cannot both be true."
        )
    lecture_video_specific_payload_present = (
        lecture_video_id_present
        or lecture_video_manifest_present
        or video_description_duration_ms_present
        or regenerate_requested_present
        or overwrite_manifest_present
    )
    lecture_slide_specific_payload_present = (
        lecture_slide_deck_id_present
        or narration_prompt_present
        or lecture_slide_page_notes_present
        or lecture_slide_content_items_present
        or lecture_slide_additional_context_files_present
        or lecture_slide_questions_present
        or regenerate_narration_requested_present
        or regenerate_questions_requested_present
    )
    shared_lecture_payload_present = (
        voice_id_present
        or generation_prompt_present
        or regenerate_audio_requested_present
    )
    lecture_video_payload_present = lecture_video_specific_payload_present or (
        self.interaction_mode == InteractionMode.LECTURE_VIDEO
        and shared_lecture_payload_present
    )
    lecture_slide_payload_present = lecture_slide_specific_payload_present or (
        self.interaction_mode == InteractionMode.LECTURE_SLIDES
        and shared_lecture_payload_present
    )
    overwrite_manifest = (
        self.overwrite_manifest if overwrite_manifest_present else False
    )

    if lecture_video_payload_present and lecture_slide_payload_present:
        raise ValueError(
            "Lecture video data and lecture slide data cannot be updated together."
        )
    if lecture_video_payload_present and self.lecture_video_id is None:
        raise ValueError(
            "Specifying a lecture_video_id is required when updating lecture video data."
        )
    if (
        lecture_video_payload_present
        and overwrite_manifest
        and self.lecture_video_manifest is None
    ):
        raise ValueError(
            "Specifying a lecture_video_manifest is required when overwriting a lecture video manifest."
        )
    if (
        lecture_video_payload_present
        and not overwrite_manifest
        and self.lecture_video_manifest is not None
    ):
        raise ValueError(
            "lecture_video_manifest cannot be supplied when overwrite_manifest is false."
        )
    if lecture_video_payload_present and not self.voice_id:
        raise ValueError(
            "Specifying a voice_id is required when updating lecture video data."
        )
    if lecture_slide_payload_present and self.lecture_slide_deck_id is None:
        raise ValueError(
            "Specifying a lecture_slide_deck_id is required when updating lecture slide data."
        )
    if lecture_slide_payload_present and not self.voice_id:
        raise ValueError(
            "Specifying a voice_id is required when updating lecture slide data."
        )

    if not self.interaction_mode:
        return self
    if self.interaction_mode in {
        InteractionMode.LECTURE_VIDEO,
        InteractionMode.LECTURE_SLIDES,
    } and (
        (self.code_interpreter_file_ids and len(self.code_interpreter_file_ids) > 0)
        or (self.file_search_file_ids and len(self.file_search_file_ids) > 0)
        or any(tool["type"] != "web_search" for tool in (self.tools or []))
        or (self.mcp_servers and len(self.mcp_servers) > 0)
    ):
        raise ValueError(
            "Lecture lesson assistants only support the Web Search tool. "
            "Please remove other tools and their files or select a different interaction mode."
        )
    if (
        self.interaction_mode
        in {InteractionMode.LECTURE_VIDEO, InteractionMode.LECTURE_SLIDES}
        and self.convert_to_next_gen is not None
    ):
        raise ValueError(
            "Cannot switch to or from next-gen for Lecture lesson assistants."
        )
    return self


class ToolOption(TypedDict):
    type: (
        Literal["file_search"]
        | Literal["code_interpreter"]
        | Literal["web_search"]
        | Literal["mcp_server"]
    )


class MCPAuthType(StrEnum):
    NONE = "none"
    TOKEN = "token"
    HEADER = "header"


class MCPServerToolInput(BaseModel):
    """Input for create/update MCP servers - used in assistant requests"""

    display_name: str = Field(..., min_length=1, max_length=100)
    server_label: str | None = None
    server_url: HttpUrl = Field(..., max_length=2048)
    auth_type: MCPAuthType = MCPAuthType.NONE
    authorization_token: str | None = None
    headers: dict[str, str] | None = None
    description: str | None = Field(None, max_length=1000)
    enabled: bool = True

    @computed_field  # type: ignore
    @property
    def server_url_str(self) -> str:
        return str(self.server_url)


class MCPServerToolResponse(BaseModel):
    """Response model for MCP servers - uses server_label as identifier"""

    display_name: str
    server_label: str
    server_url: str
    auth_type: MCPAuthType
    headers: dict[str, str] | None = None
    description: str | None = None
    enabled: bool

    model_config = ConfigDict(
        from_attributes=True,
    )


class MCPServerToolsResponse(BaseModel):
    """Response model for list of MCP servers"""

    mcp_servers: list[MCPServerToolResponse]


class BufferedStreamHandlerToolCallState(BaseModel):
    tool_call_id: int
    output_index: int


class CreateAssistant(BaseModel):
    name: str = Field(..., min_length=3, max_length=100)
    code_interpreter_file_ids: list[str] | None = None
    file_search_file_ids: list[str] | None = None
    instructions: str = Field(..., min_length=3)
    description: str
    notes: str | None = None
    interaction_mode: InteractionMode = InteractionMode.CHAT
    model: str = Field(..., min_length=2)
    lecture_check_instructions: str | None = Field(None, min_length=3, max_length=20000)
    lecture_generation_model: str | None = Field(None, min_length=2, max_length=200)
    lecture_gemini_model: str | None = Field(
        None, min_length=2, max_length=200, pattern=r"^gemini-[A-Za-z0-9._-]+$"
    )
    temperature: float | None = Field(None, ge=0.0, le=2.0)
    reasoning_effort: int | None = Field(None, ge=-1, le=2)
    verbosity: int | None = Field(None, ge=0, le=2)
    realtime_vad_mode: RealtimeVadMode = RealtimeVadMode.SEMANTIC_VAD
    realtime_eagerness: RealtimeEagerness = RealtimeEagerness.AUTO
    realtime_vad_threshold: float | None = Field(0.5, ge=0.0, le=1.0)
    realtime_vad_prefix_padding_ms: int | None = Field(300, ge=0)
    realtime_vad_silence_duration_ms: int | None = Field(500, ge=0)
    realtime_vad_idle_timeout_ms: int | None = Field(None, ge=5000, le=30000)
    realtime_voice: RealtimeVoice = RealtimeVoice.MARIN
    realtime_speed: float = Field(1.0, ge=0.25, le=1.5)
    realtime_noise_reduction: RealtimeNoiseReduction = RealtimeNoiseReduction.FAR_FIELD
    realtime_transcription_model: RealtimeTranscriptionModel = (
        RealtimeTranscriptionModel.WHISPER_1
    )
    elevenlabs_stability: float = Field(DEFAULT_ELEVENLABS_STABILITY, ge=0.0, le=1.0)
    elevenlabs_similarity_boost: float = Field(
        DEFAULT_ELEVENLABS_SIMILARITY_BOOST, ge=0.0, le=1.0
    )
    elevenlabs_use_speaker_boost: bool = DEFAULT_ELEVENLABS_USE_SPEAKER_BOOST
    elevenlabs_style: float = Field(DEFAULT_ELEVENLABS_STYLE, ge=0.0, le=1.0)
    elevenlabs_speed: float = Field(DEFAULT_ELEVENLABS_SPEED, ge=0.7, le=1.2)
    elevenlabs_config: ElevenLabsConfig = Field(default_factory=ElevenLabsConfig)
    tools: list[ToolOption] = Field(default_factory=list)
    lecture_video_id: int | None = None
    lecture_video_manifest: LectureVideoManifest | None = None
    lecture_slide_deck_id: int | None = None
    lecture_slide_page_notes: list[LectureSlidePageNotes] = Field(default_factory=list)
    lecture_slide_content_items: list[LectureSlideContentItemInput] = Field(
        default_factory=list
    )
    lecture_slide_additional_context_file_ids: list[int] = Field(default_factory=list)
    lecture_slide_additional_context_file_metadata: list[
        LectureSlideAdditionalContextFileMetadataInput
    ] = Field(default_factory=list)
    lecture_slide_questions: list[LectureSlideQuestionInput] = Field(
        default_factory=list
    )
    voice_id: str | None = None
    generation_prompt: str | None = Field(None, max_length=20000)
    narration_prompt: str | None = Field(None, max_length=20000)
    # The API intentionally allows non-UI-step values; only the editor slider
    # snaps to 5-second increments.
    video_description_duration_ms: int | None = Field(None, ge=5000, le=300000)
    overwrite_manifest: bool | None = None
    published: bool = False
    use_latex: bool = False
    use_mermaid: bool = False
    use_svg: bool = False
    use_image_descriptions: bool = False
    hide_prompt: bool = False
    assistant_should_message_first: bool = False
    allow_lesson_timeline_bypass: bool = False
    should_record_user_information: bool = False
    prevent_user_thread_deletion: bool = False
    disable_prompt_randomization: bool = False
    allow_user_file_uploads: bool = True
    allow_user_image_uploads: bool = True
    input_moderation_enabled: bool = False
    hide_reasoning_summaries: bool = True
    hide_file_search_result_quotes: bool = True
    hide_file_search_document_names: bool = False
    hide_file_search_queries: bool = True
    hide_web_search_sources: bool = False
    hide_web_search_actions: bool = False
    hide_code_interpreter_code: bool = False
    hide_code_interpreter_output: bool = False
    hide_mcp_server_call_details: bool = True
    deleted_private_files: list[int] = []
    create_classic_assistant: bool = False
    mcp_servers: list[MCPServerToolInput] = []

    @field_validator("lecture_video_manifest", mode="before")
    @classmethod
    def validate_lecture_video_manifest(cls, value):
        return validate_lecture_video_manifest(value)

    @field_validator("voice_id")
    @classmethod
    def validate_voice_id(cls, value: str | None):
        if value is None:
            return value
        value = value.strip()
        return value or None

    _temperature_check = model_validator(mode="after")(temperature_validator)
    _lecture_video_check = model_validator(mode="after")(
        lecture_video_validator_create_assistant
    )
    _lecture_slide_context_file_metadata_check = model_validator(mode="after")(
        validate_lecture_slide_context_file_metadata
    )


class AssistantInstructionsPreviewRequest(BaseModel):
    instructions: str
    use_latex: bool = False
    use_mermaid: bool = False
    use_svg: bool = False
    disable_prompt_randomization: bool = False
    interaction_mode: InteractionMode | None = None


class AssistantInstructionsPreviewResponse(BaseModel):
    instructions_preview: str

    model_config = ConfigDict(
        from_attributes=True,
    )


class CopyAssistantRequest(BaseModel):
    name: str | None = Field(None, min_length=3, max_length=100)
    target_class_id: int | None = None


class CopyAssistantCheckResponse(BaseModel):
    allowed: bool


class UpdateAssistantShareNameRequest(BaseModel):
    name: str


class UpdateAssistant(BaseModel):
    name: str | None = Field(None, min_length=3, max_length=100)
    code_interpreter_file_ids: list[str] | None = None
    file_search_file_ids: list[str] | None = None
    instructions: str | None = Field(None, min_length=3)
    description: str | None = None
    notes: str | None = None
    interaction_mode: InteractionMode | None = None
    lecture_video_id: int | None = None
    lecture_video_manifest: LectureVideoManifest | None = None
    lecture_slide_deck_id: int | None = None
    lecture_slide_page_notes: list[LectureSlidePageNotes] | None = None
    lecture_slide_content_items: list[LectureSlideContentItemInput] | None = None
    lecture_slide_additional_context_file_ids: list[int] | None = None
    lecture_slide_additional_context_file_metadata: (
        list[LectureSlideAdditionalContextFileMetadataInput] | None
    ) = None
    lecture_slide_questions: list[LectureSlideQuestionInput] | None = None
    voice_id: str | None = None
    generation_prompt: str | None = Field(None, max_length=20000)
    narration_prompt: str | None = Field(None, max_length=20000)
    # The API intentionally allows non-UI-step values; only the editor slider
    # snaps to 5-second increments.
    video_description_duration_ms: int | None = Field(None, ge=5000, le=300000)
    regenerate_requested: bool | None = None
    regenerate_narration_requested: bool | None = None
    regenerate_questions_requested: bool | None = None
    regenerate_audio_requested: bool | None = None
    overwrite_manifest: bool | None = None
    model: str | None = Field(None, min_length=2)
    lecture_check_instructions: str | None = Field(None, min_length=3, max_length=20000)
    lecture_generation_model: str | None = Field(None, min_length=2, max_length=200)
    lecture_gemini_model: str | None = Field(
        None, min_length=2, max_length=200, pattern=r"^gemini-[A-Za-z0-9._-]+$"
    )
    temperature: float | None = Field(None, ge=0.0, le=2.0)
    reasoning_effort: int | None = Field(None, ge=-1, le=2)
    verbosity: int | None = Field(None, ge=0, le=2)
    realtime_vad_mode: RealtimeVadMode | None = None
    realtime_eagerness: RealtimeEagerness | None = None
    realtime_vad_threshold: float | None = Field(None, ge=0.0, le=1.0)
    realtime_vad_prefix_padding_ms: int | None = Field(None, ge=0)
    realtime_vad_silence_duration_ms: int | None = Field(None, ge=0)
    realtime_vad_idle_timeout_ms: int | None = Field(None, ge=5000, le=30000)
    realtime_voice: RealtimeVoice | None = None
    realtime_speed: float | None = Field(None, ge=0.25, le=1.5)
    realtime_noise_reduction: RealtimeNoiseReduction | None = None
    realtime_transcription_model: RealtimeTranscriptionModel | None = None
    elevenlabs_stability: float | None = Field(None, ge=0.0, le=1.0)
    elevenlabs_similarity_boost: float | None = Field(None, ge=0.0, le=1.0)
    elevenlabs_use_speaker_boost: bool | None = None
    elevenlabs_style: float | None = Field(None, ge=0.0, le=1.0)
    elevenlabs_speed: float | None = Field(None, ge=0.7, le=1.2)
    elevenlabs_config: ElevenLabsConfig | None = None
    tools: list[ToolOption] | None = None
    published: bool | None = None
    use_latex: bool | None = None
    use_mermaid: bool | None = None
    use_svg: bool | None = None
    hide_prompt: bool | None = None
    assistant_should_message_first: bool | None = None
    allow_lesson_timeline_bypass: bool | None = None
    should_record_user_information: bool | None = None
    prevent_user_thread_deletion: bool | None = None
    disable_prompt_randomization: bool | None = None
    allow_user_file_uploads: bool | None = None
    allow_user_image_uploads: bool | None = None
    input_moderation_enabled: bool | None = None
    hide_reasoning_summaries: bool | None = None
    hide_file_search_result_quotes: bool | None = None
    hide_file_search_document_names: bool | None = None
    hide_file_search_queries: bool | None = None
    hide_web_search_sources: bool | None = None
    hide_web_search_actions: bool | None = None
    hide_code_interpreter_code: bool | None = None
    hide_code_interpreter_output: bool | None = None
    hide_mcp_server_call_details: bool | None = None
    use_image_descriptions: bool | None = None
    convert_to_next_gen: bool | None = None
    deleted_private_files: list[int] = []
    mcp_servers: list[MCPServerToolInput] | None = None

    @field_validator("lecture_video_manifest", mode="before")
    @classmethod
    def validate_lecture_video_manifest(cls, value):
        return validate_lecture_video_manifest(value)

    @field_validator("voice_id")
    @classmethod
    def validate_voice_id(cls, value: str | None):
        if value is None:
            return value
        value = value.strip()
        return value or None

    _temperature_check = model_validator(mode="after")(temperature_validator)
    _lecture_video_check = model_validator(mode="after")(
        lecture_video_validator_update_assistant
    )
    _lecture_slide_context_file_metadata_check = model_validator(mode="after")(
        validate_lecture_slide_context_file_metadata
    )


class DeleteAssistant(BaseModel):
    has_code_interpreter_files: bool = False
    private_files: list[int] = []


class Assistants(BaseModel):
    assistants: list[Assistant]
    creators: dict[int, User]

    model_config = ConfigDict(
        from_attributes=True,
    )


class Thread(BaseModel):
    id: int
    name: str | None
    version: int = 2
    class_id: int
    interaction_mode: InteractionMode
    assistant_names: dict[int, str] = {}
    assistant_id: int | None = None
    private: bool
    tools_available: str | None
    user_names: list[str] = []
    created: datetime
    last_activity: datetime
    display_user_info: bool
    prevent_user_thread_deletion: bool = False
    anonymous_session: bool = False
    lecture_video_id: int | None = None
    lecture_language_code: str | None = None
    lecture_language_name: str | None = None
    is_current_user_participant: bool = False

    model_config = ConfigDict(
        from_attributes=True,
    )


class ThreadWithOptionalToken(BaseModel):
    thread: Thread
    session_token: str | None = None

    model_config = ConfigDict(
        from_attributes=True,
    )


def file_validator(self):
    if (
        len(
            set(self.file_search_file_ids or []).union(
                set(self.code_interpreter_file_ids or [])
            )
        )
        > 10
    ) or len(self.vision_file_ids) > 10:
        raise ValueError("You cannot upload more than 10 files in a single message.")
    return self


class ImageProxy(BaseModel):
    name: str
    description: str
    content_type: str
    complements: str | None = None


class CreateThread(BaseModel):
    parties: list[int] = []
    message: str | None = None
    code_interpreter_file_ids: list[str] = Field([])
    file_search_file_ids: list[str] = Field([])
    vision_file_ids: list[str] = Field([])
    vision_image_descriptions: list[ImageProxy] = Field([])
    tools_available: list[ToolOption] = Field(default_factory=list)
    assistant_id: int
    timezone: str | None = None
    conversation_id: str | None = None

    _file_check = model_validator(mode="after")(file_validator)


class PromptRandomOption(BaseModel):
    id: str
    text: str
    weight: float = 1.0

    def __str__(self) -> str:
        return f"{repr(self.text)} (id={self.id}, weight={self.weight})"


class PromptRandomBlock(BaseModel):
    id: str
    seed: str
    options: list[PromptRandomOption] = []
    count: int = 1
    allow_repeat: bool = False
    sep: str = "\n"

    def __str__(self) -> str:
        options_str = ", ".join(str(option) for option in self.options)
        return f"PromptRandomBlock(id={self.id}, options=[{options_str}], count={self.count}, allow_repeat={self.allow_repeat}, seed={self.seed}, sep={repr(self.sep)})"


class CreateAudioThread(BaseModel):
    parties: list[int] = []
    assistant_id: int
    timezone: str | None = None
    conversation_id: str | None = None


class CreateLectureThread(BaseModel):
    parties: list[int] = []
    assistant_id: int
    timezone: str | None = None
    conversation_id: str | None = None
    language_code: str = Field("original", min_length=2, max_length=16)


class VideoMetadata(BaseModel):
    content_length: int
    content_type: str
    etag: str | None = None
    last_modified: datetime | None = None


class CreateThreadRunRequest(BaseModel):
    timezone: str | None = None


class ThreadName(BaseModel):
    name: str | None
    can_generate: bool


class ActivitySummaryOpts(BaseModel):
    days: int | None = 7


class ActivitySummarySubscription(BaseModel):
    class_id: int
    class_name: str
    class_private: bool
    class_has_api_key: bool
    subscribed: bool
    last_email_sent: datetime | None
    last_summary_empty: bool


class ExternalLoginsResponse(BaseModel):
    external_logins: list[ExternalLogin]


class ActivitySummarySubscriptionAdvancedOpts(BaseModel):
    dna_as_create: bool
    dna_as_join: bool


class ActivitySummarySubscriptions(BaseModel):
    subscriptions: list[ActivitySummarySubscription]
    advanced_opts: ActivitySummarySubscriptionAdvancedOpts


class AITopic(BaseModel):
    topic_label: str
    challenge: str
    confusion_example: str | None


class AITopicSummary(BaseModel):
    topic: AITopic
    relevant_threads: list[int]


class AIAssistantSummaryOutput(BaseModel):
    topics: list[AITopicSummary]


class AIAssistantSummary(BaseModel):
    assistant_name: str
    topics: list[AITopicSummary]
    has_threads: bool


class TopicSummary(BaseModel):
    topic_label: str
    challenge: str
    confusion_example: str | None
    relevant_thread_urls: list[str]


class AssistantSummary(BaseModel):
    assistant_name: str
    topics: list[TopicSummary]
    has_threads: bool


class ClassSummary(BaseModel):
    class_id: int
    class_name: str
    assistant_summaries: list[AssistantSummary]


class ClassSummaryExport(BaseModel):
    link: str
    summary_type: str | None
    title: str | None
    first_name: str
    email: str
    summary_html: str
    class_name: str
    time_since: str


class SummarySubscriptionResult(BaseModel):
    subscribed: bool


class ThreadUserMessages(BaseModel):
    id: int
    thread_id: str
    user_messages: list[str]


class ThreadsToSummarize(BaseModel):
    threads: list[ThreadUserMessages]


class NewThreadMessage(BaseModel):
    message: str = Field(..., min_length=1)
    code_interpreter_file_ids: list[str] = Field([])
    file_search_file_ids: list[str] = Field([])
    vision_file_ids: list[str] = Field([])
    vision_image_descriptions: list[ImageProxy] = Field([])
    timezone: str | None = None
    generate_speech: bool | None = None
    lecture_video_playback_position_ms: int | None = None

    _file_check = model_validator(mode="after")(file_validator)


class Threads(BaseModel):
    threads: list[Thread]

    model_config = ConfigDict(
        from_attributes=True,
    )


class Role(Enum):
    """Possible user roles.

    @deprecated This role enum is deprecated. Use ClassUserRoles instead,
    along with the new permissions system.
    """

    ADMIN = "admin"
    WRITE = "write"
    READ = "read"


class ClassUserRoles(BaseModel):
    admin: bool
    teacher: bool
    student: bool

    def string(self) -> str:
        return f"admin={self.admin},teacher={self.teacher},student={self.student}"


class CreateUserClassRole(BaseModel):
    email: str = Field(..., min_length=3, max_length=100)
    display_name: str | None = None
    sso_id: str | None = None
    external_logins: list[ExternalLoginLookupItem] = Field(default_factory=list)
    last_active: datetime | None = None
    roles: ClassUserRoles


class LMSType(Enum):
    CANVAS = "canvas"
    HARVARD_LXP = "harvard_lxp"

    @classmethod
    def from_lti_platform(cls, platform: "LMSPlatform") -> "LMSType":
        try:
            return cls(platform.value)
        except ValueError:
            raise ValueError(
                f"No LMSType mapping for LMSPlatform {platform!r}"
            ) from None


class CreateUserResult(BaseModel):
    email: str
    display_name: str | None = None
    error: str | None = None


class CreateUserResults(BaseModel):
    results: list[CreateUserResult]


class UserClassRole(BaseModel):
    user_id: int
    class_id: int
    lms_tenant: str | None = None
    lms_type: LMSType | None = None
    roles: ClassUserRoles

    model_config = ConfigDict(
        from_attributes=True,
    )


class UserClassRoles(BaseModel):
    roles: list[UserClassRole]


class EmailValidationRequest(BaseModel):
    emails: str


class EmailValidationResult(BaseModel):
    email: str
    valid: bool
    isUser: bool = False
    name: str | None
    error: str | None = None


class EmailValidationResults(BaseModel):
    results: list[EmailValidationResult]


class UpdateUserClassRole(BaseModel):
    role: Literal["admin"] | Literal["teacher"] | Literal["student"] | None


class CreateInvite(BaseModel):
    user_id: int
    inviter_name: str | None
    email: str = Field(..., min_length=3, max_length=100)
    class_name: str = Field(..., min_length=3, max_length=100)
    formatted_role: str | None = None


class DownloadExport(BaseModel):
    link: str
    email: str
    class_name: str


class DownloadTranscriptExport(DownloadExport):
    thread_link: str
    thread_users: list[str]


class MessageForSpeakerMatch(BaseModel):
    role: str
    user_id: int | None
    text: str
    norm_text: str
    tokens: set[str]


class ClonedGroupNotification(BaseModel):
    link: str
    email: str = Field(..., min_length=3, max_length=100)
    class_name: str = Field(..., min_length=3, max_length=100)


class MultipleClassThreadExportRequest(BaseModel):
    class_ids: list[int]
    user_emails: list[str] | None = None
    user_ids: list[int] | None = None
    include_user_emails: bool = False
    last_activity_after: datetime | None = None
    last_activity_before: datetime | None = None


class ThreadExportRequest(BaseModel):
    last_activity_after: datetime | None = None
    last_activity_before: datetime | None = None
    assistant_ids: list[int] | None = None


class CreateUserInviteConfig(BaseModel):
    invites: list[CreateInvite] = []
    formatted_roles: dict[str, str] = {}
    inviter_display_name: str | None = None


class UpdateUserInfo(BaseModel):
    """Fields that the user can edit about themselves."""

    first_name: str | None = Field(None, min_length=1, max_length=100)
    last_name: str | None = Field(None, min_length=1, max_length=100)
    display_name: str | None = Field(None, min_length=1, max_length=100)


class ClassUser(BaseModel, UserNameMixin):
    id: int
    state: UserState
    roles: ClassUserRoles
    explanation: list[list[str]] | None
    lms_tenant: str | None = None
    lms_type: LMSType | None = None


class UserGroup(BaseModel):
    name: str
    explanation: list[list[str]] | None


class SupervisorUser(BaseModel):
    name: str | None = None
    email: str


class ClassSupervisors(BaseModel):
    users: list[SupervisorUser]


class ClassUsers(BaseModel):
    users: list[ClassUser]
    limit: int
    offset: int
    total: int

    model_config = ConfigDict(
        from_attributes=True,
    )


class CreateInstitution(BaseModel):
    name: str = Field(..., min_length=3, max_length=100)


class UpdateInstitution(BaseModel):
    name: str | None = Field(None, min_length=3, max_length=100)


class CopyInstitution(BaseModel):
    name: str = Field(..., min_length=3, max_length=100)


class Institution(BaseModel):
    id: int
    name: str
    description: str | None
    logo: str | None
    default_api_key_id: int | None = None
    default_lv_narration_tts_api_key_id: int | None = None
    default_lv_manifest_generation_api_key_id: int | None = None
    created: datetime
    updated: datetime | None

    model_config = ConfigDict(
        from_attributes=True,
    )


class Institutions(BaseModel):
    institutions: list[Institution]

    model_config = ConfigDict(
        from_attributes=True,
    )


class AddInstitutionAdminRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=100)


class InstitutionAdmin(BaseModel, UserNameMixin):
    id: int

    model_config = ConfigDict(
        from_attributes=True,
    )


class InstitutionWithAdmins(Institution):
    admins: list[InstitutionAdmin] = Field(default_factory=list)
    root_admins: list[InstitutionAdmin] = Field(default_factory=list)

    model_config = ConfigDict(
        from_attributes=True,
    )


class InstitutionAdminResponse(BaseModel):
    institution_id: int
    user_id: int
    email: str
    added_admin: bool


class LectureLessonAccessUsers(BaseModel):
    users: list[InstitutionAdmin] = Field(default_factory=list)


class LectureLessonAccessResponse(BaseModel):
    user_id: int
    email: str
    added_access: bool


class LMSPlatform(StrEnum):
    CANVAS = "canvas"
    HARVARD_LXP = "harvard_lxp"


class LTIRegistrationReviewStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class LTIRegistrationMethod(StrEnum):
    DYNAMIC = "dynamic"
    MANUAL = "manual"


class LTITokenAlgorithm(StrEnum):
    RS256 = "RS256"


class LTIRegistrationInstitution(BaseModel):
    id: int
    name: str

    model_config = ConfigDict(
        from_attributes=True,
    )


class LTIRegistrationReviewer(BaseModel):
    id: int
    email: str | None
    first_name: str | None
    last_name: str | None
    display_name: str | None

    model_config = ConfigDict(
        from_attributes=True,
    )


class LTIRegistration(BaseModel):
    id: int
    issuer: str
    client_id: str | None
    auth_login_url: str
    auth_token_url: str
    key_set_url: str
    token_algorithm: LTITokenAlgorithm
    lms_platform: LMSPlatform | None
    canvas_account_name: str | None
    admin_name: str | None
    admin_email: str | None
    friendly_name: str | None
    enabled: bool
    review_status: LTIRegistrationReviewStatus
    registration_method: LTIRegistrationMethod = LTIRegistrationMethod.DYNAMIC
    internal_notes: str | None
    review_notes: str | None
    review_by: LTIRegistrationReviewer | None
    institutions: list[LTIRegistrationInstitution]
    created: datetime
    updated: datetime | None

    model_config = ConfigDict(
        from_attributes=True,
    )


class LTIRegistrations(BaseModel):
    registrations: list[LTIRegistration]

    model_config = ConfigDict(
        from_attributes=True,
    )


class LTIRegistrationDetail(LTIRegistration):
    openid_configuration: str | None
    registration_data: str | None
    lti_classes_count: int = 0
    manual_configuration_url: str | None = None

    model_config = ConfigDict(
        from_attributes=True,
    )


class UpdateLTIRegistration(BaseModel):
    friendly_name: str | None = Field(None, max_length=200)
    admin_name: str | None = Field(None, max_length=200)
    admin_email: str | None = Field(None, max_length=200)
    internal_notes: str | None = Field(None, max_length=5000)
    review_notes: str | None = Field(None, max_length=5000)


class SetLTIRegistrationStatus(BaseModel):
    review_status: LTIRegistrationReviewStatus


class SetLTIRegistrationEnabled(BaseModel):
    enabled: bool


class SetLTIRegistrationInstitutions(BaseModel):
    institution_ids: list[int]


class CreateManualLTIRegistration(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)
    admin_name: str = Field(..., min_length=1, max_length=200)
    admin_email: str = Field(..., min_length=3, max_length=200)
    issuer: str = Field(..., min_length=1, max_length=2048)
    auth_login_url: str = Field(..., min_length=1, max_length=2048)
    auth_token_url: str = Field(..., min_length=1, max_length=2048)
    key_set_url: str = Field(..., min_length=1, max_length=2048)
    provider_id: int = Field(0, ge=0)
    sso_field: (
        Literal[
            "canvas.sisIntegrationId",
            "canvas.sisSourceId",
            "person.sourcedId",
        ]
        | None
    ) = None
    institution_ids: list[int] = Field(..., min_length=1)
    show_in_course_navigation: bool = True
    internal_notes: str | None = Field(None, max_length=5000)

    @field_validator("name", "admin_name")
    @classmethod
    def validate_non_empty_name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Value cannot be blank")
        return value

    @field_validator("issuer", "auth_login_url", "auth_token_url", "key_set_url")
    @classmethod
    def validate_platform_url(cls, value: str) -> str:
        value = value.strip()
        parsed = urlparse(value)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.fragment
        ):
            raise ValueError("Must be an HTTP(S) URL without credentials or a fragment")
        return value

    @model_validator(mode="after")
    def validate_sso_selection(self) -> "CreateManualLTIRegistration":
        if self.provider_id == 0 and self.sso_field is not None:
            raise ValueError("SSO field must be null when no SSO provider is selected")
        if self.provider_id != 0 and self.sso_field is None:
            raise ValueError("SSO field is required when an SSO provider is selected")
        return self


class AcceptManualLTIRegistration(BaseModel):
    client_id: str = Field(..., min_length=1, max_length=200)

    @field_validator("client_id")
    @classmethod
    def validate_client_id(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Client ID cannot be blank")
        return value


class ManualLTIRegistrationTemplate(BaseModel):
    id: int
    name: str
    admin_name: str
    admin_email: str
    issuer: str
    auth_login_url: str
    auth_token_url: str
    key_set_url: str
    provider_id: int
    sso_field: (
        Literal[
            "canvas.sisIntegrationId",
            "canvas.sisSourceId",
            "person.sourcedId",
        ]
        | None
    )
    institution_ids: list[int]
    show_in_course_navigation: bool


class CanvasPlatformPreset(BaseModel):
    id: str
    label: str
    issuer: str
    auth_login_url: str
    auth_token_url: str
    key_set_url: str

    model_config = ConfigDict(from_attributes=True)


class CanvasPlatformPresets(BaseModel):
    default_preset_id: str
    presets: list[CanvasPlatformPreset]


class InstitutionWithDefaultAPIKey(BaseModel):
    id: int
    name: str

    model_config = ConfigDict(
        from_attributes=True,
    )


class InstitutionsWithDefaultAPIKey(BaseModel):
    institutions: list[InstitutionWithDefaultAPIKey]

    model_config = ConfigDict(
        from_attributes=True,
    )


class SetInstitutionDefaultAPIKeyRequest(BaseModel):
    default_api_key_id: int | None = None
    default_lv_narration_tts_api_key_id: int | None = None
    default_lv_manifest_generation_api_key_id: int | None = None


# Status documenting the state of the LMS sync.
# NONE: The user has not authorized the app to sync with LMS.
# AUTHORIZED: The user has authorized the app to sync with LMS.
# LINKED: The user has linked the LMS course to the class.
# DISMISSED: The user has dismissed the LMS sync dialog.
# ERROR: There was an error during the LMS sync. The user should try again.
class LMSStatus(StrEnum):
    NONE = auto()
    AUTHORIZED = auto()
    LINKED = auto()
    DISMISSED = auto()
    ERROR = auto()


class LTIStatus(StrEnum):
    PENDING = auto()
    LINKED = auto()
    ERROR = auto()


class LMSInstance(BaseModel):
    tenant: str
    tenant_friendly_name: str
    type: LMSType
    base_url: str

    model_config = ConfigDict(
        from_attributes=True,
    )


class LMSInstances(BaseModel):
    instances: list[LMSInstance]

    model_config = ConfigDict(
        from_attributes=True,
    )


class CreateUserClassRoles(BaseModel):
    roles: list[CreateUserClassRole]
    silent: bool = False
    lms_tenant: str | None = None
    lms_type: LMSType | None = None
    lti_class_id: int | None = None
    is_lti_launch: bool = False
    sso_tenant: str | None = None


class LTIClass(BaseModel):
    id: int
    canvas_account_name: str | None = None
    client_id: str | None = None
    lti_status: LTIStatus
    last_synced: datetime | None = None
    lti_platform: LMSPlatform
    registration_id: int
    course_name: str | None = None
    course_term: str | None = None
    course_id: str | None = None

    model_config = ConfigDict(
        from_attributes=True,
    )


class LTIClasses(BaseModel):
    classes: list[LTIClass]

    model_config = ConfigDict(
        from_attributes=True,
    )


class LMSClass(BaseModel):
    lms_id: int
    lms_type: LMSType
    lms_tenant: str
    name: str
    course_code: str
    term: str

    model_config = ConfigDict(
        from_attributes=True,
    )


class LMSClasses(BaseModel):
    classes: list[LMSClass]

    model_config = ConfigDict(
        from_attributes=True,
    )


class LMSClassRequest(BaseModel):
    name: str
    course_code: str
    term: str
    lms_id: int
    lms_type: LMSType
    lms_tenant: str

    model_config = ConfigDict(
        from_attributes=True,
    )


class LMSUser(BaseModel, UserNameMixin):
    id: int

    model_config = ConfigDict(
        from_attributes=True,
    )


class CanvasAccessToken(BaseModel):
    access_token: str
    expires_in: int
    refresh_token: str

    model_config = ConfigDict(
        from_attributes=True,
    )


class CanvasStoredAccessToken(BaseModel):
    user_id: int | None = None
    access_token: str | None = None
    refresh_token: str | None = None
    expires_in: int | None = None
    token_added_at: datetime | None = None
    now: datetime

    model_config = ConfigDict(
        from_attributes=True,
    )


class CanvasInitialAccessTokenRequest(BaseModel):
    client_id: str
    client_secret: str
    response_type: str
    code: str
    redirect_uri: str

    model_config = ConfigDict(
        from_attributes=True,
    )


class CanvasRefreshAccessTokenRequest(BaseModel):
    client_id: str
    client_secret: str
    grant_type: str
    refresh_token: str

    model_config = ConfigDict(
        from_attributes=True,
    )


T = TypeVar("T")


class CanvasRequestResponse(BaseModel, Generic[T]):
    response: list[dict[str, T]] | dict[str, T]
    next_page: str | None


class CreateUpdateCanvasClass(BaseModel):
    class_id: int
    user_id: int
    canvas_course: LMSClass

    model_config = ConfigDict(
        from_attributes=True,
    )


class AIProvider(StrEnum):
    OPENAI = "openai"
    AZURE = "azure"


class ClassCredentialProvider(StrEnum):
    GEMINI = "gemini"
    ELEVENLABS = "elevenlabs"


class ClassCredentialPurpose(StrEnum):
    LECTURE_VIDEO_NARRATION_TTS = "lecture_video_narration_tts"
    LECTURE_VIDEO_MANIFEST_GENERATION = "lecture_video_manifest_generation"


class Class(BaseModel):
    id: int
    name: str
    term: str
    institution_id: int
    institution: Institution | None = None
    created: datetime
    updated: datetime | None
    private: bool | None = None
    archived: datetime | None = None
    lms_user: LMSUser | None = None
    lms_type: LMSType | None = None
    lms_tenant: str | None = None
    lms_status: LMSStatus | None = None
    lms_class: LMSClass | None = None
    lms_last_synced: datetime | None = None
    any_can_create_assistant: bool | None = None
    any_can_publish_assistant: bool | None = None
    any_can_share_assistant: bool | None = None
    any_can_publish_thread: bool | None = None
    any_can_upload_class_file: bool | None = None
    download_link_expiration: str | None = None
    last_rate_limited_at: datetime | None = None
    ai_provider: AIProvider | None = None

    model_config = ConfigDict(
        from_attributes=True,
    )


class ClassLMSInfo(BaseModel):
    id: int
    name: str
    created: datetime
    updated: datetime | None
    private: bool | None = None
    lms_user: LMSUser | None = None
    lms_type: LMSType | None = None
    lms_tenant: str | None = None
    lms_status: LMSStatus | None = None
    lms_class: LMSClass | None = None
    lms_course_id: int | None = None
    lms_access_token: SecretStr | None = None
    lms_refresh_token: SecretStr | None = None
    lms_expires_in: int | None = None
    lms_token_added_at: datetime | None = None
    lms_last_synced: datetime | None = None


class CopyClassRequest(BaseModel):
    name: str = Field(..., min_length=3, max_length=100)
    term: str = Field(..., min_length=1, max_length=100)
    institution_id: int | None = None
    private: bool = False
    any_can_create_assistant: bool = False
    any_can_publish_assistant: bool = False
    any_can_share_assistant: bool = False
    any_can_publish_thread: bool = False
    any_can_upload_class_file: bool = False
    copy_assistants: Literal["moderators", "all"] = "moderators"
    copy_users: Literal["moderators", "all"] = "moderators"


class CreateClass(BaseModel):
    name: str = Field(..., min_length=3, max_length=100)
    term: str = Field(..., min_length=1, max_length=100)
    api_key_id: int | None = None
    private: bool = False
    any_can_create_assistant: bool = False
    any_can_publish_assistant: bool = False
    any_can_share_assistant: bool = False
    any_can_publish_thread: bool = False
    any_can_upload_class_file: bool = False


class UpdateClass(BaseModel):
    name: str | None = Field(None, min_length=3, max_length=100)
    term: str | None = Field(None, min_length=1, max_length=100)
    private: bool | None = None
    archived: datetime | None = None
    any_can_create_assistant: bool | None = None
    any_can_publish_assistant: bool | None = None
    any_can_share_assistant: bool | None = None
    any_can_publish_thread: bool | None = None
    any_can_upload_class_file: bool | None = None


class TransferClassRequest(BaseModel):
    institution_id: int = Field(..., gt=0)


class APIKeyCheck(BaseModel):
    has_api_key: bool
    has_lecture_video_providers: bool = False


TKeySourceModel = TypeVar("TKeySourceModel", bound=BaseModel)


def _validate_key_source(model: TKeySourceModel) -> TKeySourceModel:
    if model.api_key_id is not None:
        return model
    if not model.api_key:
        raise ValueError("api_key or api_key_id must be provided")
    if model.provider is None:
        raise ValueError("provider must be provided when api_key is used")
    return model


class UpdateApiKey(BaseModel):
    api_key: str | None = None
    api_key_id: int | None = Field(None, gt=0)
    provider: AIProvider | None = None
    endpoint: str | None = None
    api_version: str | None = None

    @field_validator("api_key", "endpoint", "api_version")
    @classmethod
    def strip_if_not_none(cls, v: str | None) -> str | None:
        if isinstance(v, str):
            return v.strip()
        return v

    @model_validator(mode="after")
    def validate_key_source(self) -> "UpdateApiKey":
        return _validate_key_source(self)

    model_config = ConfigDict(
        from_attributes=True,
    )


class CreateClassCredential(BaseModel):
    api_key: str | None = None
    api_key_id: int | None = Field(None, gt=0)
    provider: ClassCredentialProvider | None = None
    purpose: ClassCredentialPurpose

    @field_validator("api_key")
    @classmethod
    def strip_api_key(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("api_key must not be empty")
        return v

    @model_validator(mode="after")
    def validate_key_source(self) -> "CreateClassCredential":
        return _validate_key_source(self)

    model_config = ConfigDict(
        from_attributes=True,
    )


def mask_api_key_value(api_key: str) -> str:
    if len(api_key) <= 12:
        return "*" * len(api_key)
    return f"{api_key[:8]}{'*' * 20}{api_key[-4:]}"


class RedactedApiKey(BaseModel):
    redacted_api_key: str
    provider: str
    endpoint: str | None = None
    api_version: str | None = None
    available_as_default: bool | None = None

    @classmethod
    def from_api_key_obj(cls, api_key_obj: object) -> "RedactedApiKey":
        return cls(
            redacted_api_key=getattr(api_key_obj, "redacted_api_key"),
            provider=getattr(api_key_obj, "provider"),
            endpoint=getattr(api_key_obj, "endpoint", None),
            api_version=getattr(api_key_obj, "api_version", None),
            available_as_default=getattr(api_key_obj, "available_as_default", None),
        )

    @classmethod
    def from_raw(
        cls,
        api_key: str,
        provider: str,
        endpoint: str | None = None,
        api_version: str | None = None,
        available_as_default: bool | None = None,
    ) -> "RedactedApiKey":
        return cls(
            redacted_api_key=mask_api_key_value(api_key),
            provider=provider,
            endpoint=endpoint,
            api_version=api_version,
            available_as_default=available_as_default,
        )

    model_config = ConfigDict(
        from_attributes=True,
    )


class APIKeyValidationResponse(BaseModel):
    valid: bool
    region: str | None = None


class APIKeyResponse(BaseModel):
    api_key: RedactedApiKey | None = None

    model_config = ConfigDict(
        from_attributes=True,
    )


class ClassCredentialSlot(BaseModel):
    purpose: ClassCredentialPurpose
    credential: RedactedApiKey | None = None

    model_config = ConfigDict(
        from_attributes=True,
    )


class ClassCredentialResponse(BaseModel):
    credential: ClassCredentialSlot

    model_config = ConfigDict(
        from_attributes=True,
    )


class ClassCredentialsResponse(BaseModel):
    credentials: list[ClassCredentialSlot]

    model_config = ConfigDict(
        from_attributes=True,
    )


class ClassAPIKeyResponse(BaseModel):
    ai_provider: AIProvider | None = None
    has_gemini_credential: bool = False
    has_elevenlabs_credential: bool = False
    lecture_video_elevenlabs_only_mode: bool = False
    api_key: RedactedApiKey | None = None
    credentials: list[ClassCredentialSlot] | None = None

    model_config = ConfigDict(
        from_attributes=True,
    )


class DefaultAPIKey(BaseModel):
    id: int
    redacted_key: str
    name: str | None = None
    provider: str
    endpoint: str | None = None

    model_config = ConfigDict(
        from_attributes=True,
    )


class DefaultAPIKeys(BaseModel):
    default_keys: list[DefaultAPIKey]

    model_config = ConfigDict(
        from_attributes=True,
    )


class AssistantModel(BaseModel):
    id: str
    created: datetime
    owner: str
    name: str
    sort_order: float
    description: str
    default_prompt_id: str | None = None
    type: InteractionMode
    is_latest: bool
    is_new: bool
    highlight: bool
    supports_classic_assistants: bool
    supports_next_gen_assistants: bool
    supports_minimal_reasoning_effort: bool
    supports_none_reasoning_effort: bool
    supports_tools_with_none_reasoning_effort: bool = False
    supports_verbosity: bool
    supports_web_search: bool
    supports_mcp_server: bool
    supports_vision: bool
    vision_support_override: bool | None = None
    supports_file_search: bool
    supports_code_interpreter: bool
    supports_temperature: bool
    supports_temperature_with_reasoning_none: bool = False
    supports_reasoning: bool
    hide_in_model_selector: bool | None = None
    is_available: bool = True
    reasoning_effort_levels: list[int] | None = None


class AssistantModelLite(BaseModel):
    id: str
    supports_vision: bool
    azure_supports_vision: bool = False  # For future use
    supports_reasoning: bool = False


class AssistantModelLiteResponse(BaseModel):
    models: list[AssistantModelLite]

    model_config = ConfigDict(
        from_attributes=True,
    )


class AssistantModelDict(TypedDict):
    name: str
    sort_order: float
    is_latest: bool
    is_new: bool
    highlight: bool
    type: Literal["chat", "voice"]
    supports_classic_assistants: bool
    supports_next_gen_assistants: bool
    supports_minimal_reasoning_effort: bool
    supports_none_reasoning_effort: bool
    supports_tools_with_none_reasoning_effort: NotRequired[bool]
    supports_verbosity: bool
    supports_web_search: bool
    supports_mcp_server: bool
    supports_vision: bool
    supports_file_search: bool
    supports_code_interpreter: bool
    supports_temperature: bool
    supports_temperature_with_reasoning_none: NotRequired[bool]
    supports_reasoning: bool
    description: str
    reasoning_effort_levels: NotRequired[list[int]]
    default_prompt_id: NotRequired[str]


class AssistantDefaultPrompt(BaseModel):
    id: str
    prompt: str


class AssistantModels(BaseModel):
    cache_mode: Literal["redis", "direct"] = "direct"
    models: list[AssistantModel]
    default_prompts: list[AssistantDefaultPrompt] = []
    enforce_classic_assistants: bool = False


class Classes(BaseModel):
    classes: list[Class]

    model_config = ConfigDict(
        from_attributes=True,
    )


class OpenAIRunError(BaseModel):
    code: str
    message: str


class OpenAIRun(BaseModel):
    # See OpenAI's Run type. We select a subset of fields.
    id: str
    assistant_id: str
    cancelled_at: int | None
    completed_at: int | None
    created_at: float
    expires_at: int | None
    failed_at: int | None
    instructions: SecretStr
    last_error: OpenAIRunError | None
    metadata: dict[str, str]
    model: str
    object: Literal["thread.run"]
    status: (
        Literal["queued"]
        | Literal["in_progress"]
        | Literal["requires_action"]
        | Literal["cancelling"]
        | Literal["cancelled"]
        | Literal["failed"]
        | Literal["incomplete"]
        | Literal["completed"]
        | Literal["expired"]
        | Literal["pending"]
    )
    thread_id: str
    tools: list[Tool]
    # required_action // not shown
    # usage // not shown


class ImageFile(BaseModel):
    file_id: str


class MessageContentCodeOutputImageFile(BaseModel):
    image_file: ImageFile
    type: Literal["code_output_image_file"]


class MessageContentCodeOutputImageURL(BaseModel):
    url: str
    type: Literal["code_output_image_url"]


class MessageContentCodeOutputLogs(BaseModel):
    logs: str
    type: Literal["code_output_logs"]


class MessageContentCode(BaseModel):
    code: str
    type: Literal["code"]


CodeInterpreterMessageContent = Union[
    MessageContentCodeOutputImageFile,
    MessageContentCode,
    MessageContentCodeOutputImageURL,
    MessageContentCodeOutputLogs,
]


class CodeInterpreterPlaceholderContent(BaseModel):
    run_id: str
    step_id: str
    thread_id: str
    type: Literal["code_interpreter_call_placeholder"]


class FileSearchCall(BaseModel):
    step_id: str
    type: Literal["file_search_call"]
    queries: list[str]
    status: Literal["in_progress", "searching", "completed", "incomplete", "failed"]


class FileSearchMessage(BaseModel):
    id: str
    assistant_id: str
    created_at: float
    content: list[FileSearchCall]
    metadata: dict[str, str]
    object: Literal["thread.message"]
    message_type: Literal["file_search_call"]
    role: Literal["assistant"]
    run_id: str
    thread_id: str
    output_index: int | None = None


class WebSearchActionType(StrEnum):
    SEARCH = "search"
    FIND = "find"
    OPEN_PAGE = "open_page"


class WebSearchCall(BaseModel):
    step_id: str
    type: Literal["web_search_call"]
    action: WebSearchAction | None = None
    status: Literal["in_progress", "searching", "completed", "incomplete", "failed"]


class WebSearchMessage(BaseModel):
    id: str
    assistant_id: str
    created_at: float
    content: list[WebSearchCall]
    metadata: dict[str, str]
    object: Literal["thread.message"]
    message_type: Literal["web_search_call"]
    role: Literal["assistant"]
    run_id: str
    thread_id: str
    output_index: int | None = None


class MCPListToolsTool(BaseModel):
    name: str
    description: str | None = None
    input_schema: dict[str, Any] | None = None
    annotations: dict[str, Any] | None = None


class MCPServerCall(BaseModel):
    step_id: str
    type: Literal["mcp_server_call"]
    server_label: str
    server_name: str | None = None
    tool_name: str | None = None
    arguments: str | None = None
    output: str | None = None
    error: dict[str, Any] | str | None = None
    status: (
        Literal[
            "in_progress",
            "completed",
            "incomplete",
            "calling",
            "failed",
        ]
        | None
    ) = None


class MCPListToolsCall(BaseModel):
    step_id: str
    type: Literal["mcp_list_tools_call"]
    server_label: str
    server_name: str | None = None
    tools: list[MCPListToolsTool] = []
    error: dict[str, Any] | str | None = None
    status: (
        Literal[
            "in_progress",
            "completed",
            "incomplete",
            "calling",
            "failed",
        ]
        | None
    ) = None


class MCPMessage(BaseModel):
    id: str
    assistant_id: str
    created_at: float
    content: list[MCPServerCall | MCPListToolsCall]
    metadata: dict[str, str]
    object: Literal["thread.message"]
    message_type: Literal["mcp_server_call", "mcp_list_tools_call"]
    role: Literal["assistant"]
    run_id: str
    thread_id: str
    output_index: int | None = None


class CodeInterpreterMessage(BaseModel):
    id: str
    assistant_id: str
    created_at: float
    content: (
        list[CodeInterpreterMessageContent] | list[CodeInterpreterPlaceholderContent]
    )
    metadata: dict[str, str]
    object: Literal["thread.message"] | Literal["code_interpreter_call_placeholder"]
    message_type: Literal["code_interpreter_call"] | None = None
    role: Literal["assistant"]
    run_id: str
    thread_id: str
    output_index: int | None = None


class CodeInterpreterMessages(BaseModel):
    ci_messages: list[CodeInterpreterMessage] = []


class ThreadRun(BaseModel):
    thread: Thread
    run: OpenAIRun | None

    model_config = ConfigDict(
        from_attributes=True,
    )


class ThreadParticipants(BaseModel):
    user: list[str]
    assistant: dict[int, str]


class MessagePhase(StrEnum):
    COMMENTARY = "commentary"
    FINAL_ANSWER = "final_answer"


ThreadAnnotation: TypeAlias = Annotated[
    Union[FileCitationAnnotation, FilePathAnnotation, AnnotationURLCitation],
    Field(discriminator="type"),
]


class ThreadText(OpenAIText):
    annotations: list[ThreadAnnotation]


class ThreadTextContentBlock(TextContentBlock):
    text: ThreadText


class ThreadFollowupSuggestionsContentBlock(BaseModel):
    type: Literal["followup_suggestions"]
    suggestions: list[str]


ThreadMessageContent: TypeAlias = Annotated[
    Union[
        ImageFileContentBlock,
        ImageURLContentBlock,
        ThreadTextContentBlock,
        RefusalContentBlock,
        ThreadFollowupSuggestionsContentBlock,
    ],
    Field(discriminator="type"),
]


class ThreadMessage(OpenAIMessage):
    status: Literal["in_progress", "incomplete", "completed"] | None
    """
    The status of the message, which can be either `in_progress`, `incomplete`, or
    `completed`. Can be `None` for user messages.
    """

    created_at: float | int
    """Classic Assistants:
    The Unix timestamp (in seconds) for when the message was created.

    Next-Gen Assistants:
    The Unix timestamp (in fractional seconds) for when the message was created."""

    output_index: int | None = None
    """The output index of the message, if applicable for Next-Gen Assistants."""

    phase: MessagePhase | None = None
    """Assistant message phase for supported next-gen models; otherwise `None`."""

    content: list[ThreadMessageContent]
    """The content of the message in array of text and/or images."""

    metadata: dict[str, str | bool | int] | None = None
    """Set of 16 key-value pairs that can be attached to an object.

    This can be useful for storing additional information about the object in a
    structured format, and querying for objects via API or the dashboard.

    Keys are strings with a maximum length of 64 characters. Values are strings with
    a maximum length of 512 characters.

    **Departure from OpenAI API:** This field can also include typed local metadata
    values, such as integers, in addition to the previously supported strings and
    booleans.
    """


class ThreadMessages(BaseModel):
    limit: int
    messages: list[ThreadMessage]
    fs_messages: list[FileSearchMessage] = []
    ci_messages: list[CodeInterpreterMessage] = []
    ws_messages: list[WebSearchMessage] = []
    mcp_messages: list[MCPMessage] = []
    reasoning_messages: list["ReasoningMessage"] = []
    has_more: bool


class VoiceModeRecording(BaseModel):
    recording_id: str
    duration: int

    model_config = ConfigDict(
        from_attributes=True,
    )


class ThreadWithMeta(BaseModel):
    thread: Thread
    read_only: bool = False
    read_only_message: str | None = None
    assistant_avatar_url: str | None = None
    model: str
    tools_available: str
    run: OpenAIRun | None
    messages: list[ThreadMessage]
    limit: int
    ci_messages: list[CodeInterpreterMessage] | None
    fs_messages: list[FileSearchMessage] | None = None
    ws_messages: list[WebSearchMessage] | None = None
    mcp_messages: list[MCPMessage] | None = None
    reasoning_messages: list["ReasoningMessage"] | None = None
    attachments: dict[str, File] | None
    instructions: str | None
    lecture_video_id: int | None = None
    lecture_video_matches_assistant: bool | None = None
    lecture_slide_matches_assistant: bool | None = None
    lecture_video_session: LectureVideoSession | None = None
    lecture_video_tts_available: bool = False
    lecture_video_captions_available: bool = False
    lecture_slide_deck: LectureSlideDeckView | None = None
    lecture_slide_tts_available: bool = False
    lecture_slide_captions_available: bool = False
    interactive_lesson_session: InteractiveLessonSession | None = None
    recording: VoiceModeRecording | None = None
    has_more: bool

    model_config = ConfigDict(
        from_attributes=True,
    )


class FileSearchToolAnnotationResult(BaseModel):
    file_id: str
    filename: str
    text: str


class AuthToken(BaseModel):
    """Auth Token - minimal token used to log in."""

    sub: str
    exp: int
    iat: int


class CanvasToken(BaseModel):
    """Canvas Token - minimal token used to sync class with Canvas course."""

    class_id: str
    user_id: str
    lms_tenant: str
    exp: int
    iat: int


class CanvasRedirect(BaseModel):
    url: str


class CourseBridgeAccessToken(BaseModel):
    access_token: str
    expires_in: int | None = None
    token_type: str | None = None
    scope: str | None = None


class SessionToken(BaseModel):
    """Session Token - stores information about user for a session."""

    sub: str
    exp: int
    iat: int


class SessionStatus(StrEnum):
    VALID = auto()
    ANONYMOUS = auto()
    MISSING = auto()
    INVALID = auto()
    ERROR = auto()


class SessionState(BaseModel):
    status: SessionStatus
    error: str | None = None
    token: SessionToken | None = None
    user: User | None = None
    profile: Profile | None = None
    agreement_id: int | None = None


class ConnectorService(BaseModel):
    slug: str = Field(..., min_length=1, pattern=r"^[a-z0-9_-]+$")
    display_name: str = Field(..., min_length=1)


class ConnectorServices(BaseModel):
    services: list[ConnectorService]


class ConnectorConfigSchema(BaseModel):
    id: int
    service: str
    account_scope: str
    display_name: str
    host: str
    client_id: str
    enabled: bool
    created: datetime
    updated: datetime

    model_config = ConfigDict(from_attributes=True)


class ConnectorConfigs(BaseModel):
    configs: list[ConnectorConfigSchema]


class CreateConnectorConfig(BaseModel):
    service: str = Field(..., min_length=1)
    account_scope: str = Field(..., min_length=1)
    display_name: str = Field(..., min_length=1)
    host: str = Field(..., min_length=1)
    client_id: str = Field(..., min_length=1)
    client_secret: str = Field(..., min_length=1)
    enabled: bool = True

    @field_validator(
        "service",
        "account_scope",
        "display_name",
        "host",
        "client_id",
        "client_secret",
    )
    @classmethod
    def strip_required_strings(cls, v: str) -> str:
        value = v.strip()
        if not value:
            raise ValueError("field must not be empty after stripping whitespace")
        return value


class UpdateConnectorConfig(BaseModel):
    account_scope: str = Field(..., min_length=1)
    display_name: str = Field(..., min_length=1)
    host: str = Field(..., min_length=1)
    client_id: str = Field(..., min_length=1)
    client_secret: str | None = Field(
        default=None,
        description="Set to null to keep the existing connector secret.",
    )
    enabled: bool

    @field_validator("account_scope", "display_name", "host", "client_id")
    @classmethod
    def strip_required_strings(cls, v: str) -> str:
        value = v.strip()
        if not value:
            raise ValueError("field must not be empty after stripping whitespace")
        return value

    @field_validator("client_secret")
    @classmethod
    def strip_optional_secret(cls, v: str | None) -> str | None:
        if v is None:
            return None
        value = v.strip()
        if not value:
            raise ValueError(
                "client_secret must not be empty after stripping whitespace"
            )
        return value


class Support(BaseModel):
    blurb: str
    can_post: bool


class SupportRequest(BaseModel):
    email: str | None = None
    name: str | None = None
    category: str | None = None
    message: str = Field(..., min_length=1, max_length=1000)


class FileTypeInfo(BaseModel):
    name: str
    mime_type: str
    file_search: bool
    code_interpreter: bool
    vision: bool
    input_file: bool = False
    extensions: list[str]


class FileUploadSupport(BaseModel):
    types: list[FileTypeInfo]
    allow_private: bool
    private_file_max_size: int
    class_file_max_size: int
    assistant_avatar_max_size: int


class GrantQuery(BaseModel):
    target_type: str
    target_id: int
    relation: str


class GrantsQuery(BaseModel):
    grants: list[GrantQuery]


class GrantDetail(BaseModel):
    request: GrantQuery
    verdict: bool


class Grants(BaseModel):
    grants: list[GrantDetail]


class GrantsList(BaseModel):
    subject_type: str
    subject_id: int
    target_type: str
    relation: str
    target_ids: list[int]


class AgreementBody(BaseModel):
    id: int
    body: str

    model_config = ConfigDict(
        from_attributes=True,
    )


class Agreement(BaseModel):
    id: int
    name: str
    created: datetime
    updated: datetime | None

    model_config = ConfigDict(
        from_attributes=True,
    )


class Agreements(BaseModel):
    agreements: list[Agreement]

    model_config = ConfigDict(
        from_attributes=True,
    )


class AgreementPolicyLite(BaseModel):
    id: int

    model_config = ConfigDict(
        from_attributes=True,
    )


class AgreementDetail(BaseModel):
    id: int
    name: str
    body: str
    policies: list[AgreementPolicyLite]

    model_config = ConfigDict(
        from_attributes=True,
    )


class AgreementLite(BaseModel):
    id: int
    name: str

    model_config = ConfigDict(
        from_attributes=True,
    )


class AgreementPolicy(BaseModel):
    id: int
    name: str
    agreement_id: int
    agreement: AgreementLite
    not_before: datetime | None
    not_after: datetime | None
    apply_to_all: bool

    model_config = ConfigDict(
        from_attributes=True,
    )


class ExternalLoginProviderLite(BaseModel):
    id: int

    model_config = ConfigDict(
        from_attributes=True,
    )


class AgreementPolicyDetail(BaseModel):
    id: int
    name: str
    agreement_id: int
    not_before: datetime | None
    not_after: datetime | None
    apply_to_all: bool
    limit_to_providers: list[ExternalLoginProviderLite] | None

    model_config = ConfigDict(
        from_attributes=True,
    )


class AgreementPolicies(BaseModel):
    policies: list[AgreementPolicy]

    model_config = ConfigDict(
        from_attributes=True,
    )


class CreateAgreementRequest(BaseModel):
    name: str
    body: str


class UpdateAgreementRequest(BaseModel):
    name: str | None = None
    body: str | None = None


class ToggleAgreementPolicyRequest(BaseModel):
    action: Literal["enable", "disable"]


class CreateAgreementPolicyRequest(BaseModel):
    name: str
    agreement_id: int
    apply_to_all: bool
    limit_to_providers: list[int] | None


class UpdateAgreementPolicyRequest(BaseModel):
    name: str | None = None
    agreement_id: int | None = None
    apply_to_all: bool | None = None
    limit_to_providers: list[int] | None = None


class AnnotationType(StrEnum):
    FILE_PATH = "file_path"
    URL_CITATION = "url_citation"
    FILE_CITATION = "file_citation"
    CONTAINER_FILE_CITATION = "container_file_citation"


class CodeInterpreterOutputType(StrEnum):
    LOGS = "logs"
    IMAGE = "image"


class ToolCallType(StrEnum):
    CODE_INTERPRETER = "code_interpreter_call"
    FILE_SEARCH = "file_search_call"
    WEB_SEARCH = "web_search_call"
    MCP_SERVER = "mcp_server_call"
    MCP_LIST_TOOLS = "mcp_list_tools_call"


class ToolCallStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    SEARCHING = "searching"
    INTERPRETING = "interpreting"
    CALLING = "calling"
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    FAILED = "failed"


class MessagePartType(StrEnum):
    INPUT_TEXT = "input_text"
    INPUT_IMAGE = "input_image"
    INPUT_FILE = "input_file"
    OUTPUT_TEXT = "output_text"
    REFUSAL = "refusal"


class MessageStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    PENDING = "pending"


class ReasoningStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"


class ReasoningSummaryPart(BaseModel):
    id: int
    part_index: int
    summary_text: str


class ReasoningCall(BaseModel):
    step_id: str
    type: Literal["reasoning"]
    summary: list[ReasoningSummaryPart]
    status: ReasoningStatus
    thought_for: str | None = None


class ReasoningMessage(BaseModel):
    id: str
    assistant_id: str
    created_at: float
    content: list[ReasoningCall]
    metadata: dict[str, str]
    object: Literal["thread.message"]
    message_type: Literal["reasoning"]
    role: Literal["assistant"]
    run_id: str
    thread_id: str
    output_index: int | None = None


class MessageRole(StrEnum):
    USER = "user"
    SYSTEM = "system"
    ASSISTANT = "assistant"
    DEVELOPER = "developer"


class RunStatus(StrEnum):
    QUEUED = "queued"
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    INCOMPLETE = "incomplete"
