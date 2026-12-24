from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ZITADEL_ISSUER: str
    ZITADEL_JWKS_URL: str
    ZITADEL_CLIENT_ID: str
    ZITADEL_PROJECT_ID: (
        str  # Tokenin aud kısmında bulunmalı - yoksa albot için üretilmemiş bri tokendir
    )

    database_url: str
    # DATABASE_URL: str

    # No defaults for addresses and credentials: a missing variable must stop the app at startup.
    # docker-compose.yml sets the local values; docs/docker.md lists every variable.
    SEARXNG_URL: str

    CRAWL4AI_URL: str
    CRAWL4AI_API_TOKEN: str

    RABBITMQ_URL: str

    # Live run progress (pub/sub only).
    REDIS_URL: str


class LLMSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    LITELLM_PROXY_URL: str
    LITELLM_API_KEY: str
    LITELLM_MODEL: str


settings = Settings()
llm_settings = LLMSettings()
