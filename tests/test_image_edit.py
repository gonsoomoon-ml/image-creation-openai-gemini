"""이미지 편집 유틸 단위테스트."""
from PIL import Image

from image_edit import gemini_aspect, load_input_rgb, openai_size, to_openai_mask


def test_to_openai_mask_alpha(tmp_path):
    # 좌 픽셀 흰(편집), 우 픽셀 검(유지) 인 2x1 마스크
    m = Image.new("L", (2, 1))
    m.putpixel((0, 0), 255)
    m.putpixel((1, 0), 0)
    p = tmp_path / "mask.jpg"
    m.save(p)

    out = Image.open(to_openai_mask(p)).convert("RGBA")
    assert out.getpixel((0, 0))[3] == 0     # 흰 → 투명 → 편집 영역
    assert out.getpixel((1, 0))[3] == 255   # 검 → 불투명 → 유지 영역


def test_openai_size_auto_portrait():
    assert openai_size(800, 1200, "auto") == "1024x1536"


def test_openai_size_auto_landscape():
    assert openai_size(1200, 800, "auto") == "1536x1024"


def test_openai_size_auto_square():
    assert openai_size(1000, 1000, "auto") == "1024x1024"


def test_openai_size_explicit_overrides_input():
    assert openai_size(1200, 800, "1:1") == "1024x1024"


def test_gemini_aspect_portrait():
    assert gemini_aspect(800, 1200, "auto") == "3:4"


def test_load_input_rgb_flattens_alpha_to_white(tmp_path):
    # 좌: 완전 투명, 우: 불투명 빨강 인 2x1 RGBA 이미지
    im = Image.new("RGBA", (2, 1), (0, 0, 0, 0))
    im.putpixel((1, 0), (255, 0, 0, 255))
    p = tmp_path / "in.png"
    im.save(p)

    out = load_input_rgb(p)
    assert out.mode == "RGB"
    assert out.getpixel((0, 0)) == (255, 255, 255)  # 투명 → 흰 배경
    assert out.getpixel((1, 0)) == (255, 0, 0)      # 불투명 → 색 유지
