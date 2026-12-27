# 柠剪 · Lemon Cut

把中文竖屏口播剪成带字幕和动效的短片。保留清爽网感 A、干货商务 B、金字错落 C 和杂志拼贴 D。开场三秒检查、字幕对齐、图层避让、音效时点和混音规则见 `tools/qa.py`、`tools/templates.py`、`tools/render.py`、`tools/llm_decide.py`、`tools/mix.py`。

## 下载

前往本仓库 [Releases](https://github.com/kyl619031313-sketch/lemon-cut-app/releases) 页面，展开对应版本的 **Assets**，下载 Mac 的 arm64 ZIP 或 Windows 的 x64 内测 ZIP，并核对该版本的 `SHA256SUMS`。请勿使用来源不明的安装包。

## Mac · Apple 芯片

1. 解压 ZIP，把柠剪拖进「应用程序」。内含 Python、视频工具、听写和人脸模型，用系统 Vision 抠像。首启不用安装 Python，也不下载模型。预留至少 6 GB 给解压和更新，剪辑缓存另计。构建目标为 macOS 13 以上，尚未逐个系统验证。
2. 目前未获苹果公证。核实来源和校验值后尝试打开，若仅提示开发者无法验证，进入「系统设置 → 隐私与安全性」，找到柠剪，选择「仍要打开」并确认。若提示文件损坏、恶意软件或校验失败，停止安装。不要关闭系统安全功能。
3. 新建剪辑，选一条自己有权使用的竖屏口播和模板。第一次需要 AI 判断时在系统隐藏输入框里填自己的 DeepSeek API 密钥，点「保存」。取消会中断该次任务。密钥以仅当前账号可读写的明文文件保存在 `~/Library/Application Support/com.lemon.desktop.community/deepseek.key`。要更换，退出应用，把该文件移到安全位置，下次使用再填。不要把它放入源码或分享给别人。
4. 等待处理完成，预览、检查字幕和声音，导出到「影片/柠剪」。首次处理可能更慢。Mac 版已配置应用内更新，检查地址指向本仓库 Releases（`latest.json`）并做签名与版本校验；更新会用完整应用包替换引擎、模型和界面，草稿与密钥留在包外。

## Windows x64 · 内测，未真机验证

> Windows 版当前为**内测版本，尚未在 Windows 真机完成首装与出片验收**，且**暂不支持应用内自动更新**；升级请前往本仓库 Releases 手动下载新版 ZIP。

1. 需要已装 WebView2 运行时的 Windows x64。将 `Lemon-Windows-x64-preview.zip` 完整解压到自己可写的短路径，如 `C:\Lemon`。保留程序与 engine 文件夹的相对位置。Python、FFmpeg、听写和人脸模型均已包含。
2. 阅读 [RVM 上游许可](https://github.com/PeterL1n/RobustVideoMatting)。如选择自行下载，双击 `engine\models.cmd` 并按 Y 确认。脚本校验内置模型，从上游 GitHub Release 下载约 15 MB 的 GPL-3.0 抠像模型并核对 SHA-256。不下载可浏览界面，暂不能出片。
3. 在「凭据管理器 → Windows 凭据 → 添加普通凭据」填写地址 `Lemon.DeepSeek`，用户名填 Lemon，密码填自己的 DeepSeek API 密钥。
4. 双击 `lemon-desktop.exe`，新建剪辑，完成后导出到「视频/柠剪」。升级时下载新版本 ZIP，解压到新文件夹并重复上述模型步骤。

## 数据和费用

听写、检测、渲染在本机执行。使用 AI 剪辑时，转写文字、提供的文稿、相关提示词和效果计划等会发往 DeepSeek，费用由你的账户承担。请先确认内容适合发送。默认无背景音乐，转场使用程序生成的短音效。请自行核对字幕、剪点和素材授权。

自有代码采用 [MIT](LICENSE)。第三方组件、FFmpeg（GPL v3.0 及源码获取方式）、模型权重与字体许可详见 [第三方许可声明](THIRD_PARTY_LICENSES.md) 与 [素材说明](ASSETS.md)。开发者见 [构建说明](BUILD.md)。
