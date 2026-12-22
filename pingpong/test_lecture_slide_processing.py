import asyncio
import json
import logging
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from pingpong import lecture_slide_processing, lecture_slide_service, models, schemas
from pingpong.config import config
from pingpong.migrations.m22_realign_slide_context import backfill_slide_context
from pingpong.now import utcnow

pytestmark = pytest.mark.asyncio


def _minimal_pdf(text: str) -> bytes:
    stream = f"BT /F1 24 Tf 72 720 Td ({text}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        + b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length "
        + str(len(stream)).encode("ascii")
        + b" >>\nstream\n"
        + stream
        + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii"))
        output.extend(obj)
        output.extend(b"\nendobj\n")
    xref_offset = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(
        f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return bytes(output)


def _openai_not_found_error(file_id: str) -> openai.NotFoundError:
    request = httpx.Request("GET", f"https://api.openai.com/v1/files/{file_id}")
    response = httpx.Response(404, request=request)
    return openai.NotFoundError(
        f"No file found with id '{file_id}'.",
        response=response,
        body={"error": {"message": "not found"}},
    )


async def test_gif_narration_frame_timestamps_scale_with_duration():
    short = lecture_slide_processing._gif_narration_frame_timestamps_ms(1_000)
    medium = lecture_slide_processing._gif_narration_frame_timestamps_ms(3_000)
    long = lecture_slide_processing._gif_narration_frame_timestamps_ms(5_000)
    unknown = lecture_slide_processing._gif_narration_frame_timestamps_ms(None)

    assert len(short) == 3
    assert short[0] == 0
    assert short[-1] == 900
    assert len(medium) == 5
    assert medium[0] == 0
    assert medium[-1] == 2_900
    assert len(long) == 8
    assert long[0] == 0
    assert long[-1] == 4_900
    assert unknown == [0, 967, 1_933, 2_900]


@pytest.mark.parametrize(
    "kind, content_type",
    [
        (schemas.LectureSlideContentKind.GIF, "image/gif"),
        (schemas.LectureSlideContentKind.VIDEO, "video/mp4"),
        (schemas.LectureSlideContentKind.VIDEO, "video/webm"),
    ],
)
async def test_animated_media_inputs_include_ordered_frame_labels(
    config, monkeypatch, kind, content_type
):
    media_key = f"animated.{content_type.split('/')[1]}"

    class Store:
        async def stream_video(self, key: str):
            assert key == media_key
            yield b"media-bytes"

    monkeypatch.setattr(config, "video_store", SimpleNamespace(store=Store()))

    def extract_frames(media_bytes: bytes, duration_ms: int | None):
        assert media_bytes == b"media-bytes"
        assert duration_ms == 5_000
        return [(0, b"first"), (2_500, b"middle"), (4_999, b"last")]

    monkeypatch.setattr(
        lecture_slide_processing, "_extract_gif_narration_frames", extract_frames
    )
    media = SimpleNamespace(
        key=media_key,
        content_type=content_type,
        content_kind=kind,
        duration_ms=5_000,
    )

    content = await lecture_slide_processing._lecture_slide_media_input_images(
        [(7, media)]
    )

    assert [item["text"] for item in content[::2]] == [
        f"{kind.value.upper()} at slide_position 7 — frame 1 of 3, t=0.00s:",
        f"{kind.value.upper()} at slide_position 7 — frame 2 of 3, t=2.50s:",
        f"{kind.value.upper()} at slide_position 7 — frame 3 of 3, t=5.00s:",
    ]
    assert [item["image_url"] for item in content[1::2]] == [
        "data:image/png;base64,Zmlyc3Q=",
        "data:image/png;base64,bWlkZGxl",
        "data:image/png;base64,bGFzdA==",
    ]


def _deck(
    *,
    class_id: int = 1,
    deck_id: int = 1,
    status: schemas.LectureSlideDeckStatus = schemas.LectureSlideDeckStatus.UPLOADED,
    slide_count: int = 1,
) -> models.LectureSlideDeck:
    source = models.LectureSlideSourceStoredObject(
        key=f"slides-{deck_id}.pdf",
        original_filename=f"slides-{deck_id}.pdf",
        content_type="application/pdf",
        content_length=100,
    )
    return models.LectureSlideDeck(
        id=deck_id,
        class_id=class_id,
        source_stored_object=source,
        display_name=f"Slides {deck_id}",
        voice_id="voice-test",
        generation_prompt="Manifest prompt",
        narration_prompt="Narration prompt",
        status=status,
        slide_count=slide_count,
    )


def _generated_slide_context_kwargs() -> dict:
    return {
        "deck_summary": "A compact lesson summary.",
        "slides": [
            schemas.LectureSlideContextSlideV5(
                slide_position=0,
                title="First",
                start_offset_ms=0,
                end_offset_ms=500,
                visible_text="First slide",
                visual_context="A simple opening slide.",
                narration_summary="The narration introduces the topic.",
                key_points=["The first point matters."],
                diagrams=[],
                equations_or_symbols=[],
            ),
            schemas.LectureSlideContextSlideV5(
                slide_position=1,
                title="Second",
                start_offset_ms=500,
                end_offset_ms=1200,
                visible_text="Second slide",
                visual_context="A follow-up example.",
                narration_summary="The narration applies the topic.",
                key_points=["The example applies the point."],
                diagrams=[],
                equations_or_symbols=[],
            ),
        ],
        "summary_checkpoints": [
            schemas.LectureSlideContextSummaryCheckpointV5(
                end_offset_ms=500,
                end_slide_position=0,
                summary="The topic has been introduced.",
            ),
            schemas.LectureSlideContextSummaryCheckpointV5(
                end_offset_ms=1200,
                end_slide_position=1,
                summary="The topic has been introduced and applied.",
            ),
        ],
        "moment_contexts": [
            schemas.LectureSlideContextMomentV5(
                start_offset_ms=0,
                center_offset_ms=500,
                end_offset_ms=1000,
                slide_position=0,
                before="The lesson is beginning.",
                at="The first point is introduced.",
                after="The lesson moves to the example.",
            )
        ],
    }


async def test_offset_is_in_window_keeps_zero_boundary_only_for_first_window():
    assert lecture_slide_processing._offset_is_in_window(0, 0, 1000)
    assert not lecture_slide_processing._offset_is_in_window(0, 1, 1000)
    assert lecture_slide_processing._offset_is_in_window(500, 1, 1000)
    assert not lecture_slide_processing._offset_is_in_window(1001, 1, 1000)


async def test_merge_slide_chunk_manifests_carries_cumulative_summaries_forward():
    first_manifest = lecture_slide_processing.GeneratedSlideManifest(
        deck_summary="First chunk summary.",
        slides=[
            schemas.LectureSlideContextSlideV5(
                slide_position=0,
                title="First",
                narration_summary="First slide.",
            )
        ],
        summary_checkpoints=[
            schemas.LectureSlideContextSummaryCheckpointV5(
                end_offset_ms=1000,
                end_slide_position=0,
                summary="First chunk summary.",
            )
        ],
        moment_contexts=[
            schemas.LectureSlideContextMomentV5(
                start_offset_ms=0,
                center_offset_ms=500,
                end_offset_ms=1000,
                slide_position=0,
                before="Before first.",
                at="At first.",
                after="After first.",
            )
        ],
    )
    second_manifest = lecture_slide_processing.GeneratedSlideManifest(
        deck_summary="Second chunk summary.",
        slides=[
            schemas.LectureSlideContextSlideV5(
                slide_position=1,
                title="Second",
                narration_summary="Second slide.",
            )
        ],
        summary_checkpoints=[
            schemas.LectureSlideContextSummaryCheckpointV5(
                end_offset_ms=2000,
                end_slide_position=1,
                summary="Second chunk summary.",
            )
        ],
        moment_contexts=[
            schemas.LectureSlideContextMomentV5(
                start_offset_ms=1000,
                center_offset_ms=1500,
                end_offset_ms=2000,
                slide_position=1,
                before="Before second.",
                at="At second.",
                after="After second.",
            )
        ],
    )

    merged = lecture_slide_processing._merge_slide_chunk_manifests(
        [first_manifest, second_manifest]
    )

    assert merged.deck_summary == "First chunk summary. Second chunk summary."
    assert [slide.slide_position for slide in merged.slides] == [0, 1]
    assert [checkpoint.summary for checkpoint in merged.summary_checkpoints] == [
        "First chunk summary.",
        "First chunk summary. Second chunk summary.",
    ]
    assert [moment.center_offset_ms for moment in merged.moment_contexts] == [500, 1500]


async def _create_class_and_deck(
    db, *, deck_id: int = 1, slide_count: int = 1
) -> models.LectureSlideDeck:
    async with db.async_session() as session:
        class_ = models.Class(id=1, name="Slide Class", api_key="sk-test")
        deck = _deck(deck_id=deck_id, slide_count=slide_count)
        session.add_all([class_, deck])
        await session.commit()
        return deck


@pytest.mark.parametrize("generation_model", [None, "gpt-5.6-sol"])
@pytest.mark.parametrize("started_by_assistant", [False, True])
async def test_material_model_is_separate_from_chat_model(
    db, generation_model, started_by_assistant
):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        assistant = models.Assistant(
            name="Slides",
            class_id=1,
            lecture_slide_deck_id=1,
            model="gpt-4o-mini",
            lecture_generation_model=generation_model,
        )
        session.add(assistant)
        await session.flush()
        deck = await session.get(models.LectureSlideDeck, 1)
        run = await lecture_slide_processing.queue_lecture_slide_processing_run(
            session,
            deck,
            requested_by_assistant_id=assistant.id if started_by_assistant else None,
        )
        await session.flush()
        assert await lecture_slide_processing._get_responses_model_for_run(
            session, run.id, deck.id
        ) == (generation_model or "gpt-4o-mini")
        assert assistant.model == "gpt-4o-mini"


async def test_narration_regeneration_can_force_question_regeneration(db):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        run = await lecture_slide_processing.queue_narration_text_processing_run(
            session,
            deck,
            requested_by_assistant_id=42,
            force_manifest_generation=True,
        )
        assert run is not None
        assert run.stage == schemas.LectureSlideProcessingStage.NARRATION_TEXT
        assert run.force_manifest_generation is True


async def test_queue_lecture_slide_processing_run_reuses_active_run(db):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None

        first = await lecture_slide_processing.queue_lecture_slide_processing_run(
            session, deck, requested_by_assistant_id=42
        )
        second = await lecture_slide_processing.queue_lecture_slide_processing_run(
            session, deck, requested_by_assistant_id=42
        )
        await session.commit()

        assert first is not None
        assert second is not None
        assert first.id == second.id
        assert deck.status == schemas.LectureSlideDeckStatus.PROCESSING
        assert first.stage == schemas.LectureSlideProcessingStage.SLIDE_ASSET_EXTRACTION
        assert first.attempt_number == 1


async def test_translation_queue_deduplicates_and_preserves_retry_history(db):
    async with db.async_session() as session:
        deck = _deck(status=schemas.LectureSlideDeckStatus.READY, slide_count=1)
        page = models.LectureSlidePage(
            lecture_slide_deck=deck,
            position=0,
            content_kind=schemas.LectureSlideContentKind.SLIDE,
            narration_text="Source narration",
        )
        session.add_all([deck, page])
        await session.flush()

        await lecture_slide_processing.queue_lecture_slide_translation(
            session,
            deck,
            language_code="es",
            language_name="Spanish",
            openai_model="gpt-4.1-mini",
        )
        translation = await models.LectureSlideTranslation.get_by_deck_and_language(
            session, deck.id, "es"
        )
        assert translation is not None
        await lecture_slide_processing.queue_lecture_slide_translation(
            session,
            deck,
            language_code="es",
            language_name="Spanish",
            openai_model="gpt-5-mini",
        )
        runs = list(
            await session.scalars(
                select(models.LectureSlideTranslationRun).where(
                    models.LectureSlideTranslationRun.translation_id_snapshot
                    == translation.id
                )
            )
        )
        assert len(runs) == 1

        audio = models.LectureSlideNarrationStoredObject(
            key="translated-part.webm",
            content_type="audio/webm",
            content_length=100,
            duration_ms=500,
        )
        session.add(audio)
        await session.flush()
        translated_page = models.LectureSlideTranslationPage(
            translation_id=translation.id,
            position=0,
            narration_text="Narración traducida",
            narration_stored_object_id=audio.id,
            word_timings=[],
        )
        session.add(translated_page)
        runs[0].status = schemas.LectureSlideTranslationRunStatus.FAILED
        translation.status = schemas.LectureSlideTranslationStatus.FAILED
        await session.flush()

        await lecture_slide_processing.queue_lecture_slide_translation(
            session,
            deck,
            language_code="es",
            language_name="Spanish",
            openai_model="gpt-5-mini",
        )
        runs = list(
            await session.scalars(
                select(models.LectureSlideTranslationRun)
                .where(
                    models.LectureSlideTranslationRun.translation_id_snapshot
                    == translation.id
                )
                .order_by(models.LectureSlideTranslationRun.attempt_number)
            )
        )

        assert translation.openai_model == "gpt-4.1-mini"
        assert [run.attempt_number for run in runs] == [1, 2]
        assert runs[-1].completed_parts == 1
        assert translated_page.narration_stored_object_id == audio.id


@pytest.mark.parametrize("video_muted", [False, True])
async def test_translation_uses_one_structured_call_for_eligible_pages(
    db, monkeypatch, video_muted
):
    async with db.async_session() as session:
        class_ = models.Class(id=1, name="Slide Class", api_key="sk-test")
        deck = _deck(status=schemas.LectureSlideDeckStatus.READY, slide_count=3)
        deck.class_ = class_
        pages = [
            models.LectureSlidePage(
                lecture_slide_deck=deck,
                position=0,
                content_kind=schemas.LectureSlideContentKind.SLIDE,
                narration_text="Explain the first slide.",
            ),
            models.LectureSlidePage(
                lecture_slide_deck=deck,
                position=1,
                content_kind=schemas.LectureSlideContentKind.VIDEO,
                video_muted=video_muted,
                narration_text="Explain the video."
                if video_muted
                else "Inserted video transcript.",
            ),
            models.LectureSlidePage(
                lecture_slide_deck=deck,
                position=2,
                content_kind=schemas.LectureSlideContentKind.SLIDE,
                narration_text=" ",
            ),
        ]
        translation = models.LectureSlideTranslation(
            lecture_slide_deck=deck,
            language_code="es",
            language_name="Spanish",
            openai_model="gpt-4.1-mini",
            status=schemas.LectureSlideTranslationStatus.PROCESSING,
            stage=schemas.LectureSlideTranslationStage.TRANSLATION_TEXT,
        )
        run = models.LectureSlideTranslationRun(
            translation=translation,
            translation_id_snapshot=0,
            stage=schemas.LectureSlideTranslationStage.TRANSLATION_TEXT,
            attempt_number=1,
            status=schemas.LectureSlideTranslationRunStatus.RUNNING,
            lease_token="translation-token",
        )
        session.add_all([class_, deck, *pages, translation, run])
        await session.flush()
        run.translation_id_snapshot = translation.id
        await session.commit()
        translation_id = translation.id
        run_id = run.id

    captured_calls = []

    async def fake_get_openai_client(_session, _class_id):
        return SimpleNamespace()

    async def fake_parse(_client, **kwargs):
        captured_calls.append(kwargs)
        return lecture_slide_processing.TranslatedSlideNarrationSet(
            slides=[
                lecture_slide_processing.TranslatedSlideNarration(
                    slide_position=0,
                    narration_text="Explica la primera diapositiva.",
                ),
                *(
                    [
                        lecture_slide_processing.TranslatedSlideNarration(
                            slide_position=1,
                            narration_text="Explica el video.",
                        )
                    ]
                    if video_muted
                    else []
                ),
            ]
        )

    async def immediate_heartbeat(_run_id, _lease_token, awaitable):
        return await awaitable

    monkeypatch.setattr(
        lecture_slide_processing,
        "get_openai_client_by_class_id",
        fake_get_openai_client,
    )
    monkeypatch.setattr(lecture_slide_processing, "_parse_responses_output", fake_parse)
    monkeypatch.setattr(
        lecture_slide_processing,
        "_await_with_translation_lease_heartbeat",
        immediate_heartbeat,
    )

    result = await lecture_slide_processing._generate_translation_text(
        run_id,
        "translation-token",
        translation_id,
    )

    assert result is not None
    assert len(captured_calls) == 1
    payload = captured_calls[0]["input_messages"][0]["content"][0]["text"]
    assert '"slide_position": 0' in payload
    assert ('"slide_position": 1' in payload) is video_muted
    assert [slide.slide_position for slide in result.slides] == (
        [0, 1] if video_muted else [0]
    )
    assert '"slide_position": 2' not in payload
    assert captured_calls[0]["model"] == "gpt-4.1-mini"
    assert (
        "---ElevenLabs Pronunciation Metadata---" in captured_calls[0]["instructions"]
    )


async def test_translation_chunks_large_source_payloads(db, monkeypatch):
    async with db.async_session() as session:
        class_ = models.Class(id=1, name="Slide Class", api_key="sk-test")
        deck = _deck(status=schemas.LectureSlideDeckStatus.READY, slide_count=3)
        deck.class_ = class_
        pages = [
            models.LectureSlidePage(
                lecture_slide_deck=deck,
                position=position,
                content_kind=schemas.LectureSlideContentKind.SLIDE,
                narration_text=f"Explain slide {position}.",
            )
            for position in range(3)
        ]
        translation = models.LectureSlideTranslation(
            lecture_slide_deck=deck,
            language_code="es",
            language_name="Spanish",
            openai_model="gpt-4.1-mini",
            status=schemas.LectureSlideTranslationStatus.PROCESSING,
            stage=schemas.LectureSlideTranslationStage.TRANSLATION_TEXT,
        )
        run = models.LectureSlideTranslationRun(
            translation=translation,
            translation_id_snapshot=0,
            stage=schemas.LectureSlideTranslationStage.TRANSLATION_TEXT,
            attempt_number=1,
            status=schemas.LectureSlideTranslationRunStatus.RUNNING,
            lease_token="translation-token",
        )
        session.add_all([class_, deck, *pages, translation, run])
        await session.flush()
        run.translation_id_snapshot = translation.id
        await session.commit()
        translation_id = translation.id
        run_id = run.id

    captured_positions = []

    async def fake_get_openai_client(_session, _class_id):
        return SimpleNamespace()

    async def fake_parse(_client, **kwargs):
        payload = kwargs["input_messages"][0]["content"][0]["text"]
        source_items = json.loads(payload.split("\n", 3)[-1])
        captured_positions.append([item["slide_position"] for item in source_items])
        return lecture_slide_processing.TranslatedSlideNarrationSet(
            slides=[
                lecture_slide_processing.TranslatedSlideNarration(
                    slide_position=item["slide_position"],
                    narration_text=f"Diapositiva {item['slide_position']}.",
                )
                for item in source_items
            ]
        )

    async def immediate_heartbeat(_run_id, _lease_token, awaitable):
        return await awaitable

    monkeypatch.setattr(
        lecture_slide_processing,
        "LECTURE_SLIDE_TRANSLATION_SOURCE_TOKEN_BUDGET",
        15,
    )
    monkeypatch.setattr(
        lecture_slide_processing, "_count_text_tokens", lambda _text: 10
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "get_openai_client_by_class_id",
        fake_get_openai_client,
    )
    monkeypatch.setattr(lecture_slide_processing, "_parse_responses_output", fake_parse)
    monkeypatch.setattr(
        lecture_slide_processing,
        "_await_with_translation_lease_heartbeat",
        immediate_heartbeat,
    )

    result = await lecture_slide_processing._generate_translation_text(
        run_id,
        "translation-token",
        translation_id,
    )

    assert result is not None
    assert captured_positions == [[0], [1], [2]]
    assert [slide.slide_position for slide in result.slides] == [0, 1, 2]


async def test_translation_rejects_a_single_oversized_slide(monkeypatch):
    monkeypatch.setattr(
        lecture_slide_processing,
        "LECTURE_SLIDE_TRANSLATION_SOURCE_TOKEN_BUDGET",
        9,
    )
    monkeypatch.setattr(
        lecture_slide_processing, "_count_text_tokens", lambda _text: 10
    )

    with pytest.raises(RuntimeError, match="slide 4 narration exceeds"):
        lecture_slide_processing._translation_source_chunks(
            [{"slide_position": 4, "narration_text": "Too long"}]
        )


async def test_translation_audio_passes_language_code_and_persists_timings(
    db, monkeypatch
):
    async with db.async_session() as session:
        class_ = models.Class(id=1, name="Slide Class", api_key="sk-test")
        deck = _deck(status=schemas.LectureSlideDeckStatus.READY, slide_count=1)
        deck.class_ = class_
        deck.voice_id = "voice-1"
        translation = models.LectureSlideTranslation(
            lecture_slide_deck=deck,
            language_code="es",
            language_name="Spanish",
            openai_model="gpt-4.1-mini",
            status=schemas.LectureSlideTranslationStatus.PROCESSING,
            stage=schemas.LectureSlideTranslationStage.NARRATION_AUDIO,
        )
        page = models.LectureSlideTranslationPage(
            translation=translation,
            position=0,
            narration_text="Narración traducida",
            narration_tts_text="Narración pronunsiada",
        )
        run = models.LectureSlideTranslationRun(
            translation=translation,
            translation_id_snapshot=0,
            stage=schemas.LectureSlideTranslationStage.NARRATION_AUDIO,
            attempt_number=1,
            total_parts=1,
            status=schemas.LectureSlideTranslationRunStatus.RUNNING,
            lease_token="translation-token",
        )
        session.add_all([class_, deck, translation, page, run])
        await session.flush()
        run.translation_id_snapshot = translation.id
        await session.commit()
        translation_id = translation.id
        run_id = run.id
        page_id = page.id

    captured_language_codes = []
    captured_texts = []

    async def fake_api_key(_class_id):
        return "elevenlabs-key"

    async def fake_synthesize(_api_key, _voice_id, _text, *, language_code, **_kwargs):
        captured_language_codes.append(language_code)
        captured_texts.append(_text)
        return SimpleNamespace(
            audio=b"audio",
            content_type="audio/webm",
            words=[
                lecture_slide_processing.ElevenLabsSpeechWordTiming(
                    word="Narración",
                    start_ms=0,
                    end_ms=200,
                ),
                lecture_slide_processing.ElevenLabsSpeechWordTiming(
                    word="pronunsiada",
                    start_ms=200,
                    end_ms=400,
                ),
            ],
        )

    async def immediate_heartbeat(_run_id, _lease_token, awaitable):
        return await awaitable

    async def fake_store(_key, _content_type, audio):
        return "translated-part.webm", len(audio)

    monkeypatch.setattr(
        lecture_slide_processing, "_get_elevenlabs_api_key", fake_api_key
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "synthesize_elevenlabs_speech_with_timings",
        fake_synthesize,
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_await_with_translation_lease_heartbeat",
        immediate_heartbeat,
    )
    monkeypatch.setattr(lecture_slide_processing, "_store_audio", fake_store)
    monkeypatch.setattr(
        lecture_slide_processing, "audio_duration_ms", lambda *_args: 500
    )

    completed = await lecture_slide_processing._synthesize_translation_audio(
        run_id,
        "translation-token",
        translation_id,
    )

    assert completed is True
    assert captured_language_codes == ["es"]
    assert captured_texts == ["Narración pronunsiada"]
    async with db.async_session() as session:
        page = await session.get(models.LectureSlideTranslationPage, page_id)
        assert page is not None
        assert page.narration_stored_object_id is not None
        assert page.word_timings == [
            {"word": "Narración", "start_ms": 0, "end_ms": 200},
            {"word": "traducida", "start_ms": 200, "end_ms": 400},
        ]


async def test_translation_composite_retry_reuses_committed_artifacts(db, monkeypatch):
    async with db.async_session() as session:
        class_ = models.Class(id=1, name="Slide Class", api_key="sk-test")
        deck = _deck(status=schemas.LectureSlideDeckStatus.READY)
        deck.class_ = class_
        audio = models.LectureSlideNarrationStoredObject(
            key="translated-continuous.webm",
            content_type="audio/webm",
            content_length=100,
            duration_ms=500,
        )
        caption = models.LectureSlideCaptionStoredObject(
            key="translated-captions.vtt",
            content_type="text/vtt",
            content_length=50,
        )
        translation = models.LectureSlideTranslation(
            lecture_slide_deck=deck,
            language_code="es",
            language_name="Spanish",
            openai_model="gpt-4.1-mini",
            status=schemas.LectureSlideTranslationStatus.PROCESSING,
            stage=schemas.LectureSlideTranslationStage.COMPOSITE_ARTIFACTS,
            total_duration_ms=500,
            continuous_narration_stored_object=audio,
            caption_stored_object=caption,
        )
        run = models.LectureSlideTranslationRun(
            translation=translation,
            translation_id_snapshot=0,
            stage=schemas.LectureSlideTranslationStage.COMPOSITE_ARTIFACTS,
            attempt_number=2,
            status=schemas.LectureSlideTranslationRunStatus.RUNNING,
            lease_token="translation-token",
        )
        session.add_all([class_, deck, audio, caption, translation, run])
        await session.flush()
        run.translation_id_snapshot = translation.id
        await session.commit()
        translation_id = translation.id
        run_id = run.id

    async def fail_combine(_stored_objects):
        pytest.fail("committed composite audio should be reused")

    monkeypatch.setattr(
        lecture_slide_processing, "_combine_audio_objects", fail_combine
    )

    assert await lecture_slide_processing._persist_translation_composite_artifacts(
        run_id,
        "translation-token",
        translation_id,
    )


async def test_translation_composite_rejects_expired_lease_before_offsets(
    db, monkeypatch
):
    async with db.async_session() as session:
        class_ = models.Class(id=1, name="Slide Class", api_key="sk-test")
        deck = _deck(status=schemas.LectureSlideDeckStatus.READY)
        deck.class_ = class_
        translation = models.LectureSlideTranslation(
            lecture_slide_deck=deck,
            language_code="es",
            language_name="Spanish",
            openai_model="gpt-4.1-mini",
            status=schemas.LectureSlideTranslationStatus.PROCESSING,
            stage=schemas.LectureSlideTranslationStage.COMPOSITE_ARTIFACTS,
        )
        page = models.LectureSlideTranslationPage(
            translation=translation,
            position=0,
            narration_text="",
        )
        run = models.LectureSlideTranslationRun(
            translation=translation,
            translation_id_snapshot=0,
            stage=schemas.LectureSlideTranslationStage.COMPOSITE_ARTIFACTS,
            attempt_number=1,
            status=schemas.LectureSlideTranslationRunStatus.RUNNING,
            lease_token="new-owner-token",
        )
        session.add_all([class_, deck, translation, page, run])
        await session.flush()
        run.translation_id_snapshot = translation.id
        await session.commit()
        translation_id = translation.id
        run_id = run.id
        page_id = page.id

    async def fail_combine(_stored_objects):
        pytest.fail("an expired lease must not reach composite generation")

    monkeypatch.setattr(
        lecture_slide_processing, "_combine_audio_objects", fail_combine
    )

    assert not await lecture_slide_processing._persist_translation_composite_artifacts(
        run_id,
        "expired-token",
        translation_id,
    )
    async with db.async_session() as session:
        page = await session.get(models.LectureSlideTranslationPage, page_id)
        assert page is not None
        assert page.start_offset_ms is None
        assert page.end_offset_ms is None


async def test_queue_lecture_slide_processing_run_rewinds_later_active_run(db):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        deck.status = schemas.LectureSlideDeckStatus.PROCESSING
        later_run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=deck.id,
            lecture_slide_deck_id_snapshot=deck.id,
            class_id=deck.class_id,
            assistant_id_at_start=42,
            stage=schemas.LectureSlideProcessingStage.COMPOSITE_ARTIFACTS,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
            leased_by="worker",
            lease_expires_at=utcnow() + timedelta(minutes=5),
        )
        session.add(later_run)
        await session.flush()
        later_run_id = later_run.id

        rewound = await lecture_slide_processing.queue_audio_processing_run(
            session, deck, requested_by_assistant_id=42
        )
        await session.commit()

        assert rewound is not None
        assert rewound.id != later_run_id
        assert rewound.stage == schemas.LectureSlideProcessingStage.NARRATION_AUDIO
        assert rewound.status == schemas.LectureSlideProcessingRunStatus.QUEUED
        assert rewound.attempt_number == 2

    async with db.async_session() as session:
        runs = list(
            (
                await session.scalars(
                    select(models.LectureSlideProcessingRun).order_by(
                        models.LectureSlideProcessingRun.attempt_number
                    )
                )
            ).all()
        )

    assert [run.status for run in runs] == [
        schemas.LectureSlideProcessingRunStatus.CANCELLED,
        schemas.LectureSlideProcessingRunStatus.QUEUED,
    ]
    assert (
        runs[0].cancel_reason
        == schemas.LectureSlideProcessingCancelReason.SUPERSEDED_BY_EARLIER_STAGE
    )
    assert runs[0].lease_token is None
    assert runs[0].leased_by is None
    assert runs[0].lease_expires_at is None


