"""GPT-Image-2.5 (flare / sunburst) 추가에 대한 순수 로직 테스트.

네트워크를 타지 않는 부분만 검증한다: 단가 계산, 모델→provider 매핑,
--models 파싱, usage.json 병합(기존 행 보존), montage 라벨.
"""
import json

import pytest

import generate_sample as gs
import make_montage as mm
from pricing import openai_cost

NEW_MODELS = ["gpt-image-2.5-flare", "gpt-image-2.5-sunburst"]

# 실측 토큰 예시(cat-fullbody 의 gpt-image-2 실행값과 같은 스케일)
TOKENS = dict(text_in=130, image_in=800, image_out=7000, text_out=0)


@pytest.mark.parametrize("model", NEW_MODELS)
def test_단가표에_신규모델이_있다(model):
    """단가표에 없으면 openai_cost 가 None 을 돌려주고 비용이 n/a 로 표시된다."""
    assert openai_cost(model, **TOKENS) is not None


@pytest.mark.parametrize("model", NEW_MODELS)
def test_신규모델_단가는_gpt_image_2와_동일(model):
    """공식 문서 기준 세 모델의 per-token 단가가 같다 → 같은 토큰이면 같은 비용."""
    assert openai_cost(model, **TOKENS) == openai_cost("gpt-image-2", **TOKENS)


@pytest.mark.parametrize("model", NEW_MODELS)
def test_모델이_provider에_등록되어_있다(model):
    """load_cases() 가 MODEL_PROVIDER 로 검증하므로 미등록이면 케이스 실행이 거부된다."""
    assert model in gs.MODEL_PROVIDER
    assert gs.MODEL_PROVIDER[model] in gs.PROVIDERS


def test_기본모델세트는_그대로다():
    """DEFAULT_MODELS 에 신규 모델을 넣으면 기존 워크플로가 4종에 재과금된다."""
    for model in NEW_MODELS:
        assert model not in gs.DEFAULT_MODELS


def test_models_플래그_파싱():
    assert gs._parse_models_flag(["--models=a,b"]) == ["a", "b"]
    assert gs._parse_models_flag(["--models= a , b "]) == ["a", "b"]
    assert gs._parse_models_flag(["cat-fullbody"]) is None


def test_usage_병합이_기존행을_보존한다(tmp_path):
    """회귀 방지: 신규 2종만 돌려도 기존 4종 결과가 지워지면 안 된다."""
    existing = [
        {"model": "gpt-image-2", "est_cost_usd": 0.21},
        {"model": "gemini-3-pro-image", "est_cost_usd": 0.135},
    ]
    (tmp_path / "usage.json").write_text(json.dumps(existing), encoding="utf-8")

    gs._merge_usage(tmp_path, [{"model": "gpt-image-2.5-flare", "est_cost_usd": 0.19}])

    merged = json.loads((tmp_path / "usage.json").read_text(encoding="utf-8"))
    names = {r["model"] for r in merged}
    assert names == {"gpt-image-2", "gemini-3-pro-image", "gpt-image-2.5-flare"}


def test_montage_라벨이_실제_모델명을_쓴다():
    """라벨이 OPENAI_MODEL 로 하드코딩되면 flare 결과가 'gpt-image-2' 로 오표기된다."""
    row = {"model": "gpt-image-2.5-flare", "provider": "openai", "quality": "high"}
    assert mm._label_of(row) == "gpt-image-2.5-flare (high)"


def test_montage_품질변형_라벨은_기존대로():
    row = {"model": "gpt-image-2-low", "provider": "openai", "quality": "low"}
    assert mm._label_of(row) == "gpt-image-2 (low)"


def test_montage가_프록시행을_버리지_않는다():
    """provider 가 openai/gemini 가 아니면 montage 에서 행이 통째로 사라진다."""
    row = {"model": "gpt-image-2.5-flare", "provider": "openai", "endpoint": "proxy"}
    assert mm._provider_of(row) == "openai"


# ── quality 사다리: gpt-image-2 는 3단, GPT-Image-2.5 는 xhigh/max 추가 ──────────

def test_모델별_지원_quality가_정의되어_있다():
    for model in [gs.OPENAI_IMAGE_MODEL, *NEW_MODELS]:
        assert model in gs.MODEL_QUALITIES


def test_gpt_image_2는_max를_지원하지_않는다():
    """사다리가 다르므로 모델별로 검증해야 한다. 아니면 max 요청이 API 에서 실패한다."""
    assert "max" not in gs.MODEL_QUALITIES[gs.OPENAI_IMAGE_MODEL]
    assert "xhigh" not in gs.MODEL_QUALITIES[gs.OPENAI_IMAGE_MODEL]


@pytest.mark.parametrize("model", NEW_MODELS)
def test_신규모델은_xhigh_max를_지원한다(model):
    assert {"xhigh", "max"} <= set(gs.MODEL_QUALITIES[model])


def test_지원하지_않는_quality는_거부된다():
    bad = gs._invalid_quality_pairs([gs.OPENAI_IMAGE_MODEL], ["max"])
    assert bad == [(gs.OPENAI_IMAGE_MODEL, "max")]


def test_지원하는_조합은_통과한다():
    assert gs._invalid_quality_pairs(NEW_MODELS, ["high", "max"]) == []


@pytest.mark.parametrize("label,expected", [
    ("gpt-image-2.5-flare-max", "gpt-image-2.5-flare"),
    ("gpt-image-2.5-flare-xhigh", "gpt-image-2.5-flare"),
    ("gpt-image-2-low", "gpt-image-2"),
    ("gpt-image-2.5-sunburst", "gpt-image-2.5-sunburst"),
])
def test_montage가_quality접미사를_정확히_떼어낸다(label, expected):
    """'-xhigh' 가 '-high' 로 잘못 매칭되면 모델명이 망가진다."""
    assert mm._base_model_of({"model": label}) == expected
