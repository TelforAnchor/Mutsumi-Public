# 在 Ubuntu 部署云端大脑

在 Ubuntu 22.04 或 24.04 上，从仓库根目录创建部署配置并生成后台令牌。

```bash
cd deploy/cloud
install -m 0600 .env.cloud.example .env.cloud
openssl rand -hex 32
```

把生成的令牌填入 `.env.cloud` 的 `ADMIN_TOKEN`，按需填写 `MUTSUMI_LLM_CHAT_API_KEY` 等项目配置，然后运行 `bash install_ubuntu.sh`。首次安装会创建 `data/` 和用于挂载的 `persona/style.md`。若事先放入个人设定，确保容器用户能读取该文件。后续更新代码后，直接重新运行安装脚本。

容器用 UID/GID `10001:10001` 运行。导入已有 `data/` 时，确认该 UID 能读取和写入目录及数据库，并核对旧库中保存的后台令牌和渠道设置。保持 `data/client-pair/` 持久化，其中的 TLS 证书和私钥用于现有配对。私钥、数据库和 `.env.cloud` 都应仅由可信管理员访问。备份接口导出完整数据库。

在云防火墙为电脑和伴侣客户端放行 `19471/tcp`，并确保 SSH 端口可达。管理端口默认仅监听云服务器的 `127.0.0.1:8000`。本地运行 `ssh -N -L 8000:127.0.0.1:8000 用户@云主机` 后，通过 `http://127.0.0.1:8000` 访问后台。可用 `bash install_ubuntu.sh --configure-ufw` 补充对应 UFW 规则。Docker 发布的端口可能绕过 UFW，公网访问限制应在云防火墙配置。[Docker 防火墙说明](https://docs.docker.com/engine/install/ubuntu/#firewall-limitations)

## 配对本地 GPU 电脑

通过 SSH 隧道调用后台 `POST /api/clients/pair`，带上 `X-Admin-Token` 请求头，JSON 正文使用 `{"address":"公网域名或 IP","role":"worker"}`。把返回的 `uri` 传给本地代理。打开后台批准待处理配对，也可以用同一令牌调用 `POST /api/clients/approve`。在后台状态中的 `tts_worker_online` 确认代理上线。

在本地仓库根目录，使用已安装项目依赖的 Python 运行以下命令。

```powershell
python scripts/local_edge_worker.py --config "$env:USERPROFILE\.mutsumi-public\edge-worker.json" --pair "mutsumi://pair?..."
```

之后用相同的 `--config` 启动即可。代理会保存 `url`、`pin` 和 `token`，也支持通过 `MUTSUMI_EDGE_URL`、`MUTSUMI_EDGE_PIN`、`MUTSUMI_EDGE_TOKEN` 提供连接信息。保护配对链接与本地 JSON，设备丢失后在后台撤销对应 worker。

代理使用本地项目的 TTS 设置。确认本地 `MUTSUMI_TTS_ENABLED=true`，并设置对应的 `MUTSUMI_TTS_REF_DIR`、`MUTSUMI_TTS_API_URL` 和 `MUTSUMI_TTS_ON_DEMAND`。如果 GPU 冷启动超过默认 20 秒，可提高云端 `MUTSUMI_REMOTE_TTS_TIMEOUT_SECONDS`。远端合成失败时，聊天会发送文字。

代理启动后立即拉取备份，成功后默认每小时拉取一次，并保留最近 14 份。默认使用 `~/.mutsumi-public/cloud-backups`。可以通过 `MUTSUMI_EDGE_BACKUP_DIR`、`MUTSUMI_EDGE_BACKUP_INTERVAL_SECONDS` 和 `MUTSUMI_EDGE_BACKUP_KEEP` 修改。备份目录应位于支持硬链接的文件系统，例如 NTFS 或 ext4，以便原子发布快照。备份只包含 SQLite 数据库，媒体文件和配对资料需另行保存。

## Windows 本地网关

可选的 SSH 网关使用用户主目录中的专用配置。将自己的登录密钥放在 `~/.ssh/mutsumi_public_cloud_ed25519`，确保 SSH 已核对主机指纹且允许使用该密钥登录。现有脚本使用 root 账户，应根据自己的服务器策略调整。

在 `~/.mutsumi-public/cloud-admin.json` 中填写自己的 `host`、`admin_port`（默认 8000）和 `admin_token`。配置和密钥齐备时，Windows 主启动器会自动进入网关模式。环境变量 `MUTSUMI_FORCE_LOCAL=1` 可以仅运行本地服务。工作端配对使用独立的 `~/.mutsumi-public/edge-worker.json`。