async def test_deck_has_slide_manifest_accepts_v5_context_version(db):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        deck.context_version = 5
        question = models.LectureSlideQuestion(
            lecture_slide_deck_id=1,
            position=0,
            slide_position=0,
            slide_offset_ms=0,
            stop_offset_ms=1000,
            question_type=schemas.LectureSlideQuestionType.SINGLE_SELECT,
            question_text="Question?",
            intro_text="",
            options=[
                models.LectureSlideQuestionOption(
                    position=0,
                    option_text="Option",
                    post_answer_text="",
                    continue_offset_ms=1000,
                )
            ],
        )
        session.add(question)
        await session.commit()

    assert await lecture_slide_processing._deck_has_slide_manifest(1)


async def test_generate_slide_context_v5_uses_context_only_response_model(monkeypatch):
    captured = {}

    async def fake_parse_responses_output(
        openai_client,
        *,
        model,
        instructions,
        response_model,
        input_messages,
        fast_mode=False,
    ):
        assert fast_mode is True
        captured["model"] = model
        captured["instructions"] = instructions
        captured["response_model"] = response_model
        captured["input_messages"] = input_messages
        return response_model(**_generated_slide_context_kwargs())

    monkeypatch.setattr(
        lecture_slide_processing,
        "_parse_responses_output",
        fake_parse_responses_output,
    )

    context = await lecture_slide_processing.generate_slide_context_v5(
        openai_client=SimpleNamespace(),
        model="gpt-test",
        file_id="file-test",
        generation_prompt="Focus on the lesson.",
        page_ranges=[
            {"slide_position": 0, "start_offset_ms": 0, "end_offset_ms": 500},
            {"slide_position": 1, "start_offset_ms": 500, "end_offset_ms": 1200},
        ],
        transcript=[
            schemas.LectureVideoManifestWordV3(
                id="word-0",
                word="hello",
                start_offset_ms=0,
                end_offset_ms=100,
            )
        ],
        total_duration_ms=1200,
    )

    assert context.version == 5
    assert context.deck_summary == "A compact lesson summary."
    assert captured["model"] == "gpt-test"
    assert captured["response_model"] is lecture_slide_processing.GeneratedSlideContext
    assert (
        "Do not create, rewrite, summarize, or include knowledge-check questions."
        in (captured["instructions"])
    )
    assert "questions" not in captured["response_model"].model_fields


async def test_generate_slide_context_v5_chunks_skips_empty_filtered_context(
    monkeypatch,
):
    async def fake_parse_responses_output(
        openai_client,
        *,
        model,
        instructions,
        response_model,
        input_messages,
        fast_mode=False,
    ):
        assert fast_mode is True
        return response_model(
            deck_summary="Outside chunk summary.",
            slides=[
                schemas.LectureSlideContextSlideV5(
                    slide_position=1,
                    title="Outside",
                    start_offset_ms=1000,
                    end_offset_ms=2000,
                    visible_text="Outside slide",
                    visual_context="The next chunk slide.",
                    narration_summary="The next chunk narration.",
                    key_points=["Outside point"],
                    diagrams=[],
                    equations_or_symbols=[],
                )
            ],
            summary_checkpoints=[
                schemas.LectureSlideContextSummaryCheckpointV5(
                    end_offset_ms=2000,
                    end_slide_position=1,
                    summary="Outside checkpoint.",
                )
            ],
            moment_contexts=[
                schemas.LectureSlideContextMomentV5(
                    start_offset_ms=1000,
                    center_offset_ms=1500,
                    end_offset_ms=2000,
                    slide_position=1,
                    before="Before outside.",
                    at="At outside.",
                    after="After outside.",
                )
            ],
        )

    monkeypatch.setattr(
        lecture_slide_processing,
        "_parse_responses_output",
        fake_parse_responses_output,
    )

    contexts = await lecture_slide_processing._generate_slide_context_v5_chunks(
        openai_client=SimpleNamespace(),
        model="gpt-test",
        file_id="file-test",
        generation_prompt="Focus on the lesson.",
        page_ranges=[
            {"slide_position": 0, "start_offset_ms": 0, "end_offset_ms": 1000},
            {"slide_position": 1, "start_offset_ms": 1000, "end_offset_ms": 2000},
        ],
        transcript=[
            schemas.LectureVideoManifestWordV3(
                id="word-0",
                word="hello",
                start_offset_ms=0,
                end_offset_ms=100,
            )
        ],
        total_duration_ms=2000,
        chunk=lecture_slide_processing.SlideManifestGenerationChunk(
            generation_start_ms=0,
            generation_end_ms=1000,
            context_start_ms=0,
            context_end_ms=2000,
        ),
    )

    assert contexts == []


async def test_claim_next_processing_run_recovers_expired_lease(db):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        run = await lecture_slide_processing.queue_lecture_slide_processing_run(
            session, deck
        )
        assert run is not None
        run.status = schemas.LectureSlideProcessingRunStatus.RUNNING
        run.lease_token = "old-token"
        run.leased_by = "old-worker"
        run.lease_expires_at = utcnow() - timedelta(minutes=1)
        await session.commit()

    claimed = await lecture_slide_processing.claim_next_processing_run(
        leased_by="worker"
    )
    assert claimed is not None
    run_id, lease_token = claimed
    assert lease_token != "old-token"

    async with db.async_session() as session:
        run = await session.get(models.LectureSlideProcessingRun, run_id)
        assert run is not None
        assert run.status == schemas.LectureSlideProcessingRunStatus.RUNNING
        assert run.lease_token == lease_token
        assert run.leased_by == "worker"


async def test_recover_failed_processing_run_marks_deck_failed(db):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        run = await lecture_slide_processing.queue_lecture_slide_processing_run(
            session, deck
        )
        assert run is not None
        run.status = schemas.LectureSlideProcessingRunStatus.RUNNING
        run.lease_token = "lease"
        await session.commit()
        run_id = run.id

    recovered = await lecture_slide_processing.recover_failed_processing_run(
        run_id, "lease", error_message="failed"
    )

    assert recovered
    async with db.async_session() as session:
        run = await session.get(models.LectureSlideProcessingRun, run_id)
        deck = await session.get(models.LectureSlideDeck, 1)
        assert run is not None
        assert deck is not None
        assert run.status == schemas.LectureSlideProcessingRunStatus.FAILED
        assert run.error_message == "failed"
        assert deck.status == schemas.LectureSlideDeckStatus.FAILED
        assert deck.error_message == "failed"


async def test_extract_slide_assets_from_pdf_reads_text_and_dimensions(tmp_path):
    pdf_path = tmp_path / "slides.pdf"
    pdf_path.write_bytes(_minimal_pdf("Hello Slides"))

    assets = lecture_slide_processing.extract_slide_assets_from_pdf(str(pdf_path))

    assert len(assets) == 1
    assert assets[0].position == 0
    assert assets[0].width_px > 0
    assert assets[0].height_px > 0
    assert "Hello Slides" in (assets[0].extracted_text or "")


async def test_extract_slide_assets_from_pdf_cleans_empty_pdf_output_dir(
    monkeypatch, tmp_path
):
    pdf_path = tmp_path / "empty.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
    output_dir = tmp_path / "extracted"

    def fake_mkdtemp(prefix):
        output_dir.mkdir()
        return str(output_dir)

    monkeypatch.setattr(
        lecture_slide_processing.tempfile,
        "mkdtemp",
        fake_mkdtemp,
    )
    monkeypatch.setattr(
        lecture_slide_processing.subprocess,
        "run",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "PdfReader",
        lambda path: SimpleNamespace(pages=[]),
    )

    assets = lecture_slide_processing.extract_slide_assets_from_pdf(str(pdf_path))

    assert assets == []
    assert not output_dir.exists()


async def test_extract_and_store_slide_assets_replaces_existing_pages(
    db, monkeypatch, tmp_path
):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            user_notes="Keep these notes.",
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.SLIDE_ASSET_EXTRACTION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([page, run])
        await session.commit()
        run_id = run.id

    asset_dir = tmp_path / "assets"
    asset_dir.mkdir()
    image_path = asset_dir / "slide.png"
    image_path.write_bytes(b"replacement image")

    class FakeVideoStore:
        async def put(self, _key, _body, _content_type):
            return None

    monkeypatch.setattr(config, "video_store", SimpleNamespace(store=FakeVideoStore()))
    monkeypatch.setattr(
        lecture_slide_processing,
        "extract_slide_assets_from_pdf",
        lambda _pdf_path: [
            lecture_slide_processing.ExtractedSlideAsset(
                position=0,
                image_path=str(image_path),
                width_px=640,
                height_px=480,
                extracted_text="Replacement text.",
            )
        ],
    )

    await lecture_slide_processing._extract_and_store_slide_assets(
        run_id,
        "lease",
        1,
        str(tmp_path / "slides.pdf"),
    )

    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        assert deck.slide_count == 1
        assert len(deck.pages) == 1
        assert deck.pages[0].extracted_text == "Replacement text."
        assert deck.pages[0].user_notes == "Keep these notes."


async def test_list_rendered_pdf_page_images_sorts_zero_padded_names(tmp_path):
    for filename in ("page-10.png", "page-02.png", "page-01.png"):
        (tmp_path / filename).write_bytes(b"")

    image_paths = lecture_slide_processing._list_rendered_pdf_page_images(
        str(tmp_path), 3
    )

    assert [path.split("/")[-1] for path in image_paths] == [
        "page-01.png",
        "page-02.png",
        "page-10.png",
    ]


async def test_get_or_upload_openai_input_pdf_reuses_source_file(db, monkeypatch):
    deck = await _create_class_and_deck(db)
    retrieved_file_ids: list[str] = []
    async with db.async_session() as session:
        file = await models.File.create(
            session,
            {
                "file_id": "file-existing-slide-source",
                "private": True,
                "name": "slides.pdf",
                "content_type": "application/pdf",
            },
            class_id=deck.class_id,
        )
        source = await session.get(
            models.LectureSlideSourceStoredObject, deck.source_stored_object_id
        )
        assert source is not None
        source.openai_file_object_id = file.id
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=deck.id,
            lecture_slide_deck_id_snapshot=deck.id,
            class_id=deck.class_id,
            stage=schemas.LectureSlideProcessingStage.NARRATION_TEXT,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([source, run])
        await session.commit()
        run_id = run.id

    async def fail_upload(*_args, **_kwargs):
        raise AssertionError("should not upload an already linked slide source")

    class FakeFiles:
        async def retrieve(self, file_id):
            retrieved_file_ids.append(file_id)
            return SimpleNamespace(id=file_id)

    monkeypatch.setattr(
        lecture_slide_processing,
        "upload_lecture_slide_source_to_openai",
        fail_upload,
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "get_openai_client_by_class_id",
        lambda _session, _class_id: _async_value(SimpleNamespace(files=FakeFiles())),
    )

    file_id = await lecture_slide_processing._get_or_upload_openai_input_pdf(
        run_id,
        "lease",
        deck.id,
        "/missing/slides.pdf",
    )

    assert file_id == "file-existing-slide-source"
    assert retrieved_file_ids == ["file-existing-slide-source"]


async def test_get_or_upload_openai_input_pdf_uploads_when_source_has_no_file(
    db, monkeypatch, tmp_path
):
    deck = await _create_class_and_deck(db)
    pdf_path = tmp_path / "slides.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")
    captured: dict[str, object] = {}
    async with db.async_session() as session:
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=deck.id,
            lecture_slide_deck_id_snapshot=deck.id,
            class_id=deck.class_id,
            stage=schemas.LectureSlideProcessingStage.NARRATION_TEXT,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add(run)
        await session.commit()
        run_id = run.id

    async def fake_upload(
        session,
        source,
        *,
        class_id,
        uploader_id,
        source_bytes,
    ):
        captured["class_id"] = class_id
        captured["uploader_id"] = uploader_id
        captured["source_bytes"] = source_bytes
        file = await models.File.create(
            session,
            {
                "file_id": "file-uploaded-slide-source",
                "private": True,
                "uploader_id": uploader_id,
                "name": source.original_filename,
                "content_type": source.content_type,
            },
            class_id=class_id,
        )
        source.openai_file_object_id = file.id
        session.add(source)
        captured["file_object_id"] = file.id
        return file

    monkeypatch.setattr(
        lecture_slide_processing,
        "upload_lecture_slide_source_to_openai",
        fake_upload,
    )

    file_id = await lecture_slide_processing._get_or_upload_openai_input_pdf(
        run_id,
        "lease",
        deck.id,
        str(pdf_path),
    )

    assert file_id == "file-uploaded-slide-source"
    assert captured["class_id"] == deck.class_id
    assert captured["uploader_id"] is None
    assert captured["source_bytes"] == b"%PDF-1.4"
    async with db.async_session() as session:
        source = await session.get(
            models.LectureSlideSourceStoredObject, deck.source_stored_object_id
        )
        assert source is not None
        assert source.openai_file_object_id == captured["file_object_id"]


