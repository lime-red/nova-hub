"""
Centralized configuration management for Nova Hub

Loads configuration from config.toml and provides typed access via Pydantic.
"""

import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import toml
from pydantic import BaseModel, ConfigDict
from pydantic_settings import BaseSettings


class ServerConfig(BaseModel):
    """Server configuration"""
    host: str = "0.0.0.0"
    port: int = 8000
    data_dir: str = "./data"
    environment: str = "production"
    # The address sysops reach the hub at, e.g. "https://hub.example.com". It
    # goes into claim links and the config files they hand out. Unset, it is
    # taken from the request, which is wrong behind a proxy that does not pass
    # X-Forwarded-Proto.
    public_url: Optional[str] = None


class HubConfig(BaseModel):
    """Hub identification"""
    bbs_name: str = "Nova Hub"
    bbs_index: str = "01"
    # Location lines for the hub's own entry in generated nodelists. The
    # hub's FidoNet address is not here because it differs per league; it
    # lives on League.hub_fidonet_address.
    city: str = ""
    state: str = ""
    country: str = ""


class ProcessingConfig(BaseModel):
    """Packet processing configuration"""
    # A run waits until uploads have been quiet this many seconds, so the rest
    # of a client's sync joins the same run; but never longer than
    # settle_max_seconds, so a steady stream still gets processed.
    # See processing_service._settle.
    settle_seconds: int = 5
    settle_max_seconds: int = 60
    # Days of bulk content to keep. Dosemu transcripts and generated file bodies
    # older than this are dropped; the rows themselves, and every count on them,
    # are kept. 0 disables the pass. See backend/services/retention_service.py.
    retention_days: int = 30
    retention_batch_size: int = 500
    # Days to keep a delivered Immortal Barons packet, its row and its file
    # (#210). A packet still waiting for its board is kept however old. 0 keeps
    # them all. retention_days 0 turns this off too.
    packet_retention_days: int = 14
    # Days of processing runs to keep one by one. Older runs are counted into
    # one row per day (and per league), then deleted (#223). 0 keeps them all.
    run_history_days: int = 90


class DosemuConfig(BaseModel):
    """Dosemu configuration"""
    dosemu_path: str = "/usr/bin/dosemu"
    config_dir: str = "./dosemu_configs"
    capture_output: bool = True
    timeout: int = 300
    # TERM passed to dosemu. It refuses to start under TERM=dumb, which is what
    # `script` supplies when the hub has no controlling terminal.
    term: str = "linux"


class DatabaseConfig(BaseModel):
    """Database configuration"""
    path: str = "./data/nova-hub.db"


class SecurityConfig(BaseModel):
    """Security configuration"""
    jwt_secret: str = "change-me-in-production"
    # A console session lasts this long without use, and is renewed while in
    # use, up to session_max_days after the login (#411).
    jwt_expiry_hours: int = 24
    session_max_days: int = 14
    max_upload_size_bytes: int = 10 * 1024 * 1024  # 10 MB
    min_password_length: int = 12
    cookie_secure: bool = True
    # Peers whose X-Forwarded-For / -Host / -Proto the hub believes: the reverse
    # proxy in front of it. Anyone else could write those headers themselves.
    trusted_proxies: list[str] = ["127.0.0.1", "::1"]


class IdentityConfig(BaseModel):
    """Sysop sign-in through an identity provider. See backend/services/identity_provider.py.

    Off unless provider is set. The local username/password login stays either
    way, as the hub operator's break-glass.
    """
    provider: str = ""  # "" (off) or "workos"
    client_id: str = ""
    api_key: str = ""
    # The WorkOS API. Tests point it at the local emulator (`workos emulate`).
    api_base: str = "https://api.workos.com"


class RateLimitingConfig(BaseModel):
    """Rate limiting configuration"""
    enabled: bool = True
    auth_attempts_per_minute: int = 10
    auth_lockout_seconds: int = 300


class EmailAlertConfig(BaseModel):
    """SMTP email alerting configuration"""
    enabled: bool = False
    smtp_host: str = "localhost"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    from_address: str = "nova-hub@localhost"
    to_addresses: List[str] = []
    use_tls: bool = True
    timeout: int = 10


class WebhookAlertConfig(BaseModel):
    """Webhook alerting configuration"""
    enabled: bool = False
    url: str = ""
    secret: str = ""  # HMAC-SHA256 signing secret; empty disables signing
    timeout_seconds: int = 10
    retry_attempts: int = 3


class AlertingConfig(BaseModel):
    """Out-of-band alert delivery configuration"""
    enabled: bool = False
    email: EmailAlertConfig = EmailAlertConfig()
    webhook: WebhookAlertConfig = WebhookAlertConfig()


class Config(BaseModel):
    """Main configuration container"""
    server: ServerConfig = ServerConfig()
    hub: HubConfig = HubConfig()
    processing: ProcessingConfig = ProcessingConfig()
    dosemu: DosemuConfig = DosemuConfig()
    database: DatabaseConfig = DatabaseConfig()
    security: SecurityConfig = SecurityConfig()
    rate_limiting: RateLimitingConfig = RateLimitingConfig()
    identity: IdentityConfig = IdentityConfig()
    alerting: AlertingConfig = AlertingConfig()

    # Raw config for accessing per-league dosemu settings
    _raw: Dict[str, Any] = {}

    model_config = ConfigDict(arbitrary_types_allowed=True)

    def get(self, key: str, default: Any = None) -> Any:
        """Dictionary-style access for backwards compatibility"""
        parts = key.split(".")
        current = self._raw
        for part in parts:
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return default
        return current


# Global config instance
_config: Optional[Config] = None


def default_config_path() -> str:
    """config.toml in the working directory, unless NOVA_HUB_CONFIG names another file."""
    return os.environ.get("NOVA_HUB_CONFIG", "config.toml")


def load_config(config_path: Optional[str] = None) -> Config:
    """Load configuration from TOML file"""
    global _config

    raw_config = toml.load(config_path or default_config_path())

    alerting_raw = dict(raw_config.get("alerting", {}))
    email_raw = dict(alerting_raw.get("email", {}))
    webhook_raw = dict(alerting_raw.get("webhook", {}))
    alerting_base = {k: v for k, v in alerting_raw.items() if k not in ("email", "webhook")}

    _config = Config(
        server=ServerConfig(**raw_config.get("server", {})),
        hub=HubConfig(**raw_config.get("hub", {})),
        processing=ProcessingConfig(**raw_config.get("processing", {})),
        dosemu=DosemuConfig(**raw_config.get("dosemu", {})),
        database=DatabaseConfig(**raw_config.get("database", {})),
        security=SecurityConfig(**raw_config.get("security", {})),
        rate_limiting=RateLimitingConfig(**raw_config.get("rate_limiting", {})),
        identity=IdentityConfig(**raw_config.get("identity", {})),
        alerting=AlertingConfig(
            **alerting_base,
            email=EmailAlertConfig(**email_raw),
            webhook=WebhookAlertConfig(**webhook_raw),
        ),
    )
    _config._raw = raw_config

    return _config


def get_config() -> Config:
    """Get the current config instance, loading if necessary"""
    global _config
    if _config is None:
        _config = load_config()
    return _config


# Expose config as module-level variable for convenience
# This will be initialized when the module is imported from main.py
config: Config = None  # type: ignore


def init_config(config_path: Optional[str] = None) -> Config:
    """Initialize the global config instance"""
    global config
    config = load_config(config_path)
    return config
