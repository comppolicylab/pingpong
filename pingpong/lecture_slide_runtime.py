from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy.ext.asyncio import AsyncSession

import pingpong.interactive_lesson_runtime as interactive_lesson_runtime
import pingpong.models as models
import pingpong.schemas as schemas
from pingpong.now import NowFn

CONTROLLER_SESSION_HEADER = "x-lecture-slide-controller-session"
CONTROLLER_LEASE_DURATION_MS = interactive_lesson_runtime.CONTROLLER_LEASE_DURATION_MS
ERROR_CONTROLLER_LEASE_EXPIRED = (
    interactive_lesson_runtime.ERROR_CONTROLLER_LEASE_EXPIRED
)
PLAYBACK_PROGRESS_TOLERANCE_MS = (
    interactive_lesson_runtime.PLAYBACK_PROGRESS_TOLERANCE_MS
)
MIN_PLAYBACK_RATE = interactive_lesson_runtime.MIN_PLAYBACK_RATE
MAX_PLAYBACK_RATE = interactive_lesson_runtime.MAX_PLAYBACK_RATE
PLAYBACK_RATE_STEP = interactive_lesson_runtime.PLAYBACK_RATE_STEP

MSG_STALE_PAGE = interactive_lesson_runtime.MSG_STALE_PAGE
MSG_TAB_DISCONNECTED = interactive_lesson_runtime.MSG_TAB_DISCONNECTED
MSG_LESSON_UPDATED = interactive_lesson_runtime.MSG_LESSON_UPDATED
MSG_QUESTION_ALREADY_CLOSED = interactive_lesson_runtime.MSG_QUESTION_ALREADY_CLOSED
MSG_REFRESH_AND_RETRY = interactive_lesson_runtime.MSG_REFRESH_AND_RETRY

LectureSlideRuntimeError = interactive_lesson_runtime.InteractiveLessonRuntimeError
LectureSlideNotFoundError = interactive_lesson_runtime.InteractiveLessonNotFoundError
LectureSlideValidationError = (
    interactive_lesson_runtime.InteractiveLessonValidationError
)
LectureSlideConflictError = interactive_lesson_runtime.InteractiveLessonConflictError


@dataclass(frozen=True)
class _TranslatedQuestionOption:
    source: models.LectureSlideQuestionOption
    option_text: str
    continue_offset_ms: int
    continue_slide_offset_ms: int
    post_answer_text: str | None

    def __getattr__(self, name: str) -> Any:
        if name == "source":
            raise AttributeError(name)
        return getattr(self.source, name)


@dataclass(frozen=True)
class _TranslatedQuestion:
    source: models.LectureSlideQuestion
    question_text: str
    stop_offset_ms: int
    slide_offset_ms: int
    options: list[_TranslatedQuestionOption]
    correct_option: _TranslatedQuestionOption | None
    intro_text: str

    def __getattr__(self, name: str) -> Any:
        if name == "source":
            raise AttributeError(name)
        return getattr(self.source, name)


def usable_lecture_slide_translation(
    thread: models.Thread,
) -> models.LectureSlideTranslation | None:
    deck = thread.lecture_slide_deck
    translation = thread.lecture_slide_translation
    if (
        deck is None
        or translation is None
        or not translation.has_complete_timeline_for_deck(deck)
    ):
        return None
    return translation


def _timeline(pages: Any) -> list[tuple[int, int, int]]:
    return sorted(
        (page.position, page.start_offset_ms, page.end_offset_ms)
        for page in pages
        if page.start_offset_ms is not None and page.end_offset_ms is not None
    )


def timeline_pages(thread: models.Thread) -> list[tuple[int, int, int]]:
    translation = usable_lecture_slide_translation(thread)
    if translation is not None:
        return _timeline(translation.pages)
    deck = thread.lecture_slide_deck
    return _timeline(deck.pages) if deck is not None else []


