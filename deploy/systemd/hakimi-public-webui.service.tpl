[Unit]
Description=Hakimi Password-Protected Public WebUI Proxy
After=network.target hakimi-webui.service

[Service]
WorkingDirectory=__PROJECT_DIR__
EnvironmentFile=-__PROJECT_DIR__/network.env
# 将 __PUBLIC_HOSTNAME__ 替换为你自己的公网域名（例如配合 Cloudflare Tunnel / Nginx 反代）
ExecStart=__PYTHON_BIN__ -m webui.public_access --hostname __PUBLIC_HOSTNAME__ --port 8767
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
