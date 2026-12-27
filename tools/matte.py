"""使用系统 Vision 生成与剪后视频等长的灰度遮罩。"""
import ctypes
import os
from pathlib import Path
import subprocess
import sys

def mask(rgb):
    import cv2
    import numpy as np
    h,w = rgb.shape[:2]
    rgba = cv2.cvtColor(rgb, cv2.COLOR_RGB2RGBA)
    result = np.empty((h,w), np.uint8)
    if not hasattr(mask, "lib"):
        mask.lib = ctypes.CDLL(str(Path(__file__).resolve().parents[1]/"bin/vision.dylib"))
        mask.lib.maskFrame.argtypes = (ctypes.c_void_p,ctypes.c_int,ctypes.c_int,ctypes.c_void_p)
    if mask.lib.maskFrame(rgba.ctypes.data,w,h,result.ctypes.data):
        raise RuntimeError("系统人像分割失败")
    return result

def main(video,out):
    import numpy as np
    from render import FFMPEG, TONEMAP_VF, probe_hdr
    vf = (TONEMAP_VF + "," if probe_hdr(video) else "") + "scale=720:1280,format=rgb24"
    with subprocess.Popen([FFMPEG,"-v","error","-i",video,"-vf",vf,"-f","rawvideo","-"],stdout=subprocess.PIPE) as dec,\
         subprocess.Popen([FFMPEG,"-v","error","-y","-f","rawvideo","-pix_fmt","gray","-s","720x1280","-r","30","-i","-","-c:v","ffv1",out],stdin=subprocess.PIPE) as enc:
        while buf := dec.stdout.read(720*1280*3):
            enc.stdin.write(mask(np.frombuffer(buf,np.uint8).reshape(1280,720,3)).tobytes())
        enc.stdin.close()
        if dec.wait() or enc.wait():
            raise RuntimeError("遮罩编解码失败")

if __name__ == "__main__":
    if os.name == "nt":
        import windows_mask
        windows_mask.main()
    else:
        main(*sys.argv[1:])
