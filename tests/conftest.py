"""테스트에서 src/ 모듈을 import 할 수 있게 경로를 추가한다."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
