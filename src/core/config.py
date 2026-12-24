from pydantic_settings import (
    BaseSettings,
    DotEnvSettingsSource,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

# Written by the zitadel_seed compose service. It holds the project ID and client ID that the
# local Zitadel generated. It exists only on developer machines, see docs/auth-zitadel.md.
ZITADEL_SEED_FILE = ".zitadel/seed.env"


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

    SEARXNG_URL: str = "http://searxng:8080"

    # The default matches the rabbitmq service in docker-compose.yml.
    RABBITMQ_URL: str = "amqp://albot:albot_local_pw@rabbitmq:5672/"

    # Live run progress (pub/sub only). The default matches the redis service in docker-compose.yml.
    REDIS_URL: str = "redis://redis:6379/0"

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        # First source wins: the seed file beats stale IDs left in the environment or in .env.
        seed_file = DotEnvSettingsSource(settings_cls, env_file=ZITADEL_SEED_FILE)
        return init_settings, seed_file, env_settings, dotenv_settings, file_secret_settings


class LLMSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    LITELLM_PROXY_URL: str
    LITELLM_API_KEY: str
    LITELLM_MODEL: str


settings = Settings()
llm_settings = LLMSettings()
