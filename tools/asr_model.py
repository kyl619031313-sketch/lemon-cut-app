"""The workbench uses the same local speech model for both listening passes."""

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load(directory, **options):
    """加载听写模型。"""
    from faster_whisper import WhisperModel
    if os.name != "nt":
        return WhisperModel(directory, **options)
    # 底层库按系统编码打开文件，路径里有中文就找不到；进到模型目录里用「.」加载
    back = os.getcwd()
    os.chdir(directory)
    try:
        return WhisperModel(".", **options)
    finally:
        os.chdir(back)


def default_path():
    configured = os.environ.get("KOUBO_ASR_MODEL_DIR")
    if not configured:
        return str(ROOT / "models" / "faster-whisper-medium")

    directory = (ROOT / Path(configured).expanduser()).resolve()
    files = ("config.json", "model.bin", "tokenizer.json")
    for name in files:
        path = directory / name
        if not path.is_file() or path.stat().st_size <= 0:
            raise ValueError(f"指定的本地语音模型没有装完整，缺少 {name}。请检查 KOUBO_ASR_MODEL_DIR")
    with (directory / "config.json").open(encoding="utf-8") as stream:
        config = json.load(stream)
    if not isinstance(config, dict) or not config.get("alignment_heads"):
        raise ValueError("指定的本地语音模型缺少逐词时间配置，不能用于自动剪辑")
    return str(directory)