async def test_get_or_upload_openai_input_pdf_warns_on_dangling_source_file(
    db, monkeypatch, tmp_path, caplog
):
    deck = await _create_class_and_deck(db)
    pdf_path = tmp_path / "slides.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")
    async with db.async_session() as session:
        source = await session.get(
            models.LectureSlideSourceStoredObject, deck.source_stored_object_id
        )
        assert source is not None
        source.openai_file_object_id = 999
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=deck.id,
            lecture_slide_deck_id_snapshot=deck.id,
            class_id=deck.class_id,
            stage=schemas.LectureSlideProcessingStage.NARRATION_TEXT,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([source, run])
        await session.commit()
        run_id = run.id

    async def fake_upload(
        session,
        source,
        *,
        class_id,
        uploader_id,
        source_bytes,
    ):
        file = await models.File.create(
            session,
            {
                "file_id": "file-recovered-slide-source",
                "private": True,
                "uploader_id": uploader_id,
                "name": source.original_filename,
                "content_type": source.content_type,
            },
            class_id=class_id,
        )
        source.openai_file_object_id = file.id
        session.add(source)
        return file

    monkeypatch.setattr(
        lecture_slide_processing,
        "upload_lecture_slide_source_to_openai",
        fake_upload,
    )

    with caplog.at_level(logging.WARNING):
        file_id = await lecture_slide_processing._get_or_upload_openai_input_pdf(
            run_id,
            "lease",
            deck.id,
            str(pdf_path),
        )

    assert file_id == "file-recovered-slide-source"
    assert "stale OpenAI file object pointer" in caplog.text


async def test_get_or_upload_openai_input_pdf_reuploads_stale_openai_file(
    db, monkeypatch, tmp_path, caplog
):
    deck = await _create_class_and_deck(db)
    pdf_path = tmp_path / "slides.pdf"
    pdf_path.write_bytes(b"%PDF-1.4")
    async with db.async_session() as session:
        old_file = await models.File.create(
            session,
            {
                "file_id": "file-stale-slide-source",
                "private": True,
                "name": "slides.pdf",
                "content_type": "application/pdf",
            },
            class_id=deck.class_id,
        )
        source = await session.get(
            models.LectureSlideSourceStoredObject, deck.source_stored_object_id
        )
        assert source is not None
        source.openai_file_object_id = old_file.id
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=deck.id,
            lecture_slide_deck_id_snapshot=deck.id,
            class_id=deck.class_id,
            stage=schemas.LectureSlideProcessingStage.NARRATION_TEXT,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([source, run])
        await session.commit()
        run_id = run.id

    class FakeFiles:
        async def retrieve(self, file_id):
            raise _openai_not_found_error(file_id)

    async def fake_upload(
        session,
        source,
        *,
        class_id,
        uploader_id,
        source_bytes,
    ):
        file = await models.File.create(
            session,
            {
                "file_id": "file-new-slide-source",
                "private": True,
                "uploader_id": uploader_id,
                "name": source.original_filename,
                "content_type": source.content_type,
            },
            class_id=class_id,
        )
        source.openai_file_object_id = file.id
        session.add(source)
        return file

    monkeypatch.setattr(
        lecture_slide_processing,
        "get_openai_client_by_class_id",
        lambda _session, _class_id: _async_value(SimpleNamespace(files=FakeFiles())),
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "upload_lecture_slide_source_to_openai",
        fake_upload,
    )

    with caplog.at_level(logging.WARNING):
        file_id = await lecture_slide_processing._get_or_upload_openai_input_pdf(
            run_id,
            "lease",
            deck.id,
            str(pdf_path),
        )

    assert file_id == "file-new-slide-source"
    assert "missing upstream" in caplog.text
    async with db.async_session() as session:
        source = await session.get(
            models.LectureSlideSourceStoredObject, deck.source_stored_object_id
        )
        assert source is not None
        assert source.openai_file_object_id != old_file.id


async def test_upload_lecture_slide_source_to_openai_cleans_up_on_cancellation(
    db, monkeypatch
):
    deck = await _create_class_and_deck(db)
    deleted_file_ids: list[str] = []

    class FakeFiles:
        async def create(self, **_kwargs):
            return SimpleNamespace(id="file-cancelled-upload")

        async def delete(self, file_id):
            deleted_file_ids.append(file_id)

    async def fail_file_create(*_args, **_kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(
        lecture_slide_service,
        "get_openai_client_by_class_id",
        lambda _session, _class_id: _async_value(SimpleNamespace(files=FakeFiles())),
    )
    monkeypatch.setattr(lecture_slide_service.models.File, "create", fail_file_create)

    async with db.async_session() as session:
        source = await session.get(
            models.LectureSlideSourceStoredObject, deck.source_stored_object_id
        )
        assert source is not None
        with pytest.raises(asyncio.CancelledError):
            await lecture_slide_service.upload_lecture_slide_source_to_openai(
                session,
                source,
                class_id=deck.class_id,
                uploader_id=None,
                source_bytes=b"%PDF-1.4",
            )

    assert deleted_file_ids == ["file-cancelled-upload"]


async def test_generate_narration_text_requires_exact_slide_count(
    db,
):
    await _create_class_and_deck(db, slide_count=2)
    async with db.async_session() as session:
        session.add_all(
            [
                models.LectureSlidePage(
                    lecture_slide_deck_id=1,
                    position=0,
                    user_notes="Emphasize the setup before introducing the result.",
                ),
                models.LectureSlidePage(
                    lecture_slide_deck_id=1,
                    position=1,
                    user_notes="Mention this is a common exam misconception.",
                ),
            ]
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_TEXT,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add(run)
        await session.commit()
        run_id = run.id

    captured: dict[str, object] = {}

    class FakeResponses:
        async def parse(self, **kwargs):
            captured.update(kwargs)
            response_model = kwargs["text_format"]
            return SimpleNamespace(
                output_parsed=response_model(
                    slides=[
                        lecture_slide_processing.GeneratedSlideNarration(
                            slide_position=0,
                            narration_text="First slide narration.",
                        ),
                        lecture_slide_processing.GeneratedSlideNarration(
                            slide_position=1,
                            narration_text="Second slide narration.",
                        ),
                    ]
                )
            )

    fake_client = SimpleNamespace(responses=FakeResponses())

    narration_set = await lecture_slide_processing._generate_narration_text(
        run_id,
        "lease",
        1,
        "file-pdf",
        "assistant-chat-model",
        fake_client,
    )

    assert narration_set is not None
    assert len(narration_set.slides) == 2
    assert captured["service_tier"] == "priority"
    assert str(captured["instructions"]).startswith("Narration prompt")
    assert "---ElevenLabs Pronunciation Metadata---" in str(captured["instructions"])
    response_model = captured["text_format"]
    assert issubclass(
        response_model, lecture_slide_processing.GeneratedSlideNarrationSet
    )
    slides_schema = response_model.model_json_schema()["properties"]["slides"]
    assert slides_schema["minItems"] == 2
    assert slides_schema["maxItems"] == 2
    payload = json.dumps(captured["input"])
    assert "Generate narration for exactly 2 slides" in payload
    assert "AUTHOR COMMENTS BY SLIDE" in payload
    assert "Emphasize the setup before introducing the result." in payload
    assert "Mention this is a common exam misconception." in payload
    assert "Narration prompt" not in payload
    assert "FIXED EXISTING NARRATION" not in payload
    assert "Existing narration is provided" not in str(captured["instructions"])


async def test_generate_narration_text_appends_faithful_transcript_addendum(db):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        session.add(models.LectureSlidePage(lecture_slide_deck_id=1, position=0))
        file = await models.File.create(
            session,
            {
                "file_id": "file-transcript",
                "private": True,
                "uploader_id": None,
                "name": "transcript.txt",
                "content_type": "text/plain",
            },
            class_id=1,
        )
        await models.LectureSlideAdditionalContextFile.create(
            session,
            lecture_slide_deck_id=1,
            file_object_id=file.id,
            class_id=1,
            uploader_id=None,
            position=0,
            original_filename="transcript.txt",
            content_type="text/plain",
            content_length=1024,
            file_kind=schemas.LECTURE_SLIDE_CONTEXT_FILE_KIND_TRANSCRIPT,
            usage_mode=schemas.LECTURE_SLIDE_CONTEXT_FILE_USAGE_FAITHFUL,
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_TEXT,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add(run)
        await session.commit()
        run_id = run.id

    captured: dict[str, object] = {}

    class FakeResponses:
        async def parse(self, **kwargs):
            captured.update(kwargs)
            response_model = kwargs["text_format"]
            return SimpleNamespace(
                output_parsed=response_model(
                    slides=[
                        lecture_slide_processing.GeneratedSlideNarration(
                            slide_position=0,
                            narration_text="Slide narration.",
                        ),
                    ]
                )
            )

    fake_client = SimpleNamespace(responses=FakeResponses())

    narration_set = await lecture_slide_processing._generate_narration_text(
        run_id,
        "lease",
        1,
        "file-pdf",
        "assistant-chat-model",
        fake_client,
    )

    assert narration_set is not None
    instructions = captured["instructions"]
    assert instructions.startswith("Narration prompt")
    assert (
        lecture_slide_processing.FAITHFUL_TRANSCRIPT_NARRATION_ADDENDUM in instructions
    )
    assert instructions.endswith(
        "Apply pronunciation metadata only inside `narration_text`."
    )
    payload = json.dumps(captured["input"])
    assert "Filename: transcript.txt" in payload
    assert "marked FAITHFUL" in payload
    assert "file-transcript" in payload


async def test_generated_slide_question_separates_tts_pronunciation_metadata():
    tagged = '\ue200say\ue202{"speech":"leed","content":"lead"}\ue201'
    question = lecture_slide_processing.GeneratedSlideQuestion(
        slide_position=0,
        question_text="What happens next?",
        intro_text=f"You {tagged} the process.",
        options=[
            lecture_slide_processing.GeneratedSlideChoice(
                option_text="Continue",
                post_answer_text=f"That will {tagged} onward.",
                correct=True,
            ),
            lecture_slide_processing.GeneratedSlideChoice(
                option_text="Stop",
                post_answer_text="Not quite.",
                correct=False,
            ),
        ],
    )

    result = lecture_slide_processing._generated_slide_question_to_input(question)

    assert result.intro_text == "You lead the process."
    assert result.intro_tts_text == "You leed the process."
    assert result.options[0].post_answer_text == "That will lead onward."
    assert result.options[0].post_answer_tts_text == "That will leed onward."


async def test_persist_slide_narration_separates_tts_pronunciation_override(db):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        session.add(models.LectureSlidePage(lecture_slide_deck_id=1, position=0))
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_TEXT,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add(run)
        await session.commit()
        run_id = run.id

    tagged = '\ue200say\ue202{"speech":"leed","content":"lead"}\ue201'
    await lecture_slide_processing._persist_narration_text(
        run_id,
        "lease",
        1,
        lecture_slide_processing.GeneratedSlideNarrationSet(
            slides=[
                lecture_slide_processing.GeneratedSlideNarration(
                    slide_position=0,
                    narration_text=f"These pipes {tagged} water away.",
                )
            ]
        ),
    )

    async with db.async_session() as session:
        page = await session.scalar(
            select(models.LectureSlidePage).where(
                models.LectureSlidePage.lecture_slide_deck_id == 1
            )
        )
        assert page is not None
        assert page.narration_text == "These pipes lead water away."
        assert page.narration_tts_text == "These pipes leed water away."


async def test_generated_narration_model_requires_each_requested_position_once():
    response_model = lecture_slide_processing._generated_slide_narration_set_model(
        [0, 2]
    )

    with pytest.raises(ValueError, match="each requested slide position"):
        response_model(
            slides=[
                {"slide_position": 0, "narration_text": "First."},
                {"slide_position": 0, "narration_text": "Duplicate."},
            ]
        )


async def test_generate_slide_manifest_uses_pdf_and_transcript_not_extracted_text(
    db,
    config,
    monkeypatch,
):
    await _create_class_and_deck(db)

    class Store:
        async def stream_video(self, key: str):
            assert key == "insert.png"
            yield b"inserted-image"

    monkeypatch.setattr(config, "video_store", SimpleNamespace(store=Store()))
    async with db.async_session() as session:
        media = models.LectureSlideMediaStoredObject(
            class_id=1,
            uploader_id=123,
            key="insert.png",
            original_filename="insert.png",
            content_type="image/png",
            content_length=14,
            content_kind=schemas.LectureSlideContentKind.IMAGE,
            width_px=640,
            height_px=480,
        )
        session.add(media)
        await session.flush()
        media_page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            content_kind=schemas.LectureSlideContentKind.IMAGE,
            media_stored_object_id=media.id,
            extracted_text="DO NOT SEND EXTRACTED TEXT",
            start_offset_ms=0,
            end_offset_ms=1000,
        )
        source_page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=1,
            content_kind=schemas.LectureSlideContentKind.SLIDE,
            source_page_number=0,
            start_offset_ms=1000,
            end_offset_ms=2000,
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.MANIFEST_GENERATION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([media_page, source_page, run])
        await session.commit()
        run_id = run.id

    captured: dict[str, object] = {}

    class FakeResponses:
        async def parse(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                output_parsed=lecture_slide_processing.GeneratedSlideManifest(
                    questions=[
                        lecture_slide_processing.GeneratedSlideQuestion(
                            slide_position=0,
                            question_text="What is shown?",
                            intro_text="Try this.",
                            options=[
                                lecture_slide_processing.GeneratedSlideChoice(
                                    option_text="Slides",
                                    post_answer_text="Right.",
                                    correct=True,
                                ),
                                lecture_slide_processing.GeneratedSlideChoice(
                                    option_text="Video",
                                    post_answer_text="Not quite.",
                                    correct=False,
                                ),
                            ],
                        )
                    ],
                )
            )

    fake_client = SimpleNamespace(responses=FakeResponses())
    transcript = [
        schemas.LectureVideoManifestWordV3(
            id="w1", word="transcript-token", start_offset_ms=0, end_offset_ms=500
        )
    ]

    manifest = await lecture_slide_processing._generate_slide_manifest(
        run_id,
        "lease",
        1,
        "file-pdf",
        transcript,
        "assistant-chat-model",
        fake_client,
    )

    assert manifest is not None
    assert captured["model"] == "assistant-chat-model"
    instructions = str(captured["instructions"])
    assert "Manifest prompt" in instructions
    assert "YOUR TASK:" in instructions
    assert "QUESTIONS:" in instructions
    assert "unmarked autogenerated question" in instructions
    assert "the slide visibly contains an interaction prompt" in instructions
    assert "a Poll Everywhere or multiple-choice question" in instructions
    assert "It is valid to return no unmarked autogenerated questions" in instructions
    assert "questions may be an empty array" in instructions
    assert "A question appears between slides" in instructions
    assert "set slide_position to the zero-based slide after which" in instructions
    assert "SLIDE CHAT CONTEXT:" in instructions
    assert "deck_summary" in instructions
    assert "summary_checkpoints" in instructions
    assert "moment_contexts" in instructions
    assert "visible_text" in instructions
    assert "visual_context" in instructions
    assert (
        "Each question's options array uses option_text, post_answer_text, and correct"
        in instructions
    )
    assert "pause_after_word_id" not in instructions
    assert "stop_offset_ms" not in instructions
    assert "continue_offset_ms" not in instructions
    assert captured["service_tier"] == "priority"
    assert captured["text_format"] is lecture_slide_processing.GeneratedSlideManifest
    payload = json.dumps(captured["input"])
    assert "file-pdf" in payload
    assert "transcript-token" in payload
    assert "SLIDE TIMING SOURCE DATA:" in payload
    assert "ORDERED SLIDE CONTENT MAP:" in payload
    content = captured["input"][0]["content"]
    content_map_text = next(
        item["text"]
        for item in content
        if item.get("type") == "input_text"
        and item["text"].startswith("ORDERED SLIDE CONTENT MAP:")
    )
    assert '"content_kind": "image"' in content_map_text
    assert '"pdf_page_number": 1' in content_map_text
    assert "data:image/png;base64,aW5zZXJ0ZWQtaW1hZ2U=" in payload
    assert "WORD-LEVEL TRANSCRIPT SOURCE DATA:" in payload
    assert "return only the schema-valid JSON object" in payload
    assert "Manifest prompt" not in payload
    assert "DO NOT SEND EXTRACTED TEXT" not in payload
    assert len(manifest.questions) == 1


async def test_generate_slide_manifest_rejects_multiple_correct_options(
    db,
):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            start_offset_ms=0,
            end_offset_ms=1000,
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.MANIFEST_GENERATION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([page, run])
        await session.commit()
        run_id = run.id

    class FakeResponses:
        async def parse(self, **_kwargs):
            return SimpleNamespace(
                output_parsed=lecture_slide_processing.GeneratedSlideManifest(
                    questions=[
                        lecture_slide_processing.GeneratedSlideQuestion(
                            slide_position=0,
                            question_text="What is shown?",
                            options=[
                                lecture_slide_processing.GeneratedSlideChoice(
                                    option_text="Slides",
                                    correct=True,
                                ),
                                lecture_slide_processing.GeneratedSlideChoice(
                                    option_text="Also slides",
                                    correct=True,
                                ),
                            ],
                        )
                    ],
                )
            )

    fake_client = SimpleNamespace(responses=FakeResponses())
    transcript = [
        schemas.LectureVideoManifestWordV3(
            id="w1", word="token", start_offset_ms=0, end_offset_ms=1000
        )
    ]
    with pytest.raises(ValueError, match="at most one correct"):
        await lecture_slide_processing._generate_slide_manifest(
            run_id,
            "lease",
            1,
            "file-pdf",
            transcript,
            "assistant-chat-model",
            fake_client,
        )


async def test_persist_slide_manifest_replaces_existing_questions(db, monkeypatch):
    await _create_class_and_deck(db, slide_count=2)
    async with db.async_session() as session:
        first_page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            start_offset_ms=0,
            end_offset_ms=500,
        )
        second_page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=1,
            start_offset_ms=500,
            end_offset_ms=1200,
        )
        old_question = models.LectureSlideQuestion(
            lecture_slide_deck_id=1,
            position=0,
            slide_position=0,
            slide_offset_ms=0,
            stop_offset_ms=100,
            question_type=schemas.LectureSlideQuestionType.SINGLE_SELECT,
            question_text="Old question?",
            intro_text="",
            options=[
                models.LectureSlideQuestionOption(
                    position=0,
                    option_text="Old option",
                    post_answer_text="",
                    continue_offset_ms=100,
                )
            ],
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.MANIFEST_GENERATION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([first_page, second_page, old_question, run])
        await session.commit()
        run_id = run.id

    manifest = lecture_slide_processing.GeneratedSlideManifest(
        **_generated_slide_context_kwargs(),
        questions=[
            lecture_slide_processing.GeneratedSlideQuestion(
                slide_position=0,
                question_text="New question?",
                options=[
                    lecture_slide_processing.GeneratedSlideChoice(
                        option_text="Correct",
                        correct=True,
                    ),
                    lecture_slide_processing.GeneratedSlideChoice(
                        option_text="Incorrect",
                        correct=False,
                    ),
                ],
            ),
            lecture_slide_processing.GeneratedSlideQuestion(
                slide_position=1,
                question_text="Follow-up question?",
                options=[
                    lecture_slide_processing.GeneratedSlideChoice(
                        option_text="Second correct",
                        correct=True,
                    ),
                    lecture_slide_processing.GeneratedSlideChoice(
                        option_text="Second incorrect",
                        correct=False,
                    ),
                ],
            ),
        ],
    )
    transcript = [
        schemas.LectureVideoManifestWordV3(
            id="slide-0-word-0",
            word="hello",
            start_offset_ms=0,
            end_offset_ms=100,
        )
    ]

    await lecture_slide_processing._persist_slide_manifest(
        run_id,
        "lease",
        1,
        manifest,
        transcript,
    )

    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        assert deck.context_version == 5
        assert deck.context_data is not None
        assert deck.context_data["version"] == 5
        assert deck.context_data["deck_summary"] == "A compact lesson summary."
        assert deck.context_data["slides"][0]["title"] == "First"
        assert deck.lecture_slide_chat_available is True
        assert deck.transcript_data is not None
        assert len(deck.questions) == 2
        assert deck.questions[0].question_text == "New question?"
        assert deck.questions[0].slide_offset_ms == 500
        assert deck.questions[0].stop_offset_ms == 500
        assert deck.questions[1].question_text == "Follow-up question?"
        assert deck.questions[1].slide_offset_ms == 700
        assert deck.questions[1].stop_offset_ms == 1200
        assert [option.option_text for option in deck.questions[0].options] == [
            "Correct",
            "Incorrect",
        ]
        assert [option.continue_offset_ms for option in deck.questions[0].options] == [
            500,
            500,
        ]
        assert [option.continue_offset_ms for option in deck.questions[1].options] == [
            1200,
            1200,
        ]
        assert deck.questions[0].correct_option is not None
        assert deck.questions[0].correct_option.option_text == "Correct"
        assert [question.stop_offset_ms for question in deck.questions] == [
            500,
            1200,
        ]
        assert [
            option.continue_offset_ms
            for question in deck.questions
            for option in question.options
        ] == [500, 500, 1200, 1200]


async def test_persist_slide_manifest_preserves_existing_v5_context_on_failure(db):
    await _create_class_and_deck(db, slide_count=1)
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        deck.context_version = 5
        deck.context_data = schemas.LectureSlideContextV5.model_validate(
            {
                "version": 5,
                **_generated_slide_context_kwargs(),
            }
        ).model_dump()
        deck.lecture_slide_chat_available = True
        page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            start_offset_ms=0,
            end_offset_ms=500,
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.MANIFEST_GENERATION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([page, run])
        await session.commit()
        run_id = run.id

    await lecture_slide_processing._persist_slide_manifest(
        run_id,
        "lease",
        1,
        lecture_slide_processing.GeneratedSlideManifest(questions=[]),
        [],
    )

    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        assert deck.context_version == 5
        assert deck.context_data is not None
        assert deck.context_data["version"] == 5
        assert deck.context_data["deck_summary"] == "A compact lesson summary."
        assert deck.lecture_slide_chat_available is True


async def test_persist_slide_manifest_falls_back_to_v4_when_v5_context_missing(db):
    await _create_class_and_deck(db, slide_count=1)
    async with db.async_session() as session:
        page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            start_offset_ms=0,
            end_offset_ms=500,
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.MANIFEST_GENERATION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([page, run])
        await session.commit()
        run_id = run.id
    transcript = [
        schemas.LectureVideoManifestWordV3(
            id="slide-0-word-0",
            word="hello",
            start_offset_ms=0,
            end_offset_ms=100,
        )
    ]

    await lecture_slide_processing._persist_slide_manifest(
        run_id,
        "lease",
        1,
        lecture_slide_processing.GeneratedSlideManifest(questions=[]),
        transcript,
    )

    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        assert deck.context_version == 4
        assert deck.context_data == {}
        assert deck.lecture_slide_chat_available is True


async def test_persist_slide_manifest_includes_manual_questions_from_context(db):
    await _create_class_and_deck(db, slide_count=2)
    manual_question = {
        "slide_position": 0,
        "question_text": "Instructor question?",
        "intro_text": "Answer this instructor question.",
        "options": [
            {
                "option_text": "Instructor correct",
                "post_answer_text": "Correct.",
                "correct": True,
            },
            {
                "option_text": "Instructor incorrect",
                "post_answer_text": "Try again.",
                "correct": False,
            },
        ],
    }
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        deck.context_data = {
            schemas.LECTURE_SLIDE_MANUAL_QUESTIONS_CONTEXT_KEY: [manual_question]
        }
        first_page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            start_offset_ms=0,
            end_offset_ms=500,
        )
        second_page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=1,
            start_offset_ms=500,
            end_offset_ms=1200,
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.MANIFEST_GENERATION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([deck, first_page, second_page, run])
        await session.commit()
        run_id = run.id

    manifest = lecture_slide_processing.GeneratedSlideManifest(
        questions=[
            lecture_slide_processing.GeneratedSlideQuestion(
                slide_position=0,
                question_text="Generated duplicate?",
                options=[
                    lecture_slide_processing.GeneratedSlideChoice(
                        option_text="Generated correct",
                        correct=True,
                    ),
                    lecture_slide_processing.GeneratedSlideChoice(
                        option_text="Generated incorrect",
                        correct=False,
                    ),
                ],
            ),
            lecture_slide_processing.GeneratedSlideQuestion(
                slide_position=1,
                question_text="Generated follow-up?",
                options=[
                    lecture_slide_processing.GeneratedSlideChoice(
                        option_text="Follow-up correct",
                        correct=True,
                    ),
                    lecture_slide_processing.GeneratedSlideChoice(
                        option_text="Follow-up incorrect",
                        correct=False,
                    ),
                ],
            ),
        ],
    )

    await lecture_slide_processing._persist_slide_manifest(
        run_id,
        "lease",
        1,
        manifest,
        [],
    )

    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        assert deck.context_data == {}
        assert [question.question_text for question in deck.questions] == [
            "Instructor question?",
            "Generated follow-up?",
        ]
        assert deck.questions[0].intro_narration is not None
        assert deck.questions[0].options[0].post_narration is not None
        assert deck.questions[0].correct_option is not None
        assert deck.questions[0].correct_option.option_text == "Instructor correct"


