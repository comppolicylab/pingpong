import logging
import ssl
from base64 import b64decode
from binascii import Error as BinasciiError
from collections.abc import AsyncGenerator, Mapping
from dataclasses import dataclass
from html import unescape
import re
from types import MappingProxyType
from typing import Any, Final, NoReturn
from urllib.parse import quote, urlencode

import aiohttp
import httpx
from pydantic_core import from_json
from elevenlabs import VoiceSettings
from elevenlabs.client import AsyncElevenLabs
from elevenlabs.core.api_error import ApiError as ElevenLabsApiError
from elevenlabs.core.request_options import RequestOptions
from elevenlabs.errors import (
    UnauthorizedError as ElevenLabsUnauthorizedError,
)

from pingpong import schemas
from pingpong.caption_text import caption_token_spans
from pingpong.class_credential_validation import (
    ClassCredentialValidationSSLError,
    ClassCredentialValidationUnavailableError,
    ClassCredentialVoiceValidationError,
)
from pingpong.elevenlabs_defaults import (
    DEFAULT_ELEVENLABS_SIMILARITY_BOOST,
    DEFAULT_ELEVENLABS_SPEED,
    DEFAULT_ELEVENLABS_STABILITY,
    DEFAULT_ELEVENLABS_STYLE,
    DEFAULT_ELEVENLABS_USE_SPEAKER_BOOST,
)
from pingpong.log_utils import sanitize_for_log

logger = logging.getLogger(__name__)

ELEVENLABS_VOICE_VALIDATION_SAMPLE_TEXT = (
    "Here is a sample of the voice PingPong will use for lecture video mode."
)
ELEVENLABS_VOICE_VALIDATION_OUTPUT_FORMAT = "opus_48000_32"
ELEVENLABS_VOICE_VALIDATION_CONTENT_TYPE = "audio/ogg"
ELEVENLABS_VOICE_SAMPLE_TEXT_HEADER = "X-PingPong-Voice-Sample-Text"
ELEVENLABS_TTS_MODEL = "eleven_flash_v2_5"
ELEVENLABS_TTS_VOICE_SETTINGS: Final[Mapping[str, Any]] = MappingProxyType(
    {
        "stability": DEFAULT_ELEVENLABS_STABILITY,
        "use_speaker_boost": DEFAULT_ELEVENLABS_USE_SPEAKER_BOOST,
        "similarity_boost": DEFAULT_ELEVENLABS_SIMILARITY_BOOST,
        "style": DEFAULT_ELEVENLABS_STYLE,
        "speed": DEFAULT_ELEVENLABS_SPEED,
    }
)
ELEVENLABS_STREAMING_TTS_CONNECT_TIMEOUT = aiohttp.ClientWSTimeout(
    ws_receive=30.0,
    ws_close=10.0,
)


@dataclass(frozen=True)
class ElevenLabsSpeechWordTiming:
    word: str
    start_ms: int
    end_ms: int
    join_left: bool = False


@dataclass(frozen=True)
class ElevenLabsSpeechWithTimings:
    content_type: str
    audio: bytes
    words: tuple[ElevenLabsSpeechWordTiming, ...]


@dataclass(frozen=True)
class ElevenLabsLanguage:
    code: str
    name: str


# Published at https://elevenlabs.io/docs/help-center/other/what-languages-do-you-support.
# Codes use the speech API's ISO 639-1 convention where available and ElevenLabs'
# established identifier for Filipino.
ELEVENLABS_FLASH_V2_5_LANGUAGES: Final[tuple[ElevenLabsLanguage, ...]] = (
    ElevenLabsLanguage("ar", "Arabic"),
    ElevenLabsLanguage("bg", "Bulgarian"),
    ElevenLabsLanguage("hr", "Croatian"),
    ElevenLabsLanguage("cs", "Czech"),
    ElevenLabsLanguage("da", "Danish"),
    ElevenLabsLanguage("nl", "Dutch"),
    ElevenLabsLanguage("en", "English"),
    ElevenLabsLanguage("fil", "Filipino"),
    ElevenLabsLanguage("fi", "Finnish"),
    ElevenLabsLanguage("fr", "French"),
    ElevenLabsLanguage("de", "German"),
    ElevenLabsLanguage("el", "Greek"),
    ElevenLabsLanguage("hi", "Hindi"),
    ElevenLabsLanguage("hu", "Hungarian"),
    ElevenLabsLanguage("id", "Indonesian"),
    ElevenLabsLanguage("it", "Italian"),
    ElevenLabsLanguage("ja", "Japanese"),
    ElevenLabsLanguage("ko", "Korean"),
    ElevenLabsLanguage("ms", "Malay"),
    ElevenLabsLanguage("zh", "Mandarin Chinese"),
    ElevenLabsLanguage("no", "Norwegian"),
    ElevenLabsLanguage("pl", "Polish"),
    ElevenLabsLanguage("pt", "Portuguese"),
    ElevenLabsLanguage("ro", "Romanian"),
    ElevenLabsLanguage("ru", "Russian"),
    ElevenLabsLanguage("sk", "Slovak"),
    ElevenLabsLanguage("es", "Spanish"),
    ElevenLabsLanguage("sv", "Swedish"),
    ElevenLabsLanguage("ta", "Tamil"),
    ElevenLabsLanguage("tr", "Turkish"),
    ElevenLabsLanguage("uk", "Ukrainian"),
    ElevenLabsLanguage("vi", "Vietnamese"),
)

