"""在本机准备 GitHub Release 附件。不会创建标签、上传或发布。"""
from pathlib import Path
import argparse
from base64 import b64decode
import datetime
import hashlib
import json
import os
import platform
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
CLI = ROOT / "node_modules/.bin/tauri"
KEY = Path(os.environ.get("LEMON_SIGNING_KEY", str(Path.home() / ".local/share/lemon-signing/lemon-cut-app-mac.key")))
SEMVER = r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}"


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def release(version, notes, out, endpoint, base, key, extra=None):
    os.chdir(ROOT)
    arch = {"arm64": "aarch64", "x86_64": "x86_64"}[platform.machine()]
    if (key.is_symlink() or not key.is_file() or key.stat().st_mode & 0o077
            or key.parent.stat().st_mode & 0o077 or key.stat().st_uid != os.getuid()
            or key.parent.resolve() != key.parent or ROOT.parent in key.resolve().parents):
        sys.exit("签名私钥应保存在仓库外本人专用目录（目录 700、文件 600）")
    public = Path(str(key) + ".pub").read_text().strip()
    config = {"version": version, "bundle": {"macOS": {"signingIdentity": "-"}},
              "plugins": {"updater": {"pubkey": public, "endpoints": [endpoint],
                                      "requireSignedVersion": True}}}
    if extra:
        extra(config)
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    env = dict(os.environ)
    env["RUSTFLAGS"] = "--remap-path-prefix="+str(Path.home())+"=/build"
    for k in list(env):
        if k.startswith(("TAURI_SIGNING_", "APPLE_")) or k in ("TAURI_CONFIG", "CARGO_BUILD_TARGET", "CARGO_TARGET_DIR"):
            del env[k]
    run(CLI, "build", "--ci", "--bundles", "app", "--config", json.dumps(config), "--", "--locked", env=env)
    name = config.get("productName", "柠剪") + ".app"
    bundle = ROOT / "src-tauri/target/release/bundle/macos" / name
    run(sys.executable, ROOT / "embed.py", bundle)
    import plistlib
    info = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
    if info["CFBundleShortVersionString"] != version or info["CFBundleIdentifier"] != config.get("identifier", "com.lemon.desktop.community"):
        sys.exit("产物与目标版本或应用标识不一致")
    run("codesign", "--verify", "--strict", "--deep", bundle)
    run("lipo", bundle / "Contents/MacOS" / info["CFBundleExecutable"], "-verify_arch", platform.machine())
    stem = f"lemon-{version}-darwin-{arch}"
    archive = out / (stem + ".app.tar.gz")
    run("tar", "-czf", archive, "-C", bundle.parent, name, env=dict(env, COPYFILE_DISABLE="1"))
    run("ditto", "-c", "-k", "--keepParent", bundle, out / (stem + ".zip"))
    run(CLI, "signer", "sign", "-f", key, "--app-version", version, archive,
        env=dict(env, TAURI_SIGNING_PRIVATE_KEY_PASSWORD=os.environ.get("TAURI_SIGNING_PRIVATE_KEY_PASSWORD","")),
        stdout=subprocess.DEVNULL)
    signature = Path(str(archive) + ".sig").read_text().strip()
    lines = b64decode(signature).splitlines()
    if (b64decode(lines[1])[2:10] != b64decode(b64decode(public).splitlines()[1])[2:10]
            or ("version:" + version).encode() not in lines[2].split(b"\t")):
        sys.exit("签名密钥或版本不匹配，禁止发布")
    doc = dict(version=version, notes=notes, pub_date=datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
               platforms={"darwin-" + arch: dict(url=base + "/" + archive.name, signature=signature)})
    (out / "latest.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    sums = [hashlib.sha256(f.read_bytes()).hexdigest() + "  " + f.name for f in sorted(out.iterdir())]
    (out / "SHA256SUMS").write_text("\n".join(sums) + "\n")
    print("仅本机生成，未上传：", out)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("repo", help="GitHub owner/repo")
    p.add_argument("previous", help="上次发版，如 0.1.0")
    p.add_argument("version")
    p.add_argument("notes", type=Path)
    p.add_argument("out", type=Path, help="不存在的新目录，须在仓库外")
    a = p.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9_.-]*", a.repo):
        p.error("仓库名无效")
    if not all(re.fullmatch(SEMVER, v) for v in (a.previous, a.version)) or (
            tuple(map(int, a.version.split("."))) <= tuple(map(int, a.previous.split(".")))):
        p.error("版本须为递增的三段数字")
    notes = a.notes.read_text().strip()
    if not notes or ROOT.parent in a.out.resolve().parents:
        p.error("请填写更新说明并选择仓库外目录")
    github = f"https://github.com/{a.repo}/releases"
    release(a.version, notes, a.out.resolve(), github + "/latest/download/latest.json",
            github + "/download/v" + a.version, KEY)
