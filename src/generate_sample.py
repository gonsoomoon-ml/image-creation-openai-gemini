"""세 모델 이미지 생성/편집(generate·edit) + 토큰 사용량/비용 비교.

cases.toml 에 정의된 테스트 케이스를 읽어, 각 케이스를 지정 모델들로 실행하고
응답의 토큰 사용량으로 예상 비용(USD)을 계산해 표로 출력한다.
결과 이미지/사용량은 outputs/<case-id>/ 아래에 저장된다.

실행:
    uv sync
    cp .env.example .env                              # 그리고 실제 API 키 입력
    uv run python src/generate_sample.py             # 모든 케이스
    uv run python src/generate_sample.py cat-fullbody  # 한 케이스만
    uv run python src/generate_sample.py --list      # 케이스 목록만 (API 호출 없음)
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import tomllib
from io import BytesIO
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types
from openai import OpenAI
from PIL import Image

from pricing import gemini_cost, openai_cost
from image_edit import load_input_rgb

# --- 경로 / 환경 ---
PROJECT_ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = PROJECT_ROOT / "outputs"
CASES_FILE = PROJECT_ROOT / "cases.toml"
load_dotenv(PROJECT_ROOT / ".env")

# 모델 ID 는 .env 에서 읽고, 미설정 시 검증된 기본값(핵심 테스트 세트)을 사용
OPENAI_IMAGE_MODEL = os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-2")
GEMINI_PRO_IMAGE_MODEL = os.getenv("GEMINI_PRO_IMAGE_MODEL", "gemini-3-pro-image")
GEMINI_FLASH_IMAGE_MODEL = os.getenv("GEMINI_FLASH_IMAGE_MODEL", "gemini-3.1-flash-image")
GEMINI_FLASH_LITE_IMAGE_MODEL = os.getenv("GEMINI_FLASH_LITE_IMAGE_MODEL", "gemini-3.1-flash-lite-image")

# GPT-Image-2.5 2종. 공식 OpenAI 모델이며, 기본은 공식 엔드포인트로 호출한다.
# OPENAI_PROXY_BASE_URL 을 설정하면 OpenAI 호환 프록시/게이트웨이를 경유한다.
OPENAI_FLARE_MODEL = os.getenv("OPENAI_FLARE_MODEL", "gpt-image-2.5-flare")
OPENAI_SUNBURST_MODEL = os.getenv("OPENAI_SUNBURST_MODEL", "gpt-image-2.5-sunburst")

# 케이스에 models 미지정 시 쓰는 기본 세트, 그리고 모델→제공자 매핑.
# 주의: GPT-Image-2.5 2종은 DEFAULT_MODELS 에 넣지 않는다 — 넣으면 기존 워크플로가
# 케이스마다 6종을 돌려 이미 결과가 있는 4종에 재과금된다. --models= 로 명시 선택할 것.
DEFAULT_MODELS = [OPENAI_IMAGE_MODEL, GEMINI_PRO_IMAGE_MODEL, GEMINI_FLASH_IMAGE_MODEL, GEMINI_FLASH_LITE_IMAGE_MODEL]
MODEL_PROVIDER = {
    OPENAI_IMAGE_MODEL: "openai",
    GEMINI_PRO_IMAGE_MODEL: "gemini",
    GEMINI_FLASH_IMAGE_MODEL: "gemini",
    GEMINI_FLASH_LITE_IMAGE_MODEL: "gemini",
    OPENAI_FLARE_MODEL: "openai_proxy",
    OPENAI_SUNBURST_MODEL: "openai_proxy",
}

# 프록시 요청 한도(기본 분당 5회 가정). 순차 실행이라 동시 요청 제한은 자연히 지켜지므로
# 호출 간 최소 간격만 강제한다. 고화질 생성은 보통 이보다 오래 걸려 실제로는 거의 대기하지 않는다.
PROXY_MIN_INTERVAL_SEC = 12.0
_proxy_last_call = 0.0


def _get_key(*names: str) -> str:
    """환경 변수에서 API 키를 읽는다. 비어 있거나 플레이스홀더면 안내 후 예외."""
    for name in names:
        value = os.getenv(name, "").strip()
        if value and not value.startswith("your_"):
            return value
    raise ValueError(
        f"환경 변수 {' 또는 '.join(names)} 가 설정되지 않았습니다. "
        ".env 파일에 실제 키를 넣어주세요 (.env.example 참고)."
    )


def _fmt_cost(cost: float | None) -> str:
    """예상 비용을 표시 문자열로. 단가표에 없는 모델이면 'n/a'."""
    return f"${cost:.4f}" if cost is not None else "n/a (단가표 없음)"


def load_cases() -> list[dict]:
    """cases.toml 을 읽어 케이스 목록을 반환. 기본 검증 포함(호출 전 fail-fast)."""
    if not CASES_FILE.exists():
        raise FileNotFoundError(f"{CASES_FILE} 가 없습니다. cases.toml 을 만들어 주세요.")
    cases = tomllib.loads(CASES_FILE.read_text(encoding="utf-8")).get("case", [])
    seen: set[str] = set()
    for c in cases:
        cid = c.get("id")
        if not cid:
            raise ValueError("각 [[case]] 에는 id 가 필요합니다.")
        if cid in seen:
            raise ValueError(f"중복된 case id: {cid}")
        seen.add(cid)
        if c.get("type") not in ("edit", "generate"):
            raise ValueError(f"[{cid}] type 은 'edit' 또는 'generate' 여야 합니다.")
        if not c.get("prompt"):
            raise ValueError(f"[{cid}] prompt 가 필요합니다.")
        if c["type"] == "edit" and not c.get("image"):
            raise ValueError(f"[{cid}] edit 케이스에는 image 가 필요합니다.")
        for m in c.get("models", DEFAULT_MODELS):
            if m not in MODEL_PROVIDER:
                raise ValueError(
                    f"[{cid}] 알 수 없는 모델 '{m}'. 사용 가능: {list(MODEL_PROVIDER)}"
                )
    return cases


def _openai_image(client: OpenAI, model: str, prompt: str, image_path: Path | None, out_dir: Path,
                  quality: str = "high", label: str | None = None, endpoint: str = "official") -> dict:
    """OpenAI 호환 이미지 호출의 공통 본체. client 만 갈아끼우면 공식/프록시 양쪽에 쓴다.

    image_path 있으면 편집(images.edit), 없으면 생성(images.generate).
    quality 는 출력 토큰 수를 바꿔 비용·소요시간을 함께 좌우한다
    (gpt-image-2: low|medium|high / GPT-Image-2.5: +xhigh|max|auto).
    label 을 주면 그 이름으로 저장(품질 변형 비교용, 예: gpt-image-2-low)."""
    if image_path is not None:
        buf = BytesIO()
        load_input_rgb(image_path).save(buf, format="png")
        buf.name = "input.png"   # SDK 가 파일명/MIME 추론하도록
        buf.seek(0)
        resp = client.images.edit(
            model=model, image=buf, prompt=prompt,
            size="1024x1024",   # gpt-image-2: 1024x1024 / 1536x1024 / 1024x1536 / auto
            quality=quality,    # low | medium | high (출력 토큰=비용=속도)
            # 주의: gpt-image-2 에는 input_fidelity 를 쓰지 말 것
        )
    else:
        resp = client.images.generate(
            model=model, prompt=prompt, size="1024x1024", quality=quality,
        )
    out_name = label or model
    out_path = out_dir / f"{out_name}.png"
    out_path.write_bytes(base64.b64decode(resp.data[0].b64_json))

    u = resp.usage  # GPT image 모델에만 존재
    out_det = getattr(u, "output_tokens_details", None)
    image_out = getattr(out_det, "image_tokens", None) if out_det else None
    text_out = getattr(out_det, "text_tokens", 0) if out_det else 0
    if image_out is None:
        image_out, text_out = u.output_tokens, 0  # 상세 없으면 전부 이미지로 근사
    in_det = getattr(u, "input_tokens_details", None)
    text_in = getattr(in_det, "text_tokens", u.input_tokens) if in_det else u.input_tokens
    image_in = getattr(in_det, "image_tokens", 0) if in_det else 0

    cost = openai_cost(model, text_in=text_in, image_in=image_in, image_out=image_out, text_out=text_out)
    return {
        # provider 는 '모델 계열', endpoint 는 '어느 주소로 불렀나'. 분리해 두면
        # make_montage 가 프록시 결과도 OpenAI 그룹으로 정상 배치한다.
        "provider": "openai",
        "endpoint": endpoint,
        "model": out_name,
        "quality": quality,
        "path": str(out_path.relative_to(PROJECT_ROOT)),
        "input_tokens": u.input_tokens,
        "output_tokens": u.output_tokens,
        "total_tokens": u.total_tokens,
        "est_cost_usd": cost,
    }


def generate_openai(model: str, prompt: str, image_path: Path | None, out_dir: Path,
                    quality: str = "high", label: str | None = None) -> dict:
    """공식 OpenAI 엔드포인트로 호출(본인 OPENAI_API_KEY 에 과금)."""
    client = OpenAI(api_key=_get_key("OPENAI_API_KEY"))
    return _openai_image(client, model, prompt, image_path, out_dir,
                         quality=quality, label=label, endpoint="official")


def _proxy_pace() -> None:
    """프록시의 분당 요청 한도를 넘지 않도록 직전 호출과의 간격을 확보한다."""
    global _proxy_last_call
    wait = PROXY_MIN_INTERVAL_SEC - (time.monotonic() - _proxy_last_call)
    if wait > 0:
        print(f"    [대기] 분당 5회 제한 준수 — {wait:.1f}s")
        time.sleep(wait)
    _proxy_last_call = time.monotonic()


def generate_openai_proxy(model: str, prompt: str, image_path: Path | None, out_dir: Path,
                          quality: str = "high", label: str | None = None) -> dict:
    """OpenAI 호환 프록시로 호출. 본체 로직은 공식 경로와 완전히 동일하다.

    프록시는 재시도가 꺼져 있는 경우가 많아, 여기서는 429(요청 한도)에 한해 SDK 재시도를 켠다.
    중복 이미지 생성이 걱정되는 구간이므로 재시도 횟수는 최소로 둔다."""
    base_url = os.getenv("OPENAI_PROXY_BASE_URL", "").strip()
    if not base_url:
        raise ValueError(
            "OPENAI_PROXY_BASE_URL 이 설정되지 않았습니다. "
            "프록시 주소를 .env 에 넣거나, 공식 엔드포인트를 쓰려면 이 모델들을 제외하고 실행하세요 (.env.example 참고)."
        )
    _proxy_pace()
    client = OpenAI(api_key=_get_key("OPENAI_PROXY_API_KEY"), base_url=base_url,
                    timeout=320, max_retries=2)
    return _openai_image(client, model, prompt, image_path, out_dir,
                         quality=quality, label=label, endpoint="proxy")


def generate_gemini(model: str, prompt: str, image_path: Path | None, out_dir: Path) -> dict:
    """Gemini 이미지. image_path 있으면 편집(프롬프트+이미지), 없으면 생성(프롬프트만)."""
    client = genai.Client(api_key=_get_key("GOOGLE_API_KEY", "GEMINI_API_KEY"))
    contents = [prompt] if image_path is None else [prompt, load_input_rgb(image_path)]
    resp = client.models.generate_content(
        model=model,
        contents=contents,
        config=types.GenerateContentConfig(
            response_modalities=["TEXT", "IMAGE"],
            image_config=types.ImageConfig(aspect_ratio="1:1", image_size="1K"),
        ),
    )
    out_path = out_dir / f"{model}.png"
    for part in resp.parts:
        if part.inline_data is not None:
            Image.open(BytesIO(part.inline_data.data)).save(out_path)
            break

    um = resp.usage_metadata
    prompt_tokens = um.prompt_token_count or 0
    cand_tokens = um.candidates_token_count or 0
    # candidates 중 IMAGE 모달리티 토큰만 (상세 없으면 candidates 전체로 근사)
    image_out_tokens = cand_tokens
    for d in getattr(um, "candidates_tokens_details", None) or []:
        mod = getattr(d, "modality", None)
        if getattr(mod, "name", str(mod)) == "IMAGE":
            image_out_tokens = d.token_count

    cost = gemini_cost(model, prompt_tokens=prompt_tokens, image_out_tokens=image_out_tokens)
    return {
        "provider": "gemini",
        "model": model,
        "path": str(out_path.relative_to(PROJECT_ROOT)),
        "prompt_tokens": prompt_tokens,
        "candidates_tokens": cand_tokens,
        "total_tokens": um.total_token_count,
        "est_cost_usd": cost,
    }


PROVIDERS = {
    "openai": generate_openai,
    "openai_proxy": generate_openai_proxy,
    "gemini": generate_gemini,
}


def _parse_models_flag(args: list[str]) -> list[str] | None:
    """--models=a,b 를 파싱. 없으면 None(= 케이스별 models / DEFAULT_MODELS 사용)."""
    csv = next((a.split("=", 1)[1] for a in args if a.startswith("--models=")), None)
    if csv is None:
        return None
    return [m.strip() for m in csv.split(",") if m.strip()]


def _run_case(case: dict, models: list[str] | None = None) -> list[dict]:
    """한 케이스를 모델별로 실행하고 결과 목록을 반환. outputs/<id>/usage.json 에 병합 저장.

    models 를 주면 케이스의 models/DEFAULT_MODELS 대신 그 목록만 실행한다."""
    cid = case["id"]
    out_dir = OUT_DIR / cid
    out_dir.mkdir(parents=True, exist_ok=True)

    image_path = None
    if case["type"] == "edit":
        image_path = PROJECT_ROOT / case["image"]
        if not image_path.exists():
            print(f"  [건너뜀] {cid}: 입력 이미지 없음 {image_path}")
            return []

    results = []
    for model in models or case.get("models", DEFAULT_MODELS):
        fn = PROVIDERS[MODEL_PROVIDER[model]]
        print(f"  [{case['type']}] {cid} · {model} ...")
        try:
            t0 = time.perf_counter()
            res = fn(model, case["prompt"], image_path, out_dir)
            res["elapsed_sec"] = round(time.perf_counter() - t0, 2)  # API 호출 포함 전체 소요(초)
            results.append(res)
            print(f"    → {res['path']}  (비용 {_fmt_cost(res['est_cost_usd'])}, {res['elapsed_sec']}s)")
        except Exception as e:  # noqa: BLE001 - 샘플이므로 셀 단위 실패 격리
            print(f"    [건너뜀] {model}: {e}")

    if results:
        # 덮어쓰지 않고 병합한다 — --models 로 일부 모델만 돌려도 기존 결과 행이 보존된다.
        _merge_usage(out_dir, results)
    return results


# 모델별 지원 quality. gpt-image-2 는 3단이지만 GPT-Image-2.5 는 xhigh/max 가 더 있어
# 사다리 자체가 다르다 — 실측 결과 2.5 의 high 는 gpt-image-2 의 medium 과 출력 토큰이 같다(1756).
# 따라서 "같은 quality 이름 = 같은 등급"이 아니며, 모델별로 검증해야 한다.
MODEL_QUALITIES = {
    OPENAI_IMAGE_MODEL: ("low", "medium", "high"),
    OPENAI_FLARE_MODEL: ("low", "medium", "high", "xhigh", "max", "auto"),
    OPENAI_SUNBURST_MODEL: ("low", "medium", "high", "xhigh", "max", "auto"),
}


def _invalid_quality_pairs(models: list[str], qualities: list[str]) -> list[tuple[str, str]]:
    """(모델, quality) 조합 중 지원되지 않는 것들을 반환. API 호출 전 fail-fast 용."""
    return [
        (m, q) for m in models for q in qualities
        if q not in MODEL_QUALITIES.get(m, ())
    ]


def _merge_usage(out_dir: Path, new_results: list[dict]) -> None:
    """새 결과를 outputs/<id>/usage.json 에 라벨(model) 기준으로 병합(기존 항목 보존)."""
    path = out_dir / "usage.json"
    merged: dict[str, dict] = {}
    if path.exists():
        for row in json.loads(path.read_text(encoding="utf-8")):
            merged[row["model"]] = row
    for res in new_results:
        merged[res["model"]] = res
    path.write_text(json.dumps(list(merged.values()), indent=2, ensure_ascii=False), encoding="utf-8")


def _run_quality_sweep(cases: list[dict], qualities: list[str],
                       models: list[str] | None = None) -> None:
    """지정 모델들을 여러 quality 로 돌려 비용·속도를 비교(라벨 <model>-<quality>).
    models 생략 시 기존 동작대로 gpt-image-2 만 돌린다.
    다른 모델/기존 결과는 건드리지 않고 usage.json 에 병합한다(재과금 최소화)."""
    models = models or [OPENAI_IMAGE_MODEL]
    bad = _invalid_quality_pairs(models, qualities)
    if bad:
        for m, q in bad:
            print(f"'{m}' 은 quality '{q}' 를 지원하지 않습니다 (사용 가능: {list(MODEL_QUALITIES.get(m, ()))})")
        return
    rows: list[tuple[str, dict]] = []
    for case in cases:
        out_dir = OUT_DIR / case["id"]
        out_dir.mkdir(parents=True, exist_ok=True)
        image_path = None
        if case["type"] == "edit":
            image_path = PROJECT_ROOT / case["image"]
            if not image_path.exists():
                print(f"  [건너뜀] {case['id']}: 입력 이미지 없음 {image_path}")
                continue
        new: list[dict] = []
        for model in models:
            fn = PROVIDERS[MODEL_PROVIDER[model]]
            for q in qualities:
                label = f"{model}-{q}"
                print(f"  [{q}] {case['id']} · {label} ...")
                try:
                    t0 = time.perf_counter()
                    res = fn(model, case["prompt"], image_path, out_dir, quality=q, label=label)
                    res["elapsed_sec"] = round(time.perf_counter() - t0, 2)
                    new.append(res)
                    rows.append((case["id"], res))
                    print(f"    → {res['path']}  (비용 {_fmt_cost(res['est_cost_usd'])}, {res['elapsed_sec']}s)")
                except Exception as e:  # noqa: BLE001 - 셀 단위 실패 격리
                    print(f"    [건너뜀] {label}: {e}")
        if new:
            _merge_usage(out_dir, new)

    if not rows:
        print("\n생성된 결과가 없습니다. .env 의 API 키/케이스 설정을 확인하세요.")
        return
    print(f"\n{'case':20}{'model':28}{'quality':9}{'total_tokens':>14}{'est_cost_usd':>14}{'elapsed_sec':>13}")
    print("-" * 98)
    for cid, r in rows:
        print(f"{cid:20}{r['model']:28}{r.get('quality', ''):9}"
              f"{r['total_tokens']:>14}{_fmt_cost(r['est_cost_usd']):>14}{r['elapsed_sec']:>13.2f}")


def main() -> None:
    args = sys.argv[1:]
    cases = load_cases()

    if "--list" in args:
        print("사용 가능한 케이스:")
        for c in cases:
            n = len(c.get("models", DEFAULT_MODELS))
            print(f"  - {c['id']:20} [{c['type']:8}] 모델 {n}종")
        return

    wanted = [a for a in args if not a.startswith("-")]
    if wanted:
        ids = {c["id"] for c in cases}
        for w in wanted:
            if w not in ids:
                print(f"알 수 없는 케이스: {w} (사용 가능: {sorted(ids)})")
                return
        cases = [c for c in cases if c["id"] in wanted]

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # --models=a,b : 케이스 설정을 무시하고 이 모델들만 실행(기존 결과에 병합).
    # 신규 모델만 돌려 이미 결과가 있는 모델에 재과금하지 않으려는 용도.
    models = _parse_models_flag(args)
    if models:
        unknown = [m for m in models if m not in MODEL_PROVIDER]
        if unknown:
            print(f"알 수 없는 모델: {unknown} (사용 가능: {list(MODEL_PROVIDER)})")
            return
        print(f"[모델 지정] {', '.join(models)} — 다른 모델은 건너뜁니다\n")

    # --quality=low,max : 해당 quality 들로 추가 실행(라벨 <model>-<quality>, 기존 결과에 병합).
    # --models 와 함께 쓰면 그 모델들을, 없으면 gpt-image-2 만 돌린다.
    quality_csv = next((a.split("=", 1)[1] for a in args if a.startswith("--quality=")), None)
    if quality_csv:
        _run_quality_sweep(cases, [q.strip() for q in quality_csv.split(",") if q.strip()], models)
        return

    rows: list[tuple[str, dict]] = []
    for case in cases:
        print(f"[케이스] {case['id']}")
        rows.extend((case["id"], r) for r in _run_case(case, models))

    if not rows:
        print("\n생성된 결과가 없습니다. .env 의 API 키/케이스 설정을 확인하세요.")
        return

    print(f"\n{'case':20}{'model':28}{'total_tokens':>14}{'est_cost_usd':>16}{'elapsed_sec':>14}")
    print("-" * 92)
    for cid, r in rows:
        print(f"{cid:20}{r['model']:28}{r['total_tokens']:>14}{_fmt_cost(r['est_cost_usd']):>16}{r['elapsed_sec']:>14.2f}")


if __name__ == "__main__":
    main()
