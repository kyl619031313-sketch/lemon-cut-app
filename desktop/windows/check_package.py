"""对照离线构建清单逐条校验 Windows ZIP。"""
from pathlib import Path
import hashlib,json,sys,zipfile

folder = Path(sys.argv[1])
expected = json.loads((folder/"manifest.json").read_text())
with zipfile.ZipFile(folder/"Lemon-Windows-x64-preview.zip") as z:
    names = z.namelist()
    if len(set(names)) != len(names) or set(names) != {"Lemon/"+key for key in expected}:
        raise ValueError("ZIP 文件清单不一致")
    for name,digest in expected.items():
        if ".." in name.split("/") or ":" in name or "\\" in name or "rvm_mobilenet" in name:
            raise ValueError(name)
        h=hashlib.sha256()
        with z.open("Lemon/"+name) as f:
            for chunk in iter(lambda:f.read(4194304),b""):
                h.update(chunk)
        if h.hexdigest()!=digest:
            raise ValueError(name)
    print(len(names),"entries match manifest; no RVM weights")
