from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from shared import defaults as DEFAULTS


class ProcessingConfig(BaseModel):
    num_segments_to_input_to_prompt: int
    max_overlap_segments: int = Field(
        default=DEFAULTS.PROCESSING_MAX_OVERLAP_SEGMENTS,
        ge=0,
        description="Maximum number of previously identified segments carried into the next prompt.",
    )

    @model_validator(mode="after")
    def validate_overlap_limits(self) -> ProcessingConfig:
        assert self.max_overlap_segments <= self.num_segments_to_input_to_prompt, (
            "max_overlap_segments must be <= num_segments_to_input_to_prompt"
        )
        return self


class OutputConfig(BaseModel):
    fade_ms: int
    min_ad_segement_separation_seconds: int
    min_ad_segment_length_seconds: int
    min_confidence: float

    @property
    def min_ad_segment_separation_seconds(self) -> int:
        """Backwards-compatible alias for the misspelled config field."""
        return self.min_ad_segement_separation_seconds

    @min_ad_segment_separation_seconds.setter
    def min_ad_segment_separation_seconds(self, value: int) -> None:
        self.min_ad_segement_separation_seconds = value


WhisperConfigTypes = Literal["remote", "local", "test", "groq"]


class TestWhisperConfig(BaseModel):
    whisper_type: Literal["test"] = "test"


class RemoteWhisperConfig(BaseModel):
    whisper_type: Literal["remote"] = "remote"
    base_url: str = DEFAULTS.WHISPER_REMOTE_BASE_URL
    api_key: str
    language: str = DEFAULTS.WHISPER_REMOTE_LANGUAGE
    model: str = DEFAULTS.WHISPER_REMOTE_MODEL
    timeout_sec: int = DEFAULTS.WHISPER_REMOTE_TIMEOUT_SEC
    chunksize_mb: int = DEFAULTS.WHISPER_REMOTE_CHUNKSIZE_MB


class GroqWhisperConfig(BaseModel):
    whisper_type: Literal["groq"] = "groq"
    api_key: str
    language: str = DEFAULTS.WHISPER_GROQ_LANGUAGE
    model: str = DEFAULTS.WHISPER_GROQ_MODEL
    max_retries: int = DEFAULTS.WHISPER_GROQ_MAX_RETRIES


class LocalWhisperConfig(BaseModel):
    whisper_type: Literal["local"] = "local"
    model: str = DEFAULTS.WHISPER_LOCAL_MODEL


