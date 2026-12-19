# 若叶睦伴侣 · Mutsumi

面向单人使用的自托管 AI 伴侣。可以在同一条时间线上切换线上聊天和面对面场景，通过电脑、浏览器和 Android 访问同一个服务。支持本机运行，也可以把主服务部署到自己的服务器。

这是非官方同人项目。仓库提供源码，首次启动会建立新的数据库。需要自行配置模型服务，调用第三方 API 可能产生费用。

## 从这里开始

| 想做的事 | 入口 |
| --- | --- |
| 在 Windows 运行主服务 | 安装 Python 3.11 或 3.12 x64、Node.js 22 和 npm，双击 `scripts/setup.bat`，完成后双击 `scripts/start.bat` |
| 配置服务 | 打开 [本机控制台](http://127.0.0.1:8080/)，在「初始化」或设置里填写自己的接口地址、模型名和密钥。根据需要设置天气城市、前情、作息和渠道 |
| 和她聊天 | 先在[配置页](http://127.0.0.1:8080/#config?field=client_link_enabled)启用「运行手机配对服务」，重启后打开 [伴侣窗口](http://127.0.0.1:8080/companion)。使用「对话」「线上」「面对面」「空间」查看消息和动态 |
| 使用 QQ | 自行准备兼容 OneBot 的服务，填入自己的账号并绑定。使用伴侣渠道时可在控制台关闭 QQ |
| 部署到自己的云主机 | 阅读 [云端部署和工作端配对](deploy/cloud/README_CLOUD.md)。请先创建独立的后台令牌 |
| 开发或构建客户端 | 见下方的构建步骤 |

**首次使用请绑定唯一会话对象。** 在初始化的「你的 QQ 号」处填写自己使用的唯一数字 ID，保存后重启。即使只用伴侣窗口，程序也需要这个标识来关联记忆。若打算接入 QQ，请从一开始就使用自己的 QQ 号。未绑定时消息无法正常回复。

本机安装默认关闭 QQ 和 NapCat 自动启动。伴侣聊天依赖配对服务，启用时会在所有网卡上监听配对端口（默认 19471），请按需要设置防火墙。

第一次安装会下载 Python 和前端依赖。后台默认在本机监听。不要把管理端口、令牌、二维码和配对链接公开。建议从文字聊天开始，确认接口能用后再逐个开启可选功能。

## 功能

- **日常与关系**　日程、天气、事件、主线和当前场景共同描述角色状态。可设置初次相识的经过，管理主动消息、睡眠留言和重复约定。
- **对话与记忆**　支持分阶段生成、自然联想、日期检索、向量检索、两跳关联、工作记忆、用户画像和相处习惯。可以查看记忆包及原始依据。
- **阅读与陪伴**　支持文档、截图精读、联网查阅、音乐和视频理解，以及由本地工作端提供的屏幕和音频采集。具体能力取决于接口和媒体可访问性。
- **拍照和动态**　提供合照编辑器、34 张项目合照蒙版、动态和对话拍照功能。生成图片需自行配置服务和参考图。
- **反馈与评测**　支持赞踩、缺陷标签、理想改写与本地评测。反馈保存在自己的服务中，模型训练需要另行安排。

## 可选组件

- **语音**　未附带任何语音模型、参考录音或说话人素材。文字聊天不依赖语音。若要合成语音，在角色语音页面配置自备的 GPT-SoVITS 服务、模型和参考音。可将参考音放到 `data/voice`，用同名 JSON 提供文本和语种，例如 `{"text":"今天的风很轻。","language":"zh"}`。本地启动脚本支持 `MUTSUMI_SOVITS_DIR`，默认目录为 `data/GPT-SoVITS`。可选的 V5 工具需自行准备相应环境和素材。
- **桌宠和主世界**　使用有权使用的 Live2D 模型和 SDK。在 Windows 安装 Visual Studio C++ x64 生成工具和 Windows SDK 后运行 `scripts/setup-desktop.bat`，从控制台选择模型目录并扫描。默认目录为 `data/live2d`。主世界按界面提示提供官方 Cubism SDK for Web ZIP。
- **影音**　按需安装 FFmpeg 和 FFprobe，可在设置中指定路径。语音转写、视觉、搜索和影音理解需选择支持相应输入的服务。
- **隐私**　聊天、记忆、上传内容、反馈和凭据可能保存在数据目录或备份里。启用外部模型、联网查询或屏幕与音频采集时，相关内容可能交给所配置的服务处理。请只在需要时授权采集。不要上传自己的运行目录、日志、签名材料或备份。

## 构建与测试

Web 前端通过 `scripts/build-web.ps1` 构建到 `app/admin/static`。首次 Windows 安装和云端 Docker 构建会自动完成这一步。手动构建时可在 `web` 中依次运行 `npm ci`、`npm run lint`、`npm run build`。

在项目根目录用 PowerShell 执行以下命令安装开发依赖并测试。

```powershell
powershell -ExecutionPolicy Bypass -File scripts/setup.ps1 -Dev
powershell -ExecutionPolicy Bypass -File scripts/test.ps1
```

**Android** 源码位于 `clients/android`。构建需要 JDK 17、Android SDK Build-Tools、平台的 android.jar、ZXing Core 和 Pillow。示例中的路径请改为实际位置。

```powershell
.\.venv\Scripts\python.exe clients/android/build.py --jdk "C:\Tools\jdk-17" --tools "C:\Android\build-tools\34.0.0" --platform "C:\Android\platforms\android-34\android.jar" --zxing "C:\Tools\zxing-core.jar"
```

生成的 APK 在 `var/companion-build/release` 中，首次构建会建立独立的本地签名。请私下备份签名目录，后续升级沿用同一签名。公开版应用 ID 为 `app.mutsumi.community`。安装后从自己服务的配对页面生成二维码，在客户端内扫码并在控制台确认。

**Windows** 可直接使用本机服务和伴侣窗口。独立客户端源码位于 `clients/windows`，可在准备 PyInstaller 和 Windows 构建工具后查看 `build.py` 与 `pack.py`。本版本分发源码，不含签名安装程序。

## 素材与依赖

角色及原作相关权利归相应权利人所有。项目用于非商业交流。第三方软件、服务、模型、SDK 和素材各自适用其许可，请自行取得所需授权。本仓库不提供游戏模型、官方 SDK、声音权重、私人角色卡或预配置的账号。
