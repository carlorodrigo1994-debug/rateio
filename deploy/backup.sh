#!/bin/bash
# Backup diário do banco do rateio (mantém 60 dias)
cd /home/carlo/rateio || exit 1
/home/carlo/rateio/.venv/bin/python -c "import sqlite3; s=sqlite3.connect('rateio.db'); d=sqlite3.connect('backups/rateio-$(date +%F).db'); s.backup(d); d.close()"
chmod 600 backups/*.db
find backups -name 'rateio-*.db' -mtime +60 -delete
# anexos (NFs em PDF/imagem/XML)
if [ -d anexos ]; then
  tar -czf "backups/anexos-$(date +%F).tar.gz" anexos && chmod 600 backups/anexos-*.tar.gz
  find backups -name 'anexos-*.tar.gz' -mtime +60 -delete
fi
