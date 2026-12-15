import json
from pathlib import Path

import pytest

from agent_harness.config import AgentConfig, LLMProvider
from scripts.paid_probe import (
    ARMS, COMMON, LIMIT_CNY, LIMIT_TOKENS, MAX_INPUT, MAX_OUTPUT, PROVIDERS, check_budget,
)


def test_independent_endpoints_and_unchanged_default():
    default = AgentConfig()
    assert default.provider == LLMProvider.DEEPSEEK
    assert default.estimate_cost_cny(1980, 127) is None
    assert default.estimate_cost_usd(1980, 127) == pytest.approx(0.0006743)
    ark = default.with_provider("ark")
    silicon = default.with_provider("siliconflow")
    assert (ark.model, ark.base_url) == (
        "doubao-seed-2-0-mini-260428", "https://ark.cn-beijing.volces.com/api/v3")
    assert (silicon.model, silicon.base_url) == (
        "Qwen/Qwen3-30B-A3B-Instruct-2507", "https://api.siliconflow.cn/v1")
    assert not ark.has_api_key and not silicon.has_api_key
    assert ark.estimate_cost_cny(1980, 127) == pytest.approx(0.00065)
    assert silicon.estimate_cost_cny(1980, 127) == pytest.approx(0.0017416)
    assert silicon.estimate_cost_cny(1980, 127, 1980) == silicon.estimate_cost_cny(1980, 127)


@pytest.mark.parametrize("size,factor", [(32768, 1), (32769, 2), (131072, 2), (131073, 4)])
def test_ark_input_tiers_include_cache_hits(size, factor):
    cfg = AgentConfig(provider="ark")
    cny = cfg.estimate_cost_cny(size, 127, size - 1)
    assert cny == pytest.approx((0.20 + (size - 1) * 0.04 + 254) * factor / 1_000_000)
    assert cfg.estimate_cost_usd(size, 127, size - 1) == round(cny / cfg.budget_cny_per_usd, 8)
    with pytest.raises(ValueError):
        cfg.estimate_cost_cny(size, 127, size + 1)


def test_pairing_changes_one_setting_only():
    assert len(PROVIDERS) * len(ARMS) == 10
    assert ARMS["smoke"][0] == "task_real_06"
    for left, right, setting in (
        ("reminder-off", "reminder-on", "progress_reminder"),
        ("compact", "retain", "retain_observation_chars"),
    ):
        assert ARMS[left][0] == ARMS[right][0]
        a, b = ({**COMMON, **ARMS[name][1]} for name in (left, right))
        assert {k for k in a if a[k] != b[k]} == {setting}
        assert a["enable_observation_masking"] and not a["enable_memory"]


@pytest.mark.parametrize("provider", PROVIDERS)
def test_prepaid_budget_reserves_before_sending(provider):
    cfg = AgentConfig(provider=provider)
    reserve = check_budget([], cfg)
    assert reserve == cfg.estimate_cost_cny(MAX_INPUT, MAX_OUTPUT)
    assert reserve < 0.23
    # 只使用旧实验的真实用量检查总量熔断，不重发请求。
    previous = Path(__file__).resolve().parents[1] / "benchmarks_real/results/20261214/trials.json"
    old = json.loads(previous.read_text(encoding="utf8"))
    calls = []
    for r in old:
        if sum(c["total_tokens"] for c in calls) + MAX_INPUT + MAX_OUTPUT > LIMIT_TOKENS:
            break
        check_budget(calls, cfg)
        calls.append(dict(total_tokens=r["tokens"], cost_cny=0))
    with pytest.raises(RuntimeError):
        check_budget(calls, cfg)
    with pytest.raises(RuntimeError):
        check_budget([dict(total_tokens=0, cost_cny=LIMIT_CNY - reserve + 0.0001)], cfg)
    with pytest.raises(ValueError):
        check_budget([], AgentConfig())
