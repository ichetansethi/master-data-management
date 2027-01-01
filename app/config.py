from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    """
    Application settings.
    """

    leads_db_url: str
    app_config_db_url: str
    jwt_secret_key: str
    jwt_algorithm: str
    jwt_access_token_expire_minutes: int

    s3_endpoint_url: str
    s3_poll_interval_seconds: int = 60

    kafka_bootstrap_servers: str = "localhost:9092"
    clickhouse_host: str = "localhost"
    clickhouse_port: int = 8123
    clickhouse_user: str = "default"
    clickhouse_password: str = "clickhouse"
    clickhouse_database: str = "call_reporting"
    kafka_call_outcomes_topic: str = "call-outcomes"
    kafka_call_outcomes_partitions: int = 3
    kafka_call_outcomes_dlq_topic: str = "call-outcomes-dlq"
    kafka_consumer_group: str = "call-outcomes-clickhouse"
    kafka_consumer_max_records: int = 5000  # events per ClickHouse insert; see docs/scale-test.md

    # Report worker (arq).
    redis_url: str = "redis://localhost:6379/0"
    report_worker_concurrency: int = 2  # each large report can use hundreds of MB in ClickHouse
    report_max_retries: int = 3
    report_timeout_seconds: int = 900
    clickhouse_report_max_memory_mb: int = 3072  # per report query

    # Email delivery. Sending is disabled until smtp_host and smtp_from are set.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_starttls: bool = True
    smtp_batch_size: int = 50  # recipients per message
    email_max_attachment_mb: int = 20

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()