ELEVENLABS_V3_LANGUAGES: Final[tuple[ElevenLabsLanguage, ...]] = (
    ElevenLabsLanguage("af", "Afrikaans"),
    ElevenLabsLanguage("ar", "Arabic"),
    ElevenLabsLanguage("hy", "Armenian"),
    ElevenLabsLanguage("as", "Assamese"),
    ElevenLabsLanguage("az", "Azerbaijani"),
    ElevenLabsLanguage("be", "Belarusian"),
    ElevenLabsLanguage("bn", "Bengali"),
    ElevenLabsLanguage("bs", "Bosnian"),
    ElevenLabsLanguage("bg", "Bulgarian"),
    ElevenLabsLanguage("ca", "Catalan"),
    ElevenLabsLanguage("ceb", "Cebuano"),
    ElevenLabsLanguage("ny", "Chichewa"),
    ElevenLabsLanguage("hr", "Croatian"),
    ElevenLabsLanguage("cs", "Czech"),
    ElevenLabsLanguage("da", "Danish"),
    ElevenLabsLanguage("nl", "Dutch"),
    ElevenLabsLanguage("en", "English"),
    ElevenLabsLanguage("et", "Estonian"),
    ElevenLabsLanguage("fil", "Filipino"),
    ElevenLabsLanguage("fi", "Finnish"),
    ElevenLabsLanguage("fr", "French"),
    ElevenLabsLanguage("gl", "Galician"),
    ElevenLabsLanguage("ka", "Georgian"),
    ElevenLabsLanguage("de", "German"),
    ElevenLabsLanguage("el", "Greek"),
    ElevenLabsLanguage("gu", "Gujarati"),
    ElevenLabsLanguage("ha", "Hausa"),
    ElevenLabsLanguage("he", "Hebrew"),
    ElevenLabsLanguage("hi", "Hindi"),
    ElevenLabsLanguage("hu", "Hungarian"),
    ElevenLabsLanguage("is", "Icelandic"),
    ElevenLabsLanguage("id", "Indonesian"),
    ElevenLabsLanguage("ga", "Irish"),
    ElevenLabsLanguage("it", "Italian"),
    ElevenLabsLanguage("ja", "Japanese"),
    ElevenLabsLanguage("jv", "Javanese"),
    ElevenLabsLanguage("kn", "Kannada"),
    ElevenLabsLanguage("kk", "Kazakh"),
    ElevenLabsLanguage("ky", "Kirghiz"),
    ElevenLabsLanguage("ko", "Korean"),
    ElevenLabsLanguage("lv", "Latvian"),
    ElevenLabsLanguage("ln", "Lingala"),
    ElevenLabsLanguage("lt", "Lithuanian"),
    ElevenLabsLanguage("lb", "Luxembourgish"),
    ElevenLabsLanguage("mk", "Macedonian"),
    ElevenLabsLanguage("ms", "Malay"),
    ElevenLabsLanguage("ml", "Malayalam"),
    ElevenLabsLanguage("zh", "Mandarin Chinese"),
    ElevenLabsLanguage("mr", "Marathi"),
    ElevenLabsLanguage("ne", "Nepali"),
    ElevenLabsLanguage("no", "Norwegian"),
    ElevenLabsLanguage("ps", "Pashto"),
    ElevenLabsLanguage("fa", "Persian"),
    ElevenLabsLanguage("pl", "Polish"),
    ElevenLabsLanguage("pt", "Portuguese"),
    ElevenLabsLanguage("pa", "Punjabi"),
    ElevenLabsLanguage("ro", "Romanian"),
    ElevenLabsLanguage("ru", "Russian"),
    ElevenLabsLanguage("sr", "Serbian"),
    ElevenLabsLanguage("sd", "Sindhi"),
    ElevenLabsLanguage("sk", "Slovak"),
    ElevenLabsLanguage("sl", "Slovenian"),
    ElevenLabsLanguage("so", "Somali"),
    ElevenLabsLanguage("es", "Spanish"),
    ElevenLabsLanguage("sw", "Swahili"),
    ElevenLabsLanguage("sv", "Swedish"),
    ElevenLabsLanguage("ta", "Tamil"),
    ElevenLabsLanguage("te", "Telugu"),
    ElevenLabsLanguage("th", "Thai"),
    ElevenLabsLanguage("tr", "Turkish"),
    ElevenLabsLanguage("uk", "Ukrainian"),
    ElevenLabsLanguage("ur", "Urdu"),
    ElevenLabsLanguage("vi", "Vietnamese"),
    ElevenLabsLanguage("cy", "Welsh"),
)


