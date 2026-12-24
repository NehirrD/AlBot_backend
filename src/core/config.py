from pydantic_settings import BaseSettings, SettingsConfigDict

# Real environment variables always win over these files; a later file wins over an earlier one.
# The second file exists only on developer machines: the zitadel_seed compose service writes the
# IDs of the local Zitadel there. See docs/auth-zitadel.md.
ENV_FILES = (".env", ".zitadel/seed.env")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ENV_FILES, extra="ignore")

    ZITADEL_ISSUER: str
    ZITADEL_JWKS_URL: str
    ZITADEL_CLIENT_ID: str
    ZITADEL_PROJECT_ID: (
        str  # Tokenin aud kısmında bulunmalı - yoksa albot için üretilmemiş bri tokendir
    )

    database_url: str
    # DATABASE_URL: str

    SEARXNG_URL: str = "http://searxng:8080"

    # The default matches the rabbitmq service in docker-compose.yml.
    RABBITMQ_URL: str = "amqp://albot:albot_local_pw@rabbitmq:5672/"

    # Live run progress (pub/sub only). The default matches the redis service in docker-compose.yml.
    REDIS_URL: str = "redis://redis:6379/0"


class LLMSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    LITELLM_PROXY_URL: str
    LITELLM_API_KEY: str
    LITELLM_MODEL: str


settings = Settings()
llm_settings = LLMSettings()
