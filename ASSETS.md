# 素材与第三方许可边界

自有代码采用 [MIT](LICENSE)。下列第三方组件、模型与素材遵循各自原始条款，完整许可文本与对应源码获取方式见 [第三方许可声明](THIRD_PARTY_LICENSES.md)。

|对象|当前处理|替换或补齐方式|
|---|---|---|
|Mixkit 配乐，包括 Owies Ukulele、Close Up，以及个人曲库|不含音频、曲库索引或试听文件，默认关配乐|在导出后自行添加已获授权的音乐。原增益、淡入淡出和避让逻辑保留|
|T1 圆窗短嗖、D2 轻木敲、D3 卡片滑入、Freesound 828802 翻页及旧音效库|全部不带原录音|程序生成短噪声和衰减音，保留事件、间隔、峰值与混音设置。听感有变化|
|刘建毛草、志莽行书、阿里及旧网页字体|不分发|装饰字回退到马善政。构建时仅用 Noto Sans SC、Noto Serif SC、ZCOOL KuaiLe、Ma Shan Zheng，按 fonts/checksums 校验并附各自 OFL|
|真人素材、参考截图、私人案例、训练资料|不分发|模板预览使用本项目自绘的五张卡通矢量插画（`pics/{A,B,C,D,auto}.jpg`），图标使用本项目几何图形|
|Robust Video Matting|源码和安装包均不含 GPL-3.0 权重|Mac 用系统 Vision，Windows 由用户阅读许可后通过 `engine\models.cmd` 自行从上游下载|
|Whisper medium、YuNet|源码不含权重，Mac 和 Windows 的 ZIP 内置|按 `desktop/windows/install_model.py` 摘要核对，来源与 MIT 许可声明见 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)|
|FFmpeg、Python、OpenCV、PyAV、Rust 和 npm 依赖|源码不带可执行文件，双端 ZIP 均内置 GPL v3.0 构建的 FFmpeg|双端安装包均附 `engine/bin/FFmpeg-LICENSE.txt`（GPL v3.0 全文）与 `engine/THIRD_PARTY_LICENSES.md`（含 FFmpeg 对应源码获取方式）|

不纳入公开版的还有历史仓库、项目配置、凭据、更新签名私钥、真实用户目录和个人工程。不要直接上传工作目录的父目录。