# Published v4 family language list: https://elevenlabs.io/docs/overview/models.
ELEVENLABS_V4_LANGUAGES: Final[tuple[ElevenLabsLanguage, ...]] = (
    ElevenLabsLanguage("ace", "Acehnese"),
    ElevenLabsLanguage("af", "Afrikaans"),
    ElevenLabsLanguage("am", "Amharic"),
    ElevenLabsLanguage("gcf", "Antillean Creole"),
    ElevenLabsLanguage("ar", "Arabic"),
    ElevenLabsLanguage("hy", "Armenian"),
    ElevenLabsLanguage("as", "Assamese"),
    ElevenLabsLanguage("ast", "Asturian"),
    ElevenLabsLanguage("az", "Azerbaijani"),
    ElevenLabsLanguage("ban", "Balinese"),
    ElevenLabsLanguage("bci", "Baoulé"),
    ElevenLabsLanguage("ba", "Bashkir"),
    ElevenLabsLanguage("eu", "Basque"),
    ElevenLabsLanguage("be", "Belarusian"),
    ElevenLabsLanguage("bn", "Bengali"),
    ElevenLabsLanguage("bew", "Betawi"),
    ElevenLabsLanguage("bhb", "Bhili"),
    ElevenLabsLanguage("bik", "Bikol"),
    ElevenLabsLanguage("bs", "Bosnian"),
    ElevenLabsLanguage("bg", "Bulgarian"),
    ElevenLabsLanguage("my", "Burmese"),
    ElevenLabsLanguage("yue", "Cantonese"),
    ElevenLabsLanguage("ca", "Catalan"),
    ElevenLabsLanguage("ceb", "Cebuano"),
    ElevenLabsLanguage("hr", "Croatian"),
    ElevenLabsLanguage("cs", "Czech"),
    ElevenLabsLanguage("da", "Danish"),
    ElevenLabsLanguage("doi", "Dogri"),
    ElevenLabsLanguage("nl", "Dutch"),
    ElevenLabsLanguage("en", "English"),
    ElevenLabsLanguage("et", "Estonian"),
    ElevenLabsLanguage("ee", "Ewe"),
    ElevenLabsLanguage("fan", "Fang"),
    ElevenLabsLanguage("fil", "Filipino"),
    ElevenLabsLanguage("fi", "Finnish"),
    ElevenLabsLanguage("fr", "French"),
    ElevenLabsLanguage("ff", "Fula (Pulaar)"),
    ElevenLabsLanguage("gl", "Galician"),
    ElevenLabsLanguage("ka", "Georgian"),
    ElevenLabsLanguage("de", "German"),
    ElevenLabsLanguage("el", "Greek"),
    ElevenLabsLanguage("gu", "Gujarati"),
    ElevenLabsLanguage("ha", "Hausa"),
    ElevenLabsLanguage("he", "Hebrew"),
    ElevenLabsLanguage("hi", "Hindi"),
    ElevenLabsLanguage("hu", "Hungarian"),
    ElevenLabsLanguage("is", "Icelandic"),
    ElevenLabsLanguage("ilo", "Ilocano"),
    ElevenLabsLanguage("id", "Indonesian"),
    ElevenLabsLanguage("ga", "Irish"),
    ElevenLabsLanguage("it", "Italian"),
    ElevenLabsLanguage("jam", "Jamaican Creole"),
    ElevenLabsLanguage("ja", "Japanese"),
    ElevenLabsLanguage("jv", "Javanese"),
    ElevenLabsLanguage("kab", "Kabyle"),
    ElevenLabsLanguage("kam", "Kamba"),
    ElevenLabsLanguage("kn", "Kannada"),
    ElevenLabsLanguage("ks", "Kashmiri"),
    ElevenLabsLanguage("kk", "Kazakh"),
    ElevenLabsLanguage("km", "Khmer"),
    ElevenLabsLanguage("rw", "Kinyarwanda"),
    ElevenLabsLanguage("kok", "Konkani"),
    ElevenLabsLanguage("ko", "Korean"),
    ElevenLabsLanguage("ky", "Kyrgyz"),
    ElevenLabsLanguage("lo", "Lao"),
    ElevenLabsLanguage("lv", "Latvian"),
    ElevenLabsLanguage("ln", "Lingala"),
    ElevenLabsLanguage("lt", "Lithuanian"),
    ElevenLabsLanguage("lg", "Luganda"),
    ElevenLabsLanguage("luy", "Luhya"),
    ElevenLabsLanguage("lb", "Luxembourgish"),
    ElevenLabsLanguage("mk", "Macedonian"),
    ElevenLabsLanguage("mak", "Makasar"),
    ElevenLabsLanguage("mg", "Malagasy"),
    ElevenLabsLanguage("ms", "Malay"),
    ElevenLabsLanguage("ml", "Malayalam"),
    ElevenLabsLanguage("mt", "Maltese"),
    ElevenLabsLanguage("zh", "Mandarin Chinese"),
    ElevenLabsLanguage("mi", "Māori"),
    ElevenLabsLanguage("mr", "Marathi"),
    ElevenLabsLanguage("mn", "Mongolian"),
    ElevenLabsLanguage("mfe", "Morisyen"),
    ElevenLabsLanguage("ne", "Nepali"),
    ElevenLabsLanguage("no", "Norwegian"),
    ElevenLabsLanguage("oc", "Occitan"),
    ElevenLabsLanguage("or", "Odia"),
    ElevenLabsLanguage("ryu", "Okinawan"),
    ElevenLabsLanguage("pap", "Papiamento"),
    ElevenLabsLanguage("ps", "Pashto"),
    ElevenLabsLanguage("fa", "Persian"),
    ElevenLabsLanguage("pl", "Polish"),
    ElevenLabsLanguage("pt", "Portuguese"),
    ElevenLabsLanguage("pa", "Punjabi"),
    ElevenLabsLanguage("ro", "Romanian"),
    ElevenLabsLanguage("ru", "Russian"),
    ElevenLabsLanguage("sas", "Sasak"),
    ElevenLabsLanguage("sr", "Serbian"),
    ElevenLabsLanguage("sn", "Shona"),
    ElevenLabsLanguage("sd", "Sindhi"),
    ElevenLabsLanguage("si", "Sinhala"),
    ElevenLabsLanguage("sk", "Slovak"),
    ElevenLabsLanguage("sl", "Slovenian"),
    ElevenLabsLanguage("so", "Somali"),
    ElevenLabsLanguage("ckb", "Sorani Kurdish"),
    ElevenLabsLanguage("es", "Spanish"),
    ElevenLabsLanguage("suk", "Sukuma"),
    ElevenLabsLanguage("su", "Sundanese"),
    ElevenLabsLanguage("sw", "Swahili"),
    ElevenLabsLanguage("sv", "Swedish"),
    ElevenLabsLanguage("tg", "Tajik"),
    ElevenLabsLanguage("ta", "Tamil"),
    ElevenLabsLanguage("tt", "Tatar"),
    ElevenLabsLanguage("te", "Telugu"),
    ElevenLabsLanguage("th", "Thai"),
    ElevenLabsLanguage("bo", "Tibetan"),
    ElevenLabsLanguage("ti", "Tigrinya"),
    ElevenLabsLanguage("tn", "Tswana"),
    ElevenLabsLanguage("tr", "Turkish"),
    ElevenLabsLanguage("uk", "Ukrainian"),
    ElevenLabsLanguage("ur", "Urdu"),
    ElevenLabsLanguage("ug", "Uyghur"),
    ElevenLabsLanguage("uz", "Uzbek"),
    ElevenLabsLanguage("vi", "Vietnamese"),
    ElevenLabsLanguage("cy", "Welsh"),
    ElevenLabsLanguage("wo", "Wolof"),
    ElevenLabsLanguage("yo", "Yoruba"),
    ElevenLabsLanguage("zza", "Zaza"),
    ElevenLabsLanguage("zu", "Zulu"),
)