async def test_persist_slide_manifest_preserves_unchanged_manual_question_rows(db):
    await _create_class_and_deck(db)
    manual_question = {
        "slide_position": 0,
        "question_text": "Instructor question?",
        "intro_text": "Answer this instructor question.",
        "options": [
            {
                "option_text": "Instructor correct",
                "post_answer_text": "Correct.",
                "correct": True,
            },
            {
                "option_text": "Instructor incorrect",
                "post_answer_text": "Try again.",
                "correct": False,
            },
        ],
    }
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        deck.context_data = {
            schemas.LECTURE_SLIDE_MANUAL_QUESTIONS_CONTEXT_KEY: [manual_question]
        }
        intro_narration = models.LectureSlideNarration(
            status=schemas.LectureSlideNarrationStatus.READY
        )
        question = models.LectureSlideQuestion(
            lecture_slide_deck_id=1,
            position=0,
            slide_position=0,
            slide_offset_ms=500,
            stop_offset_ms=500,
            question_type=schemas.LectureSlideQuestionType.SINGLE_SELECT,
            question_text="Instructor question?",
            intro_text="Answer this instructor question.",
            intro_narration=intro_narration,
            options=[
                models.LectureSlideQuestionOption(
                    position=0,
                    option_text="Instructor correct",
                    post_answer_text="Correct.",
                    continue_slide_position=0,
                    continue_slide_offset_ms=500,
                    continue_offset_ms=500,
                ),
                models.LectureSlideQuestionOption(
                    position=1,
                    option_text="Instructor incorrect",
                    post_answer_text="Try again.",
                    continue_slide_position=0,
                    continue_slide_offset_ms=500,
                    continue_offset_ms=500,
                ),
            ],
        )
        first_page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            start_offset_ms=0,
            end_offset_ms=500,
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.MANIFEST_GENERATION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([deck, first_page, question, run])
        await session.flush()
        await session.execute(
            models.lecture_slide_question_single_select_correct_option_association.insert().values(
                question_id=question.id,
                option_id=question.options[0].id,
            )
        )
        question_id = question.id
        intro_narration_id = intro_narration.id
        run_id = run.id
        await session.commit()

    await lecture_slide_processing._persist_slide_manifest(
        run_id,
        "lease",
        1,
        lecture_slide_processing.GeneratedSlideManifest(questions=[]),
        [],
    )

    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        assert deck.context_data == {}
        assert len(deck.questions) == 1
        assert deck.questions[0].id == question_id
        assert deck.questions[0].intro_narration_id == intro_narration_id
        assert deck.questions[0].intro_narration is not None
        assert deck.questions[0].intro_narration.status == (
            schemas.LectureSlideNarrationStatus.READY
        )


async def test_apply_question_drafts_defers_timing_when_pages_are_untimed(db):
    # A manually-authored (complete) question on an untimed slide must NOT be routed
    # to LLM regeneration; it is persisted with deferred (NULL) offsets and the
    # pipeline re-timer fills them once the slide is timed.
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        page = models.LectureSlidePage(lecture_slide_deck_id=1, position=0)
        old_question = models.LectureSlideQuestion(
            lecture_slide_deck_id=1,
            position=0,
            slide_position=0,
            slide_offset_ms=0,
            stop_offset_ms=100,
            question_type=schemas.LectureSlideQuestionType.SINGLE_SELECT,
            question_text="Old question?",
            intro_text="",
        )
        session.add_all([page, old_question])
        await session.flush()

        result = await lecture_slide_service.apply_lecture_slide_question_drafts(
            session,
            deck,
            [
                schemas.LectureSlideQuestionInput(
                    slide_position=0,
                    question_text="New question?",
                    options=[
                        schemas.LectureSlideQuestionOptionInput(
                            option_text="Correct",
                            correct=True,
                        ),
                        schemas.LectureSlideQuestionOptionInput(
                            option_text="Incorrect",
                            correct=False,
                        ),
                    ],
                )
            ],
        )

        # Manual complete drafts never trigger generation, even when untimed.
        assert result.requires_question_generation is False
        assert result.questions_changed is True
        # ...and they are not stashed for the LLM to re-emit.
        assert schemas.LECTURE_SLIDE_MANUAL_QUESTIONS_CONTEXT_KEY not in (
            deck.context_data or {}
        )

        question = await session.scalar(
            select(models.LectureSlideQuestion)
            .where(models.LectureSlideQuestion.lecture_slide_deck_id == 1)
            .options(selectinload(models.LectureSlideQuestion.options))
        )
        assert question is not None
        # The manual edit is persisted (not preserved as the old question)...
        assert question.question_text == "New question?"
        # ...with deferred NULL offsets to be filled by the re-timer.
        assert question.slide_offset_ms is None
        assert question.stop_offset_ms is None
        for option in question.options:
            assert option.continue_offset_ms is None


async def test_apply_question_drafts_splits_manual_pronunciation_annotations(db):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        session.add(models.LectureSlidePage(lecture_slide_deck_id=1, position=0))
        await session.flush()

        await lecture_slide_service.apply_lecture_slide_question_drafts(
            session,
            deck,
            [
                schemas.LectureSlideQuestionInput(
                    slide_position=0,
                    question_text="What happens next?",
                    intro_text="You [[lead=>leed]] the process.",
                    options=[
                        schemas.LectureSlideQuestionOptionInput(
                            option_text="Continue",
                            post_answer_text="This will [[lead=>leed]] onward.",
                            correct=True,
                        ),
                        schemas.LectureSlideQuestionOptionInput(
                            option_text="Stop",
                            post_answer_text="Not quite.",
                            correct=False,
                        ),
                    ],
                )
            ],
        )

        question = await session.scalar(
            select(models.LectureSlideQuestion)
            .where(models.LectureSlideQuestion.lecture_slide_deck_id == 1)
            .options(selectinload(models.LectureSlideQuestion.intro_narration))
            .options(
                selectinload(models.LectureSlideQuestion.options).selectinload(
                    models.LectureSlideQuestionOption.post_narration
                )
            )
        )
        assert question is not None
        assert question.intro_text == "You lead the process."
        assert question.intro_narration is not None
        assert question.intro_narration.tts_text == "You leed the process."
        [correct_option] = [
            option for option in question.options if option.option_text == "Continue"
        ]
        assert correct_option.post_answer_text == "This will lead onward."
        assert correct_option.post_narration is not None
        assert correct_option.post_narration.tts_text == "This will leed onward."

        await lecture_slide_service.apply_lecture_slide_question_drafts(
            session,
            deck,
            [
                schemas.LectureSlideQuestionInput(
                    id=question.id,
                    slide_position=0,
                    question_text="What happens next?",
                    intro_text="You lead the process.",
                    intro_tts_text=None,
                    options=[
                        schemas.LectureSlideQuestionOptionInput(
                            id=option.id,
                            option_text=option.option_text,
                            post_answer_text=option.post_answer_text or "",
                            post_answer_tts_text=None,
                            correct=option.option_text == "Continue",
                        )
                        for option in question.options
                    ],
                )
            ],
        )

        assert question.intro_narration is not None
        assert question.intro_narration.tts_text is None
        assert correct_option.post_narration is not None
        assert correct_option.post_narration.tts_text is None


async def test_apply_question_drafts_matches_questions_and_options_by_id(db):
    await _create_class_and_deck(db, slide_count=2)
    async with db.async_session() as session:
        session.add_all(
            [
                models.LectureSlidePage(
                    lecture_slide_deck_id=1,
                    position=0,
                    start_offset_ms=0,
                    end_offset_ms=500,
                ),
                models.LectureSlidePage(
                    lecture_slide_deck_id=1,
                    position=1,
                    start_offset_ms=500,
                    end_offset_ms=1000,
                ),
            ]
        )
        intro_narration = models.LectureSlideNarration(
            status=schemas.LectureSlideNarrationStatus.READY,
            tts_text="Existing in-tro.",
        )
        option_narration = models.LectureSlideNarration(
            status=schemas.LectureSlideNarrationStatus.READY,
            tts_text="First feed-back.",
        )
        question = models.LectureSlideQuestion(
            lecture_slide_deck_id=1,
            position=0,
            slide_position=0,
            slide_offset_ms=500,
            stop_offset_ms=500,
            question_type=schemas.LectureSlideQuestionType.SINGLE_SELECT,
            question_text="Existing question?",
            intro_text="Existing intro.",
            intro_narration=intro_narration,
            options=[
                models.LectureSlideQuestionOption(
                    position=0,
                    option_text="First",
                    post_answer_text="First feedback.",
                    post_narration=option_narration,
                    continue_slide_position=0,
                    continue_slide_offset_ms=500,
                    continue_offset_ms=500,
                ),
                models.LectureSlideQuestionOption(
                    position=1,
                    option_text="Second",
                    post_answer_text="Second feedback.",
                    continue_slide_position=0,
                    continue_slide_offset_ms=500,
                    continue_offset_ms=500,
                ),
            ],
        )
        session.add(question)
        await session.flush()
        await session.execute(
            models.lecture_slide_question_single_select_correct_option_association.insert().values(
                question_id=question.id,
                option_id=question.options[0].id,
            )
        )
        question_id = question.id
        first_option_id = question.options[0].id
        second_option_id = question.options[1].id
        intro_narration_id = intro_narration.id
        option_narration_id = option_narration.id

        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        result = await lecture_slide_service.apply_lecture_slide_question_drafts(
            session,
            deck,
            [
                schemas.LectureSlideQuestionInput(
                    slide_position=0,
                    question_text="Inserted question?",
                    intro_text="Inserted intro.",
                    intro_tts_text="Inserted in-tro.",
                    options=[
                        schemas.LectureSlideQuestionOptionInput(
                            option_text="Inserted correct",
                            post_answer_text="Inserted feedback.",
                            post_answer_tts_text="Inserted feed-back.",
                            correct=True,
                        ),
                        schemas.LectureSlideQuestionOptionInput(
                            option_text="Inserted incorrect",
                            correct=False,
                        ),
                    ],
                ),
                schemas.LectureSlideQuestionInput(
                    id=question_id,
                    slide_position=1,
                    question_text="Existing question?",
                    intro_text="Existing intro.",
                    options=[
                        schemas.LectureSlideQuestionOptionInput(
                            id=second_option_id,
                            option_text="Second",
                            post_answer_text="Second feedback.",
                            correct=True,
                        ),
                        schemas.LectureSlideQuestionOptionInput(
                            id=first_option_id,
                            option_text="First",
                            post_answer_text="First feedback.",
                            correct=False,
                        ),
                    ],
                ),
            ],
        )
        await session.commit()

    assert result.questions_changed is True
    async with db.async_session() as session:
        questions = (
            await session.scalars(
                select(models.LectureSlideQuestion)
                .where(models.LectureSlideQuestion.lecture_slide_deck_id == 1)
                .options(selectinload(models.LectureSlideQuestion.options))
                .options(selectinload(models.LectureSlideQuestion.intro_narration))
                .options(
                    selectinload(models.LectureSlideQuestion.options).selectinload(
                        models.LectureSlideQuestionOption.post_narration
                    )
                )
                .options(selectinload(models.LectureSlideQuestion.correct_option))
                .order_by(models.LectureSlideQuestion.position)
            )
        ).all()

    assert len(questions) == 2
    inserted_question, existing_question = questions
    assert inserted_question.id != question_id
    assert inserted_question.intro_narration is not None
    assert inserted_question.intro_narration.tts_text == "Inserted in-tro."
    assert inserted_question.options[0].post_narration is not None
    assert inserted_question.options[0].post_narration.tts_text == "Inserted feed-back."
    assert existing_question.id == question_id
    assert existing_question.position == 1
    assert existing_question.slide_position == 1
    assert existing_question.intro_narration_id == intro_narration_id
    assert existing_question.intro_narration is not None
    assert existing_question.intro_narration.tts_text == "Existing in-tro."
    assert [option.id for option in existing_question.options] == [
        second_option_id,
        first_option_id,
    ]
    assert existing_question.options[1].post_narration_id == option_narration_id
    assert existing_question.options[1].post_narration is not None
    assert existing_question.options[1].post_narration.tts_text == "First feed-back."
    assert existing_question.correct_option is not None
    assert existing_question.correct_option.id == second_option_id


