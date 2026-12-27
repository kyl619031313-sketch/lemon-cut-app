"""在最终签名与压缩前嵌入全量引擎。仅使用独立构建目录。"""
from pathlib import Path
import subprocess,sys,shutil,os,hashlib
root = Path(__file__).resolve().parents[1]
bundle = Path(sys.argv[1]).resolve()
deps = Path(os.environ["LEMON_DEPS"]).resolve()
e = bundle/"Contents/Resources/engine"
e.mkdir(parents=True,exist_ok=False)
def cp(src,dst):
    dst.parent.mkdir(parents=True,exist_ok=True)
    shutil.copyfile(src,dst)
    if src.stat().st_mode & 0o111: dst.chmod(0o755)
for f in (root/"tools").glob("*.py"):
    if f.stem not in ("windows_mask","windows_assets","win_compat"):
        cp(f,e/"tools"/f.name)
for n in ("start.py","导演规则.md","LICENSE","THIRD_PARTY_LICENSES.md"):
    cp(root/n,e/n)
(e/"registry.json").write_text("{}")
cp(root/"LICENSES/FFmpeg-GPL-3.0.txt",e/"bin/FFmpeg-LICENSE.txt")
for n in ("ffmpeg","ffprobe"):
    cp(deps/"bin"/n,e/"bin"/n)
for n in ("config.json","model.bin","tokenizer.json","vocabulary.txt"):
    path = Path("models/faster-whisper-medium")/n
    cp(deps/path,e/path)
n = "models/face_detection_yunet_2023mar.onnx"
cp(deps/n,e/n)
for line in (root/"fonts/checksums").read_text().splitlines():
    name,digest=line.split()
    src=deps/"fonts"/name
    if hashlib.sha256(src.read_bytes()).hexdigest()!=digest: raise ValueError(name)
    cp(src,e/"fonts"/name)
for f in (root/"fonts").glob("*OFL.txt"): cp(f,e/"fonts"/f.name)
py = deps/"python"
cp(py/"bin/python3.11",e/"python/bin/python3.11")

for folder,target in [(py/"lib/python3.11",e/"python/lib/python3.11"),(deps/"site",e/"python/lib/python3.11/site-packages")]:
    for f in folder.resolve().rglob("*"):
        rel=f.relative_to(folder.resolve())
        if not f.is_file() or set(rel.parts)&{"__pycache__","site-packages","test","tests","idlelib","ensurepip","tkinter","turtledemo","playwright","greenlet","pyee","pip","zhconv"}: continue
        if rel.parts[0].startswith(("playwright-","greenlet-","pyee-","pip-","zhconv-")) or f.name in ("direct_url.json",".DS_Store") or f.suffix==".pyc": continue
        cp(f,target/rel)
        if f.name.startswith("_sysconfigdata") and f.suffix==".py":
            copy = target/rel
            copy.write_text(copy.read_text().replace(str(py.resolve()),"/opt/lemon/python"))
subprocess.run(["clang","-dynamiclib","-Wl,-install_name,@rpath/vision.dylib","-mmacosx-version-min=13.0","-fobjc-arc","-framework","Vision","-framework","CoreImage","-framework","Foundation","-framework","CoreGraphics","-framework","CoreVideo",str(root/"vision.m"),"-o",str(e/"bin/vision.dylib")],check=True)
subprocess.run(["codesign","--force","--sign","-",str(bundle)],check=True)
subprocess.run(["codesign","--verify","--deep","--strict",str(bundle)],check=True)