ELEVENLABS_MULTILINGUAL_V2_LANGUAGES: Final[tuple[ElevenLabsLanguage, ...]] = tuple(
    language
    for language in ELEVENLABS_FLASH_V2_5_LANGUAGES
    if language.code not in {"hu", "no", "vi"}
)

ELEVENLABS_MODEL_LANGUAGES: Final[
    Mapping[schemas.ElevenLabsTTSModel, tuple[ElevenLabsLanguage, ...]]
] = MappingProxyType(
    {
        schemas.ElevenLabsTTSModel.MULTILINGUAL_V2: ELEVENLABS_MULTILINGUAL_V2_LANGUAGES,
        schemas.ElevenLabsTTSModel.FLASH_V2_5: ELEVENLABS_FLASH_V2_5_LANGUAGES,
        schemas.ElevenLabsTTSModel.V3: ELEVENLABS_V3_LANGUAGES,
        schemas.ElevenLabsTTSModel.V3_CONVERSATIONAL: ELEVENLABS_V3_LANGUAGES,
        schemas.ElevenLabsTTSModel.V4: ELEVENLABS_V4_LANGUAGES,
        schemas.ElevenLabsTTSModel.V4_TURBO: ELEVENLABS_V4_LANGUAGES,
    }
)


def get_elevenlabs_client(api_key: str) -> AsyncElevenLabs:
    if not api_key:
        raise ValueError("API key is required")
    return AsyncElevenLabs(api_key=api_key)


async def _collect_audio_chunks(audio_stream) -> bytes:
    chunks: list[bytes] = []
    async for chunk in audio_stream:
        if chunk:
            chunks.append(chunk)
    return b"".join(chunks)


def _normalize_elevenlabs_error_body(body: Any) -> dict[str, Any] | None:
    if hasattr(body, "model_dump"):
        body = body.model_dump()
    elif hasattr(body, "dict"):
        body = body.dict()

    return body if isinstance(body, dict) else None


def _is_invalid_elevenlabs_voice_error(exc: ElevenLabsApiError) -> bool:
    body = _normalize_elevenlabs_error_body(exc.body)
    if body is None:
        return False

    detail = body.get("detail", body)
    if not isinstance(detail, dict):
        return False

    identifier = str(
        detail.get("code") or detail.get("status") or detail.get("type") or ""
    ).lower()
    param = str(detail.get("param") or "").lower()
    message = str(detail.get("message") or detail.get("error") or "").lower()

    if identifier in {"voice_not_found", "invalid_voice_id"}:
        return True

    if param == "voice_id":
        return True

    return (
        exc.status_code in {400, 404, 422}
        and "voice" in message
        and ("not found" in message or "invalid" in message)
    )


def _raise_elevenlabs_synthesis_error(
    exc: Exception, *, safe_voice_id: str, with_timings: bool
) -> NoReturn:
    operation = "speech synthesis with timings" if with_timings else "speech synthesis"
    audio_kind = "audio with timings" if with_timings else "audio"
    if isinstance(exc, ElevenLabsUnauthorizedError):
        logger.warning(
            "ElevenLabs %s failed due to credential error. voice_id=%s",
            operation,
            safe_voice_id,
            exc_info=exc,
        )
        raise ClassCredentialValidationUnavailableError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to generate the ElevenLabs audio right now.",
        ) from exc
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        logger.warning(
            "Timed out generating ElevenLabs %s for voice_id=%s.",
            audio_kind,
            safe_voice_id,
            exc_info=exc,
        )
        raise ClassCredentialValidationUnavailableError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to generate the ElevenLabs audio right now.",
        ) from exc
    if isinstance(exc, ssl.SSLError):
        logger.warning(
            "SSL error generating ElevenLabs %s for voice_id=%s.",
            audio_kind,
            safe_voice_id,
            exc_info=exc,
        )
        raise ClassCredentialValidationSSLError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to generate the ElevenLabs audio due to an SSL error.",
        ) from exc
    if isinstance(exc, ElevenLabsApiError):
        if _is_invalid_elevenlabs_voice_error(exc):
            logger.info(
                "ElevenLabs %s rejected voice_id=%s",
                operation,
                safe_voice_id,
                exc_info=exc,
            )
            raise ClassCredentialVoiceValidationError(
                "Invalid voice ID provided. Please choose a different voice."
            ) from exc
        logger.warning(
            "Failed to generate ElevenLabs %s for voice_id=%s due to provider API error.",
            audio_kind,
            safe_voice_id,
            exc_info=exc,
        )
        raise ClassCredentialValidationUnavailableError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to generate the ElevenLabs audio right now.",
        ) from exc
    if isinstance(exc, ValueError):
        logger.warning(
            "ElevenLabs %s failed due to credential error. voice_id=%s",
            operation,
            safe_voice_id,
            exc_info=exc,
        )
        raise ClassCredentialValidationUnavailableError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to generate the ElevenLabs audio right now.",
        ) from exc
    logger.warning(
        "Failed to generate ElevenLabs %s for voice_id=%s due to provider error.",
        audio_kind,
        safe_voice_id,
        exc_info=exc,
    )
    raise ClassCredentialValidationUnavailableError(
        provider=schemas.ClassCredentialProvider.ELEVENLABS,
        message="Unable to generate the ElevenLabs audio right now.",
    ) from exc


async def synthesize_elevenlabs_voice_sample(
    api_key: str,
    voice_id: str,
    *,
    model_id: str = ELEVENLABS_TTS_MODEL,
    voice_settings: Mapping[str, Any] | None = None,
) -> tuple[str, str, bytes]:
    try:
        content_type, audio = await synthesize_elevenlabs_speech(
            api_key,
            voice_id,
            ELEVENLABS_VOICE_VALIDATION_SAMPLE_TEXT,
            model_id=model_id,
            voice_settings=voice_settings,
            timeout_seconds=15,
        )
    except ClassCredentialValidationSSLError as exc:
        raise ClassCredentialValidationSSLError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to validate the ElevenLabs voice due to an SSL error.",
        ) from exc
    except ClassCredentialValidationUnavailableError as exc:
        raise ClassCredentialValidationUnavailableError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to validate the ElevenLabs voice right now.",
        ) from exc
    return (
        ELEVENLABS_VOICE_VALIDATION_SAMPLE_TEXT,
        content_type,
        audio,
    )