async def test_parse_responses_output_retries_transient_openai_failure(monkeypatch):
    attempts = 0

    async def fake_sleep(_delay):
        return None

    class FakeResponses:
        async def parse(self, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("503 temporarily unavailable")
            return SimpleNamespace(
                output_parsed=lecture_slide_processing.GeneratedSlideNarrationSet(
                    slides=[
                        lecture_slide_processing.GeneratedSlideNarration(
                            slide_position=0,
                            narration_text="Recovered.",
                        )
                    ]
                ),
                kwargs=kwargs,
            )

    monkeypatch.setattr(lecture_slide_processing.asyncio, "sleep", fake_sleep)
    fake_client = SimpleNamespace(responses=FakeResponses())

    narration_set = await lecture_slide_processing._parse_responses_output(
        fake_client,
        model="assistant-chat-model",
        instructions="Narrate.",
        response_model=lecture_slide_processing.GeneratedSlideNarrationSet,
        input_messages=[{"role": "user", "content": "source"}],
    )

    assert attempts == 2
    assert narration_set.slides[0].narration_text == "Recovered."


async def test_slide_manifest_chunk_planning_is_not_bound_by_duration():
    total_duration_ms = 45 * 60 * 1000
    page_ranges = [
        {
            "slide_position": 0,
            "start_offset_ms": 0,
            "end_offset_ms": total_duration_ms,
        }
    ]
    transcript = [
        schemas.LectureVideoManifestWordV3(
            id="w1",
            word="short",
            start_offset_ms=0,
            end_offset_ms=1000,
        )
    ]

    chunks = lecture_slide_processing._plan_slide_manifest_generation_chunks(
        total_duration_ms,
        generation_prompt="Manifest prompt",
        page_ranges=page_ranges,
        transcript=transcript,
    )

    assert chunks == [
        lecture_slide_processing.SlideManifestGenerationChunk(
            generation_start_ms=0,
            generation_end_ms=total_duration_ms,
            context_start_ms=0,
            context_end_ms=total_duration_ms,
        )
    ]


async def test_slide_manifest_chunk_planning_splits_on_token_budget(monkeypatch):
    total_duration_ms = 4000
    page_ranges = [
        {
            "slide_position": index,
            "start_offset_ms": index * 1000,
            "end_offset_ms": (index + 1) * 1000,
        }
        for index in range(4)
    ]
    transcript = [
        schemas.LectureVideoManifestWordV3(
            id=f"slide-{index}-word-0",
            word="dense " * 300,
            start_offset_ms=index * 1000,
            end_offset_ms=(index + 1) * 1000,
        )
        for index in range(4)
    ]
    fixed_request_tokens = (
        lecture_slide_processing._slide_manifest_request_token_estimate(
            generation_prompt="Manifest prompt",
            page_ranges=[],
            transcript=[],
            total_duration_ms=total_duration_ms,
        )
    )
    first_page_tokens = lecture_slide_processing._slide_manifest_source_token_estimate(
        [page_ranges[0]],
        [transcript[0]],
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "SLIDE_MANIFEST_INPUT_TOKEN_BUDGET",
        fixed_request_tokens + first_page_tokens + 5,
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "SLIDE_MANIFEST_CHUNK_CONTEXT_OVERLAP_TOKENS",
        0,
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "SLIDE_MANIFEST_MIN_CHUNK_SOURCE_TOKENS",
        1,
    )

    chunks = lecture_slide_processing._plan_slide_manifest_generation_chunks(
        total_duration_ms,
        generation_prompt="Manifest prompt",
        page_ranges=page_ranges,
        transcript=transcript,
    )

    assert [
        (chunk.generation_start_ms, chunk.generation_end_ms) for chunk in chunks
    ] == [
        (0, 1000),
        (1000, 2000),
        (2000, 3000),
        (3000, 4000),
    ]


async def test_slide_manifest_generation_window_prompt_matches_filter_contract():
    instructions = (
        lecture_slide_processing._build_slide_manifest_generation_instructions(
            "Manifest prompt",
            total_duration_ms=2000,
            generation_start_ms=1000,
            generation_end_ms=2000,
            context_start_ms=500,
            context_end_ms=2000,
        )
    )

    assert (
        "offsets greater than 1000ms and less than or equal to 2000ms" in instructions
    )
    assert (
        "create questions only after slides whose end_offset_ms is inside that same "
        "requested generation window"
    ) in instructions
    assert "from 1000ms through 2000ms" not in instructions


async def test_slide_generation_instructions_honor_context_file_labels():
    manifest_instructions = (
        lecture_slide_processing._build_slide_manifest_generation_instructions(
            "Manifest prompt",
            total_duration_ms=2000,
        )
    )
    context_instructions = (
        lecture_slide_processing._build_slide_context_generation_instructions(
            "Manifest prompt",
            total_duration_ms=2000,
        )
    )

    for instructions in (manifest_instructions, context_instructions):
        assert (
            "Each additional context file is labeled with the instructor's "
            "intended usage; honor those labels." in instructions
        )
        assert "marked FAITHFUL" not in instructions

    faithful_manifest_instructions = (
        lecture_slide_processing._build_slide_manifest_generation_instructions(
            "Manifest prompt",
            total_duration_ms=2000,
            has_faithful_transcript=True,
        )
    )
    faithful_context_instructions = (
        lecture_slide_processing._build_slide_context_generation_instructions(
            "Manifest prompt",
            total_duration_ms=2000,
            has_faithful_transcript=True,
        )
    )
    for instructions in (
        faithful_manifest_instructions,
        faithful_context_instructions,
    ):
        assert "instructor transcripts marked FAITHFUL" in instructions
        assert "reliable narration source material" in instructions


async def test_slide_manifest_question_request_prompt_limits_unmarked_questions():
    instructions = (
        lecture_slide_processing._build_slide_manifest_generation_instructions(
            "Manifest prompt",
            total_duration_ms=3000,
            question_requests=[
                schemas.LectureSlideQuestionInput(
                    mode=schemas.LectureSlideQuestionDraftMode.PARTIAL,
                    slide_position=1,
                    question_text="Start from this prompt.",
                ),
                schemas.LectureSlideQuestionInput(
                    mode=schemas.LectureSlideQuestionDraftMode.MARKER,
                    slide_position=2,
                ),
                schemas.LectureSlideQuestionInput(
                    mode=schemas.LectureSlideQuestionDraftMode.MARKER,
                    slide_position=2,
                ),
            ],
        )
    )

    assert "Partial question drafts to complete: [1]" in instructions
    assert "Marker-only required questions to create: [2, 2]" in instructions
    assert (
        "Other autogenerated questions are allowed only under the "
        "unmarked autogenerated question rules in the QUESTIONS section."
    ) in instructions
    assert (
        "Add unmarked autogenerated questions only when the slide visibly "
        "contains an interaction prompt"
    ) in instructions
    assert (
        "Do not add unmarked autogenerated questions to ordinary content"
    ) in instructions
    assert (
        "Do not generate additional unrequested questions after "
        "instructor-selected slide positions."
    ) in instructions


async def test_filter_slide_questions_keeps_non_final_chunk_end_boundary():
    questions = [
        lecture_slide_processing.GeneratedSlideQuestion(
            slide_position=0,
            question_text="Boundary?",
            options=[
                lecture_slide_processing.GeneratedSlideChoice(
                    option_text="Yes",
                    correct=True,
                ),
                lecture_slide_processing.GeneratedSlideChoice(
                    option_text="No",
                    correct=False,
                ),
            ],
        ),
        lecture_slide_processing.GeneratedSlideQuestion(
            slide_position=1,
            question_text="Next?",
            options=[
                lecture_slide_processing.GeneratedSlideChoice(
                    option_text="Yes",
                    correct=True,
                ),
                lecture_slide_processing.GeneratedSlideChoice(
                    option_text="No",
                    correct=False,
                ),
            ],
        ),
    ]
    page_ranges = [
        {"slide_position": 0, "start_offset_ms": 0, "end_offset_ms": 1000},
        {"slide_position": 1, "start_offset_ms": 1000, "end_offset_ms": 2000},
    ]

    first_chunk_questions = lecture_slide_processing._filter_slide_questions_for_window(
        questions,
        page_ranges=page_ranges,
        start_offset_ms=0,
        end_offset_ms=1000,
    )
    second_chunk_questions = (
        lecture_slide_processing._filter_slide_questions_for_window(
            questions,
            page_ranges=page_ranges,
            start_offset_ms=1000,
            end_offset_ms=2000,
        )
    )

    assert [question.slide_position for question in first_chunk_questions] == [0]
    assert [question.slide_position for question in second_chunk_questions] == [1]


async def test_validate_slide_manifest_skips_untimed_slide_questions():
    manifest = lecture_slide_processing.GeneratedSlideManifest(
        questions=[
            lecture_slide_processing.GeneratedSlideQuestion(
                slide_position=0,
                question_text="Untimed?",
                options=[
                    lecture_slide_processing.GeneratedSlideChoice(
                        option_text="Yes",
                        correct=True,
                    ),
                    lecture_slide_processing.GeneratedSlideChoice(
                        option_text="No",
                        correct=False,
                    ),
                ],
            ),
            lecture_slide_processing.GeneratedSlideQuestion(
                slide_position=1,
                question_text="Timed?",
                options=[
                    lecture_slide_processing.GeneratedSlideChoice(
                        option_text="Yes",
                        correct=True,
                    ),
                    lecture_slide_processing.GeneratedSlideChoice(
                        option_text="No",
                        correct=False,
                    ),
                ],
            ),
        ],
    )
    page_ranges = [
        {"slide_position": 0, "start_offset_ms": None, "end_offset_ms": None},
        {"slide_position": 1, "start_offset_ms": 1000, "end_offset_ms": 2000},
    ]

    validated = lecture_slide_processing._validate_generated_slide_manifest(
        manifest,
        page_ranges=page_ranges,
        total_duration_ms=2000,
    )

    assert [question.slide_position for question in validated.questions] == [1]


async def _async_value(value):
    return value


async def test_combine_audio_objects_uses_ffmpeg_stream_copy(monkeypatch):
    downloaded_keys: list[str] = []
    commands: list[list[str]] = []
    concat_files: list[str] = []

    class FakeAudioStore:
        async def get_file(self, key):
            downloaded_keys.append(key)
            yield key.encode("utf-8")
            yield b"-audio"

    def fake_run(command, *, capture_output, text, timeout):
        commands.append(command)
        concat_files.append(Path(command[command.index("-i") + 1]).read_text())
        assert timeout == lecture_slide_processing.FFMPEG_CONCAT_TIMEOUT_SECONDS
        Path(command[-1]).write_bytes(b"combined-audio")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(
        config, "lecture_video_audio_store", SimpleNamespace(store=FakeAudioStore())
    )
    monkeypatch.setattr(
        lecture_slide_processing.shutil, "which", lambda _name: "ffmpeg"
    )
    monkeypatch.setattr(lecture_slide_processing.subprocess, "run", fake_run)

    result = await lecture_slide_processing._combine_audio_objects(
        [SimpleNamespace(key="first.ogg"), SimpleNamespace(key="second.ogg")]
    )

    assert result == b"combined-audio"
    assert downloaded_keys == ["first.ogg", "second.ogg"]
    assert len(commands) == 1
    assert commands[0][commands[0].index("-c") + 1] == "copy"
    assert commands[0][-1].endswith(".webm")
    assert "file '" in concat_files[0]
    assert "input-0.audio" in concat_files[0]
    assert "input-1.audio" in concat_files[0]


async def test_combine_audio_objects_reencodes_when_stream_copy_fails(monkeypatch):
    commands: list[list[str]] = []

    class FakeAudioStore:
        async def get_file(self, key):
            yield key.encode("utf-8")

    def fake_run(command, *, capture_output, text, timeout):
        commands.append(command)
        if len(commands) == 1:
            return SimpleNamespace(returncode=1, stderr="copy failed")
        Path(command[-1]).write_bytes(b"reencoded-audio")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(
        config, "lecture_video_audio_store", SimpleNamespace(store=FakeAudioStore())
    )
    monkeypatch.setattr(
        lecture_slide_processing.shutil, "which", lambda _name: "ffmpeg"
    )
    monkeypatch.setattr(lecture_slide_processing.subprocess, "run", fake_run)

    result = await lecture_slide_processing._combine_audio_objects(
        [SimpleNamespace(key="first.ogg")]
    )

    assert result == b"reencoded-audio"
    assert len(commands) == 2
    assert commands[0][commands[0].index("-c") + 1] == "copy"
    assert commands[1][commands[1].index("-c:a") + 1] == "libopus"
    assert commands[1][commands[1].index("-b:a") + 1] == "64k"
    assert commands[1][commands[1].index("-application") + 1] == "voip"


async def test_combine_audio_objects_requires_ffmpeg(monkeypatch):
    monkeypatch.setattr(
        config, "lecture_video_audio_store", SimpleNamespace(store=SimpleNamespace())
    )
    monkeypatch.setattr(lecture_slide_processing.shutil, "which", lambda _name: None)

    with pytest.raises(
        RuntimeError,
        match="ffmpeg is required for lecture slide audio concatenation",
    ):
        await lecture_slide_processing._combine_audio_objects(
            [SimpleNamespace(key="first.ogg")]
        )


async def test_combine_audio_objects_reencodes_when_stream_copy_times_out(monkeypatch):
    commands: list[list[str]] = []

    class FakeAudioStore:
        async def get_file(self, key):
            yield key.encode("utf-8")

    def fake_run(command, *, capture_output, text, timeout):
        commands.append(command)
        if len(commands) == 1:
            raise lecture_slide_processing.subprocess.TimeoutExpired(
                command, timeout, stderr=b"stalled"
            )
        Path(command[-1]).write_bytes(b"reencoded-audio")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(
        config, "lecture_video_audio_store", SimpleNamespace(store=FakeAudioStore())
    )
    monkeypatch.setattr(
        lecture_slide_processing.shutil, "which", lambda _name: "ffmpeg"
    )
    monkeypatch.setattr(lecture_slide_processing.subprocess, "run", fake_run)

    result = await lecture_slide_processing._combine_audio_objects(
        [SimpleNamespace(key="first.ogg")]
    )

    assert result == b"reencoded-audio"
    assert len(commands) == 2
    assert commands[0][commands[0].index("-c") + 1] == "copy"
    assert commands[1][commands[1].index("-c:a") + 1] == "libopus"


async def test_remux_continuous_narration_to_webm_uses_direct_ffmpeg_input(
    monkeypatch,
):
    commands: list[list[str]] = []

    def fake_run(command, *, capture_output, text, timeout):
        commands.append(command)
        assert timeout == lecture_slide_processing.FFMPEG_CONCAT_TIMEOUT_SECONDS
        Path(command[-1]).write_bytes(b"webm-audio")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(
        lecture_slide_processing.shutil, "which", lambda _name: "ffmpeg"
    )
    monkeypatch.setattr(lecture_slide_processing.subprocess, "run", fake_run)

    result = await lecture_slide_processing.remux_continuous_narration_to_webm(
        b"ogg-audio"
    )

    assert result == b"webm-audio"
    assert len(commands) == 1
    assert "-f" not in commands[0]
    assert commands[0][commands[0].index("-c") + 1] == "copy"
    input_path = Path(commands[0][commands[0].index("-i") + 1])
    assert input_path.name == "input.ogg"
    assert commands[0][-1].endswith(".webm")


async def test_total_stored_audio_duration_requires_every_duration():
    with pytest.raises(
        RuntimeError,
        match="Lecture slide narration duration is missing",
    ):
        lecture_slide_processing._total_stored_audio_duration_ms(
            [
                SimpleNamespace(key="ready.ogg", duration_ms=100),
                SimpleNamespace(key="missing.ogg", duration_ms=None),
            ]
        )


@pytest.mark.parametrize("spoken", ["nuh-ray-shun.", "nuh ray shun."])
@pytest.mark.parametrize("video_muted", [False, True])
async def test_synthesize_slide_audio_skips_empty_pages_and_stores_ogg_metadata(
    db, monkeypatch, spoken, video_muted
):
    await _create_class_and_deck(db, slide_count=3)
    async with db.async_session() as session:
        pages = [
            models.LectureSlidePage(
                lecture_slide_deck_id=1,
                position=0,
                content_kind=schemas.LectureSlideContentKind.VIDEO
                if video_muted
                else schemas.LectureSlideContentKind.SLIDE,
                video_muted=video_muted,
                narration_text="First narration.",
                narration_tts_text=f"First {spoken}",
            ),
            models.LectureSlidePage(
                lecture_slide_deck_id=1,
                position=1,
                narration_text="   ",
            ),
            models.LectureSlidePage(
                lecture_slide_deck_id=1,
                position=2,
                narration_text="Final narration.",
            ),
        ]
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_AUDIO,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([*pages, run])
        await session.commit()
        page_ids = [page.id for page in pages]
        run_id = run.id

    requested_texts: list[str] = []
    stored_content_types: list[str] = []

    async def fake_get_elevenlabs_api_key(_class_id):
        return "elevenlabs-key"

    async def fake_synthesize_speech_with_timings(_api_key, _voice_id, text, **_kwargs):
        requested_texts.append(text)
        return SimpleNamespace(
            audio=f"audio-{text}".encode("utf-8"),
            words=tuple(
                lecture_slide_processing.ElevenLabsSpeechWordTiming(
                    word=word,
                    start_ms=index * 100,
                    end_ms=(index + 1) * 100,
                )
                for index, word in enumerate(text.split())
            ),
        )

    async def fake_store_audio(store_key, content_type, audio):
        stored_content_types.append(content_type)
        return store_key, len(audio)

    monkeypatch.setattr(
        lecture_slide_processing, "_get_elevenlabs_api_key", fake_get_elevenlabs_api_key
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "synthesize_elevenlabs_speech_with_timings",
        fake_synthesize_speech_with_timings,
    )
    monkeypatch.setattr(lecture_slide_processing, "_store_audio", fake_store_audio)
    monkeypatch.setattr(lecture_slide_processing, "audio_duration_ms", lambda *_: 100)

    artifacts = await lecture_slide_processing._synthesize_slide_audio(
        run_id, "lease", 1
    )

    assert requested_texts == [f"First {spoken}", "Final narration."]
    assert stored_content_types == ["audio/ogg", "audio/ogg"]
    assert artifacts is not None
    assert [artifact.page_id for artifact in artifacts] == [page_ids[0], page_ids[2]]
    assert [word.word for word in artifacts[0].word_timings] == [
        "First",
        "narration.",
    ]
    assert artifacts[0].word_timings[1].start_ms == 100
    assert artifacts[0].word_timings[1].end_ms == 100 * (1 + len(spoken.split()))
    assert [artifact.content_type for artifact in artifacts] == [
        "audio/ogg",
        "audio/ogg",
    ]
    async with db.async_session() as session:
        blank_page = await session.get(models.LectureSlidePage, page_ids[1])
        first_page = await session.get(models.LectureSlidePage, page_ids[0])
        assert blank_page is not None
        assert blank_page.narration_id is None
        assert first_page is not None
        assert first_page.narration_id is not None
        first_narration = await session.get(
            models.LectureSlideNarration,
            first_page.narration_id,
        )
        assert first_narration is not None
        assert first_narration.stored_object_id is not None
        stored_object = await session.get(
            models.LectureSlideNarrationStoredObject,
            first_narration.stored_object_id,
        )
        assert stored_object is not None
        assert stored_object.content_type == "audio/ogg"


async def test_synthesize_slide_audio_skips_pages_with_existing_narration(
    db, monkeypatch
):
    await _create_class_and_deck(db, slide_count=2)
    async with db.async_session() as session:
        stored_object = models.LectureSlideNarrationStoredObject(
            key="slides/page-0.ogg",
            content_type="audio/ogg",
            content_length=5,
            duration_ms=1000,
        )
        pages = [
            models.LectureSlidePage(
                lecture_slide_deck_id=1,
                position=0,
                narration_text="Existing narration.",
                narration=models.LectureSlideNarration(
                    stored_object=stored_object,
                    status=schemas.LectureSlideNarrationStatus.READY,
                ),
            ),
            models.LectureSlidePage(
                lecture_slide_deck_id=1,
                position=1,
                narration_text="Changed narration.",
            ),
        ]
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_AUDIO,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([stored_object, *pages, run])
        await session.commit()
        changed_page_id = pages[1].id
        run_id = run.id

    requested_texts: list[str] = []

    async def fake_get_elevenlabs_api_key(_class_id):
        return "elevenlabs-key"

    async def fake_synthesize_speech_with_timings(_api_key, _voice_id, text, **_kwargs):
        requested_texts.append(text)
        return SimpleNamespace(audio=f"audio-{text}".encode("utf-8"), words=())

    async def fake_store_audio(store_key, _content_type, audio):
        return store_key, len(audio)

    monkeypatch.setattr(
        lecture_slide_processing, "_get_elevenlabs_api_key", fake_get_elevenlabs_api_key
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "synthesize_elevenlabs_speech_with_timings",
        fake_synthesize_speech_with_timings,
    )
    monkeypatch.setattr(lecture_slide_processing, "_store_audio", fake_store_audio)
    monkeypatch.setattr(lecture_slide_processing, "audio_duration_ms", lambda *_: 500)

    artifacts = await lecture_slide_processing._synthesize_slide_audio(
        run_id, "lease", 1
    )

    assert requested_texts == ["Changed narration."]
    assert artifacts is not None
    assert [artifact.page_id for artifact in artifacts] == [changed_page_id]


async def test_synthesize_slide_audio_renews_lease_after_persisting_pages(
    db, monkeypatch
):
    await _create_class_and_deck(db, slide_count=2)
    now = utcnow()
    initial_lease_expiry = now - timedelta(minutes=1)
    async with db.async_session() as session:
        pages = [
            models.LectureSlidePage(
                lecture_slide_deck_id=1,
                position=0,
                narration_text="First narration.",
            ),
            models.LectureSlidePage(
                lecture_slide_deck_id=1,
                position=1,
                narration_text="Second narration.",
            ),
        ]
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_AUDIO,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
            lease_expires_at=initial_lease_expiry,
        )
        session.add_all([*pages, run])
        await session.commit()
        run_id = run.id

    async def fake_get_elevenlabs_api_key(_class_id):
        return "elevenlabs-key"

    async def fake_synthesize_speech_with_timings(_api_key, _voice_id, text, **_kwargs):
        return SimpleNamespace(audio=f"audio-{text}".encode(), words=())

    async def fake_store_audio(store_key, _content_type, audio):
        return store_key, len(audio)

    monkeypatch.setattr(lecture_slide_processing, "utcnow", lambda: now)
    monkeypatch.setattr(
        lecture_slide_processing, "_get_elevenlabs_api_key", fake_get_elevenlabs_api_key
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "synthesize_elevenlabs_speech_with_timings",
        fake_synthesize_speech_with_timings,
    )
    monkeypatch.setattr(lecture_slide_processing, "_store_audio", fake_store_audio)
    monkeypatch.setattr(lecture_slide_processing, "audio_duration_ms", lambda *_: 100)

    artifacts = await lecture_slide_processing._synthesize_slide_audio(
        run_id, "lease", 1
    )

    assert artifacts is not None
    assert len(artifacts) == 2
    async with db.async_session() as session:
        run = await session.get(models.LectureSlideProcessingRun, run_id)
        assert run is not None
        assert run.lease_expires_at == (
            now + lecture_slide_processing.RUN_LEASE_DURATION
        ).replace(tzinfo=None)


async def test_synthesize_slide_audio_deletes_uploaded_audio_when_db_lookup_raises(
    db, monkeypatch
):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            narration_text="Narration.",
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_AUDIO,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([page, run])
        await session.commit()
        run_id = run.id

    async def fake_get_elevenlabs_api_key(_class_id):
        return "elevenlabs-key"

    async def fake_synthesize_speech_with_timings(
        _api_key, _voice_id, _text, **_kwargs
    ):
        return SimpleNamespace(audio=b"audio", words=())

    async def fake_store_audio(store_key, _content_type, _audio):
        return store_key, 5

    async def fake_delete_audio_key(key):
        deleted_keys.append(key)

    async def fake_get_by_id(_cls, _session, _id):
        raise RuntimeError("db lookup failed")

    deleted_keys: list[str] = []
    monkeypatch.setattr(
        lecture_slide_processing, "_get_elevenlabs_api_key", fake_get_elevenlabs_api_key
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "synthesize_elevenlabs_speech_with_timings",
        fake_synthesize_speech_with_timings,
    )
    monkeypatch.setattr(lecture_slide_processing, "_store_audio", fake_store_audio)
    monkeypatch.setattr(lecture_slide_processing, "audio_duration_ms", lambda *_: 100)
    monkeypatch.setattr(
        lecture_slide_processing, "_delete_audio_key_quietly", fake_delete_audio_key
    )
    monkeypatch.setattr(
        models.LectureSlideProcessingRun,
        "get_by_id",
        classmethod(fake_get_by_id),
    )

    with pytest.raises(RuntimeError, match="db lookup failed"):
        await lecture_slide_processing._synthesize_slide_audio(run_id, "lease", 1)

    assert deleted_keys


async def test_backfill_slide_context_is_scoped_and_idempotent(db):
    async with db.async_session() as session:
        session.add(models.Class(id=1, name="Slide Class", api_key="sk-test"))
        for deck_id in (1, 2):
            deck = _deck(
                deck_id=deck_id,
                slide_count=2,
                status=schemas.LectureSlideDeckStatus.READY,
            )
            deck.context_version = 5
            deck.context_data = schemas.LectureSlideContextV5(
                **_generated_slide_context_kwargs()
            ).model_dump()
            deck.pages = [
                models.LectureSlidePage(
                    position=0, start_offset_ms=0, end_offset_ms=1000
                ),
                models.LectureSlidePage(
                    position=1, start_offset_ms=1000, end_offset_ms=3000
                ),
            ]
            session.add(deck)
        await session.commit()

        assert await backfill_slide_context(session) == 2
        assert await backfill_slide_context(session, deck_id=1, apply=True) == 1
        assert await backfill_slide_context(session, apply=True) == 1
        assert await backfill_slide_context(session, apply=True) == 0

    async with db.async_session() as session:
        saved = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert saved.context_data["moment_contexts"][0]["center_offset_ms"] == 1000
        assert saved.context_data["summary_checkpoints"][1]["end_offset_ms"] == 3000