def _page_index(pages: list[tuple[int, int, int]], offset_ms: int) -> int:
    return next(
        (index for index, (_, _, end) in enumerate(pages) if offset_ms < end),
        len(pages) - 1,
    )


def _remap_offset(
    old_pages: list[tuple[int, int, int]],
    new_pages: list[tuple[int, int, int]],
    offset_ms: int,
) -> int:
    index = _page_index(old_pages, offset_ms)
    _, start, end = old_pages[index]
    _, new_start, new_end = new_pages[index]
    fraction = (
        min(max((offset_ms - start) / (end - start), 0.0), 1.0) if end > start else 0.0
    )
    return new_start + round(fraction * (new_end - new_start))


def realign_slide_context(
    context: schemas.LectureSlideContextV5, deck: models.LectureSlideDeck
) -> bool:
    """Retime a parsed context in place when narration changes on the same slides."""
    old = [
        (slide.slide_position, slide.start_offset_ms, slide.end_offset_ms)
        for slide in context.slides
        if slide.start_offset_ms is not None and slide.end_offset_ms is not None
    ]
    new = _timeline(deck.pages)
    if not old or old == new:
        return False
    if [p for p, _, _ in old] != [p for p, _, _ in new]:
        return False

    for timeline in (old, new):
        previous_end = 0
        for _, start, end in timeline:
            if start != previous_end or end <= start:
                return False
            previous_end = end

    # A moment can span several slides. Map each boundary on its own slide.
    for moment in context.moment_contexts:
        moment.start_offset_ms = _remap_offset(old, new, moment.start_offset_ms)
        moment.center_offset_ms = _remap_offset(old, new, moment.center_offset_ms)
        moment.end_offset_ms = _remap_offset(old, new, moment.end_offset_ms)
    for checkpoint in context.summary_checkpoints:
        checkpoint.end_offset_ms = _remap_offset(old, new, checkpoint.end_offset_ms)
    ranges = {position: (start, end) for position, start, end in new}
    for slide in context.slides:
        if slide.slide_position in ranges:
            slide.start_offset_ms, slide.end_offset_ms = ranges[slide.slide_position]
    return True


def to_source_offset(thread: models.Thread, offset_ms: int) -> int:
    deck = thread.lecture_slide_deck
    if deck is None or usable_lecture_slide_translation(thread) is None:
        return offset_ms
    source_pages = _timeline(deck.pages)
    translated_pages = timeline_pages(thread)
    if not source_pages or len(source_pages) != len(translated_pages):
        return offset_ms
    return _remap_offset(translated_pages, source_pages, offset_ms)