def _temporary_unquote_v3_ipa(text: str, model_id: str) -> str:
    # TEMP #2141: quoted IPA can make v3 say "quote". Apply only at the
    # synthesis boundary; retain the authored text, IPA conversion, and cache.
    if model_id != "eleven_v3":
        return text
    return re.sub(r'"(/[^/"\r\n]+/)"', r"\1", text)


async def synthesize_elevenlabs_speech(
    api_key: str,
    voice_id: str,
    text: str,
    *,
    model_id: str = ELEVENLABS_TTS_MODEL,
    voice_settings: Mapping[str, Any] | None = None,
    timeout_seconds: int | None = None,
) -> tuple[str, bytes]:
    safe_voice_id = sanitize_for_log(voice_id)
    try:
        client = get_elevenlabs_client(api_key)
        request_options = (
            RequestOptions(timeout_in_seconds=timeout_seconds)
            if timeout_seconds is not None
            else None
        )
        audio = await _collect_audio_chunks(
            client.text_to_speech.convert(
                voice_id=voice_id,
                text=_temporary_unquote_v3_ipa(text, model_id),
                model_id=model_id,
                output_format=ELEVENLABS_VOICE_VALIDATION_OUTPUT_FORMAT,
                voice_settings=VoiceSettings(
                    **(
                        ELEVENLABS_TTS_VOICE_SETTINGS
                        if voice_settings is None
                        else voice_settings
                    )
                ),
                request_options=request_options,
            ),
        )
    except Exception as exc:
        _raise_elevenlabs_synthesis_error(
            exc, safe_voice_id=safe_voice_id, with_timings=False
        )

    if not audio:
        logger.warning(
            "ElevenLabs speech synthesis returned empty audio. voice_id=%s",
            safe_voice_id,
        )
        raise ClassCredentialValidationUnavailableError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to generate the ElevenLabs audio right now.",
        )

    return (ELEVENLABS_VOICE_VALIDATION_CONTENT_TYPE, audio)


async def synthesize_elevenlabs_speech_with_timings(
    api_key: str,
    voice_id: str,
    text: str,
    *,
    model_id: str = ELEVENLABS_TTS_MODEL,
    language_code: str | None = None,
    voice_settings: Mapping[str, Any] | None = None,
    timeout_seconds: int | None = None,
) -> ElevenLabsSpeechWithTimings:
    safe_voice_id = sanitize_for_log(voice_id)
    try:
        client = get_elevenlabs_client(api_key)
        request_options = (
            RequestOptions(timeout_in_seconds=timeout_seconds)
            if timeout_seconds is not None
            else None
        )
        language_options = (
            {"language_code": language_code}
            if language_code is not None
            and model_id != schemas.ElevenLabsTTSModel.MULTILINGUAL_V2
            else {}
        )
        response = await client.text_to_speech.convert_with_timestamps(
            voice_id=voice_id,
            text=_temporary_unquote_v3_ipa(text, model_id),
            model_id=model_id,
            output_format=ELEVENLABS_VOICE_VALIDATION_OUTPUT_FORMAT,
            voice_settings=VoiceSettings(
                **(
                    ELEVENLABS_TTS_VOICE_SETTINGS
                    if voice_settings is None
                    else voice_settings
                )
            ),
            request_options=request_options,
            **language_options,
        )
    except Exception as exc:
        _raise_elevenlabs_synthesis_error(
            exc, safe_voice_id=safe_voice_id, with_timings=True
        )

    audio_base64 = getattr(response, "audio_base_64", None)
    if not audio_base64:
        logger.warning(
            "ElevenLabs speech synthesis with timings returned empty audio. voice_id=%s",
            safe_voice_id,
        )
        raise ClassCredentialValidationUnavailableError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to generate the ElevenLabs audio right now.",
        )
    try:
        audio = b64decode(audio_base64, validate=True)
    except (BinasciiError, ValueError) as exc:
        logger.warning(
            "ElevenLabs speech synthesis with timings returned invalid audio. voice_id=%s",
            safe_voice_id,
            exc_info=exc,
        )
        raise ClassCredentialValidationUnavailableError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to generate the ElevenLabs audio right now.",
        ) from exc
    if not audio:
        logger.warning(
            "ElevenLabs speech synthesis with timings returned empty decoded audio. voice_id=%s",
            safe_voice_id,
        )
        raise ClassCredentialValidationUnavailableError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to generate the ElevenLabs audio right now.",
        )

    alignment = response.alignment or response.normalized_alignment
    words = _timing_words_from_alignment(alignment)
    if text.strip() and not words:
        logger.warning(
            "ElevenLabs speech synthesis with timings returned no alignment words. voice_id=%s",
            safe_voice_id,
        )
        raise ClassCredentialValidationUnavailableError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to generate the ElevenLabs audio right now.",
        )
    return ElevenLabsSpeechWithTimings(
        content_type=ELEVENLABS_VOICE_VALIDATION_CONTENT_TYPE,
        audio=audio,
        words=tuple(words),
    )


def _timing_words_from_alignment(
    alignment: Any | None,
) -> list[ElevenLabsSpeechWordTiming]:
    if alignment is None:
        return []

    characters = list(getattr(alignment, "characters", []) or [])
    starts = list(getattr(alignment, "character_start_times_seconds", []) or [])
    ends = list(getattr(alignment, "character_end_times_seconds", []) or [])
    count = min(len(characters), len(starts), len(ends))
    # Map text offsets back to provider entries (an entry may contain >1 char).
    text = "".join(str(character) for character in characters[:count])
    source_indices = [index for index in range(count) for _ in str(characters[index])]
    words: list[ElevenLabsSpeechWordTiming] = []
    previous_end = -1
    for start, end in caption_token_spans(text):
        first, last = source_indices[start], source_indices[end - 1]
        start_seconds = float(starts[first] or 0)
        end_seconds = float(
            ends[last] if ends[last] is not None else (starts[last] or 0)
        )
        words.append(
            ElevenLabsSpeechWordTiming(
                word=text[start:end],
                start_ms=_seconds_to_ms(start_seconds),
                end_ms=max(_seconds_to_ms(start_seconds), _seconds_to_ms(end_seconds)),
                join_left=start == previous_end,
            )
        )
        previous_end = end
    return words


