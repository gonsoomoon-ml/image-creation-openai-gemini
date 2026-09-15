"""공용 단가/비용 계산 단위테스트."""
from pricing import GEMINI_RATES, OPENAI_RATES, gemini_cost, openai_cost


def test_openai_cost_gpt_image_2():
    # text_in 100 @ $5, image_in 500 @ $8, image_out 4000 @ $30 (per 1M)
    c = openai_cost("gpt-image-2", text_in=100, image_in=500, image_out=4000)
    assert c == round((100 * 5 + 500 * 8 + 4000 * 30) / 1e6, 4)


def test_gemini_cost_flash_lite_new_model():
    # 신규 모델: input 100 @ $0.25, image-out 1120 @ $30 (per 1M) ≈ $0.0336
    c = gemini_cost("gemini-3.1-flash-lite-image", prompt_tokens=100, image_out_tokens=1120)
    assert c == round((100 * 0.25 + 1120 * 30.0) / 1e6, 4)
    assert c == 0.0336


def test_flash_lite_registered():
    assert GEMINI_RATES["gemini-3.1-flash-lite-image"] == {"input": 0.25, "image_out": 30.0}


def test_unknown_model_returns_none():
    assert openai_cost("nope", text_in=1, image_in=1, image_out=1) is None
    assert gemini_cost("nope", prompt_tokens=1, image_out_tokens=1) is None