class LectureSlideAdapter:
    state_model: Any = models.LectureSlideThreadState
    interaction_model: Any = models.LectureSlideInteraction
    state_enum: Any = schemas.InteractiveLessonSessionState

    async def get_thread_with_context(
        self, session: AsyncSession, thread_id: int
    ) -> models.Thread | None:
        return await models.Thread.get_by_id_with_lecture_slide_context(
            session, thread_id
        )

    def get_asset(self, thread: models.Thread) -> models.LectureSlideDeck | None:
        return thread.lecture_slide_deck

    def get_questions(
        self, thread: models.Thread
    ) -> list[interactive_lesson_runtime.LessonQuestion]:
        if thread.lecture_slide_deck is None:
            return []
        translation = usable_lecture_slide_translation(thread)
        if translation is not None:
            texts = getattr(translation, "question_texts", None) or {}
            translated_pages = {page.position: page for page in translation.pages}
            translated_speech = {
                narration.source_narration_id: narration.text
                for narration in translation.narrations
            }
            translated_questions: list[_TranslatedQuestion] = []
            for question in thread.lecture_slide_deck.questions:
                if (
                    question.slide_position is None
                    or (page := translated_pages.get(question.slide_position)) is None
                    or page.start_offset_ms is None
                    or page.end_offset_ms is None
                ):
                    continue
                # Translated narration has different word timings, so questions
                # intentionally snap to the translated slide boundary.
                slide_offset_ms = page.end_offset_ms - page.start_offset_ms
                options: list[_TranslatedQuestionOption] = []
                for option in question.options:
                    if (
                        option.continue_slide_position is None
                        or (
                            continue_page := translated_pages.get(
                                option.continue_slide_position
                            )
                        )
                        is None
                        or continue_page.start_offset_ms is None
                        or continue_page.end_offset_ms is None
                    ):
                        options = []
                        break
                    options.append(
                        _TranslatedQuestionOption(
                            source=option,
                            option_text=texts.get(f"option:{option.id}")
                            or option.option_text,
                            post_answer_text=translated_speech.get(
                                option.post_narration_id, option.post_answer_text
                            ),
                            continue_offset_ms=continue_page.end_offset_ms,
                            continue_slide_offset_ms=(
                                continue_page.end_offset_ms
                                - continue_page.start_offset_ms
                            ),
                        )
                    )
                if len(options) != len(question.options):
                    continue
                correct_option = next(
                    (
                        option
                        for option in options
                        if question.correct_option is not None
                        and option.id == question.correct_option.id
                    ),
                    None,
                )
                translated_questions.append(
                    _TranslatedQuestion(
                        source=question,
                        question_text=texts.get(f"question:{question.id}")
                        or question.question_text,
                        intro_text=translated_speech.get(
                            question.intro_narration_id, question.intro_text
                        ),
                        stop_offset_ms=page.end_offset_ms,
                        slide_offset_ms=slide_offset_ms,
                        options=options,
                        correct_option=correct_option,
                    )
                )
            return cast(
                list[interactive_lesson_runtime.LessonQuestion],
                translated_questions,
            )
        return cast(
            list[interactive_lesson_runtime.LessonQuestion],
            [
                question
                for question in thread.lecture_slide_deck.questions
                if question.slide_offset_ms is not None
                and question.stop_offset_ms is not None
            ],
        )

    def questions_are_derived(self, thread: models.Thread) -> bool:
        return usable_lecture_slide_translation(thread) is not None

    def get_state(
        self, thread: models.Thread
    ) -> interactive_lesson_runtime.LessonState | None:
        return cast(
            interactive_lesson_runtime.LessonState | None, thread.lecture_slide_state
        )

    def set_state(
        self, thread: models.Thread, state: interactive_lesson_runtime.LessonState
    ) -> None:
        thread.lecture_slide_state = cast(models.LectureSlideThreadState, state)

    def matches_assistant(self, thread: models.Thread) -> bool:
        return lecture_slide_matches_assistant(thread)

    def lesson_chat_available(self, asset: object) -> bool:
        deck = cast(models.LectureSlideDeck, asset)
        return deck.context_version in {4, 5} and deck.lecture_slide_chat_available

    def timeline_bypass_enabled(self, thread: models.Thread) -> bool:
        return bool(thread.assistant and thread.assistant.allow_lesson_timeline_bypass)

    def initial_state_fields(self) -> dict[str, Any]:
        return {"last_chat_context_end_ms": 0}

    async def change_language(
        self,
        session: AsyncSession,
        state: interactive_lesson_runtime.LessonState,
        language_code: str,
    ) -> None:
        from pingpong import lecture_threads

        thread = state.thread
        deck = thread.lecture_slide_deck
        code = language_code.strip().lower()
        if deck is None or code == (thread.lecture_language_code or "original"):
            return
        translation = None
        if code != "original":
            translation = await models.LectureSlideTranslation.get_by_deck_and_language(
                session, deck.id, code
            )
            if translation is None or not await lecture_threads.translation_is_playable(
                session, deck, translation
            ):
                raise LectureSlideValidationError(
                    "This language is not available for this lesson."
                )
        slide_state = cast(models.LectureSlideThreadState, state)
        old_pages = timeline_pages(thread)
        thread.lecture_slide_translation = translation
        thread.lecture_language_code = (
            translation.language_code if translation else "original"
        )
        thread.lecture_language_name = (
            translation.language_name if translation else "Original"
        )
        new_pages = timeline_pages(thread)
        if not old_pages or len(old_pages) != len(new_pages):
            raise LectureSlideValidationError(
                "This language is not available for this lesson."
            )
        slide_state.furthest_offset_ms = _remap_offset(
            old_pages, new_pages, slide_state.furthest_offset_ms or 0
        )
        if slide_state.last_chat_context_end_ms is not None:
            slide_state.last_chat_context_end_ms = _remap_offset(
                old_pages, new_pages, slide_state.last_chat_context_end_ms
            )
        question = interactive_lesson_runtime.get_current_question(
            thread, state, adapter=self
        )
        if question is not None and slide_state.state in {
            schemas.InteractiveLessonSessionState.AWAITING_ANSWER,
            schemas.InteractiveLessonSessionState.AWAITING_POST_ANSWER_RESUME,
        }:
            slide_state.last_known_offset_ms = question.stop_offset_ms
        else:
            slide_state.last_known_offset_ms = new_pages[
                _page_index(old_pages, slide_state.last_known_offset_ms or 0)
            ][1]

    def to_storage_event(
        self, event_type: schemas.InteractiveLessonInteractionEventType
    ) -> schemas.InteractiveLessonInteractionEventType:
        return event_type