def _seconds_to_ms(value: float) -> int:
    return max(0, round(value * 1000))


async def validate_elevenlabs_api_key(api_key: str) -> bool:
    safe_provider = sanitize_for_log(schemas.ClassCredentialProvider.ELEVENLABS.value)
    try:
        client = get_elevenlabs_client(api_key)
        await client.voices.settings.get_default(
            request_options=RequestOptions(timeout_in_seconds=10)
        )
        return True
    except ValueError:
        return False
    except ElevenLabsUnauthorizedError:
        return False
    except (httpx.TimeoutException, TimeoutError) as exc:
        logger.warning(
            "Timed out validating %s class credential.",
            safe_provider,
            exc_info=exc,
        )
        raise ClassCredentialValidationUnavailableError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to validate the ElevenLabs API key right now.",
        ) from exc
    except ssl.SSLError as exc:
        logger.warning(
            "SSL error validating %s class credential.",
            safe_provider,
            exc_info=exc,
        )
        raise ClassCredentialValidationSSLError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to validate the ElevenLabs API key due to an SSL error.",
        ) from exc
    except Exception as exc:
        logger.warning(
            "Failed to validate %s class credential due to provider error.",
            safe_provider,
            exc_info=exc,
        )
        raise ClassCredentialValidationUnavailableError(
            provider=schemas.ClassCredentialProvider.ELEVENLABS,
            message="Unable to validate the ElevenLabs API key right now.",
        ) from exc


# ---------------------------------------------------------------------------
# Streaming TTS via ElevenLabs WebSocket API
# ---------------------------------------------------------------------------

ELEVENLABS_STREAMING_TTS_MODEL = "eleven_flash_v2_5"
ELEVENLABS_STREAMING_TTS_OUTPUT_FORMAT = "pcm_24000"
ELEVENLABS_STREAMING_TTS_CHUNK_LENGTH_SCHEDULE = [50]

_MARKDOWN_FENCE_RE = re.compile(r"```(?:[\w+-]+)?\s*([\s\S]*?)```")
_MARKDOWN_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]+\)")
_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MARKDOWN_AUTOLINK_RE = re.compile(r"<((?:https?|mailto):[^>]+)>")
_MARKDOWN_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+", re.MULTILINE)
_MARKDOWN_BLOCKQUOTE_RE = re.compile(r"^\s{0,3}>\s?", re.MULTILINE)
_MARKDOWN_LIST_RE = re.compile(r"^\s{0,3}(?:[-*+]\s+|\d+\.\s+)", re.MULTILINE)
_MARKDOWN_CODE_RE = re.compile(r"`([^`]+)`")
_MARKDOWN_STRIKE_RE = re.compile(r"~~(.*?)~~")
_MARKDOWN_STRONG_RE = re.compile(r"(\*\*|__)(.*?)\1")
_MARKDOWN_EMPHASIS_RE = re.compile(r"(?<!\w)(\*|_)([^*_]+?)\1(?!\w)")
_MARKDOWN_LATEX_BLOCK_RE = re.compile(r"\$\$\s*([\s\S]*?)\s*\$\$")
_MARKDOWN_LATEX_INLINE_RE = re.compile(r"\$\s*([^$\n]+?)\s*\$")
_MARKDOWN_AUTOLINK_START_RE = re.compile(r"<(?:https?|mailto):", re.IGNORECASE)
_MARKDOWN_WHITESPACE_RE = re.compile(r"[ \t]+")
_MARKDOWN_BLANK_LINES_RE = re.compile(r"\n{3,}")

_TTS_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>]+", re.IGNORECASE)
_TTS_DOMAIN_RE = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}"
    r"(?::[0-9]+)?(?:[/#?][^\s<>]*)?",
    re.IGNORECASE,
)


def _strip_spoken_url(token: str) -> str:
    prefix = len(token) - len(token.lstrip("([{\"'"))
    address = token[prefix:].rstrip(".,;:!?)]}\"'")
    if _TTS_URL_RE.fullmatch(address) or _TTS_DOMAIN_RE.fullmatch(address):
        return token[:prefix] + token[prefix + len(address) :]
    return token


