from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "development"
    database_url: str = "sqlite:///./meza.db"
    redis_url: str = "redis://localhost:6379/0"

    jwt_secret: str = "dev-only-secret-change-me"
    # minutes a rider gets from "food ready" to "delivered" before it counts as late
    on_time_minutes: int = 30
    # default kitchen prep estimate shown to the customer at acceptance
    prep_minutes: int = 20

    # Rider pay: share of the delivery fee the customer was charged, and a floor
    # so short hops are still worth accepting. Tune here, not in code.
    rider_pay_share: float = 0.75
    rider_pay_min_ugx: int = 2500

    jwt_access_ttl_min: int = 15
    jwt_refresh_ttl_days: int = 30

    # MTN MoMo (docs/07). Empty keys => payments run in local stub mode.
    mtn_subscription_key: str = ""
    mtn_api_user: str = ""
    mtn_api_key: str = ""
    mtn_callback_host: str = ""
    mtn_target_environment: str = "sandbox"
    mtn_base_url: str = "https://sandbox.momodeveloper.mtn.com"

    sms_adapter: str = "stub"


@lru_cache
def get_settings() -> Settings:
    return Settings()
