# 第三方组件与模型许可声明（Third-Party Licenses & Notices）

本仓库自有代码采用 [MIT License](LICENSE)。二进制发行包（GitHub Releases 附件）内置或引用了下列第三方开源软件、模型与字体，各自受原许可条款约束。

---

## 1. FFmpeg（GNU GPL v3.0）

双端二进制发行包均内置启用了 GPL 组件的 FFmpeg / FFprobe，遵循 **GNU General Public License v3.0**（完整文本见 [LICENSES/FFmpeg-GPL-3.0.txt](LICENSES/FFmpeg-GPL-3.0.txt)，安装包内位于 `engine/bin/FFmpeg-LICENSE.txt`）。

- **macOS arm64 发行包内置版本**：`FFmpeg 8.1`（arm64 静态构建，编译参数含 `--enable-gpl --enable-libx264 --enable-libx265 --enable-libass --enable-libfreetype --enable-fontconfig --enable-libharfbuzz` 等）。
  - 对应源码获取方式：
    - FFmpeg 官方源码仓库：`https://git.ffmpeg.org/ffmpeg.git`（标签 `n8.1`）或官方归档 `https://ffmpeg.org/releases/ffmpeg-8.1.tar.xz`
    - 静态构建参考源：`https://evermeet.cx/ffmpeg/`
- **Windows x64 内测发行包内置版本**：`ffmpeg-n8.1.4-49-gaa9f7a5289-win64-gpl-shared-8.1`（GPL 共享库构建）。
  - 对应源码获取方式：
    - FFmpeg 官方源码仓库：`https://git.ffmpeg.org/ffmpeg.git`（commit `aa9f7a5289` / 分支 `release/8.1`）
    - Windows 构建脚本与发行源：`https://github.com/BtbN/FFmpeg-Builds`
- 本项目未对 FFmpeg 源码作任何修改。你可按 GPL v3.0 条款自由获取上述对应版本源码并重新编译替换 `engine/bin/` 下的可执行文件。

---

## 2. 预训练模型权重

| 模型 | 文件 | 上游来源 | 许可协议 | 分发方式 |
|---|---|---|---|---|
| Whisper medium（CTranslate2 量化转换版） | `models/faster-whisper-medium/{config.json,model.bin,tokenizer.json,vocabulary.txt}` | OpenAI Whisper (`https://github.com/openai/whisper`) / SYSTRAN faster-whisper (`https://huggingface.co/Systran/faster-whisper-medium`) | MIT License | 源码不含；随双端 Release ZIP 内置 |
| OpenCV YuNet 人脸检测 | `models/face_detection_yunet_2023mar.onnx` | OpenCV Zoo (`https://github.com/opencv/opencv_zoo`) | MIT License | 源码不含；随双端 Release ZIP 内置 |
| Robust Video Matting（RVM） | `models/rvm_mobilenetv3_fp32.onnx` | PeterL1n/RobustVideoMatting (`https://github.com/PeterL1n/RobustVideoMatting`) | GNU GPL v3.0 | **不随源码或安装包分发**；Mac 端使用系统 Vision 框架，Windows 端由用户阅读许可后自行通过 `engine\models.cmd` 从上游 GitHub Release 下载 |

模型文件 SHA-256 摘要见 `desktop/windows/install_model.py`。

---

## 3. 开源字体（SIL Open Font License 1.1）

双端 Release ZIP 内置以下四款免费商用开源字体，各自完整 OFL 许可文本位于 `fonts/` 及安装包 `engine/fonts/`：

- **Noto Sans SC** — [NotoSansSC-OFL.txt](fonts/NotoSansSC-OFL.txt)
- **Noto Serif SC** — [NotoSerifSC-OFL.txt](fonts/NotoSerifSC-OFL.txt)
- **Ma Shan Zheng** — [MaShanZheng-OFL.txt](fonts/MaShanZheng-OFL.txt)
- **ZCOOL KuaiLe** — [ZCOOLKuaiLe-OFL.txt](fonts/ZCOOLKuaiLe-OFL.txt)

---

## 4. 运行时与主要软件依赖

- **CPython 3.11**：Python Software Foundation License 2.0（`https://www.python.org/`）；macOS 独立构建来自 `astral-sh/python-build-standalone`（MIT / Apache-2.0 / PSF）。
- **Python 依赖**（完整清单见 `requirements.txt` 与 `desktop/windows/requirements.txt`）：`faster-whisper`（MIT）、`ctranslate2`（MIT）、`av` / PyAV（BSD-3-Clause）、`opencv-python-headless`（Apache-2.0）、`onnxruntime`（MIT）、`numpy`（BSD-3-Clause）、`Pillow`（HPND / MIT-CMU）、`scipy`（BSD-3-Clause）、`jieba`（MIT）、`pypinyin`（MIT）、`openai`（Apache-2.0）等。
- **桌面外壳与前端依赖**（完整清单见 `desktop/src-tauri/Cargo.lock` 与 `desktop/package-lock.json`）：Tauri v2 及官方插件（MIT / Apache-2.0）、Rust 生态 crates（MIT / Apache-2.0 / BSD）。