def strip_markdown_for_tts(
    text: str, *, strip_latex_delimiters: bool = False, strip_urls: bool = False
) -> str:
    """Reduce common Markdown formatting to cleaner spoken text."""
    if not text:
        return ""

    # Code identifiers such as `os.path` are not bare website references.
    code_words = (
        {
            word
            for match in _MARKDOWN_CODE_RE.finditer(text)
            for word in match.group(1).split()
        }
        if strip_urls
        else set()
    )
    plain_text = text
    plain_text = _MARKDOWN_FENCE_RE.sub(
        lambda match: match.group(1).strip(), plain_text
    )
    plain_text = _MARKDOWN_IMAGE_RE.sub(
        lambda match: match.group(1).strip(), plain_text
    )
    plain_text = _MARKDOWN_LINK_RE.sub(lambda match: match.group(1).strip(), plain_text)
    plain_text = _MARKDOWN_AUTOLINK_RE.sub(
        lambda match: match.group(1).strip(), plain_text
    )
    plain_text = _MARKDOWN_HEADING_RE.sub("", plain_text)
    plain_text = _MARKDOWN_BLOCKQUOTE_RE.sub("", plain_text)
    plain_text = _MARKDOWN_LIST_RE.sub("", plain_text)
    plain_text = _MARKDOWN_CODE_RE.sub(lambda match: match.group(1).strip(), plain_text)
    plain_text = _MARKDOWN_STRIKE_RE.sub(
        lambda match: match.group(1).strip(), plain_text
    )
    plain_text = _MARKDOWN_STRONG_RE.sub(lambda match: match.group(2), plain_text)
    plain_text = _MARKDOWN_EMPHASIS_RE.sub(lambda match: match.group(2), plain_text)
    if strip_latex_delimiters:
        plain_text = _MARKDOWN_LATEX_BLOCK_RE.sub(
            lambda match: match.group(1).strip(), plain_text
        )
        plain_text = _MARKDOWN_LATEX_INLINE_RE.sub(
            lambda match: match.group(1).strip(), plain_text
        )
    plain_text = plain_text.replace("```", "")
    plain_text = plain_text.replace("`", "")
    plain_text = plain_text.replace("![", "")
    plain_text = plain_text.replace("[", "").replace("]", "")
    plain_text = plain_text.replace("\\*", "*").replace("\\_", "_").replace("\\`", "`")
    plain_text = plain_text.replace("\\[", "[").replace("\\]", "]")
    plain_text = plain_text.replace("\\(", "(").replace("\\)", ")")
    plain_text = unescape(plain_text)
    if strip_urls:
        plain_text = re.sub(
            r"\S+",
            lambda match: match.group()
            if match.group().rstrip(".,;:!?") in code_words
            and not _TTS_URL_RE.fullmatch(match.group())
            else _strip_spoken_url(match.group()),
            plain_text,
        )
    plain_text = _MARKDOWN_WHITESPACE_RE.sub(" ", plain_text)
    plain_text = _MARKDOWN_BLANK_LINES_RE.sub("\n\n", plain_text)
    return plain_text


class StreamingMarkdownSanitizer:
    """Emit speakable snippets immediately while holding incomplete markdown.

    The sanitizer keeps only enough state to avoid streaming half-finished
    markdown constructs such as links, code spans, code fences, and autolinks.
    Plain prose is passed through as soon as it is safe to speak.
    """

    def __init__(
        self, *, strip_latex_delimiters: bool = False, strip_urls: bool = False
    ) -> None:
        self._pending = ""
        self.strip_latex_delimiters = strip_latex_delimiters
        self.strip_urls = strip_urls

    def add(self, text: str) -> list[str]:
        """Append streamed text and return any snippets safe for TTS."""
        if not text:
            return []
        self._pending += text
        return self._drain_ready()

    def drain_ready(self, *, text_boundary: bool = False) -> list[str]:
        """Drain safe text, optionally treating the current word as complete."""
        return self._drain_ready(text_boundary=text_boundary)

    def flush(self) -> str | None:
        """Return any remaining text after best-effort markdown cleanup."""
        if not self._pending:
            return None
        chunk = strip_markdown_for_tts(
            self._pending,
            strip_latex_delimiters=self.strip_latex_delimiters,
            strip_urls=self.strip_urls,
        )
        self._pending = ""
        return chunk or None

    def _drain_ready(self, *, text_boundary: bool = False) -> list[str]:
        snippets: list[str] = []
        while self._pending:
            safe_end = self._find_safe_prefix_end(self._pending)
            if self.strip_urls and not text_boundary:
                # A partial word may still become a URL in the next delta.
                boundary = re.search(r"\S+$", self._pending)
                if boundary is not None:
                    safe_end = min(
                        safe_end,
                        self._find_safe_prefix_end(self._pending[: boundary.start()]),
                    )
            if safe_end <= 0:
                break
            chunk = strip_markdown_for_tts(
                self._pending[:safe_end],
                strip_latex_delimiters=self.strip_latex_delimiters,
                strip_urls=self.strip_urls,
            )
            self._pending = self._pending[safe_end:]
            if chunk:
                snippets.append(chunk)
        return snippets

    @classmethod
    def _find_safe_prefix_end(cls, text: str) -> int:
        in_fence = False
        fence_start: int | None = None
        in_inline_code = False
        inline_code_start: int | None = None
        link_starts: list[int] = []
        pending_link_start: int | None = None
        in_link_destination = False
        link_destination_start: int | None = None
        link_destination_depth = 0
        in_autolink = False
        autolink_start: int | None = None

        i = 0
        while i < len(text):
            if in_fence:
                if text.startswith("```", i):
                    in_fence = False
                    fence_start = None
                    i += 3
                else:
                    i += 1
                continue

            if in_inline_code:
                if text[i] == "`":
                    in_inline_code = False
                    inline_code_start = None
                i += 1
                continue

            if in_link_destination:
                if text[i] == "(":
                    link_destination_depth += 1
                elif text[i] == ")":
                    link_destination_depth -= 1
                    if link_destination_depth == 0:
                        in_link_destination = False
                        link_destination_start = None
                i += 1
                continue

            if in_autolink:
                if text[i] == ">":
                    in_autolink = False
                    autolink_start = None
                i += 1
                continue

            if pending_link_start is not None:
                if text[i].isspace():
                    pending_link_start = None
                elif text[i] == "(":
                    in_link_destination = True
                    link_destination_start = pending_link_start
                    link_destination_depth = 1
                    pending_link_start = None
                    i += 1
                    continue
                else:
                    pending_link_start = None
                    continue

            if text.startswith("```", i):
                in_fence = True
                fence_start = i
                i += 3
                continue

            if text[i] == "`":
                in_inline_code = True
                inline_code_start = i
                i += 1
                continue

            if text[i] == "!" and i + 1 < len(text) and text[i + 1] == "[":
                link_starts.append(i)
                i += 2
                continue

            if text[i] == "[":
                link_starts.append(i)
                i += 1
                continue

            if text[i] == "]" and link_starts:
                pending_link_start = link_starts.pop()
                i += 1
                continue

            if _MARKDOWN_AUTOLINK_START_RE.match(text, i):
                in_autolink = True
                autolink_start = i
                i += 1
                continue

            i += 1

        unresolved_starts = link_starts
        if pending_link_start is not None:
            unresolved_starts.append(pending_link_start)
        if fence_start is not None:
            unresolved_starts.append(fence_start)
        if inline_code_start is not None:
            unresolved_starts.append(inline_code_start)
        if link_destination_start is not None:
            unresolved_starts.append(link_destination_start)
        if autolink_start is not None:
            unresolved_starts.append(autolink_start)

        return min(unresolved_starts) if unresolved_starts else len(text)


