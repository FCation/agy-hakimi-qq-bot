[Unit]
Description=Hakimi QQ Bot
After=network-online.target hakimi-snowluma.service
Wants=hakimi-snowluma.service

[Service]
WorkingDirectory=__PROJECT_DIR__
EnvironmentFile=-__PROJECT_DIR__/network.env
Environment=WEBUI_PORT=8766
ExecStart=__PYTHON_BIN__ bot_runner.py start
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
