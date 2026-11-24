"""强类型配置加载模块（Pydantic v2 + python-dotenv）。

设计要点：
1. 使用 SecretStr 保护 API Key，防止打印配置或写入日志时意外泄露明文。
2. 环境变量优先于 .env 文件（load_dotenv(override=False)），符合 12-Factor 规范。
3. 所有熔断阈值在启动时即完成强类型校验（Fail-Fast），避免运行时才暴露非法配置。
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, SecretStr


class AgentConfig(BaseModel):
    """Agent 运行时全局配置。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # LLM 接口配置（默认对接 DeepSeek OpenAI 兼容端点）
    api_key: SecretStr = Field(default=SecretStr(""), description="DeepSeek / OpenAI 兼容 API Key")
    base_url: str = Field(default="https://api.deepseek.com", min_length=1)
    model: str = Field(default="deepseek-chat", min_length=1)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)

    # 计费单价（用于本地实时估算费用熔断，单位：USD / 1M tokens）
    input_price_per_1m_usd: float = Field(default=0.27, ge=0.0)
    output_price_per_1m_usd: float = Field(default=1.10, ge=0.0)

    # 熔断与自愈阈值
    max_steps: int = Field(default=20, ge=1, le=200)
    max_cost_usd: float = Field(default=0.50, gt=0.0)
    tool_timeout_sec: float = Field(default=30.0, gt=0.0)
    max_validation_retries: int = Field(default=3, ge=1, le=10)
    loop_repeat_threshold: int = Field(default=3, ge=2, le=20)

    # Trace 日志目录
    trace_dir: Path = Field(default=Path("traces"))

    @property
    def has_api_key(self) -> bool:
        """判断是否已配置非空且非占位符的 API Key。"""
        raw = self.api_key.get_secret_value().strip()
        return bool(raw) and raw != "your_personal_deepseek_api_key_here"

    def estimate_cost_usd(self, prompt_tokens: int, completion_tokens: int) -> float:
        """根据 Token 用量估算单次调用费用（USD）。"""
        input_cost = (prompt_tokens / 1_000_000) * self.input_price_per_1m_usd
        output_cost = (completion_tokens / 1_000_000) * self.output_price_per_1m_usd
        return round(input_cost + output_cost, 8)

    @classmethod
    def from_env(cls, env_file: str | Path | None = ".env") -> AgentConfig:
        """从环境变量与可选 .env 文件构造配置。"""
        if env_file is not None:
            env_path = Path(env_file)
            if env_path.exists():
                load_dotenv(dotenv_path=env_path, override=False)

        return cls(
            api_key=SecretStr(os.getenv("DEEPSEEK_API_KEY", "")),
            base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
            model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
            temperature=float(os.getenv("AGENT_TEMPERATURE", "0.0")),
            max_steps=int(os.getenv("AGENT_MAX_STEPS", "20")),
            max_cost_usd=float(os.getenv("AGENT_MAX_COST_USD", "0.50")),
            tool_timeout_sec=float(os.getenv("AGENT_TOOL_TIMEOUT_SEC", "30")),
            max_validation_retries=int(os.getenv("AGENT_MAX_VALIDATION_RETRIES", "3")),
            loop_repeat_threshold=int(os.getenv("AGENT_LOOP_REPEAT_THRESHOLD", "3")),
            trace_dir=Path(os.getenv("AGENT_TRACE_DIR", "traces")),
        )
