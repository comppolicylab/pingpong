import pytest

import pingpong.elevenlabs as elevenlabs
from pingpong import schemas
from pingpong.server import _lecture_slide_languages


def test_published_flash_v2_5_language_list_is_static_and_sorted():
    languages = elevenlabs.ELEVENLABS_FLASH_V2_5_LANGUAGES

    assert len(languages) == 32
    assert [language.name for language in languages] == sorted(
        (language.name for language in languages),
        key=str.casefold,
    )
    assert elevenlabs.ElevenLabsLanguage("en", "English") in languages
    assert elevenlabs.ElevenLabsLanguage("es", "Spanish") in languages


def test_published_v3_language_list_is_static_and_broader_than_flash():
    languages = elevenlabs.ELEVENLABS_V3_LANGUAGES

    assert len(languages) == 74
    assert [language.name for language in languages] == sorted(
        (language.name for language in languages),
        key=str.casefold,
    )
    assert set(elevenlabs.ELEVENLABS_FLASH_V2_5_LANGUAGES) < set(languages)


def test_translation_language_response_follows_narration_model():
    flash = _lecture_slide_languages(
        can_prepare=True,
        model=schemas.ElevenLabsTTSModel.FLASH_V2_5,
    )
    v3 = _lecture_slide_languages(
        can_prepare=True,
        model=schemas.ElevenLabsTTSModel.V3,
    )

    assert len(flash.languages) == 32  # English is the original, not a translation.
    assert len(v3.languages) == 74
    assert "cy" not in {language.code for language in flash.languages}
    assert "cy" in {language.code for language in v3.languages}


@pytest.mark.parametrize(
    ("model", "count", "has_vietnamese", "has_welsh"),
    [
        (schemas.ElevenLabsTTSModel.MULTILINGUAL_V2, 29, False, False),
        (schemas.ElevenLabsTTSModel.FLASH_V2_5, 32, True, False),
        (schemas.ElevenLabsTTSModel.V3, 74, True, True),
        (schemas.ElevenLabsTTSModel.V3_CONVERSATIONAL, 74, True, True),
        (schemas.ElevenLabsTTSModel.V4, 128, True, True),
        (schemas.ElevenLabsTTSModel.V4_TURBO, 128, True, True),
    ],
)
def test_all_model_language_choices(model, count, has_vietnamese, has_welsh):
    response = _lecture_slide_languages(can_prepare=False, model=model)
    codes = {language.code for language in response.languages}
    assert len(codes) == len(response.languages) == count
    assert response.languages[0].code == "original"
    assert response.languages[0].name == "English (original)"
    assert "en" not in codes
    assert ("vi" in codes) == has_vietnamese
    assert ("cy" in codes) == has_welsh
    assert response.can_prepare is False


def test_multilingual_languages_exclude_flash_additions():
    assert set(elevenlabs.ELEVENLABS_MODEL_LANGUAGES) == set(schemas.ElevenLabsTTSModel)
    assert {
        language.code
        for language in set(elevenlabs.ELEVENLABS_FLASH_V2_5_LANGUAGES)
        - set(elevenlabs.ELEVENLABS_MULTILINGUAL_V2_LANGUAGES)
    } == {"hu", "no", "vi"}
