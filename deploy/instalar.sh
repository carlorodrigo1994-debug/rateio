#!/bin/bash
# Instala o serviço do Sistema de Rateio (rodar com: sudo bash ~/rateio/deploy/instalar.sh)
set -e
cat > /etc/systemd/system/rateio.service <<'UNIT'
[Unit]
Description=Sistema de Gestao de Rateio
After=network.target docker.service

[Service]
User=carlo
WorkingDirectory=/home/carlo/rateio
Environment=RATEIO_DB=/home/carlo/rateio/rateio.db
Environment=SCRIPT_NAME=/rateio
Environment=RATEIO_HTTPS=1
Environment=RATEIO_PROXY=1
ExecStart=/home/carlo/rateio/.venv/bin/gunicorn -w 2 -b 127.0.0.1:8095 -b 172.19.0.1:8095 app:app
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now rateio
systemctl restart rateio
ufw allow from 172.19.0.0/16 to 172.19.0.1 port 8095 proto tcp comment 'Rateio via portao-homepage'
sleep 2
systemctl is-active rateio && echo "Serviço rateio OK"
