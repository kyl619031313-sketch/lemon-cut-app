"""本机预览包。参数依次是离线依赖目录、Rust release 目录、新建的输出目录。"""
from pathlib import Path
import json, hashlib, re, shutil, subprocess, sys, tarfile, zipfile

here = Path(__file__).resolve().parent
repo = here.parents[1]
deps, release, out = (Path(p).resolve() for p in sys.argv[1:])
out.mkdir(exist_ok=False)
stage = out / "payload"
engine = stage / "engine"
python = engine / "python"
site = python / "Lib/site-packages"
modules = """analyze windows_mask asr_model background_motion beauty bgm_policy case_rules chunks clients
cut cutout delivery doc_edit faces fix_text glossary kept_caption llm_decide model_settings make_subs matte mix
pipeline post_cut_repair project_cache qa render restarts resume review review_rules script_ref
service_v2 stabilize template_c template_d template_d_art templates textfx verify_cut win_compat windows_assets"""
def cp(src, dst):
    if src.is_symlink() or not src.is_file():
        raise ValueError(src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)

for name in ("lemon-desktop.exe", "WebView2Loader.dll"):
    cp(release / name, stage / name)
for name in modules.split():
    cp(repo / "tools" / (name + ".py"), engine / "tools" / (name + ".py"))
cp(repo / "导演规则.md", engine / "导演规则.md")
for stem, style in (("NotoSansSC","Variable"),("NotoSerifSC","Variable"),("MaShanZheng","Regular"),("ZCOOLKuaiLe","Regular")):
    for suffix in ("-OFL.txt", "-" + style + ".ttf"):
        src = repo / "fonts" / (stem + suffix)
        if suffix.endswith(".ttf"):
            src = deps / "fonts" / src.name
            sums = dict(line.split() for line in (repo/"fonts/checksums").read_text().splitlines())
            if hashlib.sha256(src.read_bytes()).hexdigest() != sums[src.name]:
                raise ValueError(src)
        if src.is_symlink():
            raise ValueError("请先在隔离目录放入已核对来源的独立字体文件")
        cp(src, engine / "fonts" / src.name)
cp(here / "start.py", engine / "start.py")
cp(here / "install_model.py",engine / "install_model.py")
cp(here / "models.cmd",engine / "models.cmd")
cp(repo / "LICENSE",engine / "LICENSE")
cp(repo / "THIRD_PARTY_LICENSES.md",engine / "THIRD_PARTY_LICENSES.md")
runtime = deps / "py/python"
for f in runtime.rglob("*"):
    rel = f.relative_to(runtime)
    if f.is_dir() or set(rel.parts) & {"test","tests","__pycache__","idlelib","tkinter","turtledemo","ensurepip","site-packages"}:
        continue
    if rel.parts[0] in ("Lib","DLLs") or f.parent == runtime and f.suffix in (".dll",".txt",".exe"):
        cp(f, python / rel)
cp(here / "sitecustomize.py", python / "Lib/sitecustomize.py")
wheels = deps / "dl/wheels"
for line in (here / "requirements.txt").read_text().splitlines():
    name, version = line.split("==")
    prefix = name.lower().replace("-","_") + "-" + version
    if name == "jieba":
        with tarfile.open(wheels / (prefix + ".tar.gz")) as archive:
            for member in archive:
                path = Path(member.name)
                if member.isfile() and ".." not in path.parts and path.parts[:2] == (prefix, "jieba"):
                    dst = site.joinpath(*path.parts[1:])
                    dst.parent.mkdir(parents=True,exist_ok=True)
                    dst.write_bytes(archive.extractfile(member).read())
        continue
    wheel, = wheels.glob(prefix + "-*.whl")
    with zipfile.ZipFile(wheel) as archive:
        for name in archive.namelist():
            path = Path(name)
            if path.is_absolute() or ".." in path.parts or ".data/" in name:
                raise ValueError(name)
            if not set(path.parts) & {"tests","test","__pycache__"}:
                archive.extract(name, site)
manifest = {}
for f in sorted(stage.rglob("*")):
    if f.is_dir():
        continue
    rel = f.relative_to(stage)
    if (f.is_symlink() or set(p.lower() for p in rel.parts) & {".env","models.json","clients","projects","work","cases","training"}
        or f.name.startswith(".env") or f.suffix.lower() in {".jpg",".jpeg",".mp4",".mov",".mkv",".webm",".mp3",".wav",".m4a",".avi",".pyc"}):
        raise ValueError(rel)
    data = f.read_bytes()
    # Windows NumPy wheel embeds its CI compiler path. Ignore only this exact build marker.
    inspected = data.replace(b"/Users/runneradmin/",b"/ci/") if rel.as_posix()=="engine/python/Lib/site-packages/numpy/__config__.py" else data
    if re.search(rb'\bsk-[a-zA-Z0-9_-]{24,}|/Users/[^/\s]+/',inspected):
        raise ValueError("私人信息检查未通过 " + str(rel))
    manifest[rel.as_posix()] = hashlib.sha256(data).hexdigest()
(out / "manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=1))
print(len(manifest), "files checked")
# 在干净的构建目录中加入经校验的模型和 FFmpeg 运行时。
import runpy
config = runpy.run_path(str(here/"install_model.py"))
for name,digest in config["BUNDLED"].items():
    src = deps / name
    if config["sha256"](src) != digest:
        raise ValueError(name)
    cp(src,engine / name)
ff = deps/"ffmpeg"
cp(ff/"LICENSE.txt",engine/"bin/FFmpeg-LICENSE.txt")
for name in ("ffmpeg.exe","ffprobe.exe","avcodec-62.dll","avdevice-62.dll","avfilter-11.dll",
             "avformat-62.dll","avutil-60.dll","swresample-6.dll","swscale-9.dll"):
    cp(ff/"bin"/name,engine/"bin"/name)
archive = out/"Lemon-Windows-x64-preview.zip"
with zipfile.ZipFile(archive,"x",zipfile.ZIP_DEFLATED,compresslevel=1) as z:
    for f in sorted(stage.rglob("*")):
        if f.is_file():
            name = f.relative_to(stage).as_posix()
            manifest[name] = config["sha256"](f)
            z.write(f,"Lemon/"+name)
(out/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=1))
if archive.stat().st_size >= 2**31:
    raise ValueError("ZIP too large")
print("ZIP",archive.stat().st_size,"files",len(manifest))
