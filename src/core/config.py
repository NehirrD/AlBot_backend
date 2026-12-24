from pydantic_settings import BaseSettings, SettingsConfigDict

# Real environment variables always win over these files; a later file wins over an earlier one.
# The second file exists only on developer machines: the zitadel_seed compose service writes the
# IDs of the local Zitadel there. See docs/auth-zitadel.md.
ENV_FILES = (".env", ".zitadel/seed.env")


class Settings(BaseSettings):
    # hide_input_in_errors: a startup error must not print parts of the secrets it did receive.
    model_config = SettingsConfigDict(env_file=ENV_FILES, extra="ignore", hide_input_in_errors=True)

    ZITADEL_ISSUER: str
    ZITADEL_JWKS_URL: str
    ZITADEL_CLIENT_ID: str
    ZITADEL_PROJECT_ID: (
        str  # Tokenin aud kısmında bulunmalı - yoksa albot için üretilmemiş bri tokendir
    )

    # Browser origins that may call the API. In `.env` write it as a JSON list:
    # CORS_ORIGINS=["http://localhost:5173"]
    CORS_ORIGINS: list[str] = ["http://localhost:5173"]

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
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    LITELLM_PROXY_URL: str
    LITELLM_API_KEY: str
    LITELLM_MODEL: str


settings = Settings()
llm_settings = LLMSettings()