_SLIDE_ADAPTER = LectureSlideAdapter()


def has_active_controller(
    state: models.LectureSlideThreadState, now: datetime | None = None
) -> bool:
    return interactive_lesson_runtime.has_active_controller(state, now)


def lecture_slide_matches_assistant(thread: models.Thread | None) -> bool:
    if not thread or not thread.assistant_id or not thread.lecture_slide_deck_id:
        return False
    assistant = thread.assistant
    return bool(
        assistant
        and assistant.lecture_slide_deck_id is not None
        and assistant.lecture_slide_deck_id == thread.lecture_slide_deck_id
    )


def narration_allowed_for_thread_state(
    thread: models.Thread, narration_id: int
) -> bool:
    state = thread.lecture_slide_state
    if state is None:
        return False

    current_question = interactive_lesson_runtime.get_current_question(
        thread, state, adapter=_SLIDE_ADAPTER
    )
    if (
        state.state
        in {
            schemas.InteractiveLessonSessionState.PLAYING,
            schemas.InteractiveLessonSessionState.AWAITING_ANSWER,
        }
        and current_question is not None
        and current_question.intro_narration_id == narration_id
    ):
        return True

    return bool(
        state.state == schemas.InteractiveLessonSessionState.AWAITING_POST_ANSWER_RESUME
        and state.active_option is not None
        and state.active_option.post_narration_id == narration_id
    )


def build_lecture_slide_session(
    thread: models.Thread,
    state: models.LectureSlideThreadState,
    *,
    furthest_offset_ms: int | None = None,
    latest_interaction_at: datetime | None = None,
    request_controller_session_id: str | None = None,
    request_actor: interactive_lesson_runtime.LessonActor | None = None,
    now: datetime | None = None,
) -> schemas.InteractiveLessonSession:
    return interactive_lesson_runtime.build_interactive_lesson_session(
        thread,
        state,
        adapter=_SLIDE_ADAPTER,
        furthest_offset_ms=furthest_offset_ms,
        latest_interaction_at=latest_interaction_at,
        request_controller_session_id=request_controller_session_id,
        request_actor=request_actor,
        now=now,
    )


async def get_plausible_playback_offset_ms(
    session: AsyncSession,
    state: models.LectureSlideThreadState,
    *,
    current_time: datetime,
) -> int:
    return await interactive_lesson_runtime.get_plausible_playback_offset_ms(
        session,
        state,
        adapter=_SLIDE_ADAPTER,
        current_time=current_time,
    )


