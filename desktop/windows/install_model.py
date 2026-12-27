"""校验内置模型，仅在用户选择后到 GitHub 上游下载 RVM。"""
import hashlib
import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))

BUNDLED = {
    "models/faster-whisper-medium/config.json": "3622a2ddc41ec0e0fd4e68c13c6830f03b90c38d89aaad184de02c8c642cf807",
    "models/faster-whisper-medium/tokenizer.json": "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",
    "models/faster-whisper-medium/vocabulary.txt": "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913",
    "models/faster-whisper-medium/model.bin": "9b45e1009dcc4ab601eff815b61d80e60ce3fd8c74c1a14f4a282258286b51ae",
    "models/face_detection_yunet_2023mar.onnx": "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
}
FILES = [
    {
        "label": "人像抠像模型 RVM（约 14.3 MB，GPL-3.0）",
        "dest": os.path.join(ROOT, "models", "rvm_mobilenetv3_fp32.onnx"),
        "size": 14975696,
        "sha256": "88d4531297118f595bf2fd60f6f566aec2e559393802d1f436c380f0cbbd2828",
        "urls": [
            "https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/rvm_mobilenetv3_fp32.onnx",
        ],
    },
]


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 22), b""):
            h.update(b)
    return h.hexdigest()


def fetch(url, part, expected_size):
    have = os.path.getsize(part) if os.path.exists(part) else 0
    headers = {"User-Agent": "lemon-cut-installer"}
    if have:
        headers["Range"] = f"bytes={have}-"
    req = urllib.request.Request(url, headers=headers)
    import ssl, truststore
    with urllib.request.urlopen(req, timeout=60,context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)) as r:
        if have and r.status != 206:
            have = 0
        mode = "ab" if have else "wb"
        t0, last = time.time(), 0
        with open(part, mode) as f:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
                have += len(b)
                if expected_size > 2_000_000 and time.time() - last > 2:
                    last = time.time()
                    speed = (have / 1e6) / max(time.time() - t0, 1e-3) if mode == "wb" else 0
                    print(
                        f"\r  已下载 {have / 1e6:7.1f} / {expected_size / 1e6:.1f} MB"
                        + (f"  {speed:.1f} MB/s" if speed else ""),
                        end="",
                        flush=True,
                    )
    if expected_size > 2_000_000:
        print()
    return have


def ensure_file(item):
    dest = item["dest"]
    size = item["size"]
    digest = item["sha256"]
    if os.path.exists(dest):
        if os.path.getsize(dest) == size and sha256(dest) == digest:
            print(f"[已就绪] {item['label']}")
            return True
        raise SystemExit("已有模型校验不符，请先自行移到备份目录："+dest)

    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    for url in item["urls"]:
        host = url.split("/")[2]
        print(f"下载 {item['label']}（来源：{host}）…")
        for attempt in range(3):
            try:
                if fetch(url, part, size) >= size:
                    break
            except Exception as e:  # noqa: BLE001
                print(f"\n  下载中断（{e}），{'重试' if attempt < 2 else '换下一个下载源'}…")
                time.sleep(3)
        if os.path.exists(part) and os.path.getsize(part) == size:
            if sha256(part) == digest:
                os.replace(part, dest)
                print(f"[校验通过] {item['label']}")
                return True
            print("  校验不一致，删除重下。")
            os.remove(part)
        elif os.path.exists(part) and os.path.getsize(part) > size:
            os.remove(part)
    print(f"[失败] {item['label']} 下载未完成，请检查网络后重新运行本脚本。")
    return False


def main():
    if sys.argv[1:] not in ([],["--with-rvm"]):
        raise SystemExit("参数只能是 --with-rvm，表示已阅读并选择单独下载 GPL-3.0 的 RVM 模型")
    for name, digest in BUNDLED.items():
        path = os.path.join(ROOT, name)
        if not os.path.isfile(path) or sha256(path) != digest:
            raise SystemExit("内置模型异常，请重新解压完整的 Windows ZIP："+name)
    for item in (FILES if sys.argv[1:] else []):
        if not ensure_file(item):
            return 1
    print("\n所选模型已就绪。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