async def test_persist_slide_audio_timings_offsets_words(db):
    await _create_class_and_deck(db, slide_count=2)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        deck.context_version = 5
        deck.context_data = {
            **schemas.LectureSlideContextV5(
                **_generated_slide_context_kwargs()
            ).model_dump(),
            "extra": "preserved",
        }
        pages = [
            models.LectureSlidePage(lecture_slide_deck_id=1, position=0),
            models.LectureSlidePage(lecture_slide_deck_id=1, position=1),
        ]
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_TRANSCRIPTION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([*pages, run])
        await session.commit()
        page_ids = [page.id for page in pages]
        run_id = run.id

    artifacts = [
        lecture_slide_processing.SlideAudioArtifact(
            page_id=page_ids[0],
            page_position=0,
            content_type="audio/ogg",
            audio=b"audio-1",
            duration_ms=1000,
            store_key="a1",
            stored_object_id=1,
            word_timings=(
                lecture_slide_processing.ElevenLabsSpeechWordTiming(
                    word="hello", start_ms=100, end_ms=300
                ),
            ),
        ),
        lecture_slide_processing.SlideAudioArtifact(
            page_id=page_ids[1],
            page_position=1,
            content_type="audio/ogg",
            audio=b"audio-2",
            duration_ms=2000,
            store_key="a2",
            stored_object_id=2,
            word_timings=(
                lecture_slide_processing.ElevenLabsSpeechWordTiming(
                    word="hello", start_ms=100, end_ms=300
                ),
            ),
        ),
    ]

    words = await lecture_slide_processing._persist_slide_audio_timings(
        run_id,
        "lease",
        1,
        artifacts,
    )

    assert [word.start_offset_ms for word in words or []] == [100, 1100]
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        assert deck.total_duration_ms == 3000
        assert deck.context_data["extra"] == "preserved"
        assert deck.context_data["slides"][1]["start_offset_ms"] == 1000
        assert deck.context_data["summary_checkpoints"][1]["end_offset_ms"] == 3000
        moment = deck.context_data["moment_contexts"][0]
        assert moment["center_offset_ms"] == 1000
        assert moment["end_offset_ms"] == 2429
        assert [page.start_offset_ms for page in deck.pages] == [0, 1000]
        assert [page.end_offset_ms for page in deck.pages] == [1000, 3000]
        assert deck.transcript_data is not None
        assert len(deck.transcript_data["word_level_transcription"]) == 2


async def test_persist_slide_audio_timings_reuses_unchanged_slide_words(db):
    await _create_class_and_deck(db, slide_count=2)
    async with db.async_session() as session:
        unchanged_stored_object = models.LectureSlideNarrationStoredObject(
            key="slides/page-1.ogg",
            content_type="audio/ogg",
            content_length=5,
            duration_ms=1000,
        )
        pages = [
            models.LectureSlidePage(
                lecture_slide_deck_id=1,
                position=0,
                start_offset_ms=0,
                end_offset_ms=1000,
            ),
            models.LectureSlidePage(
                lecture_slide_deck_id=1,
                position=1,
                narration=models.LectureSlideNarration(
                    stored_object=unchanged_stored_object,
                    status=schemas.LectureSlideNarrationStatus.READY,
                ),
                start_offset_ms=1000,
                end_offset_ms=2000,
            ),
        ]
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_TRANSCRIPTION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        deck.total_duration_ms = 2000
        deck.transcript_data = lecture_slide_processing.transcript_data_from_words(
            [
                schemas.LectureVideoManifestWordV3(
                    id="slide-0-word-0",
                    word="old",
                    start_offset_ms=100,
                    end_offset_ms=300,
                ),
                schemas.LectureVideoManifestWordV3(
                    id="slide-1-word-0",
                    word="unchanged",
                    start_offset_ms=1100,
                    end_offset_ms=1300,
                ),
            ]
        )
        session.add_all([unchanged_stored_object, *pages, run, deck])
        await session.commit()
        changed_page_id = pages[0].id
        run_id = run.id

    words = await lecture_slide_processing._persist_slide_audio_timings(
        run_id,
        "lease",
        1,
        [
            lecture_slide_processing.SlideAudioArtifact(
                page_id=changed_page_id,
                page_position=0,
                content_type="audio/ogg",
                audio=b"audio-1",
                duration_ms=1500,
                store_key="a1",
                stored_object_id=1,
                word_timings=(
                    lecture_slide_processing.ElevenLabsSpeechWordTiming(
                        word="new", start_ms=0, end_ms=500
                    ),
                ),
            )
        ],
    )

    assert [
        (word.word, word.start_offset_ms, word.end_offset_ms) for word in words or []
    ] == [
        ("new", 0, 500),
        ("unchanged", 1600, 1800),
    ]
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        assert deck.total_duration_ms == 2500
        assert [page.start_offset_ms for page in deck.pages] == [0, 1500]
        assert [page.end_offset_ms for page in deck.pages] == [1500, 2500]


@pytest.mark.parametrize("existing_duplicates", [False, True])
async def test_reusing_slide_audio_does_not_multiply_boundary_caption_words(
    db, existing_duplicates
):
    await _create_class_and_deck(db, slide_count=2)
    expected = [
        schemas.LectureVideoManifestWordV3(
            id="slide-0-word-0", word="Before.", start_offset_ms=800, end_offset_ms=1000
        ),
        schemas.LectureVideoManifestWordV3(
            id="slide-1-word-0", word="The", start_offset_ms=1000, end_offset_ms=1200
        ),
        schemas.LectureVideoManifestWordV3(
            id="slide-1-word-1",
            word="remaining",
            start_offset_ms=1200,
            end_offset_ms=1500,
        ),
    ]
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        old_words = expected * 4 if existing_duplicates else expected
        deck.continuous_narration_fingerprint = "cached-audio"
        deck.transcript_data = lecture_slide_processing.transcript_data_from_words(
            old_words
        )
        for position in range(2):
            session.add(
                models.LectureSlidePage(
                    lecture_slide_deck_id=1,
                    position=position,
                    start_offset_ms=position * 1000,
                    end_offset_ms=(position + 1) * 1000,
                    narration=models.LectureSlideNarration(
                        stored_object=models.LectureSlideNarrationStoredObject(
                            key=f"slides/page-{position}.ogg",
                            content_type="audio/ogg",
                            content_length=5,
                            duration_ms=1000,
                        ),
                        status=schemas.LectureSlideNarrationStatus.READY,
                    ),
                )
            )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_TRANSCRIPTION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add(run)
        await session.commit()
        run_id = run.id

    for _ in range(3):
        words = await lecture_slide_processing._persist_slide_audio_timings(
            run_id, "lease", 1, []
        )
        assert words == expected
        captions = lecture_slide_processing.lecture_video_words_to_webvtt(words)
        assert captions.count("The") == 1
        assert captions.count("Before.") == 1
        async with db.async_session() as session:
            deck = await session.get(models.LectureSlideDeck, 1)
            assert deck is not None
            assert deck.continuous_narration_fingerprint == (
                None if existing_duplicates else "cached-audio"
            )


async def test_slide_audio_window_preserves_real_repetition_and_zero_duration_words():
    words = [
        schemas.LectureVideoManifestWordV3(
            id=f"word-{index}", word="very", start_offset_ms=start, end_offset_ms=end
        )
        for index, (start, end) in enumerate(
            [(0, 100), (100, 100), (100, 200), (200, 300)]
        )
    ]
    assert (
        lecture_slide_processing._transcript_for_slide_audio_window(
            words, start_offset_ms=100, end_offset_ms=200
        )
        == words[1:3]
    )


async def test_persist_slide_audio_timings_uses_elevenlabs_timings_without_whisper(
    db,
):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        page = models.LectureSlidePage(lecture_slide_deck_id=1, position=0)
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_TRANSCRIPTION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([page, run])
        await session.commit()
        page_id = page.id
        run_id = run.id

    words = await lecture_slide_processing._persist_slide_audio_timings(
        run_id,
        "lease",
        1,
        [
            lecture_slide_processing.SlideAudioArtifact(
                page_id=page_id,
                page_position=0,
                content_type="audio/ogg",
                audio=b"audio",
                duration_ms=100,
                store_key="a1",
                stored_object_id=1,
                word_timings=(
                    lecture_slide_processing.ElevenLabsSpeechWordTiming(
                        word="early", start_ms=-50, end_ms=120
                    ),
                    lecture_slide_processing.ElevenLabsSpeechWordTiming(
                        word="late", start_ms=80, end_ms=150
                    ),
                ),
            )
        ],
    )

    assert words is not None
    assert [
        (word.word, word.start_offset_ms, word.end_offset_ms) for word in words
    ] == [("early", 0, 100), ("late", 80, 100)]


async def test_composite_page_audio_validation_rejects_cleared_gapped_timeline():
    deck = _deck(status=schemas.LectureSlideDeckStatus.READY, slide_count=3)
    deck.total_duration_ms = 300
    deck.pages = [
        models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            narration_text="Changed narration.",
        ),
        models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=1,
            narration_text="Surviving narration.",
            start_offset_ms=100,
            end_offset_ms=200,
            narration=models.LectureSlideNarration(
                status=schemas.LectureSlideNarrationStatus.READY,
                stored_object=models.LectureSlideNarrationStoredObject(
                    key="slides/page-1.ogg",
                    content_type="audio/ogg",
                    content_length=8,
                    duration_ms=100,
                ),
            ),
        ),
        models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=2,
            narration_text="Final surviving narration.",
            start_offset_ms=200,
            end_offset_ms=300,
            narration=models.LectureSlideNarration(
                status=schemas.LectureSlideNarrationStatus.READY,
                stored_object=models.LectureSlideNarrationStoredObject(
                    key="slides/page-2.ogg",
                    content_type="audio/ogg",
                    content_length=8,
                    duration_ms=100,
                ),
            ),
        ),
    ]

    with pytest.raises(RuntimeError, match="contiguous ready narration timeline"):
        deck.validated_composite_page_audio_objects()


async def test_persist_composite_artifacts_stores_combined_audio_as_webm(
    db, monkeypatch
):
    await _create_class_and_deck(db, slide_count=2)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        deck.total_duration_ms = 200
        stored_objects = [
            models.LectureSlideNarrationStoredObject(
                key="slides/page-1.ogg",
                content_type="audio/mpeg",
                content_length=8,
                duration_ms=100,
            ),
            models.LectureSlideNarrationStoredObject(
                key="slides/page-2.ogg",
                content_type="audio/mpeg",
                content_length=8,
                duration_ms=100,
            ),
        ]
        pages = [
            models.LectureSlidePage(
                lecture_slide_deck_id=1,
                position=0,
                narration_text="First narration.",
                start_offset_ms=0,
                end_offset_ms=100,
                narration=models.LectureSlideNarration(
                    stored_object=stored_objects[0],
                    status=schemas.LectureSlideNarrationStatus.READY,
                ),
            ),
            models.LectureSlidePage(
                lecture_slide_deck_id=1,
                position=1,
                narration_text="Second narration.",
                start_offset_ms=100,
                end_offset_ms=200,
                narration=models.LectureSlideNarration(
                    stored_object=stored_objects[1],
                    status=schemas.LectureSlideNarrationStatus.READY,
                ),
            ),
        ]
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.COMPOSITE_ARTIFACTS,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([*stored_objects, *pages, run])
        await session.commit()
        run_id = run.id

    class FakeVideoStore:
        async def put(self, _key, _body, _content_type):
            return None

    stored_content_types: list[str] = []

    async def fake_store_audio(store_key, content_type, audio):
        stored_content_types.append(content_type)
        return store_key, len(audio)

    def fail_audio_duration(*_args):
        pytest.fail("composite artifact duration should use page narration durations")

    monkeypatch.setattr(config, "video_store", SimpleNamespace(store=FakeVideoStore()))
    monkeypatch.setattr(
        lecture_slide_processing,
        "_combine_audio_objects",
        lambda _stored_objects: _async_value(b"combined-webm"),
    )
    monkeypatch.setattr(lecture_slide_processing, "_store_audio", fake_store_audio)
    monkeypatch.setattr(
        lecture_slide_processing, "audio_duration_ms", fail_audio_duration
    )

    await lecture_slide_processing._persist_composite_artifacts(
        run_id,
        "lease",
        1,
        [
            schemas.LectureVideoManifestWordV3(
                id="w1", word="hello", start_offset_ms=0, end_offset_ms=100
            )
        ],
    )

    assert stored_content_types == ["audio/webm"]
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        assert deck.continuous_narration_stored_object is not None
        assert deck.continuous_narration_stored_object.content_type == "audio/webm"
        assert deck.continuous_narration_stored_object.duration_ms == 200


async def test_synthesize_knowledge_check_audio_deletes_uploaded_audio_when_db_lookup_raises(
    db, monkeypatch
):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        narration = models.LectureSlideNarration(
            status=schemas.LectureSlideNarrationStatus.PENDING,
            tts_text="In-tro narration.",
        )
        question = models.LectureSlideQuestion(
            lecture_slide_deck_id=1,
            position=0,
            slide_position=0,
            slide_offset_ms=0,
            stop_offset_ms=1000,
            question_type=schemas.LectureSlideQuestionType.SINGLE_SELECT,
            question_text="Question?",
            intro_text="Intro narration.",
            intro_narration=narration,
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.MANIFEST_GENERATION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([question, run])
        await session.commit()
        run_id = run.id

    async def fake_get_elevenlabs_api_key(_class_id):
        return "elevenlabs-key"

    requested_texts: list[str] = []

    async def fake_synthesize_speech(_api_key, _voice_id, _text, **_kwargs):
        requested_texts.append(_text)
        return "audio/mpeg", b"audio"

    async def fake_store_audio(store_key, _content_type, _audio):
        return store_key, 5

    async def fake_delete_audio_key(key):
        deleted_keys.append(key)

    async def fake_get_by_id(_cls, _session, _id):
        raise RuntimeError("db lookup failed")

    deleted_keys: list[str] = []
    monkeypatch.setattr(
        lecture_slide_processing, "_get_elevenlabs_api_key", fake_get_elevenlabs_api_key
    )
    monkeypatch.setattr(
        lecture_slide_processing, "synthesize_elevenlabs_speech", fake_synthesize_speech
    )
    monkeypatch.setattr(lecture_slide_processing, "_store_audio", fake_store_audio)
    monkeypatch.setattr(lecture_slide_processing, "audio_duration_ms", lambda *_: 100)
    monkeypatch.setattr(
        lecture_slide_processing, "_delete_audio_key_quietly", fake_delete_audio_key
    )
    monkeypatch.setattr(
        models.LectureSlideProcessingRun,
        "get_by_id",
        classmethod(fake_get_by_id),
    )

    with pytest.raises(RuntimeError, match="db lookup failed"):
        await lecture_slide_processing._synthesize_knowledge_check_audio(
            run_id, "lease", 1
        )

    assert deleted_keys
    assert requested_texts == ["In-tro narration."]


async def test_persist_composite_artifacts_deletes_uploads_when_db_lookup_raises(
    db, monkeypatch
):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        deck.total_duration_ms = 100
        stored_object = models.LectureSlideNarrationStoredObject(
            key="slides/page-1.ogg",
            content_type="audio/ogg",
            content_length=8,
            duration_ms=100,
        )
        page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            narration_text="Narration.",
            start_offset_ms=0,
            end_offset_ms=100,
            narration=models.LectureSlideNarration(
                stored_object=stored_object,
                status=schemas.LectureSlideNarrationStatus.READY,
            ),
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.COMPOSITE_ARTIFACTS,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([stored_object, page, run])
        await session.commit()
        run_id = run.id

    class FakeVideoStore:
        async def put(self, key, _body, _content_type):
            caption_keys.append(key)

        async def delete(self, key):
            deleted_caption_keys.append(key)

    async def fake_store_audio(store_key, _content_type, _audio):
        audio_keys.append(store_key)
        return store_key, 12

    async def fake_delete_audio_key(key):
        deleted_audio_keys.append(key)

    async def fake_get_by_id(_cls, _session, _id):
        raise RuntimeError("db lookup failed")

    audio_keys: list[str] = []
    caption_keys: list[str] = []
    deleted_audio_keys: list[str] = []
    deleted_caption_keys: list[str] = []
    monkeypatch.setattr(config, "video_store", SimpleNamespace(store=FakeVideoStore()))
    monkeypatch.setattr(
        lecture_slide_processing,
        "_combine_audio_objects",
        lambda _stored_objects: _async_value(b"combined-webm"),
    )
    monkeypatch.setattr(lecture_slide_processing, "_store_audio", fake_store_audio)
    monkeypatch.setattr(
        lecture_slide_processing, "_delete_audio_key_quietly", fake_delete_audio_key
    )
    monkeypatch.setattr(
        models.LectureSlideProcessingRun,
        "get_by_id",
        classmethod(fake_get_by_id),
    )

    with pytest.raises(RuntimeError, match="db lookup failed"):
        await lecture_slide_processing._persist_composite_artifacts(
            run_id,
            "lease",
            1,
            [
                schemas.LectureVideoManifestWordV3(
                    id="w1", word="hello", start_offset_ms=0, end_offset_ms=100
                )
            ],
        )

    assert deleted_audio_keys == audio_keys
    assert deleted_caption_keys == caption_keys


async def test_claim_next_any_processing_run_returns_video_assignment_for_older_video_run(
    db,
):
    async with db.async_session() as session:
        class_ = models.Class(id=1, name="Class", api_key="sk-test")
        video_object = models.LectureVideoStoredObject(
            key="video.mp4",
            original_filename="video.mp4",
            content_type="video/mp4",
            content_length=100,
        )
        session.add_all([class_, video_object])
        await session.flush()
        video = await models.LectureVideo.create(
            session,
            class_id=1,
            stored_object_id=video_object.id,
            user_id=None,
            status=schemas.LectureVideoStatus.PROCESSING,
        )
        deck = _deck(deck_id=1)
        session.add(deck)
        await session.flush()
        video_run = await models.LectureVideoProcessingRun.create(
            session,
            lecture_video_id=video.id,
            lecture_video_id_snapshot=video.id,
            class_id=1,
            assistant_id_at_start=None,
            stage=schemas.LectureVideoProcessingStage.MANIFEST_GENERATION,
            attempt_number=1,
            status=schemas.LectureVideoProcessingRunStatus.QUEUED,
        )
        slide_run = await models.LectureSlideProcessingRun.create(
            session,
            lecture_slide_deck_id=deck.id,
            lecture_slide_deck_id_snapshot=deck.id,
            class_id=1,
            assistant_id_at_start=None,
            stage=schemas.LectureSlideProcessingStage.SLIDE_ASSET_EXTRACTION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.QUEUED,
        )
        video_run.created = utcnow() - timedelta(minutes=2)
        slide_run.created = utcnow() - timedelta(minutes=1)
        await session.commit()

    claimed = await lecture_slide_processing.claim_next_any_processing_run(
        leased_by="worker"
    )

    assert claimed is not None
    assert claimed.kind == "video"
    assert claimed.run_id == video_run.id


async def test_claim_next_any_processing_run_includes_translation_jobs(db):
    async with db.async_session() as session:
        class_ = models.Class(id=1, name="Class", api_key="sk-test")
        deck = _deck(deck_id=1, status=schemas.LectureSlideDeckStatus.READY)
        translation = models.LectureSlideTranslation(
            lecture_slide_deck=deck,
            language_code="fr",
            language_name="French",
            openai_model="gpt-4.1-mini",
            status=schemas.LectureSlideTranslationStatus.QUEUED,
            stage=schemas.LectureSlideTranslationStage.TRANSLATION_TEXT,
        )
        session.add_all([class_, deck, translation])
        await session.flush()
        translation_run = models.LectureSlideTranslationRun(
            translation=translation,
            translation_id_snapshot=translation.id,
            stage=schemas.LectureSlideTranslationStage.TRANSLATION_TEXT,
            attempt_number=1,
            status=schemas.LectureSlideTranslationRunStatus.QUEUED,
            created=utcnow() - timedelta(minutes=2),
        )
        session.add(translation_run)
        slide_run = await models.LectureSlideProcessingRun.create(
            session,
            lecture_slide_deck_id=deck.id,
            lecture_slide_deck_id_snapshot=deck.id,
            class_id=1,
            assistant_id_at_start=None,
            stage=schemas.LectureSlideProcessingStage.SLIDE_ASSET_EXTRACTION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.QUEUED,
        )
        slide_run.created = utcnow() - timedelta(minutes=1)
        await session.commit()
        translation_run_id = translation_run.id

    claimed = await lecture_slide_processing.claim_next_any_processing_run(
        leased_by="worker"
    )

    assert claimed is not None
    assert claimed.kind == "translation"
    assert claimed.run_id == translation_run_id


# ---------------------------------------------------------------------------
# Lecture-slide audio/text sync fix: routing, deferred question timing,
# deterministic re-timer, and fingerprint-gated composite artifacts.
# ---------------------------------------------------------------------------


async def test_queue_audio_run_carries_force_manifest_generation(db):
    # When a narration edit coincides with a question (re)generation, the audio run
    # must carry force_manifest_generation so it regenerates the manifest after
    # re-synthesizing narration audio (rather than dropping audio in a manifest run).
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        deck.status = schemas.LectureSlideDeckStatus.READY
        run = await lecture_slide_processing.queue_audio_processing_run(
            session, deck, force_manifest_generation=True
        )
        await session.commit()

        assert run is not None
        assert run.stage == schemas.LectureSlideProcessingStage.NARRATION_AUDIO
        assert run.force_manifest_generation is True


async def test_retime_questions_from_page_offsets(db):
    # The deterministic re-timer fills question/option offsets from current page
    # offsets (no LLM); questions on untimed slides keep NULL offsets.
    await _create_class_and_deck(db, slide_count=2)
    async with db.async_session() as session:
        timed_page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            start_offset_ms=1000,
            end_offset_ms=1500,
        )
        untimed_page = models.LectureSlidePage(lecture_slide_deck_id=1, position=1)
        timed_question = models.LectureSlideQuestion(
            lecture_slide_deck_id=1,
            position=0,
            slide_position=0,
            slide_offset_ms=None,
            stop_offset_ms=None,
            question_type=schemas.LectureSlideQuestionType.SINGLE_SELECT,
            question_text="Timed?",
            intro_text="",
            options=[
                models.LectureSlideQuestionOption(
                    position=0,
                    option_text="A",
                    post_answer_text="",
                    continue_offset_ms=None,
                )
            ],
        )
        untimed_question = models.LectureSlideQuestion(
            lecture_slide_deck_id=1,
            position=1,
            slide_position=1,
            slide_offset_ms=42,
            stop_offset_ms=99,
            question_type=schemas.LectureSlideQuestionType.SINGLE_SELECT,
            question_text="Untimed?",
            intro_text="",
            options=[
                models.LectureSlideQuestionOption(
                    position=0,
                    option_text="B",
                    post_answer_text="",
                    continue_offset_ms=7,
                )
            ],
        )
        session.add_all([timed_page, untimed_page, timed_question, untimed_question])
        await session.commit()

    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        await models.LectureSlideQuestion.retime_for_deck(session, deck)
        await session.commit()

    async with db.async_session() as session:
        questions = {
            question.slide_position: question
            for question in (
                await session.scalars(
                    select(models.LectureSlideQuestion).options(
                        selectinload(models.LectureSlideQuestion.options)
                    )
                )
            ).all()
        }
        # Timed slide -> derived from page offsets.
        assert questions[0].slide_offset_ms == 500  # 1500 - 1000
        assert questions[0].stop_offset_ms == 1500
        assert questions[0].options[0].continue_offset_ms == 1500
        assert questions[0].options[0].continue_slide_offset_ms == 500
        # Untimed slide -> reset to NULL (withheld until timed).
        assert questions[1].slide_offset_ms is None
        assert questions[1].stop_offset_ms is None
        assert questions[1].options[0].continue_offset_ms is None


