"""공유 단가표(USD, per 1M tokens) + 토큰→비용 계산.

generate_sample.py 등 여러 러너 스크립트가 공용으로 import 한다.
가격 근거: design/research_models_api.md.
"""
from __future__ import annotations

OPENAI_RATES = {
    "gpt-image-2": {"text_in": 5.0, "image_in": 8.0, "image_out": 30.0, "text_out": 0.0},
    # GPT-Image-2.5 (flare=속도 최적화 / sunburst=품질 최적화).
    # 단가는 gpt-image-2 와 완전히 동일하다 → 세 모델의 비용 차이는 오직 '출력 토큰 수'에서만 발생한다.
    # 근거: developers.openai.com/api/docs/pricing 및 각 모델 문서 (2026-09-15 확인)
    "gpt-image-2.5-flare": {"text_in": 5.0, "image_in": 8.0, "image_out": 30.0, "text_out": 0.0},
    "gpt-image-2.5-sunburst": {"text_in": 5.0, "image_in": 8.0, "image_out": 30.0, "text_out": 0.0},
}
GEMINI_RATES = {
    "gemini-3-pro-image": {"input": 2.0, "image_out": 120.0},
    "gemini-3.1-flash-image": {"input": 0.5, "image_out": 60.0},
    # 신규: Nano Banana 2 Lite (2026-06-30). input $0.25 / image-out $30 per 1M.
    "gemini-3.1-flash-lite-image": {"input": 0.25, "image_out": 30.0},
}


def openai_cost(model: str, *, text_in: int, image_in: int, image_out: int, text_out: int = 0) -> float | None:
    """OpenAI 이미지 모델 토큰 → USD. 단가표에 없으면 None."""
    r = OPENAI_RATES.get(model)
    if r is None:
        return None
    return round(
        (text_in * r["text_in"] + image_in * r["image_in"]
         + image_out * r["image_out"] + text_out * r["text_out"]) / 1e6,
        4,
    )


def gemini_cost(model: str, *, prompt_tokens: int, image_out_tokens: int) -> float | None:
    """Gemini 이미지 모델 토큰 → USD. 단가표에 없으면 None."""
    r = GEMINI_RATES.get(model)
    if r is None:
        return None
    return round((prompt_tokens * r["input"] + image_out_tokens * r["image_out"]) / 1e6, 4)