async def get_thread_session(
    session: AsyncSession,
    thread_id: int,
    *,
    request_controller_session_id: str | None = None,
    request_actor: interactive_lesson_runtime.LessonActor | None = None,
    nowfn: NowFn | None = None,
) -> schemas.InteractiveLessonSession | None:
    return await interactive_lesson_runtime.get_thread_session(
        session,
        thread_id,
        adapter=_SLIDE_ADAPTER,
        request_controller_session_id=request_controller_session_id,
        request_actor=request_actor,
        nowfn=nowfn,
    )


async def initialize_thread_state(
    session: AsyncSession, thread_id: int
) -> models.LectureSlideThreadState:
    return cast(
        models.LectureSlideThreadState,
        await interactive_lesson_runtime.initialize_thread_state(
            session, thread_id, adapter=_SLIDE_ADAPTER
        ),
    )


async def get_or_initialize_thread_state(
    session: AsyncSession,
    thread_id: int,
    *,
    for_update: bool = False,
) -> models.LectureSlideThreadState:
    return cast(
        models.LectureSlideThreadState,
        await interactive_lesson_runtime.get_or_initialize_thread_state(
            session, thread_id, adapter=_SLIDE_ADAPTER, for_update=for_update
        ),
    )


async def _append_interaction(
    session: AsyncSession,
    state: models.LectureSlideThreadState,
    *,
    actor_user_id: int | None,
    event_type: schemas.InteractiveLessonInteractionEventType,
    question_id: int | None = None,
    option_id: int | None = None,
    offset_ms: int | None = None,
    from_offset_ms: int | None = None,
    to_offset_ms: int | None = None,
    idempotency_key: str | None = None,
) -> models.LectureSlideInteraction:
    return cast(
        models.LectureSlideInteraction,
        await interactive_lesson_runtime._append_interaction(
            session,
            state,
            adapter=_SLIDE_ADAPTER,
            actor_user_id=actor_user_id,
            event_type=event_type,
            question_id=question_id,
            option_id=option_id,
            offset_ms=offset_ms,
            from_offset_ms=from_offset_ms,
            to_offset_ms=to_offset_ms,
            idempotency_key=idempotency_key,
        ),
    )


async def acquire_control(
    session: AsyncSession,
    thread_id: int,
    actor: interactive_lesson_runtime.LessonActor,
    *,
    nowfn: NowFn | None = None,
) -> tuple[str, schemas.InteractiveLessonSession]:
    return await interactive_lesson_runtime.acquire_control(
        session,
        thread_id,
        actor,
        adapter=_SLIDE_ADAPTER,
        nowfn=nowfn,
    )


async def release_control(
    session: AsyncSession,
    thread_id: int,
    actor: interactive_lesson_runtime.LessonActor,
    controller_session_id: str,
    *,
    nowfn: NowFn | None = None,
) -> schemas.InteractiveLessonSession:
    return await interactive_lesson_runtime.release_control(
        session,
        thread_id,
        actor,
        controller_session_id,
        adapter=_SLIDE_ADAPTER,
        nowfn=nowfn,
    )


async def renew_control(
    session: AsyncSession,
    thread_id: int,
    actor: interactive_lesson_runtime.LessonActor,
    controller_session_id: str,
    *,
    nowfn: NowFn | None = None,
) -> datetime:
    return await interactive_lesson_runtime.renew_control(
        session,
        thread_id,
        actor,
        controller_session_id,
        adapter=_SLIDE_ADAPTER,
        nowfn=nowfn,
    )


async def process_interaction(
    session: AsyncSession,
    thread_id: int,
    actor: interactive_lesson_runtime.LessonActor,
    request: schemas.InteractiveLessonInteractionRequest,
    *,
    nowfn: NowFn | None = None,
) -> schemas.InteractiveLessonSession:
    return await interactive_lesson_runtime.process_interaction(
        session,
        thread_id,
        actor,
        request,
        adapter=_SLIDE_ADAPTER,
        nowfn=nowfn,
    )
