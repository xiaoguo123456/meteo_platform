from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "全球天气态势浏览器 API"
    data_dir: Path = Path("../data")
    cors_origins: str = "http://localhost:5173"
    # 线上对外标准源站地址（如 https://meteo.weishenai.cn），防止 X-Forwarded-Host 伪造污染 CLI 安装脚本。
    public_origin: str = ""
    # 进程角色：all（默认单进程兼容）、web（仅 API + 轻量内存预热）、worker（仅重型磁盘/SQLite 后台同步）。
    role: str = "all"
    # 站点预测统一走本机自部署 Open-Meteo，不直接让浏览器访问上游。
    open_meteo_base_url: str = "http://127.0.0.1:8090/v1/forecast"
    open_meteo_flood_base_url: str = "https://flood-api.open-meteo.com/v1/flood"
    open_meteo_satellite_base_url: Optional[str] = None
    open_meteo_satellite_model: str = "jma_jaxa_himawari"
    grid_sources_enabled: bool = True
    grid_history_url: str = ""
    grid_history_token: SecretStr = SecretStr("")
    grid_limits_url: str = ""
    grid_limits_token: SecretStr = SecretStr("")
    # 仅复用最后一个 72 点气象请求的空余位置（0..71）。设为 0 可按原有点数做对照。
    grid_extra_weather_points: int = Field(default=64, ge=0, le=71)

    model_config = SettingsConfigDict(env_prefix="METEO_", env_file=".env", extra="ignore")

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
