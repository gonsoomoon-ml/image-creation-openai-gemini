"""이미지 편집 공용 유틸: 입력 RGB 로드, 마스크 포맷 변환, aspect→크기 매핑.

모두 순수 함수(부작용 없음)라 단위테스트로 검증된다.
generate_sample.py 등 여러 러너 스크립트가 공용으로 사용.
"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image


def load_input_rgb(path: Path) -> Image.Image:
    """입력 이미지를 RGB(흰 배경 합성)로 로드. 편집 시 alpha 가 마스크로 오인되는 것 방지."""
    im = Image.open(path).convert("RGBA")
    bg = Image.new("RGB", im.size, "white")
    bg.paste(im, mask=im.split()[3])
    return bg


def to_openai_mask(mask_path: Path) -> BytesIO:
    """고객 마스크(흰=편집/검=유지, 불투명)를 OpenAI images.edit 용 RGBA PNG 로 변환.

    OpenAI 는 mask 의 '투명(alpha=0) 픽셀'을 편집 대상으로 본다.
    따라서 흰(>=128) → alpha 0(투명, 편집), 검(<128) → alpha 255(불투명, 유지)로 만든다.
    반환: name='mask.png' 인 BytesIO (SDK 가 파일명/MIME 추론).
    """
    m = Image.open(mask_path).convert("L")
    alpha = m.point(lambda v: 0 if v >= 128 else 255)
    rgba = Image.new("RGBA", m.size, (0, 0, 0, 0))
    rgba.putalpha(alpha)
    buf = BytesIO()
    rgba.save(buf, format="png")
    buf.name = "mask.png"
    buf.seek(0)
    return buf


_OPENAI_SIZES = {"square": "1024x1024", "landscape": "1536x1024", "portrait": "1024x1536"}
_GEMINI_RATIOS = {"square": "1:1", "landscape": "4:3", "portrait": "3:4"}


def _orient(width: int, height: int, aspect: str) -> str:
    """aspect 지정 또는 입력 비율로 orientation('square'|'landscape'|'portrait') 판정."""
    if aspect in ("1:1", "square"):
        return "square"
    if aspect in ("4:3", "3:2", "16:9", "landscape"):
        return "landscape"
    if aspect in ("3:4", "2:3", "9:16", "portrait"):
        return "portrait"
    # auto: 입력 비율 (정사각 판정 임계 15%)
    if width >= height * 1.15:
        return "landscape"
    if height >= width * 1.15:
        return "portrait"
    return "square"


def openai_size(width: int, height: int, aspect: str = "auto") -> str:
    """gpt-image-2 허용 크기 문자열로 매핑."""
    return _OPENAI_SIZES[_orient(width, height, aspect)]


def gemini_aspect(width: int, height: int, aspect: str = "auto") -> str:
    """Gemini ImageConfig.aspect_ratio 문자열로 매핑."""
    return _GEMINI_RATIOS[_orient(width, height, aspect)]
