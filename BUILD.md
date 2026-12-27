# 构建和隔离验证

请用独立副本。Mac 外壳在 desktop，Windows 内测外壳在 win/desktop，二者共用 tools 和导演规则。仅复制审核过的构建输入，不要使用日常开发环境中混装的包。

## Mac

在 Apple 芯片 Mac 安装 Xcode 命令行工具、Rust、Node、Python 3.11，准备仓库外的空目录，设环境变量 LEMON_DEPS 为它的绝对路径。

- python 放可独立搬移的 CPython 3.11 arm64 发行版，须有 bin/python3.11 和 lib/python3.11，解释器不依赖外置 libpython。用空虚拟环境按 requirements.txt 安装依赖，把其 site-packages 目录内容放到 site。保留 setuptools 和 pkg_resources。
- bin 放无需非系统动态库的 ffmpeg 和 ffprobe，需支持 x264、AAC、FFV1。models 放 faster-whisper-medium 目录及 face_detection_yunet_2023mar.onnx。从已核验的同版 GitHub Release 应用包的 engine/models 复制，按 desktop/windows/install_model.py 的 BUNDLED 摘要核对。
- 在源码根目录执行下列命令，最后一条会给刚构建的外壳加入完整引擎并在本地临时签名。每次都从全新外壳开始。

```sh
sh fonts/fetch_fonts.sh "$LEMON_DEPS/fonts"
cd desktop
npm ci
export RUSTFLAGS="--remap-path-prefix=$HOME=/build"
npx tauri build --ci --bundles app -- --locked
python3 embed.py src-tauri/target/release/bundle/macos/柠剪.app
```

更新构建入口是 desktop/release_mac.py。参数依次为仓库名、上版版本、新版版本、更新说明文件、仓库外不存在的输出目录。更新密钥须在仓库外，按脚本配置专用私钥及 .pub 文件。构建会先嵌入引擎再封装和签名，生成本机 ZIP、更新压缩包和清单，不发布。正式更新地址和密钥应由维护者确定。完整更新包接近 1.64 GB，需预留网络、内存及磁盘余量。

## Windows x64 内测

在 win/desktop 执行 npm ci，再执行 npx tauri build --no-bundle -- --locked。使用干净的构建账号并映射 Rust 编译路径。准备带有 lemon-desktop.exe、WebView2Loader.dll 的 release 目录。离线依赖目录需包含 py/python 下完整的 Windows x64 CPython 3.11、dl/wheels 下按 desktop/windows/requirements.txt 下载的兼容 wheel（jieba 使用源码 tar.gz），以及 fonts 下校验通过的四个字体文件。还需 models（同 Mac）、ffmpeg/LICENSE.txt 与 ffmpeg/bin 内的 Windows x64 共享库版视频工具，具体 DLL 见 package.py。执行下列命令，将示例目录改为实际路径。

```powershell
python desktop/windows/package.py C:\deps C:\release C:\output-new
python desktop/windows/check_package.py C:\output-new
```

输出目录必须尚不存在。解压后按 README 单独选择下载 RVM。Windows 尚未做真机首装和出片验收。

## Mac 离线验证

把有声音的自制竖屏合成短片命名为 input.mp4，放在 smoke.py 旁边。验证脚本创建临时 HOME、仅回环可用的假模型和新工程，调用包内服务跑完整管线。脚本打印成片路径，可使用包内 ffprobe 检查音视频流。不要带真实文稿、素材或密钥运行。此测试不覆盖图形界面，也不验证付费接口。

```sh
python3 smoke.py /path/to/柠剪.app B
```