class StreamingTTSChunker:
    """Buffer streamed text until it is suitable to send to ElevenLabs TTS."""

    # Mirrors elevenlabs.realtime_tts.text_chunker, including its asymmetric
    # brace handling: "}" is a splitter, "{" is not.
    _SPLITTERS = (
        ".",
        ",",
        "?",
        "!",
        ";",
        ":",
        "\u2014",
        "-",
        "(",
        ")",
        "[",
        "]",
        "}",
        " ",
    )

    def __init__(self) -> None:
        self._pending = ""

    def add(self, text: str) -> list[str]:
        if not text:
            return []

        if self._pending.endswith(self._SPLITTERS):
            chunk = self._with_trailing_space(self._pending)
            self._pending = text
            return [chunk]

        if text.startswith(self._SPLITTERS):
            output = self._pending + text[0]
            self._pending = text[1:]
            return [self._with_trailing_space(output)]

        self._pending += text
        return []

    def flush(self) -> str | None:
        if not self._pending:
            return None

        chunk = self._with_trailing_space(self._pending)
        self._pending = ""
        return chunk

    @staticmethod
    def _with_trailing_space(text: str) -> str:
        return text if text.endswith(" ") else f"{text} "


class ElevenLabsStreamingTTS:
    """WebSocket client for ElevenLabs streaming-input text-to-speech.

    Uses the ``/v1/text-to-speech/{voice_id}/stream-input`` WebSocket
    endpoint which accepts text chunks in real time and returns base64-
    encoded audio chunks.
    """

    def __init__(
        self,
        api_key: str,
        voice_id: str,
        *,
        model_id: str = ELEVENLABS_STREAMING_TTS_MODEL,
        output_format: str = ELEVENLABS_STREAMING_TTS_OUTPUT_FORMAT,
        voice_settings: Mapping[str, Any] | None = None,
    ) -> None:
        self._api_key = api_key
        self._voice_id = voice_id
        self._model_id = model_id
        self._output_format = output_format
        self._voice_settings = dict(
            ELEVENLABS_TTS_VOICE_SETTINGS if voice_settings is None else voice_settings
        )
        self._uses_dialogue_websocket = model_id in {
            schemas.ElevenLabsTTSModel.V3,
            schemas.ElevenLabsTTSModel.V3_CONVERSATIONAL,
            schemas.ElevenLabsTTSModel.V4,
            schemas.ElevenLabsTTSModel.V4_TURBO,
        }
        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None

    async def connect(self) -> None:
        """Open a WebSocket connection and send the initialization frame."""
        query = urlencode(
            {
                "model_id": self._model_id,
                "output_format": self._output_format,
            }
        )
        if self._uses_dialogue_websocket:
            url = f"wss://api.elevenlabs.io/v1/text-to-dialogue/stream-input?{query}"
        else:
            encoded_voice_id = quote(self._voice_id, safe="")
            url = (
                f"wss://api.elevenlabs.io/v1/text-to-speech/"
                f"{encoded_voice_id}/stream-input?{query}"
            )
        self._session = aiohttp.ClientSession(headers={"xi-api-key": self._api_key})
        try:
            self._ws = await self._session.ws_connect(
                url, timeout=ELEVENLABS_STREAMING_TTS_CONNECT_TIMEOUT
            )
            if self._uses_dialogue_websocket:
                await self._ws.send_json(
                    {
                        "voices": [self._voice_id],
                        "voice_settings": self._voice_settings,
                    }
                )
            else:
                await self._ws.send_json(
                    {
                        "text": " ",
                        "try_trigger_generation": True,
                        "voice_settings": self._voice_settings,
                        "generation_config": {
                            "chunk_length_schedule": (
                                ELEVENLABS_STREAMING_TTS_CHUNK_LENGTH_SCHEDULE
                            ),
                        },
                    }
                )
        except Exception:
            await self.cleanup()
            raise

    async def send_text(
        self,
        text: str,
        *,
        flush: bool = False,
        try_trigger_generation: bool = False,
    ) -> None:
        """Send a text chunk to be synthesized.

        *text* should ideally end with a space for optimal latency.
        When *flush* is ``True``, ElevenLabs will immediately synthesize
        any buffered text rather than waiting for more input.
        """
        if not self._ws:
            raise RuntimeError("Not connected – call connect() first")
        msg: dict[str, Any]
        if self._uses_dialogue_websocket:
            msg = {"inputs": [{"text": text, "voice_id": self._voice_id}]}
        else:
            msg = {"text": text}
        if flush:
            msg["flush"] = True
        if try_trigger_generation and not self._uses_dialogue_websocket:
            msg["try_trigger_generation"] = True
        await self._ws.send_json(msg)

    async def close_input(self) -> None:
        """Signal end of text input (EOS)."""
        if not self._ws:
            return
        if self._uses_dialogue_websocket:
            await self._ws.send_json({"close_socket": True})
        else:
            await self._ws.send_json({"text": ""})

    async def receive_audio(self) -> AsyncGenerator[str, None]:
        """Yield base64-encoded audio strings until ``isFinal`` is received."""
        if not self._ws:
            raise RuntimeError("Not connected – call connect() first")
        async for msg in self._ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                data = from_json(msg.data)
                if data.get("isFinal") or data.get("is_final"):
                    return
                audio = data.get("audio")
                if audio:
                    yield audio
            elif msg.type in (
                aiohttp.WSMsgType.ERROR,
                aiohttp.WSMsgType.CLOSED,
                aiohttp.WSMsgType.CLOSING,
            ):
                return

    async def cleanup(self) -> None:
        """Close the WebSocket and the underlying HTTP session."""
        if self._ws and not self._ws.closed:
            await self._ws.close()
        self._ws = None
        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None
