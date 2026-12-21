[Unit]
Description=Hakimi Local WebUI Settings Panel
After=network.target

[Service]
WorkingDirectory=__PROJECT_DIR__
EnvironmentFile=-__PROJECT_DIR__/network.env
ExecStart=__PYTHON_BIN__ -m webui.server --host 127.0.0.1 --port 8766
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
