[Unit]
Description=Gemini Web2API Cookie Keepalive (Optional)
After=network-online.target

[Service]
Type=oneshot
WorkingDirectory=__PROJECT_DIR__
EnvironmentFile=-__PROJECT_DIR__/network.env
ExecStart=__PYTHON_BIN__ __PROJECT_DIR__/web2api_keepalive.py
SuccessExitStatus=1
TimeoutStartSec=300
