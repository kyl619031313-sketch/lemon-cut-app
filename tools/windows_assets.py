"""离线检查安装包外的剪辑资源，不打开工程，不读取凭据。"""
import json

GROUPS = {
    "视频工具": ("bin/ffmpeg.exe", "bin/ffprobe.exe"),
    "听写模型": tuple("models/faster-whisper-medium/" + n for n in
                     ("config.json", "tokenizer.json", "model.bin", "vocabulary.txt")),
    "人脸模型": ("models/face_detection_yunet_2023mar.onnx",),
    "抠像模型": ("models/rvm_mobilenetv3_fp32.onnx",),
}


def missing(root):
    def valid(path):
        return path.is_file() and path.stat().st_size > 0
    result = [label for label, files in GROUPS.items() if not all(valid(root / f) for f in files)]
    return result