async def test_continuous_narration_fingerprint_tracks_clip_changes():
    def _deck_with_clip(duration_ms: int) -> models.LectureSlideDeck:
        deck = _deck()
        deck.pages = [
            models.LectureSlidePage(
                lecture_slide_deck_id=1,
                position=0,
                narration_text="Narration.",
                narration=models.LectureSlideNarration(
                    status=schemas.LectureSlideNarrationStatus.READY,
                    stored_object=models.LectureSlideNarrationStoredObject(
                        key="a.ogg",
                        content_type="audio/ogg",
                        content_length=8,
                        duration_ms=duration_ms,
                    ),
                ),
            ),
            # A page without narration audio is ignored by the fingerprint.
            models.LectureSlidePage(lecture_slide_deck_id=1, position=1),
        ]
        return deck

    base = _deck_with_clip(100).compute_continuous_narration_fingerprint()
    same = _deck_with_clip(100).compute_continuous_narration_fingerprint()
    changed = _deck_with_clip(250).compute_continuous_narration_fingerprint()
    assert base == same
    assert base != changed


async def test_persist_composite_artifacts_skips_when_fingerprint_unchanged(
    db, monkeypatch
):
    # A question-only edit leaves the narration clips unchanged, so the continuous
    # track must NOT be re-stitched (no re-upload, no URL churn).
    await _create_class_and_deck(db, slide_count=1)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        deck.total_duration_ms = 100
        stored_object = models.LectureSlideNarrationStoredObject(
            key="slides/page-1.ogg",
            content_type="audio/ogg",
            content_length=8,
            duration_ms=100,
        )
        existing_continuous = models.LectureSlideNarrationStoredObject(
            key="continuous-existing.webm",
            content_type="audio/webm",
            content_length=8,
            duration_ms=100,
        )
        existing_caption = models.LectureSlideCaptionStoredObject(
            key="captions-existing.vtt",
            content_type="text/vtt",
            content_length=8,
        )
        page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            narration_text="Narration.",
            start_offset_ms=0,
            end_offset_ms=100,
            narration=models.LectureSlideNarration(
                stored_object=stored_object,
                status=schemas.LectureSlideNarrationStatus.READY,
            ),
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.COMPOSITE_ARTIFACTS,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all(
            [stored_object, existing_continuous, existing_caption, page, run]
        )
        await session.flush()
        deck.continuous_narration_stored_object_id = existing_continuous.id
        deck.caption_stored_object_id = existing_caption.id
        await session.commit()
        run_id = run.id

    # Prime the stored fingerprint to match the current clips.
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        deck.continuous_narration_fingerprint = (
            deck.compute_continuous_narration_fingerprint()
        )
        session.add(deck)
        await session.commit()

    def fail_combine(*_args, **_kwargs):
        pytest.fail("continuous track should not be re-stitched when unchanged")

    def fail_store(*_args, **_kwargs):
        pytest.fail("continuous track should not be re-uploaded when unchanged")

    monkeypatch.setattr(
        lecture_slide_processing, "_combine_audio_objects", fail_combine
    )
    monkeypatch.setattr(lecture_slide_processing, "_store_audio", fail_store)

    await lecture_slide_processing._persist_composite_artifacts(run_id, "lease", 1, [])

    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        # Pointer unchanged -> no churn.
        assert deck.continuous_narration_stored_object_id is not None


async def test_process_audio_run_rereads_force_manifest_generation(db, monkeypatch):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        deck.status = schemas.LectureSlideDeckStatus.PROCESSING
        deck.context_version = 5
        deck.transcript_data = {
            "words": [
                {
                    "id": "w1",
                    "word": "hello",
                    "start_offset_ms": 0,
                    "end_offset_ms": 100,
                }
            ]
        }
        page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            start_offset_ms=0,
            end_offset_ms=100,
            narration_text="Narration.",
        )
        question = models.LectureSlideQuestion(
            lecture_slide_deck_id=1,
            position=0,
            slide_position=0,
            slide_offset_ms=0,
            stop_offset_ms=100,
            question_type=schemas.LectureSlideQuestionType.SINGLE_SELECT,
            question_text="Question?",
            intro_text="",
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_AUDIO,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
            force_manifest_generation=False,
        )
        session.add_all([page, question, run])
        await session.commit()
        run_id = run.id

    async def fake_persist_slide_audio_timings(*_args):
        async with db.async_session() as session:
            run = await session.get(models.LectureSlideProcessingRun, run_id)
            assert run is not None
            run.force_manifest_generation = True
            session.add(run)
            await session.commit()
        return [
            schemas.LectureVideoManifestWordV3(
                id="w1", word="hello", start_offset_ms=0, end_offset_ms=100
            )
        ]

    manifest_generated = False

    async def fake_generate_slide_manifest(*_args):
        nonlocal manifest_generated
        manifest_generated = True
        return lecture_slide_processing.GeneratedSlideManifest(questions=[])

    async def fake_persist_slide_manifest(*_args):
        return None

    async def fake_persist_composite_artifacts(*_args):
        assert manifest_generated is True

    monkeypatch.setattr(
        lecture_slide_processing,
        "get_openai_client_by_class_id",
        lambda _session, _class_id: _async_value(SimpleNamespace()),
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_get_responses_model_for_run",
        lambda *_args: _async_value("gpt-test"),
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_download_source_pdf",
        lambda *_args: _async_value("/tmp/slides.pdf"),
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_synthesize_slide_audio",
        lambda *_args: _async_value([SimpleNamespace(page_id=1)]),
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_persist_slide_audio_timings",
        fake_persist_slide_audio_timings,
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_get_or_upload_openai_input_pdf",
        lambda *_args: _async_value("file-test"),
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_generate_slide_manifest",
        fake_generate_slide_manifest,
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_persist_slide_manifest",
        fake_persist_slide_manifest,
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_persist_composite_artifacts",
        fake_persist_composite_artifacts,
    )

    await lecture_slide_processing._process_claimed_slide_run(run_id, "lease")

    assert manifest_generated is True


async def test_process_audio_run_without_manifest_downloads_pdf_before_generation(
    db, monkeypatch
):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        deck.status = schemas.LectureSlideDeckStatus.PROCESSING
        page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            narration_text="Narration.",
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_AUDIO,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
            force_manifest_generation=False,
        )
        session.add_all([page, run])
        await session.commit()
        run_id = run.id

    downloaded_pdf = False
    manifest_generated = False

    async def fake_download_source_pdf(*_args):
        nonlocal downloaded_pdf
        downloaded_pdf = True
        return "/tmp/slides.pdf"

    async def fake_generate_slide_manifest(*_args):
        nonlocal manifest_generated
        manifest_generated = True
        return lecture_slide_processing.GeneratedSlideManifest(questions=[])

    monkeypatch.setattr(
        lecture_slide_processing,
        "get_openai_client_by_class_id",
        lambda _session, _class_id: _async_value(SimpleNamespace()),
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_get_responses_model_for_run",
        lambda *_args: _async_value("gpt-test"),
    )
    monkeypatch.setattr(
        lecture_slide_processing, "_download_source_pdf", fake_download_source_pdf
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_synthesize_slide_audio",
        lambda *_args: _async_value([SimpleNamespace(page_id=1)]),
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_persist_slide_audio_timings",
        lambda *_args: _async_value(
            [
                schemas.LectureVideoManifestWordV3(
                    id="w1",
                    word="hello",
                    start_offset_ms=0,
                    end_offset_ms=100,
                )
            ]
        ),
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_get_or_upload_openai_input_pdf",
        lambda *_args: _async_value("file-test"),
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_generate_slide_manifest",
        fake_generate_slide_manifest,
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_persist_slide_manifest",
        lambda *_args: _async_value(None),
    )
    monkeypatch.setattr(
        lecture_slide_processing,
        "_persist_composite_artifacts",
        lambda *_args: _async_value(None),
    )

    await lecture_slide_processing._process_claimed_slide_run(run_id, "lease")

    assert downloaded_pdf is True
    assert manifest_generated is True


async def test_queue_manifest_run_escalates_force_on_reused_audio_run(db):
    # A manifest-only request that merges into an in-flight NARRATION_AUDIO run must
    # escalate force_manifest_generation, or the reused run would take the
    # post-transcription COMPOSITE shortcut and skip manifest generation entirely.
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        deck.status = schemas.LectureSlideDeckStatus.PROCESSING
        audio_run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=deck.id,
            lecture_slide_deck_id_snapshot=deck.id,
            class_id=deck.class_id,
            assistant_id_at_start=42,
            stage=schemas.LectureSlideProcessingStage.NARRATION_AUDIO,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            force_manifest_generation=False,
            lease_token="lease",
            leased_by="worker",
            lease_expires_at=utcnow() + timedelta(minutes=5),
        )
        session.add(audio_run)
        await session.flush()
        audio_run_id = audio_run.id

        reused = (
            await lecture_slide_processing.queue_manifest_generation_processing_run(
                session, deck, requested_by_assistant_id=42
            )
        )
        await session.commit()

        # Reused (manifest stage does not precede audio, so no rewind) and escalated.
        assert reused is not None
        assert reused.id == audio_run_id
        assert reused.stage == schemas.LectureSlideProcessingStage.NARRATION_AUDIO
        assert reused.force_manifest_generation is True


