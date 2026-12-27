# 仅安装到 Windows 包的 Python/Lib，子进程也能用同一套文件替换策略。
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.executable).resolve().parents[1] / "tools"))
import win_compat
win_compat.install()
