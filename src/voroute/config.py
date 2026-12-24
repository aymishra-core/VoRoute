"""Settings loaded from the environment. Provider credentials may be empty. SESSION_SECRET may not."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    deepgram_api_key: str = ""
    elevenlabs_api_key: str = ""
    # Empty skips the LLM fallback. An UNCLEAR keyword result then stays UNCLEAR.
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"
    elevenlabs_voice_id: str = "0h0djH5IqUoVaa1Pnuq7"
    # Robust delivery. High stability and similarity; style stays low.
    elevenlabs_stability: float = 0.85
    elevenlabs_similarity: float = 0.90
    elevenlabs_style: float = 0.0
    elevenlabs_speaker_boost: bool = True
    # Below 1.0 for a measured delivery. Flash accepts 0.7–1.2.
    elevenlabs_speed: float = 0.9
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_number: str = ""
    # On unless a deployment sets this false. Tests turn it off; production does not.
    twilio_validate_signature: bool = True
    public_base_url: str = ""
    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket: str = ""
    r2_endpoint: str = ""
    voroute_api_key: str = ""
    tick_token: str = ""
    # Inclusive start, exclusive end, in calling_tz. 09:00–20:00 IST by default.
    calling_hours_start: int = 9
    calling_hours_end: int = 20
    calling_tz: str = "Asia/Kolkata"
    database_url: str = "sqlite:///voroute.db"
    session_secret: str


settings = Settings()
