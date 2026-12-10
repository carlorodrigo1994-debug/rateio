# Sistema de Gestão de Rateio

Publicado em https://carloantunes.com.br/rateio/ (túnel Cloudflare → nginx portao-homepage → 172.19.0.1:8095).

- App: Flask + SQLite (`rateio.db`), serviço systemd `rateio` (gunicorn, SCRIPT_NAME=/rateio).
- `importar.py --reset`: reimporta as planilhas de `planilhas/` (APAGA o banco). Relatório em `importacao_relatorio.txt`.
- `criar_admin.py <login> "<Nome>"`: cria ou redefine a senha de um administrador.
- Backup diário às 02:30 em `backups/` (cron do usuário, 60 dias).
- Perfis: operador (gera e consulta), gestor (+ cadastros e cancelamento), admin (+ usuários, auditoria e configurações).
