from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from ..login_exchange.settings import LoginExchangeSettings
from ..schemas import ElevenLabsTTSModel
from ..redis.settings import RedisSettings


class TierLimits(BaseModel):
    thread_turns_per_day: int = Field(ge=0)
    principal_turns_per_day: int = Field(ge=0)
    daily_budget: float = Field(ge=0)
    elevenlabs_budget_percent: float | None = Field(None, ge=0, le=100)


class RegisteredLimits(TierLimits):
    monthly_budget: float = Field(ge=0)


class OpenAccessLimits(BaseModel):
    registered: RegisteredLimits
    anonymous: TierLimits
    turns_per_minute: int = Field(ge=1)
    message_max_characters: int = Field(ge=1)
    reply_max_output_tokens: int = Field(ge=16)
    recent_exchanges: int = Field(ge=1)
    daily_new_threads: int = Field(ge=0)
    daily_budget: float = Field(ge=0)
    monthly_budget: float = Field(ge=0)
    elevenlabs_budget_percent: float = Field(ge=0, le=100)


class OpenAccessPricing(BaseModel):
    tts_per_thousand_characters: dict[str, Annotated[float, Field(ge=0)]]

    @field_validator("tts_per_thousand_characters")
    @classmethod
    def validate_tts_models(cls, value: dict[str, float]) -> dict[str, float]:
        # Published API rates; existing deployments can override these explicitly.
        value = {"eleven_v4": 0.08, "eleven_v4_turbo": 0.04, **value}
        missing = {model.value for model in ElevenLabsTTSModel} - value.keys()
        if missing:
            raise ValueError(f"Missing prices for {', '.join(sorted(missing))}.")
        return value


class OpenAccessSettings(RedisSettings):
    client_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    public_key: str = Field(min_length=1)
    signing_algorithm: Literal["ES256", "EdDSA"] = "ES256"
    origin: str
    assistant_ids: list[int] = Field(min_length=1)
    free_assistant_id: int
    paused: bool = False
    anonymous_paused: bool = False
    grant_max_age_seconds: int = Field(60, ge=1, le=300)
    launch_code_ttl_seconds: int = Field(60, ge=1, le=300)
    access_token_ttl_seconds: int = Field(600, ge=60, le=3600)
    limits: OpenAccessLimits
    pricing: OpenAccessPricing
    service_tier: Literal["default", "flex", "priority"] = "default"
    input_moderation: bool = True

    @field_validator("origin")
    @classmethod
    def validate_origin(cls, value: str) -> str:
        LoginExchangeSettings.validate_origin(value, "origin")
        return value

    @model_validator(mode="after")
    def validate_free_assistant(self):
        if self.free_assistant_id not in self.assistant_ids:
            raise ValueError("free_assistant_id must be one of assistant_ids")
        return self
