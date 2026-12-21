[Unit]
Description=Hakimi SnowLuma OneBot 11 QQ Client (Podman)
After=network-online.target

[Service]
ExecStart=/usr/bin/podman run --rm --replace --name hakimi-snowluma \
  --network=slirp4netns --memory=1800m --shm-size=1g \
  --cap-add=SYS_PTRACE --security-opt=seccomp=unconfined \
  -p 127.0.0.1:3000:3000 -p 127.0.0.1:3001:3001 \
  -p 127.0.0.1:5099:5099 -p 127.0.0.1:6081:6081 \
  --env-file=__PROJECT_DIR__/snowluma/runtime.env \
  -v __PROJECT_DIR__/snowluma/data:/app/data \
  -v __PROJECT_DIR__/snowluma/qq-config:/app/.config \
  -v __PROJECT_DIR__/snowluma/qq-share:/app/.local/share \
  motricseven7/snowluma:v2.4.2
ExecStop=/usr/bin/podman stop -t 15 hakimi-snowluma
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