async def test_persist_composite_artifacts_discards_uploads_when_fingerprint_changes(
    db, monkeypatch
):
    await _create_class_and_deck(db, slide_count=1)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        deck.total_duration_ms = 100
        stored_object = models.LectureSlideNarrationStoredObject(
            key="slides/page-1.ogg",
            content_type="audio/ogg",
            content_length=8,
            duration_ms=100,
        )
        page = models.LectureSlidePage(
            lecture_slide_deck_id=1,
            position=0,
            narration_text="Narration.",
            start_offset_ms=0,
            end_offset_ms=100,
            narration=models.LectureSlideNarration(
                stored_object=stored_object,
                status=schemas.LectureSlideNarrationStatus.READY,
            ),
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.COMPOSITE_ARTIFACTS,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([stored_object, page, run])
        await session.commit()
        run_id = run.id
        stored_object_id = stored_object.id

    class FakeVideoStore:
        async def put(self, key, _body, _content_type):
            caption_keys.append(key)

        async def delete(self, key):
            deleted_caption_keys.append(key)

    audio_keys: list[str] = []
    caption_keys: list[str] = []
    deleted_audio_keys: list[str] = []
    deleted_caption_keys: list[str] = []

    async def fake_store_audio(store_key, _content_type, _audio):
        audio_keys.append(store_key)
        async with db.async_session() as session:
            stored_object = await session.get(
                models.LectureSlideNarrationStoredObject, stored_object_id
            )
            assert stored_object is not None
            stored_object.duration_ms = 250
            session.add(stored_object)
            await session.commit()
        return store_key, 12

    async def fake_delete_audio_key(key):
        deleted_audio_keys.append(key)

    monkeypatch.setattr(config, "video_store", SimpleNamespace(store=FakeVideoStore()))
    monkeypatch.setattr(
        lecture_slide_processing,
        "_combine_audio_objects",
        lambda _stored_objects: _async_value(b"combined-webm"),
    )
    monkeypatch.setattr(lecture_slide_processing, "_store_audio", fake_store_audio)
    monkeypatch.setattr(
        lecture_slide_processing, "_delete_audio_key_quietly", fake_delete_audio_key
    )

    await lecture_slide_processing._persist_composite_artifacts(
        run_id,
        "lease",
        1,
        [
            schemas.LectureVideoManifestWordV3(
                id="w1", word="hello", start_offset_ms=0, end_offset_ms=100
            )
        ],
    )

    assert deleted_audio_keys == audio_keys
    assert deleted_caption_keys == caption_keys
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        assert deck is not None
        assert deck.continuous_narration_stored_object_id is None
        assert deck.caption_stored_object_id is None
        assert deck.continuous_narration_fingerprint is None


async def test_persist_slide_manifest_defers_untimed_manual_question_rows(db):
    # Regression: a manually-authored question on an UNTIMED slide must be preserved
    # with deferred (NULL) offsets across a manifest run, not dropped and then deleted
    # by the draft applier.
    await _create_class_and_deck(db)
    manual_question = {
        "slide_position": 0,
        "question_text": "Instructor question?",
        "intro_text": "",
        "options": [
            {"option_text": "Correct", "post_answer_text": "", "correct": True},
            {"option_text": "Incorrect", "post_answer_text": "", "correct": False},
        ],
    }
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        deck.context_data = {
            schemas.LECTURE_SLIDE_MANUAL_QUESTIONS_CONTEXT_KEY: [manual_question]
        }
        # Untimed slide: the page row exists but has no offsets.
        untimed_page = models.LectureSlidePage(lecture_slide_deck_id=1, position=0)
        question = models.LectureSlideQuestion(
            lecture_slide_deck_id=1,
            position=0,
            slide_position=0,
            slide_offset_ms=None,
            stop_offset_ms=None,
            question_type=schemas.LectureSlideQuestionType.SINGLE_SELECT,
            question_text="Instructor question?",
            intro_text="",
            options=[
                models.LectureSlideQuestionOption(
                    position=0,
                    option_text="Correct",
                    post_answer_text="",
                    continue_offset_ms=None,
                ),
                models.LectureSlideQuestionOption(
                    position=1,
                    option_text="Incorrect",
                    post_answer_text="",
                    continue_offset_ms=None,
                ),
            ],
        )
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.MANIFEST_GENERATION,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([deck, untimed_page, question, run])
        await session.flush()
        await session.execute(
            models.lecture_slide_question_single_select_correct_option_association.insert().values(
                question_id=question.id,
                option_id=question.options[0].id,
            )
        )
        question_id = question.id
        run_id = run.id
        await session.commit()

    await lecture_slide_processing._persist_slide_manifest(
        run_id,
        "lease",
        1,
        lecture_slide_processing.GeneratedSlideManifest(questions=[]),
        [],
    )

    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        assert deck is not None
        # The deferred question survived rather than being deleted...
        assert len(deck.questions) == 1
        assert deck.questions[0].id == question_id
        # ...and remains untimed (NULL offsets) for the re-timer to fill.
        assert deck.questions[0].slide_offset_ms is None
        assert deck.questions[0].stop_offset_ms is None


async def test_translation_prepares_feedback_and_reuses_audio(db, monkeypatch):
    async with db.async_session() as session:
        class_ = models.Class(id=1, name="Slide Class", api_key="sk-test")
        deck = _deck(status=schemas.LectureSlideDeckStatus.READY)
        deck.class_ = class_
        question = models.LectureSlideQuestion(
            lecture_slide_deck=deck,
            position=0,
            slide_position=0,
            question_type=schemas.LectureSlideQuestionType.SINGLE_SELECT,
            question_text="Original question",
            intro_text="Choose an answer.",
            intro_narration=models.LectureSlideNarration(
                status=schemas.LectureSlideNarrationStatus.READY
            ),
        )
        option = models.LectureSlideQuestionOption(
            question=question,
            position=0,
            option_text="Original choice",
            post_answer_text="Correct, well done.",
            post_narration=models.LectureSlideNarration(
                status=schemas.LectureSlideNarrationStatus.READY
            ),
        )
        translation = models.LectureSlideTranslation(
            lecture_slide_deck=deck,
            language_code="es",
            language_name="Spanish",
            openai_model="gpt-4.1-mini",
            status=schemas.LectureSlideTranslationStatus.PROCESSING,
        )
        run = models.LectureSlideTranslationRun(
            translation=translation,
            translation_id_snapshot=0,
            attempt_number=1,
            stage=schemas.LectureSlideTranslationStage.NARRATION_AUDIO,
            status=schemas.LectureSlideTranslationRunStatus.RUNNING,
            lease_token="token",
            total_parts=1,
        )
        session.add_all([class_, deck, question, option, translation, run])
        await session.flush()
        run.translation_id_snapshot = translation.id
        await session.commit()
        translation_id, run_id, question_id, option_id = (
            translation.id,
            run.id,
            question.id,
            option.id,
        )

    parse_calls, speech_calls = [], []

    async def parse(_client, **kwargs):
        message = kwargs["input_messages"][0]["content"][0]["text"]
        items = json.loads(message[message.index("[{") :])
        parse_calls.append(items)
        assert {item["narration_text"] for item in items} in [
            {"Choose an answer.", "Correct, well done."},
            {"Original question", "Original choice"},
        ]
        return kwargs["response_model"].model_validate(
            {
                "slides": [
                    {
                        "slide_position": item["slide_position"],
                        "narration_text": f"Español {item['narration_text']}",
                    }
                    for item in items
                ]
            }
        )

    async def heartbeat(_run_id, _token, awaitable):
        return await awaitable

    async def client(*args):
        return object()

    async def api_key(*args):
        return "key"

    async def synthesize(_key, _voice, text, **kwargs):
        assert kwargs["language_code"] == "es"
        speech_calls.append(text)
        return SimpleNamespace(audio=b"audio", content_type="audio/webm")

    async def store(key, content_type, audio):
        return key, len(audio)

    monkeypatch.setattr(lecture_slide_processing, "_parse_responses_output", parse)
    monkeypatch.setattr(
        lecture_slide_processing, "_await_with_translation_lease_heartbeat", heartbeat
    )
    monkeypatch.setattr(
        lecture_slide_processing, "get_openai_client_by_class_id", client
    )
    monkeypatch.setattr(lecture_slide_processing, "_get_elevenlabs_api_key", api_key)
    monkeypatch.setattr(
        lecture_slide_processing,
        "synthesize_elevenlabs_speech_with_timings",
        synthesize,
    )
    monkeypatch.setattr(lecture_slide_processing, "_store_audio", store)
    monkeypatch.setattr(
        lecture_slide_processing, "audio_duration_ms", lambda *args: 100
    )

    for _ in range(2):
        assert await lecture_slide_processing._prepare_translation_questions(
            run_id, "token", translation_id
        )
        assert await lecture_slide_processing._prepare_translation_feedback(
            run_id, "token", translation_id
        )
    assert len(parse_calls) == 2
    assert speech_calls == ["Español Choose an answer.", "Español Correct, well done."]
    async with db.async_session() as session:
        translation = await session.get(models.LectureSlideTranslation, translation_id)
        assert translation.question_texts == {
            f"question:{question_id}": "Español Original question",
            f"option:{option_id}": "Español Original choice",
        }
        assert not await lecture_slide_processing.translation_needs_feedback(
            session, translation
        )
        question = await session.get(models.LectureSlideQuestion, question_id)
        option = await session.get(models.LectureSlideQuestionOption, option_id)
        assert question.question_text == "Original question"
        assert option.option_text == "Original choice"
        assert option.post_answer_text == "Correct, well done."
        rows = list(
            await session.scalars(select(models.LectureSlideTranslationNarration))
        )
        assert len(rows) == 2
        assert all(row.stored_object_id is not None for row in rows)


@pytest.mark.parametrize("has_feedback", [False, True])
async def test_ready_legacy_translation_is_queued_once_for_upgrade(db, has_feedback):
    async with db.async_session() as session:
        deck = _deck(status=schemas.LectureSlideDeckStatus.READY)
        translation = models.LectureSlideTranslation(
            lecture_slide_deck=deck,
            language_code="es",
            language_name="Spanish",
            openai_model="gpt-4.1-mini",
            status=schemas.LectureSlideTranslationStatus.READY,
        )
        if has_feedback:
            session.add(
                models.LectureSlideQuestion(
                    lecture_slide_deck=deck,
                    position=0,
                    slide_position=0,
                    question_type=schemas.LectureSlideQuestionType.SINGLE_SELECT,
                    question_text="Original question",
                    intro_text="Choose one.",
                    intro_narration=models.LectureSlideNarration(
                        status=schemas.LectureSlideNarrationStatus.READY
                    ),
                )
            )
        translation.runs = []
        translation.pages = []
        deck.pages = []
        session.add_all([deck, translation])
        await session.flush()
        status = lecture_slide_processing.lecture_slide_translation_status_response(
            translation,
            language_code="es",
            needs_reprocessing=await lecture_slide_processing.translation_needs_feedback(
                session, translation
            ),
        )
        assert status.status == ("not_started" if has_feedback else "ready")
        for _ in range(2):
            await lecture_slide_processing.queue_lecture_slide_translation(
                session,
                deck,
                language_code="es",
                language_name="Spanish",
                openai_model="gpt-4.1-mini",
            )
        runs = list(await session.scalars(select(models.LectureSlideTranslationRun)))
        assert len(runs) == (1 if has_feedback else 0)
        assert translation.status == (
            schemas.LectureSlideTranslationStatus.QUEUED
            if has_feedback
            else schemas.LectureSlideTranslationStatus.READY
        )


@pytest.mark.parametrize("prepared", [False, True])
async def test_question_translation_backfill_skips_complete_and_queues_once(
    db, prepared
):
    async with db.async_session() as session:
        deck = _deck(status=schemas.LectureSlideDeckStatus.READY)
        question = models.LectureSlideQuestion(
            lecture_slide_deck=deck,
            position=0,
            slide_position=0,
            question_type=schemas.LectureSlideQuestionType.OPEN_ENDED,
            question_text="Explain your answer.",
            intro_text="",
        )
        translation = models.LectureSlideTranslation(
            lecture_slide_deck=deck,
            language_code="es",
            language_name="Spanish",
            openai_model="gpt-4.1-mini",
            status=schemas.LectureSlideTranslationStatus.READY,
        )
        deck.pages = []
        session.add_all([deck, question, translation])
        await session.flush()
        if prepared:
            translation.question_texts = {
                f"question:{question.id}": "Explica tu respuesta."
            }
        await session.commit()
        # A scoped invocation must not queue unrelated decks.
        assert (
            await lecture_slide_processing.queue_question_translation_backfill(
                session, deck_id=deck.id + 1
            )
            == 0
        )
        assert await lecture_slide_processing.queue_question_translation_backfill(
            session, deck_id=deck.id
        ) == (0 if prepared else 1)
        assert (
            await lecture_slide_processing.queue_question_translation_backfill(session)
            == 0
        )
        runs = list(await session.scalars(select(models.LectureSlideTranslationRun)))
        assert len(runs) == (0 if prepared else 1)
        assert question.question_text == "Explain your answer."


async def test_tts_job_runs_four_requests_and_preserves_input_order():
    active = 0
    peak = 0
    started = asyncio.Event()
    release = asyncio.Event()

    async def synthesize(item):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active == 4:
            started.set()
        await release.wait()
        await asyncio.sleep((8 - item) * 0.001)
        active -= 1
        return item

    job = asyncio.create_task(
        lecture_slide_processing._map_tts_job(list(range(8)), synthesize)
    )
    await asyncio.wait_for(started.wait(), timeout=1)
    assert active == 4
    release.set()
    assert await job == list(range(8))
    assert peak == 4


async def test_tts_job_drains_other_requests_on_failure():
    all_started = asyncio.Event()
    active = 0

    async def synthesize(item):
        nonlocal active
        active += 1
        if active == 4:
            all_started.set()
        try:
            await all_started.wait()
            if item == 0:
                raise RuntimeError("synthesis failed")
            await asyncio.Event().wait()
        finally:
            active -= 1

    with pytest.raises(RuntimeError, match="synthesis failed"):
        await lecture_slide_processing._map_tts_job(list(range(4)), synthesize)
    assert active == 0


async def test_tts_job_drains_provider_tasks_on_cancellation(monkeypatch):
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def provider():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async def synthesize(_):
        return await lecture_slide_processing._await_with_run_lease_heartbeat(
            1, "lease", provider()
        )

    job = asyncio.create_task(lecture_slide_processing._map_tts_job([1], synthesize))
    await started.wait()
    job.cancel()
    results = await asyncio.gather(job, return_exceptions=True)
    assert isinstance(results[0], asyncio.CancelledError)
    assert stopped.is_set()


@pytest.mark.parametrize("fast_mode", [False, True])
async def test_narration_fast_mode_request_tier(fast_mode):
    captured = {}

    class Responses:
        async def parse(self, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                output_parsed=lecture_slide_processing.GeneratedSlideNarrationSet(
                    slides=[
                        lecture_slide_processing.GeneratedSlideNarration(
                            slide_position=0, narration_text="Narration."
                        )
                    ]
                )
            )

    await lecture_slide_processing._parse_responses_output(
        SimpleNamespace(responses=Responses()),
        model="gpt-5.6-sol",
        instructions="Narrate",
        input_messages=[],
        response_model=lecture_slide_processing.GeneratedSlideNarrationSet,
        fast_mode=fast_mode,
    )
    assert captured["service_tier"] == ("priority" if fast_mode else openai.omit)


async def test_slide_audio_job_synthesizes_four_pages_at_once(db, monkeypatch):
    await _create_class_and_deck(db, slide_count=8)
    async with db.async_session() as session:
        pages = [
            models.LectureSlidePage(
                lecture_slide_deck_id=1, position=index, narration_text=str(index)
            )
            for index in range(8)
        ]
        run = models.LectureSlideProcessingRun(
            lecture_slide_deck_id=1,
            lecture_slide_deck_id_snapshot=1,
            class_id=1,
            stage=schemas.LectureSlideProcessingStage.NARRATION_AUDIO,
            attempt_number=1,
            status=schemas.LectureSlideProcessingRunStatus.RUNNING,
            lease_token="lease",
        )
        session.add_all([*pages, run])
        await session.commit()
        run_id = run.id

    active = 0
    peak = 0
    first_four = asyncio.Event()
    release = asyncio.Event()

    async def key(_):
        return "test-key"

    async def synthesize(_key, _voice, text, **kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        if active == 4:
            first_four.set()
        try:
            await release.wait()
            await asyncio.sleep((8 - int(text)) * 0.001)
            return SimpleNamespace(audio=text.encode(), words=())
        finally:
            active -= 1

    async def store(key, content_type, audio):
        return key, len(audio)

    monkeypatch.setattr(lecture_slide_processing, "_get_elevenlabs_api_key", key)
    monkeypatch.setattr(
        lecture_slide_processing,
        "synthesize_elevenlabs_speech_with_timings",
        synthesize,
    )
    monkeypatch.setattr(lecture_slide_processing, "_store_audio", store)
    monkeypatch.setattr(lecture_slide_processing, "audio_duration_ms", lambda *_: 100)
    task = asyncio.create_task(
        lecture_slide_processing._synthesize_slide_audio(run_id, "lease", 1)
    )
    try:
        await asyncio.wait_for(first_four.wait(), timeout=2)
        assert active == 4
    finally:
        release.set()
    artifacts = await task
    assert artifacts is not None
    assert [artifact.page_position for artifact in artifacts] == list(range(8))
    assert [artifact.audio for artifact in artifacts] == [
        str(i).encode() for i in range(8)
    ]
    assert peak == 4
    async with db.async_session() as session:
        persisted = list(await session.scalars(select(models.LectureSlidePage)))
        assert all(page.narration_id is not None for page in persisted)


@pytest.mark.parametrize("content_kind", ["image", "gif", "video"])
async def test_inserted_visual_narration_preserves_existing_edits(
    db, monkeypatch, content_kind
):
    await _create_class_and_deck(db, slide_count=3)
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id(session, 1)
        deck.status = schemas.LectureSlideDeckStatus.READY
        narration = models.LectureSlideNarration(
            tts_text="Manually edited speech.",
            status=schemas.LectureSlideNarrationStatus.READY,
        )
        session.add(narration)
        await session.flush()
        narration_id = narration.id
        session.add_all(
            [
                models.LectureSlidePage(
                    lecture_slide_deck_id=1,
                    position=0,
                    source_page_number=0,
                    title="Keep title",
                    narration_text="Manually edited text.",
                    narration_tts_text="Manually edited speech.",
                    narration_id=narration_id,
                ),
                models.LectureSlidePage(
                    lecture_slide_deck_id=1,
                    position=1,
                    source_page_number=1,
                    narration_text="",  # Deliberate silence must also survive.
                ),
                models.LectureSlidePage(
                    lecture_slide_deck_id=1,
                    position=2,
                    source_page_number=2,
                    title="Next topic",
                    narration_text="Next, we apply this to the water cycle.",
                ),
            ]
        )
        media = await models.LectureSlideMediaStoredObject.create(
            session,
            class_id=1,
            uploader_id=deck.uploader_id,
            key="inserted",
            original_filename=f"inserted.{content_kind}",
            content_type=f"image/{content_kind}",
            content_length=100,
            content_kind=schemas.LectureSlideContentKind(content_kind),
            duration_ms=None,
            width_px=640,
            height_px=480,
        )
        result = await lecture_slide_service.apply_lecture_slide_content_items(
            session,
            deck,
            [
                schemas.LectureSlideContentItemInput(
                    content_kind="slide",
                    source_page_number=0,
                    narration_text="Manually edited [[text=>speech]].",
                ),
                schemas.LectureSlideContentItemInput(
                    content_kind=content_kind,
                    video_muted=content_kind == "video",
                    media_stored_object_id=media.id,
                    user_notes="Explain the inserted visual.",
                ),
                schemas.LectureSlideContentItemInput(
                    content_kind="slide",
                    source_page_number=1,
                    narration_text="",
                ),
                schemas.LectureSlideContentItemInput(
                    content_kind="slide",
                    source_page_number=2,
                    narration_text="Next, we apply this to the water cycle.",
                ),
            ],
            uploader_id=deck.uploader_id,
        )
        assert result.narration_generation_positions == frozenset({1})
        run = await lecture_slide_processing.queue_narration_text_processing_run(
            session,
            deck,
            narration_positions=sorted(result.narration_generation_positions),
        )
        run.status = schemas.LectureSlideProcessingRunStatus.RUNNING
        run.lease_token = "lease"
        await session.commit()
        run_id = run.id

    async def media_inputs(items):
        assert [position for position, _ in items] == [1]
        return []

    monkeypatch.setattr(
        lecture_slide_processing,
        "_lecture_slide_media_input_images",
        media_inputs,
    )

    class Responses:
        async def parse(self, **kwargs):
            assert "Generate narration for exactly 1 slides" in json.dumps(
                kwargs["input"]
            )
            message = kwargs["input"][0]["content"][-1]["text"]
            fixed_narration = json.loads(
                message.split("FIXED EXISTING NARRATION IN SLIDE ORDER:\n", 1)[1]
            )
            assert fixed_narration == [
                {
                    "slide_position": 0,
                    "content_kind": "slide",
                    "title": "Keep title",
                    "narration_text": "Manually edited text.",
                },
                {
                    "slide_position": 2,
                    "content_kind": "slide",
                    "title": None,
                    "narration_text": "",
                },
                {
                    "slide_position": 3,
                    "content_kind": "slide",
                    "title": "Next topic",
                    "narration_text": "Next, we apply this to the water cycle.",
                },
            ]
            assert (
                "Match its terminology, tone, and level of detail"
                in kwargs["instructions"]
            )
            assert (
                "Continue naturally from the preceding narration"
                in kwargs["instructions"]
            )
            assert "lead into the following narration" in kwargs["instructions"]
            assert (
                "Avoid repeating explanations already given" in kwargs["instructions"]
            )
            with pytest.raises(ValueError):
                kwargs["text_format"](
                    slides=[
                        lecture_slide_processing.GeneratedSlideNarration(
                            slide_position=0, narration_text="Overwrite existing."
                        )
                    ]
                )
            return SimpleNamespace(
                output_parsed=kwargs["text_format"](
                    slides=[
                        lecture_slide_processing.GeneratedSlideNarration(
                            slide_position=1,
                            title="Inserted",
                            narration_text="New narration.",
                        )
                    ]
                )
            )

    generated = await lecture_slide_processing._generate_narration_text(
        run_id,
        "lease",
        1,
        "file-pdf",
        "test-model",
        SimpleNamespace(responses=Responses()),
    )
    await lecture_slide_processing._persist_narration_text(
        run_id, "lease", 1, generated
    )
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        first, inserted, silent, following = sorted(
            deck.pages, key=lambda page: page.position
        )
        assert first.narration_text == "Manually edited text."
        assert first.narration_tts_text == "Manually edited speech."
        assert first.narration_id == narration_id
        assert first.title == "Keep title"
        assert inserted.narration_text == "New narration."
        assert silent.narration_text is None
        assert following.narration_text == "Next, we apply this to the water cycle."


async def test_narration_scope_merges_and_explicit_regeneration_covers_all(db):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id(session, 1)
        deck.status = schemas.LectureSlideDeckStatus.READY
        run = await lecture_slide_processing.queue_narration_text_processing_run(
            session, deck, narration_positions=[1]
        )
        reused = await lecture_slide_processing.queue_narration_text_processing_run(
            session, deck, narration_positions=[3]
        )
        assert reused.id == run.id
        assert reused.narration_positions == [1, 3]
        full = await lecture_slide_processing.queue_narration_text_processing_run(
            session, deck
        )
        assert full.id == run.id
        assert full.narration_positions is None
        reused = await lecture_slide_processing.queue_narration_text_processing_run(
            session, deck, narration_positions=[2]
        )
        assert reused.narration_positions is None


@pytest.mark.parametrize("content_kind", ["image", "gif"])
@pytest.mark.parametrize("include_unscripted", [False, True])
@pytest.mark.parametrize(
    "script, display, speech_override",
    [
        ("My own narration.", "My own narration.", None),
        (
            "These pipes [[lead=>leed]] away.",
            "These pipes lead away.",
            "These pipes leed away.",
        ),
        (" \n ", None, None),
    ],
)
async def test_inserted_visual_supplied_script_takes_precedence(
    db,
    content_kind,
    include_unscripted,
    script,
    display,
    speech_override,
    monkeypatch,
):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id(session, 1)
        deck.status = schemas.LectureSlideDeckStatus.READY
        items = []
        for position in range(2 if include_unscripted else 1):
            media = await models.LectureSlideMediaStoredObject.create(
                session,
                class_id=1,
                uploader_id=deck.uploader_id,
                key=f"inserted-{position}",
                original_filename=f"inserted-{position}.{content_kind}",
                content_type=f"image/{content_kind}",
                content_length=100,
                content_kind=schemas.LectureSlideContentKind(content_kind),
                duration_ms=None,
                width_px=640,
                height_px=480,
            )
            items.append(
                schemas.LectureSlideContentItemInput(
                    content_kind=content_kind,
                    media_stored_object_id=media.id,
                    narration_text=script if position == 0 else None,
                    user_notes="Keep the supplied script when present.",
                )
            )
        result = await lecture_slide_service.apply_lecture_slide_content_items(
            session,
            deck,
            items,
            uploader_id=deck.uploader_id,
        )
        expected_positions = ([] if display is not None else [0]) + (
            [1] if include_unscripted else []
        )
        assert result.narration_generation_positions == frozenset(expected_positions)
        assert result.requires_narration_generation == bool(expected_positions)
        if expected_positions:
            run = await lecture_slide_processing.queue_narration_text_processing_run(
                session,
                deck,
                narration_positions=expected_positions,
            )
        else:
            assert result.narration_changed
            run = await lecture_slide_processing.queue_audio_processing_run(
                session,
                deck,
            )
            assert run.stage == schemas.LectureSlideProcessingStage.NARRATION_AUDIO
        run.status = schemas.LectureSlideProcessingRunStatus.RUNNING
        run.lease_token = "lease"
        await session.commit()
        run_id = run.id

    if expected_positions:

        async def media_inputs(items):
            assert [position for position, _ in items] == expected_positions
            return []

        monkeypatch.setattr(
            lecture_slide_processing,
            "_lecture_slide_media_input_images",
            media_inputs,
        )

        class Responses:
            async def parse(self, **kwargs):
                message = kwargs["input"][0]["content"][-1]["text"]
                fixed = json.loads(
                    message.split("FIXED EXISTING NARRATION IN SLIDE ORDER:\n", 1)[1]
                )
                assert [item["narration_text"] for item in fixed] == (
                    [display] if display is not None else []
                )
                return SimpleNamespace(
                    output_parsed=kwargs["text_format"](
                        slides=[
                            lecture_slide_processing.GeneratedSlideNarration(
                                slide_position=position,
                                narration_text="Generated narration.",
                            )
                            for position in expected_positions
                        ]
                    )
                )

        generated = await lecture_slide_processing._generate_narration_text(
            run_id,
            "lease",
            1,
            "file-pdf",
            "test-model",
            SimpleNamespace(responses=Responses()),
        )
        await lecture_slide_processing._persist_narration_text(
            run_id,
            "lease",
            1,
            generated,
        )

    async with db.async_session() as session:
        deck = await models.LectureSlideDeck.get_by_id_with_processing_context(
            session, 1
        )
        pages = sorted(deck.pages, key=lambda page: page.position)
        assert pages[0].narration_text == (display or "Generated narration.")
        assert pages[0].narration_tts_text == speech_override
        if include_unscripted:
            assert pages[1].narration_text == "Generated narration."


@pytest.mark.parametrize("requested_positions", [[1], [2], None])
async def test_running_narration_scope_is_immutable(db, requested_positions):
    await _create_class_and_deck(db)
    async with db.async_session() as session:
        deck = await session.get(models.LectureSlideDeck, 1)
        run = await lecture_slide_processing.queue_narration_text_processing_run(
            session,
            deck,
            narration_positions=[1],
            force_manifest_generation=True,
        )
        run.status = schemas.LectureSlideProcessingRunStatus.RUNNING
        run.lease_token = "old-lease"
        await session.commit()
        original_id = run.id
        replacement = (
            await lecture_slide_processing.queue_narration_text_processing_run(
                session,
                deck,
                narration_positions=requested_positions,
            )
        )
        assert run.narration_positions == [1]
        if requested_positions == [1]:
            assert replacement.id == original_id
            assert run.status == schemas.LectureSlideProcessingRunStatus.RUNNING
            assert run.lease_token == "old-lease"
        else:
            assert replacement.id != original_id
            assert run.status == schemas.LectureSlideProcessingRunStatus.CANCELLED
            assert run.lease_token is None
            assert replacement.narration_positions == (
                None if requested_positions is None else [1, 2]
            )
            assert replacement.force_manifest_generation
            assert replacement.status == schemas.LectureSlideProcessingRunStatus.QUEUED
        await session.commit()


@pytest.mark.parametrize(
    "suffix, codec_args",
    [
        (".gif", []),
        (".mp4", ["-c:v", "libx264", "-pix_fmt", "yuv420p"]),
        (".webm", ["-c:v", "libvpx-vp9"]),
    ],
)
async def test_extract_narration_frames_from_real_animated_media(
    tmp_path, suffix, codec_args
):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shutil.which("ffprobe"):
        pytest.skip("ffmpeg and ffprobe are required for frame extraction")
    media_path = tmp_path / f"clip{suffix}"
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=64x48:rate=10",
            "-t",
            "1",
            "-an",
            *codec_args,
            str(media_path),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    # An unknown duration exercises probing, including video container detection.
    frames = lecture_slide_processing._extract_gif_narration_frames(
        media_path.read_bytes(), None
    )
    assert len(frames) >= 2
    timestamps = [timestamp for timestamp, _ in frames]
    assert timestamps == sorted(set(timestamps))
    assert timestamps[0] == 0
    assert all(0 <= timestamp < 1000 for timestamp in timestamps)
    assert all(frame.startswith(b"\x89PNG\r\n\x1a\n") for _, frame in frames)
