from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    telegram_token: str = ""
    openai_api_key: str = ""
    imap_user: str = ""
    imap_password: str = ""
    imap_host: str = "imap.gmail.com"
    admin_chat_id: int | None = None  # gets "trust this sender?" questions; /start shows your id while unset
    bot_email: str = ""  # address users sign up with; per-brand addresses are <local>+<tag>@<domain>

    db_url: str = "sqlite+aiosqlite:///salebot.db"
    newsletter_interval_min: int = 5
    price_check_interval_hours: float = 4
    price_drop_min_pct: float = 1.0
    max_fetch_failures: int = 5
    llm_model: str = "gpt-5-mini"

    @property
    def signup_email(self) -> str:
        return self.bot_email or self.imap_user


@lru_cache
def get_settings() -> Settings:
    return Settings()
