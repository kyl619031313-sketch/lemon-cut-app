"""Windows 私有运行时入口。由桌面外壳以 -I -B -X utf8 调用。"""
from pathlib import Path
import os
import sys

root = Path(__file__).resolve().parent
os.chdir(root)
os.environ.update(PYTHONUTF8="1", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
                  HF_HUB_OFFLINE="1", KOUBO_FFMPEG_DIR=str(root / "bin"),
                  LEMON_WINDOWS_BUNDLE="1")
for name in ("PYTHONPATH", "PYTHONHOME", "KOUBO_ASR_MODEL_DIR"):
    os.environ.pop(name, None)
os.environ["PATH"] = str(root / "bin") + os.pathsep + os.environ["PATH"]
sys.path.insert(0, str(root / "tools"))
import service_v2

if __name__ == "__main__":
    sys.exit(service_v2.main())