class Config(BaseModel):
    llm_api_key: str | None = Field(default=None)
    llm_model: str = Field(default=DEFAULTS.LLM_DEFAULT_MODEL)
    openai_base_url: str | None = None
    openai_max_tokens: int = DEFAULTS.OPENAI_DEFAULT_MAX_TOKENS
    openai_timeout: int = DEFAULTS.OPENAI_DEFAULT_TIMEOUT_SEC
    # Optional: Rate limiting controls
    llm_max_concurrent_calls: int = Field(
        default=DEFAULTS.LLM_DEFAULT_MAX_CONCURRENT_CALLS,
        description="Maximum concurrent LLM calls to prevent rate limiting",
    )
    llm_max_retry_attempts: int = Field(
        default=DEFAULTS.LLM_DEFAULT_MAX_RETRY_ATTEMPTS,
        description="Maximum retry attempts for failed LLM calls",
    )
    llm_max_input_tokens_per_call: int | None = Field(
        default=DEFAULTS.LLM_MAX_INPUT_TOKENS_PER_CALL,
        description="Maximum input tokens per LLM call to stay under API limits",
    )
    # Token-based rate limiting
    llm_enable_token_rate_limiting: bool = Field(
        default=DEFAULTS.LLM_ENABLE_TOKEN_RATE_LIMITING,
        description="Enable client-side token-based rate limiting",
    )
    llm_max_input_tokens_per_minute: int | None = Field(
        default=DEFAULTS.LLM_MAX_INPUT_TOKENS_PER_MINUTE,
        description="Override default tokens per minute limit for the model",
    )
    enable_boundary_refinement: bool = Field(
        default=DEFAULTS.ENABLE_BOUNDARY_REFINEMENT,
        description="Enable LLM-based ad boundary refinement for improved precision (consumes additional LLM tokens)",
    )
    enable_word_level_boundary_refinder: bool = Field(
        default=DEFAULTS.ENABLE_WORD_LEVEL_BOUNDARY_REFINDER,
        description="Enable word-level (heuristic-timed) ad boundary refinement",
    )
    llm_service_tier: str = Field(
        default=DEFAULTS.LLM_SERVICE_TIER,
        description=(
            "litellm service_tier passed to providers that support it "
            "(OpenAI, Gemini). Values: 'default' (unset), 'flex' (cheaper, "
            "slower, may 429/503 -- the wrapper retries with backoff and "
            "falls back to standard on exhaustion), 'priority' (faster, "
            "pricier), 'auto'. Ignored for providers without service tiers."
        ),
    )
    enable_llm_chapter_fallback_tagging: bool = Field(
        default=DEFAULTS.ENABLE_LLM_CHAPTER_FALLBACK_TAGGING,
        description=(
            "When enabled, LLM processing will preserve embedded chapters or "
            "generate fallback chapter tags from description/transcript."
        ),
    )
    self_promo_action: Literal["cut", "keep"] = Field(
        default=DEFAULTS.SELF_PROMO_ACTION,
        description=(
            "Whether the show's own promotion (its Patreon, merch, tour dates, "
            "credits) is cut. Per-feed override available in feed settings."
        ),
    )
    cross_promo_action: Literal["cut", "keep"] = Field(
        default=DEFAULTS.CROSS_PROMO_ACTION,
        description=(
            "Whether promos and trailers for other shows are cut. Per-feed "
            "override available in feed settings."
        ),
    )
    developer_mode: bool = Field(
        default=False,
        description="Enable developer mode features like test feeds",
    )
    output: OutputConfig
    processing: ProcessingConfig
    server: str | None = Field(
        default=None,
        deprecated=True,
        description="deprecated in favor of request-aware URL generation",
    )
    background_update_interval_minute: int | None = (
        DEFAULTS.APP_BACKGROUND_UPDATE_INTERVAL_MINUTE
    )
    post_cleanup_retention_days: int | None = Field(
        default=DEFAULTS.APP_POST_CLEANUP_RETENTION_DAYS,
        description="Number of days to retain processed post data before cleanup. None disables cleanup.",
    )
    # removed job_timeout
    whisper: (
        LocalWhisperConfig
        | RemoteWhisperConfig
        | TestWhisperConfig
        | GroqWhisperConfig
        | None
    ) = Field(
        default=None,
        discriminator="whisper_type",
    )
    remote_whisper: bool | None = Field(
        default=False,
        deprecated=True,
        description="deprecated in favor of [Remote|Local]WhisperConfig",
    )
    whisper_model: str | None = Field(
        default=DEFAULTS.WHISPER_LOCAL_MODEL,
        deprecated=True,
        description="deprecated in favor of [Remote|Local]WhisperConfig",
    )
    automatically_whitelist_new_episodes: bool = (
        DEFAULTS.APP_AUTOMATICALLY_WHITELIST_NEW_EPISODES
    )
    number_of_episodes_to_whitelist_from_archive_of_new_feed: int = (
        DEFAULTS.APP_NUM_EPISODES_TO_WHITELIST_FROM_ARCHIVE_OF_NEW_FEED
    )
    enable_public_landing_page: bool = DEFAULTS.APP_ENABLE_PUBLIC_LANDING_PAGE
    user_limit_total: int | None = DEFAULTS.APP_USER_LIMIT_TOTAL
    autoprocess_on_download: bool = DEFAULTS.APP_AUTOPROCESS_ON_DOWNLOAD
    cost_rate_per_hour: float = DEFAULTS.APP_COST_RATE_PER_HOUR
    whisper_cost_rate_per_hour: float = DEFAULTS.APP_WHISPER_COST_RATE_PER_HOUR
    log_max_mb: int = Field(
        default=DEFAULTS.APP_LOG_MAX_MB,
        description="Rotate app.log when it reaches this size in MB. 0 turns rotation off.",
    )
    log_backup_count: int = Field(
        default=DEFAULTS.APP_LOG_BACKUP_COUNT,
        description="Number of rotated log files (app.log.1, app.log.2, ...) to keep.",
    )

    def redacted(self) -> Config:
        return self.model_copy(
            update={
                "llm_api_key": "X" * 10,
            },
            deep=True,
        )

    @model_validator(mode="after")
    def validate_whisper_config(self) -> Config:
        new_style = self.whisper is not None

        if new_style:
            self.whisper_model = None
            self.remote_whisper = None
            return self

        # if we have old style, change to the equivalent new style
        if self.remote_whisper:
            assert self.llm_api_key is not None, (
                "must supply api key to use remote whisper"
            )
            self.whisper = RemoteWhisperConfig(
                api_key=self.llm_api_key,
                base_url=self.openai_base_url or "https://api.openai.com/v1",
            )
        else:
            assert self.whisper_model is not None, (
                "must supply whisper model to use local whisper"
            )
            self.whisper = LocalWhisperConfig(model=self.whisper_model)

        self.whisper_model = None
        self.remote_whisper = None

        return self
