"""Cria (ou redefine a senha de) um administrador.  Uso: .venv/bin/python criar_admin.py <login> "<Nome>" """
import secrets
import string
import sys

from werkzeug.security import generate_password_hash

import db

login = (sys.argv[1] if len(sys.argv) > 1 else "admin").lower()
nome = sys.argv[2] if len(sys.argv) > 2 else "Administrador"
senha = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(10)) + "9a"
con = db.connect()
db.init_db(con)
if con.execute("SELECT 1 FROM usuario WHERE login=?", (login,)).fetchone():
    con.execute("UPDATE usuario SET senha_hash=?, trocar_senha=1, ativo=1, perfil='admin' WHERE login=?",
                (generate_password_hash(senha), login))
else:
    con.execute("INSERT INTO usuario(nome, login, senha_hash, perfil, ativo, trocar_senha, criado_em) "
                "VALUES (?,?,?,'admin',1,1,?)", (nome, login, generate_password_hash(senha), db.now()))
con.execute("INSERT INTO auditoria(quando, usuario, acao, entidade, detalhe) VALUES (?,?,?,?,?)",
            (db.now(), "sistema", "criou/redefiniu admin", "usuario", login))
con.commit()
print(f"Login: {login}\nSenha provisória: {senha}\n(será pedida a troca no primeiro acesso)")
