from pathlib import Path
import os, sys
root = Path(__file__).resolve().parent
os.umask(0o077)
os.chdir(root)
for key in list(os.environ):
    if key.startswith(("PYTHON","KOUBO_","STUDIO_","LEMON_")):
        os.environ.pop(key)
os.environ.update(PYTHONUTF8="1", PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1",
                  HF_HUB_OFFLINE="1", KOUBO_FFMPEG_DIR=str(root/"bin"),
                  PATH=str(root/"bin")+":/usr/bin:/bin:/usr/sbin:/sbin")
os.execv(sys.executable,[sys.executable,"-I","-B","-X","utf8",str(root/"tools/service_v2.py"),*sys.argv[1:]])
