"""Sistema de Gestão de Rateio - Flask."""
import io
import json
import os
import re
import secrets
from datetime import date, datetime, timedelta
from functools import wraps
from types import SimpleNamespace

from flask import (Flask, abort, flash, jsonify, redirect, render_template, request, send_file, session,
                   url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import db as dbm
import obras
import padroes
from calculo import BASE_LABEL, ESCOPOS, METODOS, METODOS_TABELA, SQL_PADRAO, calcular, regra_efetiva
from db import audit, cfg, ex, q, scalar

PERFIS = {"admin": "Administrador", "gestor": "Gestor", "operador": "Operador"}
# o que cada perfil pode fazer
PERM = {
    "admin": {"gerar", "cadastros", "cancelar", "usuarios", "config"},
    "gestor": {"gerar", "cadastros", "cancelar"},
    "operador": {"gerar"},
}
MESES = ["", "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho", "Julho", "Agosto", "Setembro", "Outubro",
         "Novembro", "Dezembro"]


# ---------------- formatação ----------------
def cnpj_valido(v):
    d = re.sub(r"\D", "", v or "")
    if len(d) != 14 or d == d[0] * 14:
        return False
    for n in (12, 13):
        pesos = list(range(n - 7, 1, -1)) + list(range(9, 1, -1))
        soma = sum(int(x) * p for x, p in zip(d[:n], pesos))
        dv = 11 - soma % 11
        if (0 if dv >= 10 else dv) != int(d[n]):
            return False
    return True


def fmt_edit(v, casas=4):
    """Número para campo editável: vírgula decimal, sem separador de milhar, sem zeros à direita."""
    if v is None or v == "" or v == 0:
        return ""
    t = f"{float(v):.{casas}f}".rstrip("0").rstrip(".")
    return t.replace(".", ",")


def dia_valido(v):
    try:
        n = int(str(v or "").strip())
    except ValueError:
        return None
    return n if 1 <= n <= 31 else None


def fmt_cnpj(v):
    d = re.sub(r"\D", "", v or "")
    return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}" if len(d) == 14 else (v or "").strip()


def fmt_num(v, casas=2):
    if v is None or v == "":
        return ""
    s = f"{float(v):,.{casas}f}"
    return s.replace(",", "X").replace(".", ",").replace("X", ".")


def fmt_money(v):
    return "R$ " + fmt_num(v or 0, 2)


def fmt_pct(v, casas=4):
    return fmt_num(v or 0, casas) + "%"


def fmt_date(v):
    if not v:
        return ""
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").strftime("%d/%m/%Y")
    except ValueError:
        return v


def fmt_dt(v):
    if not v:
        return ""
    try:
        return datetime.strptime(str(v)[:19], "%Y-%m-%d %H:%M:%S").strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return v


def fmt_comp(v):
    """'2026-04' -> 'Abril/2026'"""
    m = re.fullmatch(r"(\d{4})-(\d{2})", str(v or ""))
    return f"{MESES[int(m.group(2))]}/{m.group(1)}" if m else (v or "")


def parse_num(s):
    """Aceita '1.234,56', '1234.56', '1234,56'."""
    s = str(s or "").strip().replace("R$", "").replace(" ", "")
    if not s:
        return None
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return None


# ---------------- autenticação ----------------
def current_user():
    uid = session.get("uid")
    if not uid:
        return None
    return q("SELECT * FROM usuario WHERE id=? AND ativo=1", (uid,), one=True)


def can(perm):
    u = current_user()
    return bool(u and perm in PERM.get(u["perfil"], set()))


def login_required(perm=None):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            u = current_user()
            if not u:
                return redirect(url_for("login", next=request.script_root + request.full_path.rstrip("?")))
            if u["trocar_senha"] and request.endpoint not in ("minha_conta", "logout"):
                flash("Defina uma nova senha para continuar.", "aviso")
                return redirect(url_for("minha_conta"))
            if perm and perm not in PERM.get(u["perfil"], set()):
                abort(403)
            return fn(*a, **kw)
        return wrapper
    return deco


def senha_valida(s):
    if len(s) < 8:
        return "A senha precisa ter pelo menos 8 caracteres."
    if not (re.search(r"[A-Za-z]", s) and re.search(r"\d", s)):
        return "A senha precisa ter letras e números."
    return None


def create_app():
    app = Flask(__name__)
    key_file = os.path.join(os.path.dirname(dbm.DB_PATH), ".secret_key")
    if not os.path.exists(key_file):
        with open(key_file, "w") as fh:
            fh.write(secrets.token_hex(32))
        os.chmod(key_file, 0o600)
    app.secret_key = open(key_file).read().strip()
    app.config.update(
        PERMANENT_SESSION_LIFETIME=timedelta(hours=10),
        SESSION_COOKIE_NAME="rateio_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("RATEIO_HTTPS") == "1",
        SESSION_COOKIE_PATH=os.environ.get("SCRIPT_NAME") or "/",
        MAX_CONTENT_LENGTH=20 * 1024 * 1024,
    )
    if os.environ.get("RATEIO_PROXY") == "1":
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
    app.teardown_appcontext(dbm.close_db)
    dbm.init_db()

    app.jinja_env.filters.update(ed=fmt_edit, money=fmt_money, num=fmt_num, pct=fmt_pct, d=fmt_date, dt=fmt_dt, comp=fmt_comp)
    app.jinja_env.globals.update(can=can, PERFIS=PERFIS, METODOS=METODOS, ESCOPOS=ESCOPOS, BASE_LABEL=BASE_LABEL,
                                 METODOS_TABELA=METODOS_TABELA, cfg=cfg)

    # rateios padrão (padroes.py): lista_padroes é preenchida em padroes.registrar
    h_pad = SimpleNamespace(login_required=login_required, uname=lambda: uname(), can=can, parse_num=parse_num,
                            fmt_num=fmt_num, fmt_edit=fmt_edit)

    # ---------------- CSRF ----------------
    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        return session["csrf"]

    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def check_csrf():
        if request.method == "POST":
            tok = request.form.get("csrf") or request.headers.get("X-CSRF")
            if not tok or tok != session.get("csrf"):
                abort(400, "Sessão expirada. Recarregue a página e tente novamente.")

    @app.after_request
    def headers(resp):
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        return resp

    @app.context_processor
    def ctx():
        u = current_user()
        atrasadas = 0
        if u and request.endpoint not in ("static", "login"):
            try:
                atrasadas = sum(1 for x in vencimentos_mes(date.today().strftime("%Y-%m")) if x["status"] == "atrasada")
            except Exception:  # nunca derrubar a página por causa do contador
                atrasadas = 0
        return dict(user=u, hoje=date.today(), notas_atrasadas=atrasadas)

    def uname():
        u = current_user()
        return u["nome"] if u else "?"

    @app.errorhandler(403)
    def e403(_e):
        return render_template("erro.html", titulo="Acesso negado",
                               msg="Seu perfil não tem permissão para esta área."), 403

    @app.errorhandler(404)
    def e404(_e):
        return render_template("erro.html", titulo="Não encontrado", msg="A página procurada não existe."), 404

    @app.errorhandler(413)
    def e413(_e):
        return render_template("erro.html", titulo="Arquivo grande demais",
                               msg="O tamanho máximo por envio é 20 MB. Volte e envie um arquivo menor."), 413

    @app.errorhandler(400)
    def e400(e):
        return render_template("erro.html", titulo="Requisição inválida", msg=e.description), 400

    # ---------------- login ----------------
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            login_ = request.form.get("login", "").strip().lower()
            ip = request.headers.get("X-Forwarded-For", request.remote_addr or "")
            limite = (datetime.now() - timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
            falhas = scalar("SELECT COUNT(*) FROM auditoria WHERE acao='login_falhou' AND quando>? AND "
                            "(detalhe=? OR detalhe LIKE ?)", (limite, login_, f"%ip={ip}"))
            if falhas >= 8:
                flash("Muitas tentativas. Aguarde 15 minutos e tente de novo.", "erro")
                return render_template("login.html"), 429
            u = q("SELECT * FROM usuario WHERE lower(login)=? AND ativo=1", (login_,), one=True)
            if u and check_password_hash(u["senha_hash"], request.form.get("senha", "")):
                session.clear()
                session["uid"] = u["id"]
                session.permanent = True
                ex("UPDATE usuario SET ultimo_acesso=? WHERE id=?", (dbm.now(), u["id"]))
                audit(u["nome"], "login", "usuario", u["id"])
                nxt = request.args.get("next") or ""
                raiz = (request.script_root or "") + "/"
                ok = nxt.startswith(raiz) and not nxt.startswith("//") and "\\" not in nxt
                return redirect(nxt if ok else url_for("painel"))
            audit(login_ or "?", "login_falhou", "usuario", None, f"{login_} ip={ip}")
            flash("Usuário ou senha inválidos.", "erro")
        return render_template("login.html")

    @app.route("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.route("/minha-conta", methods=["GET", "POST"])
    @login_required()
    def minha_conta():
        u = current_user()
        if request.method == "POST":
            atual, nova, conf = (request.form.get(k, "") for k in ("atual", "nova", "confirma"))
            if not check_password_hash(u["senha_hash"], atual):
                flash("Senha atual incorreta.", "erro")
            elif nova != conf:
                flash("A confirmação não confere com a nova senha.", "erro")
            elif (err := senha_valida(nova)):
                flash(err, "erro")
            else:
                ex("UPDATE usuario SET senha_hash=?, trocar_senha=0 WHERE id=?", (generate_password_hash(nova), u["id"]))
                audit(u["nome"], "trocou a senha", "usuario", u["id"])
                flash("Senha alterada com sucesso.", "ok")
                return redirect(url_for("painel"))
        return render_template("conta.html")

    # ---------------- painel ----------------
    @app.route("/")
    @login_required()
    def painel():
        comp = date.today().strftime("%Y-%m")
        stats = dict(
            centros=scalar("SELECT COUNT(*) FROM centro_custo WHERE ativo=1"),
            empresas=scalar("SELECT COUNT(*) FROM empresa WHERE ativo=1"),
            contratos=scalar("SELECT COUNT(*) FROM contrato WHERE ativo=1"),
            area=scalar("SELECT COALESCE(SUM(area_m2),0) FROM centro_custo WHERE ativo=1"),
            rateios_mes=scalar("SELECT COUNT(*) FROM rateio WHERE status='emitido' AND substr(criado_em,1,7)=?", (comp,)),
            valor_mes=scalar("SELECT COALESCE(SUM(valor_total),0) FROM rateio WHERE status='emitido' "
                             "AND substr(criado_em,1,7)=?", (comp,)),
            valor_contratos=scalar("SELECT COALESCE(SUM(valor_mensal),0) FROM contrato WHERE ativo=1"),
        )
        ultimos = q(SQL_RATEIO_LISTA + " ORDER BY r.id DESC LIMIT 8")
        pendentes = q(SQL_CONTRATO + " WHERE c.ativo=1 AND c.pendencia IS NOT NULL AND c.pendencia<>'' " + ORDEM_CONTRATO)
        comp_ant = mes_menos(comp, 1)
        conf = conferencia_dados(comp_ant)
        mensais = [x for x in conf if x["mensal"]]
        conf_res = dict(comp=comp_ant, total=len(mensais), lancados=sum(1 for x in mensais if x["lanc"]))
        hoje_s = date.today().isoformat()
        limite = (date.today() + timedelta(days=60)).isoformat()
        vencendo = q(SQL_CONTRATO + " WHERE c.ativo=1 AND c.vigencia_fim IS NOT NULL AND c.vigencia_fim<>'' "
                     "AND c.vigencia_fim<=? ORDER BY c.vigencia_fim", (limite,))
        revisar = scalar("SELECT COUNT(*) FROM contrato WHERE ativo=1 AND regra_de_id IS NULL "
                         "AND COALESCE(atualizado_em, criado_em) < ?",
                         ((date.today() - timedelta(days=365)).isoformat(),))
        venc = vencimentos_mes(comp)
        atrasadas = [x for x in venc if x["status"] == "atrasada"]
        proximas = [x for x in venc if x["status"] == "proxima"]
        return render_template("painel.html", stats=stats, ultimos=ultimos, pendentes=pendentes, conf=conf_res,
                               atrasadas=atrasadas, proximas=proximas,
                               vencendo=vencendo, hoje_s=hoje_s, revisar=revisar)

    # ---------------- helpers ----------------
    SQL_CONTRATO = """SELECT c.*, e.nome AS empresa_nome, e.cnpj AS empresa_cnpj, u.nome AS unidade_nome
                      FROM contrato c LEFT JOIN empresa e ON e.id=c.empresa_id
                      LEFT JOIN unidade u ON u.id=c.escopo_unidade_id"""
    ORDEM_CONTRATO = (" ORDER BY e.nome, CAST(substr(c.criterio,2) AS INTEGER) IS NULL, "
                      "CAST(substr(c.criterio,2) AS INTEGER), c.servico")
    SQL_RATEIO_LISTA = """SELECT r.*, (SELECT group_concat(COALESCE(s.criterio || ' ', '') || s.servico, ' | ')
                          FROM rateio_servico s WHERE s.rateio_id=r.id) AS servicos,
                          (SELECT COUNT(*) FROM rateio_servico s WHERE s.rateio_id=r.id) AS n_serv,
                          (SELECT COUNT(*) FROM anexo x WHERE x.rateio_id=r.id) AS n_anexos
                          FROM rateio r"""

    def get_contrato(cid):
        c = q(SQL_CONTRATO + " WHERE c.id=?", (cid,), one=True)
        if not c:
            abort(404)
        return c

    def get_empresa(eid):
        e = q("SELECT * FROM empresa WHERE id=?", (eid,), one=True)
        if not e:
            abort(404)
        return e

    def empresas_ativas():
        return q("""SELECT e.*, (SELECT COUNT(*) FROM contrato c WHERE c.empresa_id=e.id AND c.ativo=1) AS n_serv
                    FROM empresa e WHERE e.ativo=1 ORDER BY e.nome""")

    def servicos_da_empresa(eid, so_ativos=True):
        return q(SQL_CONTRATO + " WHERE c.empresa_id=?" + (" AND c.ativo=1" if so_ativos else "") + ORDEM_CONTRATO,
                 (eid,))

    def nome_servico(c):
        return " · ".join(x for x in (c["criterio"], c["servico"]) if x)

    # ---------------- empresas ----------------
    @app.route("/empresas")
    @login_required()
    def empresas():
        a = request.args
        where, args = ["1=1"], []
        if a.get("busca"):
            where.append("(e.nome LIKE ? OR e.razao_social LIKE ? OR e.cnpj LIKE ? OR e.id IN "
                         "(SELECT empresa_id FROM contrato WHERE servico LIKE ? OR criterio LIKE ?))")
            args += [f"%{a['busca']}%"] * 5
        if a.get("situacao", "ativos") == "ativos":
            where.append("e.ativo=1")
        elif a.get("situacao") == "inativos":
            where.append("e.ativo=0")
        rows = q(f"""SELECT e.*,
                     (SELECT COUNT(*) FROM contrato c WHERE c.empresa_id=e.id AND c.ativo=1) AS n_serv,
                     (SELECT COALESCE(SUM(valor_mensal),0) FROM contrato c WHERE c.empresa_id=e.id AND c.ativo=1) AS mensal,
                     (SELECT group_concat(COALESCE(criterio, '-'), ', ') FROM contrato c WHERE c.empresa_id=e.id AND c.ativo=1) AS criterios,
                     (SELECT COUNT(*) FROM contrato c WHERE c.empresa_id=e.id AND c.ativo=1 AND c.pendencia<>'') AS n_pend,
                     (SELECT MAX(criado_em) FROM rateio r WHERE r.empresa_id=e.id AND r.status='emitido') AS ultimo
                     FROM empresa e WHERE {' AND '.join(where)} ORDER BY e.nome""", args)
        return render_template("empresas.html", rows=rows)

    @app.route("/empresas/<int:eid>")
    @login_required()
    def empresa_ver(eid):
        e = get_empresa(eid)
        servs = q("""SELECT c.*, (SELECT COUNT(*) FROM contrato_cc x WHERE x.contrato_id=c.id) AS n_cc
                     FROM contrato c WHERE c.empresa_id=? ORDER BY c.ativo DESC,
                     CAST(substr(c.criterio,2) AS INTEGER) IS NULL, CAST(substr(c.criterio,2) AS INTEGER), c.servico""",
                  (eid,))
        hist = q(SQL_RATEIO_LISTA + " WHERE r.empresa_id=? ORDER BY r.id DESC LIMIT 30", (eid,))
        return render_template("empresa_ver.html", e=e, servs=servs, hist=hist)

    @app.route("/empresas/nova", methods=["GET", "POST"])
    @app.route("/empresas/<int:eid>/editar", methods=["GET", "POST"])
    @login_required("cadastros")
    def empresa_form(eid=None):
        e = get_empresa(eid) if eid else None
        if request.method == "POST":
            f = request.form
            nome = f.get("nome", "").strip()
            erro = None
            if not nome:
                erro = "Informe o nome da empresa."
            elif scalar("SELECT 1 FROM empresa WHERE lower(nome)=lower(?) AND id<>?", (nome, eid or 0)):
                erro = "Já existe uma empresa com esse nome."
            elif f.get("cnpj", "").strip() and not cnpj_valido(f["cnpj"]):
                erro = "CNPJ inválido. Confira os números (os dígitos verificadores não conferem)."
            if erro:
                flash(erro, "erro")
                return render_template("empresa_form.html", e=e, f=f)
            dados = dict(nome=nome, razao_social=f.get("razao_social", "").strip() or None,
                         cnpj=fmt_cnpj(f.get("cnpj", "")) or None, contato=f.get("contato", "").strip() or None,
                         telefone=f.get("telefone", "").strip() or None, email=f.get("email", "").strip() or None,
                         obs=f.get("obs", "").strip() or None, ativo=1 if f.get("ativo") else 0,
                         dia_emissao=dia_valido(f.get("dia_emissao")), contrato=0 if f.get("contrato") == "0" else 1,
                         atualizado_em=dbm.now())
            d = dbm.get_db()
            if eid:
                d.execute(f"UPDATE empresa SET {', '.join(k + '=?' for k in dados)} WHERE id=?", list(dados.values()) + [eid])
                d.execute("UPDATE contrato SET fornecedor=? WHERE empresa_id=?", (nome, eid))
                acao = "editou empresa"
            else:
                dados["criado_em"] = dbm.now()
                eid = d.execute(f"INSERT INTO empresa({', '.join(dados)}) VALUES ({', '.join('?' * len(dados))})",
                                list(dados.values())).lastrowid
                acao = "criou empresa"
            d.commit()
            audit(uname(), acao, "empresa", eid, nome)
            flash("Empresa salva." + ("" if e else " Agora cadastre os serviços/contratos dela."), "ok")
            return redirect(url_for("empresa_ver", eid=eid))
        return render_template("empresa_form.html", e=e, f=e or {"ativo": 1, "contrato": 1})

    # ---------------- gravação do documento de rateio (usado também pelo lançamento de nota fiscal) ----------------
    def gravar_rateio(e, linhas, nf, nf_data, competencia, observacao, rid=None, commit=True):
        """Cria (ou regrava, mantendo o número, se rid for informado) o rateio de uma NF.
        linhas = [(contrato, valor, itens_calculados)]. Devolve (rid, numero)."""
        d = dbm.get_db()
        total = round(sum(v for _, v, _ in linhas), 2)
        c0 = linhas[0][0]
        um = len(linhas) == 1
        cab = (e["id"], e["nome"], e["cnpj"], c0["id"] if um else None,
               ", ".join(c["criterio"] for c, _, _ in linhas if c["criterio"]) or None, e["nome"],
               c0["conta_contabil"] if um else None, c0["metodo"] if um else None,
               nf, nf_data, competencia, total, observacao)
        if rid:
            numero = scalar("SELECT numero FROM rateio WHERE id=?", (rid,))
            d.execute("""UPDATE rateio SET empresa_id=?, empresa=?, cnpj=?, contrato_id=?, criterio=?, fornecedor=?,
                         conta_contabil=?, metodo=?, nf_numero=?, nf_data=?, competencia=?, valor_total=?, observacao=?
                         WHERE id=?""", cab + (rid,))
            d.execute("DELETE FROM rateio_item WHERE rateio_id=?", (rid,))
            d.execute("DELETE FROM rateio_servico WHERE rateio_id=?", (rid,))
        else:
            ano = date.today().year
            chave = f"seq_rateio_{ano}"
            ultimo_num = scalar("SELECT MAX(CAST(substr(numero, 7) AS INTEGER)) FROM rateio WHERE numero LIKE ?",
                                (f"R{ano}-%",)) or 0
            seq = max(int(cfg(chave, "0") or 0), ultimo_num) + 1
            numero = f"R{ano}-{seq:05d}"
            d.execute("INSERT INTO config(chave, valor) VALUES (?,?) ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor",
                      (chave, str(seq)))
            rid = d.execute(
                """INSERT INTO rateio(empresa_id, empresa, cnpj, contrato_id, criterio, fornecedor, conta_contabil,
                   metodo, nf_numero, nf_data, competencia, valor_total, observacao, numero, status, criado_por, criado_em)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'emitido',?,?)""", cab + (numero, uname(), dbm.now())).lastrowid
        for o, (c, v, itens) in enumerate(linhas):
            sid = d.execute("""INSERT INTO rateio_servico(rateio_id, ordem, contrato_id, criterio, servico, conta_contabil,
                               metodo, valor) VALUES (?,?,?,?,?,?,?,?)""",
                            (rid, o, c["id"], c["criterio"], c["servico"], c["conta_contabil"],
                             regra_efetiva(c)["metodo"], v)).lastrowid
            for i, it in enumerate(itens):
                d.execute("""INSERT INTO rateio_item(rateio_id, servico_id, ordem, cc_codigo, cc_nome, unidade, base,
                             percentual, valor) VALUES (?,?,?,?,?,?,?,?,?)""",
                          (rid, sid, i, it["cc_codigo"], it["cc_nome"], it["unidade"], it["base"], it["percentual"],
                           it["valor"]))
        if commit:
            d.commit()
        return rid, numero

    # ---------------- gerar rateio (nota fiscal de uma empresa) ----------------
    @app.route("/rateios/novo", methods=["GET", "POST"])
    @login_required("gerar")
    def rateio_novo():
        emps = empresas_ativas()
        if request.method == "POST":
            f = request.form
            e = get_empresa(int(f.get("empresa_id") or 0))
            erros, linhas = [], []
            for cid in f.getlist("servico"):
                c = get_contrato(int(cid))
                if c["empresa_id"] != e["id"]:
                    abort(400, "Serviço não pertence à empresa.")
                v = parse_num(f.get(f"valor_{cid}"))
                if not v or v <= 0:
                    erros.append(f"Informe o valor de '{nome_servico(c)}'.")
                    continue
                itens, _ = calcular(c, v)
                if not itens:
                    erros.append(f"'{nome_servico(c)}' ainda não tem regra de rateio configurada.")
                    continue
                linhas.append((c, v, itens))
            if not f.getlist("servico"):
                erros.append("Marque pelo menos um serviço da nota.")
            if not re.fullmatch(r"\d{4}-\d{2}", f.get("competencia", "")):
                erros.append("Informe a competência (mês/ano).")
            nf = f.get("nf_numero", "").strip()
            if not nf:
                erros.append("Informe o número da nota fiscal.")
            elif not f.get("confirma_dup"):
                dup = q("SELECT numero FROM rateio WHERE empresa_id=? AND nf_numero=? AND status='emitido'", (e["id"], nf))
                if dup:
                    erros.append(f"A NF {nf} desta empresa já tem rateio emitido ({', '.join(r['numero'] for r in dup)}). "
                                 "Se for mesmo outro rateio, marque 'emitir mesmo assim'.")
                    f = f.copy()
                    f["mostrar_dup"] = "1"
            if erros:
                for x in erros:
                    flash(x, "erro")
                return render_template("rateio_novo.html", empresas=emps, form=f, sel=f.getlist("servico"),
                                       valores={k[6:]: v for k, v in f.items() if k.startswith("valor_")})
            rid, numero = gravar_rateio(e, linhas, nf, f.get("nf_data") or None, f["competencia"],
                                        f.get("observacao", "").strip() or None)
            total = round(sum(v for _, v, _ in linhas), 2)
            audit(uname(), "emitiu rateio", "rateio", rid,
                  f"{numero} {e['nome']} NF {nf} {fmt_money(total)} | " + "; ".join(nome_servico(c) for c, _, _ in linhas))
            n_anx, erros_anx = salvar_anexos(rid, request.files.getlist("arquivo"))
            for x in erros_anx:
                flash(x, "erro")
            flash(f"Rateio {numero} emitido." + (f" {n_anx} anexo(s) salvo(s)." if n_anx else ""), "ok")
            return redirect(url_for("rateio_ver", rid=rid))
        if not request.args.get("antigo"):
            return redirect(url_for("nota_form", empresa=request.args.get("empresa") or None,
                                    servico=request.args.get("servico") or None))
        form = {"competencia": date.today().strftime("%Y-%m"), "empresa_id": request.args.get("empresa", ""),
                "servico_pre": request.args.get("servico", "")}
        if form["servico_pre"] and not form["empresa_id"]:
            c = q("SELECT empresa_id FROM contrato WHERE id=?", (form["servico_pre"],), one=True)
            form["empresa_id"] = str(c["empresa_id"]) if c else ""
        return render_template("rateio_novo.html", empresas=emps, form=form,
                               sel=[form["servico_pre"]] if form["servico_pre"] else [], valores={})

    @app.route("/api/empresa/<int:eid>/servicos")
    @login_required("gerar")
    def api_servicos(eid):
        e = get_empresa(eid)
        return jsonify(empresa=dict(id=e["id"], nome=e["nome"], cnpj=e["cnpj"] or ""),
                       servicos=[dict(id=c["id"], criterio=c["criterio"] or "", servico=c["servico"] or "",
                                      conta=c["conta_contabil"] or "", valor_mensal=c["valor_mensal"] or 0,
                                      metodo=METODOS.get(regra_efetiva(c)["metodo"], "")
                                      + (" (regra vinculada)" if c["regra_de_id"] else ""),
                                      pendencia=c["pendencia"] or "")
                                 for c in servicos_da_empresa(eid)])

    @app.route("/api/simular")
    @login_required("gerar")
    def api_simular():
        c = get_contrato(int(request.args.get("contrato_id") or 0))
        valor = parse_num(request.args.get("valor")) or 0
        itens, avisos = calcular(c, valor)
        return jsonify(
            contrato=dict(id=c["id"], criterio=c["criterio"], fornecedor=c["empresa_nome"], servico=c["servico"],
                          conta=c["conta_contabil"] or "", metodo=METODOS.get(regra_efetiva(c)["metodo"], ""),
                          valor_mensal=c["valor_mensal"], pendencia=c["pendencia"] or ""),
            base_label=BASE_LABEL.get(c["metodo"], "Base"),
            itens=[{k: it[k] for k in ("cc_codigo", "cc_nome", "unidade", "base", "percentual", "valor")}
                   for it in itens],
            total=sum(it["valor"] for it in itens), avisos=avisos)

    # ---------------- histórico ----------------
    @app.route("/rateios")
    @login_required()
    def rateios():
        a = request.args
        where, args = ["1=1"], []
        if a.get("busca"):
            where.append("(r.numero LIKE ? OR r.empresa LIKE ? OR r.nf_numero LIKE ? OR r.id IN "
                         "(SELECT rateio_id FROM rateio_servico WHERE servico LIKE ? OR criterio LIKE ?))")
            args += [f"%{a['busca']}%"] * 5
        if a.get("empresa"):
            where.append("r.empresa_id=?")
            args.append(a["empresa"])
        if a.get("servico"):
            where.append("r.id IN (SELECT rateio_id FROM rateio_servico WHERE contrato_id=?)")
            args.append(a["servico"])
        if a.get("competencia"):
            where.append("r.competencia=?")
            args.append(a["competencia"])
        if a.get("status"):
            where.append("r.status=?")
            args.append(a["status"])
        if a.get("cc"):
            where.append("r.id IN (SELECT rateio_id FROM rateio_item WHERE cc_codigo=?)")
            args.append(a["cc"])
        w = " AND ".join(where)
        pag = max(int(a.get("pag", 1) or 1), 1)
        total = scalar(f"SELECT COUNT(*) FROM rateio r WHERE {w}", args)
        soma = scalar(f"SELECT COALESCE(SUM(r.valor_total),0) FROM rateio r WHERE {w} AND r.status='emitido'", args)
        if a.get("exportar"):
            rows = q(SQL_RATEIO_LISTA + f" WHERE {w} ORDER BY r.id DESC", args)
            return xlsx("historico_rateios.xlsx", "Rateios",
                        ["Número", "Emitido em", "Empresa", "CNPJ", "Serviços", "NF", "Data NF", "Competência", "Valor",
                         "Status", "Emitido por"],
                        [[r["numero"], fmt_dt(r["criado_em"]), r["empresa"], r["cnpj"], r["servicos"], r["nf_numero"],
                          fmt_date(r["nf_data"]), fmt_comp(r["competencia"]), r["valor_total"], r["status"],
                          r["criado_por"]] for r in rows], moeda=[8])
        rows = q(SQL_RATEIO_LISTA + f" WHERE {w} ORDER BY r.id DESC LIMIT 50 OFFSET ?", args + [(pag - 1) * 50])
        return render_template("rateios.html", rows=rows, total=total, soma=soma, pag=pag,
                               paginas=max((total + 49) // 50, 1), empresas=q("SELECT id, nome FROM empresa ORDER BY nome"))

    def get_rateio(rid):
        """Devolve (rateio, [serviços com itens], consolidado por CC)."""
        r = q("SELECT * FROM rateio WHERE id=?", (rid,), one=True)
        if not r:
            abort(404)
        servs = []
        for s in q("SELECT * FROM rateio_servico WHERE rateio_id=? ORDER BY ordem", (rid,)):
            itens = q("SELECT * FROM rateio_item WHERE servico_id=? ORDER BY ordem", (s["id"],))
            servs.append(dict(s=s, itens=itens, metodo=METODOS.get(s["metodo"], s["metodo"] or "")))
        cons = {}
        for sv in servs:
            for it in sv["itens"]:
                k = it["cc_codigo"]
                if k not in cons:
                    cons[k] = dict(cc_codigo=k, cc_nome=it["cc_nome"], unidade=it["unidade"], valor=0)
                cons[k]["valor"] += it["valor"]
        tot = r["valor_total"] or 0
        consolidado = sorted(cons.values(), key=lambda x: -x["valor"])
        for x in consolidado:
            x["valor"] = round(x["valor"], 2)
            x["percentual"] = x["valor"] / tot * 100 if tot else 0
        return r, servs, consolidado

    @app.route("/rateios/<int:rid>")
    @login_required()
    def rateio_ver(rid):
        r, servs, consolidado = get_rateio(rid)
        por_unidade = {}
        for it in consolidado:
            u = por_unidade.setdefault(it["unidade"] or "-", [0, 0])
            u[0] += it["percentual"]
            u[1] += it["valor"]
        anexos = q("SELECT * FROM anexo WHERE rateio_id=? ORDER BY id", (rid,))
        nf_controle = q("SELECT id, protocolo_id FROM nota_fiscal WHERE rateio_id=?", (rid,), one=True)
        return render_template("rateio_ver.html", r=r, servs=servs, consolidado=consolidado, por_unidade=por_unidade,
                               anexos=anexos, nf_controle=nf_controle)

    @app.route("/rateios/<int:rid>/imprimir")
    @login_required()
    def rateio_imprimir(rid):
        r, servs, consolidado = get_rateio(rid)
        audit(uname(), "imprimiu rateio", "rateio", rid, r["numero"])
        return render_template("rateio_imprimir.html", r=r, servs=servs, consolidado=consolidado)

    @app.route("/rateios/<int:rid>/excel")
    @login_required()
    def rateio_excel(rid):
        r, servs, consolidado = get_rateio(rid)
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        wb = Workbook()
        ws = wb.active
        ws.title = "Rateio"
        bold = Font(bold=True)
        fill = PatternFill("solid", fgColor="1F3A5F")
        fill2 = PatternFill("solid", fgColor="E8EEF6")
        thin = Side(style="thin", color="CCCCCC")
        ws.append([cfg("instituicao")])
        ws["A1"].font = Font(bold=True, size=14)
        ws.append([f"{cfg('titulo_impresso')} - Nº {r['numero']}"])
        ws["A2"].font = Font(bold=True, size=12)
        ws.append([])
        for k, v in [("Empresa", r["empresa"]), ("CNPJ", r["cnpj"]), ("Nota fiscal", r["nf_numero"]),
                     ("Data da NF", fmt_date(r["nf_data"])), ("Competência", fmt_comp(r["competencia"])),
                     ("Valor total da nota", r["valor_total"]),
                     ("Emitido por", f"{r['criado_por']} em {fmt_dt(r['criado_em'])}"), ("Status", r["status"].upper())]:
            ws.append([k, v])
            ws.cell(ws.max_row, 1).font = bold
            if k.startswith("Valor"):
                ws.cell(ws.max_row, 2).number_format = '"R$" #,##0.00'

        def tabela(titulo, itens, subtotal):
            ws.append([])
            ws.append([titulo])
            ws.cell(ws.max_row, 1).font = Font(bold=True, size=12, color="1F3A5F")
            ws.append(["Código CC", "Centro de custo", "Unidade", "% do rateio", "Valor (R$)"])
            for j in range(1, 6):
                c = ws.cell(ws.max_row, j)
                c.font, c.fill, c.alignment = Font(bold=True, color="FFFFFF"), fill, Alignment(horizontal="center")
            for it in itens:
                ws.append([it["cc_codigo"], it["cc_nome"], it["unidade"], it["percentual"] / 100, it["valor"]])
                ws.cell(ws.max_row, 4).number_format = "0.0000%"
                ws.cell(ws.max_row, 5).number_format = '#,##0.00'
                for j in range(1, 6):
                    ws.cell(ws.max_row, j).border = Border(bottom=thin)
            ws.append(["", subtotal, "", sum(i["percentual"] for i in itens) / 100, sum(i["valor"] for i in itens)])
            for j in range(1, 6):
                ws.cell(ws.max_row, j).font = bold
                ws.cell(ws.max_row, j).fill = fill2
            ws.cell(ws.max_row, 4).number_format = "0.0000%"
            ws.cell(ws.max_row, 5).number_format = '#,##0.00'

        for sv in servs:
            s = sv["s"]
            tabela(f"{s['criterio'] + ' · ' if s['criterio'] else ''}{s['servico']} — conta {s['conta_contabil'] or '-'} — "
                   f"{fmt_money(s['valor'])}", sv["itens"], "SUBTOTAL DO SERVIÇO")
        if len(servs) > 1:
            tabela("Consolidado da nota por centro de custo", consolidado, "TOTAL DA NOTA")
        for col, w in zip("ABCDE", (18, 48, 30, 14, 16)):
            ws.column_dimensions[col].width = w
        bio = io.BytesIO()
        wb.save(bio)
        bio.seek(0)
        return send_file(bio, as_attachment=True, download_name=f"rateio_{r['numero']}.xlsx",
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    @app.route("/rateios/<int:rid>/cancelar", methods=["POST"])
    @login_required("cancelar")
    def rateio_cancelar(rid):
        r, _, _ = get_rateio(rid)
        motivo = request.form.get("motivo", "").strip()
        if not motivo:
            flash("Informe o motivo do cancelamento.", "erro")
        elif r["status"] != "emitido":
            flash("Este rateio já está cancelado.", "erro")
        else:
            ex("UPDATE rateio SET status='cancelado', cancelado_por=?, cancelado_em=?, motivo_cancelamento=? WHERE id=?",
               (uname(), dbm.now(), motivo, rid))
            audit(uname(), "cancelou rateio", "rateio", rid, f"{r['numero']}: {motivo}")
            flash(f"Rateio {r['numero']} cancelado.", "ok")
        return redirect(url_for("rateio_ver", rid=rid))

    @app.route("/rateios/<int:rid>/apagar", methods=["POST"])
    @login_required("usuarios")
    def rateio_apagar(rid):
        """Exclusão definitiva: só administrador, confirmando a própria senha."""
        r, servs, _ = get_rateio(rid)
        u = current_user()
        if not check_password_hash(u["senha_hash"], request.form.get("senha", "")):
            audit(u["nome"], "tentou apagar rateio (senha incorreta)", "rateio", rid, r["numero"])
            flash("Senha incorreta. O rateio não foi apagado.", "erro")
            return redirect(url_for("rateio_ver", rid=rid))
        resumo = (f"{r['numero']} | {r['empresa'] or r['fornecedor']} | NF {r['nf_numero'] or '-'} | "
                  f"{fmt_comp(r['competencia'])} | {fmt_money(r['valor_total'])} | status {r['status']} | "
                  f"emitido por {r['criado_por']} em {fmt_dt(r['criado_em'])} | serviços: "
                  + "; ".join(f"{s['s']['criterio'] or ''} {s['s']['servico']} {fmt_money(s['s']['valor'])}" for s in servs)
                  + f" | motivo: {request.form.get('motivo', '').strip() or '-'}")
        for a_ in q("SELECT arquivo FROM anexo WHERE rateio_id=?", (rid,)):
            try:
                os.remove(os.path.join(ANEXOS, a_["arquivo"]))
            except FileNotFoundError:
                pass
        d = dbm.get_db()
        d.execute("DELETE FROM anexo WHERE rateio_id=?", (rid,))
        d.execute("DELETE FROM rateio_item WHERE rateio_id=?", (rid,))
        d.execute("DELETE FROM rateio_servico WHERE rateio_id=?", (rid,))
        d.execute("DELETE FROM rateio WHERE id=?", (rid,))
        d.commit()
        audit(u["nome"], "APAGOU rateio", "rateio", rid, resumo)
        flash(f"Rateio {r['numero']} apagado definitivamente. O registro ficou na auditoria.", "ok")
        return redirect(url_for("rateios"))

    # ---------------- anexos (NF em PDF/imagem/XML) ----------------
    ANEXOS = os.path.join(os.path.dirname(os.path.abspath(dbm.DB_PATH)), "anexos")
    TIPOS_ANEXO = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "xml": "application/xml"}

    def tipo_arquivo(cabeca, nome):
        if cabeca.startswith(b"%PDF"):
            return "pdf"
        if cabeca.startswith(b"\x89PNG"):
            return "png"
        if cabeca.startswith(b"\xff\xd8\xff"):
            return "jpg"
        if nome.lower().endswith(".xml") and cabeca.lstrip(b"\xef\xbb\xbf \r\n\t").startswith(b"<"):
            return "xml"
        return None

    def salvar_anexos(rid, arquivos):
        """Grava os arquivos enviados. Devolve (qtd salvos, erros)."""
        n, erros = 0, []
        for fs in arquivos:
            if not fs or not fs.filename:
                continue
            dados = fs.read()
            tipo = tipo_arquivo(dados[:16], fs.filename)
            if not tipo:
                erros.append(f"'{fs.filename}': só são aceitos PDF, JPG, PNG ou XML da NF-e.")
                continue
            os.makedirs(ANEXOS, mode=0o700, exist_ok=True)
            arq = f"{rid}_{secrets.token_hex(8)}.{tipo}"
            with open(os.path.join(ANEXOS, arq), "wb") as fh:
                fh.write(dados)
            nome = re.sub(r"[^\w.\- ()]", "_", os.path.basename(fs.filename))[:120]
            aid = ex("INSERT INTO anexo(rateio_id, nome_original, arquivo, tamanho, enviado_por, enviado_em) "
                     "VALUES (?,?,?,?,?,?)", (rid, nome, arq, len(dados), uname(), dbm.now()))
            audit(uname(), "anexou arquivo", "rateio", rid, f"{nome} ({len(dados) // 1024} KB) #{aid}")
            n += 1
        return n, erros

    @app.route("/rateios/<int:rid>/anexos", methods=["POST"])
    @login_required("gerar")
    def anexo_enviar(rid):
        get_rateio(rid)
        n, erros = salvar_anexos(rid, request.files.getlist("arquivo"))
        for x in erros:
            flash(x, "erro")
        if n:
            flash(f"{n} arquivo(s) anexado(s).", "ok")
        return redirect(url_for("rateio_ver", rid=rid) + "#anexos")

    @app.route("/anexos/<int:aid>")
    @login_required()
    def anexo_baixar(aid):
        a = q("SELECT * FROM anexo WHERE id=?", (aid,), one=True)
        if not a:
            abort(404)
        tipo = a["arquivo"].rsplit(".", 1)[-1]
        caminho = os.path.join(ANEXOS, a["arquivo"])
        if not os.path.exists(caminho):
            abort(404)
        resp = send_file(caminho, mimetype=TIPOS_ANEXO.get(tipo, "application/octet-stream"),
                         as_attachment=(tipo == "xml" or request.args.get("baixar") == "1"),
                         download_name=a["nome_original"] or a["arquivo"])
        resp.headers["Content-Security-Policy"] = "sandbox"
        return resp

    @app.route("/anexos/<int:aid>/remover", methods=["POST"])
    @login_required("gerar")
    def anexo_remover(aid):
        a = q("SELECT * FROM anexo WHERE id=?", (aid,), one=True)
        if not a:
            abort(404)
        u = current_user()
        if not (u["perfil"] == "admin" or a["enviado_por"] == u["nome"]):
            abort(403)
        try:
            os.remove(os.path.join(ANEXOS, a["arquivo"]))
        except FileNotFoundError:
            pass
        ex("DELETE FROM anexo WHERE id=?", (aid,))
        audit(uname(), "removeu anexo", "rateio", a["rateio_id"], a["nome_original"])
        flash("Anexo removido.", "ok")
        return redirect(url_for("rateio_ver", rid=a["rateio_id"]) + "#anexos")

    # ---------------- relatórios ----------------
    def meses_entre(de, ate):
        y, m = map(int, de.split("-"))
        y2, m2 = map(int, ate.split("-"))
        out = []
        while (y, m) <= (y2, m2) and len(out) < 36:
            out.append(f"{y:04d}-{m:02d}")
            m += 1
            if m > 12:
                y, m = y + 1, 1
        return out

    def mes_menos(comp, n):
        y, m = map(int, comp.split("-"))
        t = y * 12 + (m - 1) - n
        return f"{t // 12:04d}-{t % 12 + 1:02d}"

    VISOES = {"cc": "Centro de custo", "unidade": "Unidade", "empresa": "Empresa", "servico": "Serviço / contrato",
              "conta": "Conta contábil"}

    @app.route("/relatorios")
    @login_required()
    def relatorios():
        a = request.args
        hoje = date.today().strftime("%Y-%m")
        ate = a.get("ate") if re.fullmatch(r"\d{4}-\d{2}", a.get("ate", "")) else hoje
        de = a.get("de") if re.fullmatch(r"\d{4}-\d{2}", a.get("de", "")) else mes_menos(ate, 5)
        if de > ate:
            de, ate = ate, de
        meses = meses_entre(de, ate)
        de = meses[0]
        visao = a.get("visao") if a.get("visao") in VISOES else "cc"
        chave = {"cc": "i.cc_codigo || ' - ' || i.cc_nome", "unidade": "COALESCE(NULLIF(i.unidade,''),'(sem unidade)')",
                 "empresa": "COALESCE(r.empresa, r.fornecedor)",
                 "servico": "COALESCE(r.empresa, r.fornecedor) || ' · ' || COALESCE(s.criterio || ' ', '') || s.servico",
                 "conta": "COALESCE(NULLIF(s.conta_contabil,''),'(sem conta)')"}[visao]
        where = ["r.status='emitido'", "r.competencia BETWEEN ? AND ?"]
        args = [de, meses[-1]]
        if a.get("empresa"):
            where.append("r.empresa_id=?")
            args.append(a["empresa"])
        if a.get("unidade"):
            where.append("i.unidade=?")
            args.append(a["unidade"])
        if a.get("cc"):
            where.append("i.cc_codigo=?")
            args.append(a["cc"].strip())
        rows = q(f"""SELECT {chave} AS chave, r.competencia AS comp, SUM(i.valor) AS valor
                     FROM rateio_item i JOIN rateio r ON r.id=i.rateio_id
                     LEFT JOIN rateio_servico s ON s.id=i.servico_id
                     WHERE {' AND '.join(where)} GROUP BY 1, 2""", args)
        tab = {}
        for r in rows:
            tab.setdefault(r["chave"], {})[r["comp"]] = round(r["valor"] or 0, 2)
        linhas = sorted(({"nome": k, "meses": v, "total": round(sum(v.values()), 2)} for k, v in tab.items()),
                        key=lambda x: -x["total"])
        tot_mes = {m: round(sum(l_["meses"].get(m, 0) for l_ in linhas), 2) for m in meses}
        total = round(sum(tot_mes.values()), 2)
        if a.get("exportar"):
            cab = [VISOES[visao]] + [fmt_comp(m) for m in meses] + ["Total", "% do total"]
            dados = [[l_["nome"]] + [l_["meses"].get(m, 0) for m in meses] + [l_["total"],
                     l_["total"] / total if total else 0] for l_ in linhas]
            dados.append(["TOTAL"] + [tot_mes[m] for m in meses] + [total, 1 if total else 0])
            return xlsx(f"relatorio_{visao}_{de}_a_{meses[-1]}.xlsx", "Relatório", cab, dados,
                        moeda=range(1, len(meses) + 2), pct=[len(meses) + 2])
        return render_template("relatorios.html", linhas=linhas, meses=meses, tot_mes=tot_mes, total=total,
                               de=de, ate=meses[-1], visao=visao, VISOES=VISOES,
                               empresas=q("SELECT id, nome FROM empresa ORDER BY nome"),
                               unidades=q("SELECT nome FROM unidade ORDER BY nome"))

    def conferencia_dados(comp):
        servs = q(SQL_CONTRATO + " WHERE c.ativo=1" + ORDEM_CONTRATO)
        lanc = {}
        for r in q("""SELECT s.contrato_id, r.id, r.numero, r.nf_numero, s.valor
                      FROM rateio_servico s JOIN rateio r ON r.id=s.rateio_id
                      WHERE r.status='emitido' AND r.competencia=?""", (comp,)):
            lanc.setdefault(r["contrato_id"], []).append(r)
        out = []
        for c in servs:
            ls = lanc.get(c["id"], [])
            tot = round(sum(r["valor"] or 0 for r in ls), 2)
            ref = c["valor_mensal"] or 0
            out.append(dict(c=c, lanc=ls, total=tot, mensal=ref > 0,
                            dif=((tot / ref - 1) * 100) if (ls and ref and abs(tot - ref) > 0.01) else None))
        return out

    @app.route("/relatorios/conferencia")
    @login_required()
    def conferencia():
        comp = request.args.get("competencia", "")
        if not re.fullmatch(r"\d{4}-\d{2}", comp):
            comp = mes_menos(date.today().strftime("%Y-%m"), 1)
        linhas = conferencia_dados(comp)
        if request.args.get("exportar"):
            return xlsx(f"conferencia_{comp}.xlsx", "Conferência",
                        ["Empresa", "Critério", "Serviço", "Valor mensal ref.", "Situação", "Rateio(s)", "NF", "Valor lançado"],
                        [[x["c"]["empresa_nome"], x["c"]["criterio"], x["c"]["servico"], x["c"]["valor_mensal"],
                          "Lançado" if x["lanc"] else "Não lançado",
                          ", ".join(r["numero"] for r in x["lanc"]), ", ".join(r["nf_numero"] or "" for r in x["lanc"]),
                          sum(r["valor"] for r in x["lanc"])] for x in linhas], moeda=[3, 7])
        res = dict(lancados=sum(1 for x in linhas if x["lanc"]),
                   faltam=sum(1 for x in linhas if x["mensal"] and not x["lanc"]),
                   valor=round(sum(x["total"] for x in linhas), 2),
                   ref=round(sum(x["c"]["valor_mensal"] or 0 for x in linhas), 2))
        return render_template("conferencia.html", linhas=linhas, comp=comp, res=res,
                               anterior=mes_menos(comp, 1), proximo=mes_menos(comp, -1))

    @app.route("/contratos/manual")
    @login_required()
    def manual_criterios():
        """Manual de critérios de rateio: a regra vigente de cada serviço, para documentação/auditoria."""
        servs = []
        for c in q(SQL_CONTRATO + " WHERE c.ativo=1" + ORDEM_CONTRATO):
            base = regra_efetiva(c)
            itens, avisos = calcular(c, 100)
            origem = get_contrato(base["id"]) if base["id"] != c["id"] else None
            servs.append(dict(c=c, metodo=base["metodo"], escopo=base["escopo"], itens=itens, avisos=avisos,
                              origem=origem))
        audit(uname(), "gerou manual de critérios")
        return render_template("manual.html", servs=servs)


    # ---------------- calendário de emissão de NF ----------------
    import calendar as _cal

    def competencia_ref(mes):
        return mes_menos(mes, 1) if cfg("calendario_competencia", "mesma") == "anterior" else mes

    def vencimentos_mes(mes):
        """Serviços ativos com dia de emissão, com a data no mês e a situação do lançamento."""
        y, m = map(int, mes.split("-"))
        ultimo = _cal.monthrange(y, m)[1]
        comp = competencia_ref(mes)
        hoje_ = date.today()
        aviso = int(cfg("calendario_aviso_dias", "3") or 3)
        lanc = {}
        for r in q("""SELECT s.contrato_id, r.id, r.numero, r.nf_numero, r.criado_em, s.valor FROM rateio_servico s
                      JOIN rateio r ON r.id=s.rateio_id WHERE r.status='emitido' AND r.competencia=?""", (comp,)):
            lanc.setdefault(r["contrato_id"], []).append(r)
        out = []
        for c in q(SQL_CONTRATO.replace("e.cnpj AS empresa_cnpj", "e.cnpj AS empresa_cnpj, e.dia_emissao AS empresa_dia")
                   + " WHERE c.ativo=1 AND COALESCE(c.dia_emissao, e.dia_emissao) IS NOT NULL" + ORDEM_CONTRATO):
            dia_ = min(c["dia_emissao"] or c["empresa_dia"], ultimo)
            dt = date(y, m, dia_)
            ls = lanc.get(c["id"], [])
            if ls:
                st = "lancada"
            elif dt < hoje_:
                st = "atrasada"
            elif (dt - hoje_).days <= aviso:
                st = "proxima"
            else:
                st = "prevista"
            out.append(dict(c=c, data=dt, dia=dia_, status=st, lanc=ls, atraso=(hoje_ - dt).days))
        return sorted(out, key=lambda x: (x["data"], x["c"]["empresa_nome"] or ""))

    STATUS_NF = {"atrasada": "Atrasada", "proxima": "Vence em breve", "prevista": "Prevista", "lancada": "Lançada"}
    CAT_EVENTO = {"ccee_financeiro": "CCEE · financeiro", "ccee_divulgacao": "CCEE · divulgação", "feriado": "Feriado",
                  "lembrete": "Lembrete"}

    @app.route("/calendario/eventos", methods=["POST"])
    @login_required("cadastros")
    def calendario_evento():
        f = request.form
        if f.get("excluir"):
            ev = q("SELECT * FROM calendario_evento WHERE id=?", (int(f.get("excluir") or 0),), one=True)
            if ev:
                ex("DELETE FROM calendario_evento WHERE id=?", (ev["id"],))
                audit(uname(), "excluiu evento do calendário", "calendario_evento", ev["id"], f"{ev['data']} {ev['titulo']}")
                flash("Evento excluído.", "ok")
            return redirect(url_for("calendario", mes=(ev["data"][:7] if ev else None)))
        dt, tit = (f.get("data") or "").strip(), " ".join((f.get("titulo") or "").split())
        cat = f.get("categoria") if f.get("categoria") in CAT_EVENTO else "lembrete"
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", dt) or not tit:
            flash("Informe a data e o título do evento.", "erro")
            return redirect(url_for("calendario", mes=f.get("mes")))
        d_ = dbm.get_db()
        eid = d_.execute("INSERT INTO calendario_evento(data, titulo, categoria, descricao, origem, criado_por, criado_em) "
                         "VALUES (?,?,?,?,?,?,?)", (dt, tit, cat, (f.get("descricao") or "").strip() or None, "manual",
                                                    uname(), dbm.now())).lastrowid
        d_.commit()
        audit(uname(), "criou evento no calendário", "calendario_evento", eid, f"{dt} {tit}")
        flash("Evento incluído no calendário.", "ok")
        return redirect(url_for("calendario", mes=dt[:7]))

    @app.route("/calendario", methods=["GET", "POST"])
    @login_required()
    def calendario():
        if request.method == "POST":
            if not can("config"):
                abort(403)
            v = request.form.get("calendario_competencia")
            if v in ("anterior", "mesma"):
                ex("INSERT INTO config(chave, valor) VALUES ('calendario_competencia', ?) "
                   "ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor", (v,))
            dias = dia_valido(request.form.get("calendario_aviso_dias")) or 3
            ex("INSERT INTO config(chave, valor) VALUES ('calendario_aviso_dias', ?) "
               "ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor", (str(dias),))
            audit(uname(), "alterou configuração do calendário", "config", None, f"{v} / aviso {dias} dias")
            flash("Configuração do calendário salva.", "ok")
            return redirect(url_for("calendario", mes=request.form.get("mes")))
        mes = request.args.get("mes", "")
        if not re.fullmatch(r"\d{4}-\d{2}", mes):
            mes = date.today().strftime("%Y-%m")
        y, m = map(int, mes.split("-"))
        itens = vencimentos_mes(mes)
        por_dia = {}
        for x in itens:
            por_dia.setdefault(x["dia"], []).append(x)
        semanas = _cal.Calendar(firstweekday=6).monthdayscalendar(y, m)  # começa no domingo
        sem_dia = scalar("""SELECT COUNT(*) FROM contrato c LEFT JOIN empresa e ON e.id=c.empresa_id
                            WHERE c.ativo=1 AND COALESCE(c.dia_emissao, e.dia_emissao) IS NULL""")
        cont = {k: sum(1 for x in itens if x["status"] == k) for k in STATUS_NF}
        eventos = q("SELECT * FROM calendario_evento WHERE substr(data,1,7)=? ORDER BY data, categoria, titulo", (mes,))
        ev_dia = {}
        for e in eventos:
            ev_dia.setdefault(int(e["data"][8:10]), []).append(e)
        empresas_cal = [r[0] for r in q("SELECT nome FROM empresa WHERE ativo=1 ORDER BY nome")]
        return render_template("calendario.html", empresas_cal=empresas_cal, mes=mes, ano=y, mes_n=m, semanas=semanas, por_dia=por_dia,
                               itens=itens, cont=cont, sem_dia=sem_dia, comp=competencia_ref(mes),
                               anterior=mes_menos(mes, 1), proximo=mes_menos(mes, -1), STATUS_NF=STATUS_NF,
                               modo=cfg("calendario_competencia", "mesma"),
                               aviso=cfg("calendario_aviso_dias", "3"), eventos=eventos, ev_dia=ev_dia,
                               CAT_EVENTO=CAT_EVENTO)

    @app.route("/calendario/datas", methods=["GET", "POST"])
    @login_required("cadastros")
    def calendario_datas():
        """Define de uma vez o dia de emissão de cada empresa/serviço."""
        if request.method == "POST":
            d = dbm.get_db()
            mud = []
            for e in q("SELECT id, nome, dia_emissao FROM empresa"):
                v = dia_valido(request.form.get(f"emp_{e['id']}"))
                if v != e["dia_emissao"]:
                    d.execute("UPDATE empresa SET dia_emissao=? WHERE id=?", (v, e["id"]))
                    mud.append(f"{e['nome']}: {v or '-'}")
            for c in q(SQL_CONTRATO + " WHERE c.ativo=1"):
                v = dia_valido(request.form.get(f"srv_{c['id']}"))
                if v != c["dia_emissao"]:
                    d.execute("UPDATE contrato SET dia_emissao=? WHERE id=?", (v, c["id"]))
                    mud.append(f"{nome_servico(c)}: {v or '(dia da empresa)'}")
            d.commit()
            if mud:
                audit(uname(), "alterou datas de emissão", "calendario", None, "; ".join(mud)[:2000])
            flash(f"Datas salvas ({len(mud)} alteração(ões)).", "ok")
            return redirect(url_for("calendario"))
        emps = q("SELECT e.* FROM empresa e WHERE e.ativo=1 ORDER BY e.nome")
        servs = q(SQL_CONTRATO + " WHERE c.ativo=1" + ORDEM_CONTRATO)
        return render_template("calendario_datas.html", emps=emps, servs=servs, busca=request.args.get("busca", ""))

    # ---------------- contratos / serviços ----------------
    @app.route("/contratos")
    @login_required()
    def contratos():
        a = request.args
        where, args = ["1=1"], []
        if a.get("busca"):
            where.append("(e.nome LIKE ? OR c.servico LIKE ? OR c.criterio LIKE ? OR c.conta_contabil LIKE ? OR c.objeto LIKE ?)")
            args += [f"%{a['busca']}%"] * 5
        if a.get("empresa"):
            where.append("c.empresa_id=?")
            args.append(a["empresa"])
        if a.get("situacao", "ativos") == "ativos":
            where.append("c.ativo=1")
        elif a.get("situacao") == "inativos":
            where.append("c.ativo=0")
        if a.get("pendentes"):
            where.append("c.pendencia IS NOT NULL AND c.pendencia<>''")
        rows = q(SQL_CONTRATO.replace("SELECT c.*", """SELECT c.*, (SELECT COUNT(*) FROM contrato_cc x WHERE x.contrato_id=c.id) AS n_cc,
                     (SELECT nome FROM rateio_padrao p WHERE p.id=c.padrao_id) AS padrao_nome,
                     (SELECT MAX(r.criado_em) FROM rateio r JOIN rateio_servico s ON s.rateio_id=r.id
                      WHERE s.contrato_id=c.id AND r.status='emitido') AS ultimo""")
                 + f" WHERE {' AND '.join(where)}" + ORDEM_CONTRATO, args)
        return render_template("contratos.html", rows=rows, empresas=q("SELECT id, nome FROM empresa ORDER BY nome"))

    @app.route("/contratos/<int:cid>")
    @login_required()
    def contrato_ver(cid):
        c = get_contrato(cid)
        valor = parse_num(request.args.get("valor")) or c["valor_mensal"] or 1000
        itens, avisos = calcular(c, valor)
        hist = q("""SELECT r.*, s.valor AS valor_servico FROM rateio r JOIN rateio_servico s ON s.rateio_id=r.id
                    WHERE s.contrato_id=? ORDER BY r.id DESC LIMIT 20""", (cid,))
        base = regra_efetiva(c)
        padrao = None
        if "e_padrao" in base.keys():
            padrao = q("SELECT p.*, t.nome AS tipo_nome FROM rateio_padrao p LEFT JOIN tipo_custo t ON t.id=p.tipo_custo_id "
                       "WHERE p.id=?", (base["id"],), one=True)
            origem = get_contrato(c["regra_de_id"]) if c["regra_de_id"] and not c["padrao_id"] else None
        else:
            origem = get_contrato(base["id"]) if base["id"] != c["id"] else None
        dependentes = q(SQL_CONTRATO + " WHERE c.regra_de_id=?" + ORDEM_CONTRATO, (cid,))
        return render_template("contrato_ver.html", c=c, itens=itens, avisos=avisos, valor=valor, hist=hist, padrao=padrao,
                               origem=origem, dependentes=dependentes, metodo_ef=base["metodo"],
                               escopo_ef=base["escopo"])

    def ccs_datalist():
        return q("SELECT c.id, c.codigo, c.nome, u.sigla FROM centro_custo c LEFT JOIN unidade u ON u.id=c.unidade_id "
                 "WHERE c.ativo=1 ORDER BY c.nome")

    @app.route("/contratos/novo", methods=["GET", "POST"])
    @app.route("/contratos/<int:cid>/editar", methods=["GET", "POST"])
    @login_required("cadastros")
    def contrato_form(cid=None):
        c = get_contrato(cid) if cid else None
        unidades = q("SELECT * FROM unidade ORDER BY nome")
        emps = q("SELECT id, nome FROM empresa WHERE ativo=1 OR id=? ORDER BY nome", (c["empresa_id"] if c else 0,))
        if request.method == "POST":
            f = request.form
            erros = []
            emp = q("SELECT * FROM empresa WHERE id=?", (f.get("empresa_id") or 0,), one=True)
            if not emp:
                erros.append("Escolha a empresa.")
            servico = f.get("servico", "").strip()
            if not servico:
                erros.append("Descreva o serviço (ex.: Manutenção de elevadores - Erastinho).")
            modo = f.get("modo_regra", "propria")
            origem, padrao = None, None
            if modo == "padrao":
                padrao = q(SQL_PADRAO + " WHERE p.id=?", (int(f.get("padrao_id") or 0),), one=True)
                if not padrao:
                    erros.append("Escolha o rateio padrão que este serviço vai usar.")
            if modo == "vincular":
                oid = int(f.get("regra_origem") or 0)
                origem = q("SELECT * FROM contrato WHERE id=?", (oid,), one=True) if oid else None
                if origem:
                    origem = regra_efetiva(origem)
                if not origem:
                    erros.append("Escolha o serviço cuja regra será usada.")
                elif cid and origem["id"] == cid:
                    erros.append("Um serviço não pode usar a regra dele mesmo.")
                elif cid and scalar("SELECT 1 FROM contrato WHERE regra_de_id=?", (cid,)):
                    erros.append("Outros serviços usam a regra deste. Ele não pode ser vinculado a outro; "
                                 "use 'Copiar regra' ou desvincule os outros primeiro.")
            metodo = f.get("metodo") if f.get("metodo") in METODOS else "percentual"
            escopo = "lista" if metodo in METODOS_TABELA else (f.get("escopo") if f.get("escopo") in ESCOPOS else "lista")
            und = int(f["escopo_unidade_id"]) if escopo == "unidade" and f.get("escopo_unidade_id") else None
            if origem:
                metodo, escopo, und = origem["metodo"], origem["escopo"], origem["escopo_unidade_id"]
            if padrao:
                metodo, escopo, und = padrao["metodo"], "abrangencia", None
            if escopo == "unidade" and not und and modo not in ("vincular", "padrao"):
                erros.append("Escolha a unidade.")
            linhas = []
            mapa = {r["codigo"]: r["id"] for r in q("SELECT id, codigo FROM centro_custo")}
            for cc_txt, peso_txt, desc in (zip(f.getlist("cc"), f.getlist("peso"), f.getlist("desc"))
                                           if modo not in ("vincular", "padrao") else []):
                cc_txt = cc_txt.strip()
                if not cc_txt and not peso_txt.strip():
                    continue
                cod = cc_txt.split(" ")[0].strip()
                if cod not in mapa:
                    erros.append(f"Centro de custo '{cc_txt}' não encontrado. Escolha da lista.")
                    continue
                peso = parse_num(peso_txt) if metodo in METODOS_TABELA else 1
                if metodo in METODOS_TABELA and (peso is None or peso < 0):
                    erros.append(f"Valor inválido para o CC {cod}.")
                    continue
                linhas.append((mapa[cod], peso, desc.strip() or None))
            if metodo == "percentual" and linhas:
                soma = sum(p for _, p, _ in linhas)
                if abs(soma - 100) > 0.01:
                    erros.append(f"A soma dos percentuais é {fmt_num(soma, 4)}%. Ela precisa fechar em 100%.")
            if modo not in ("vincular", "padrao") and escopo == "lista" and not linhas and not f.get("pendencia", "").strip():
                erros.append("Inclua pelo menos um centro de custo (ou descreva a pendência).")
            criterio = f.get("criterio", "").strip().upper() or None
            if criterio and scalar("SELECT 1 FROM contrato WHERE upper(criterio)=? AND id<>?", (criterio, cid or 0)):
                erros.append(f"Já existe contrato com o critério {criterio}.")
            if erros:
                for x in erros:
                    flash(x, "erro")
                return render_template("contrato_form.html", c=c, f=f, unidades=unidades, ccs=ccs_datalist(), empresas=emps,
                                       servicos_regra=servicos_para_regra(cid), padroes_lista=h_pad.lista_padroes(True),
                                       linhas_form=list(zip(f.getlist("cc"), f.getlist("peso"), f.getlist("desc"))))
            dados = dict(empresa_id=emp["id"], fornecedor=emp["nome"], servico=servico, criterio=criterio,
                         objeto=f.get("objeto", "").strip() or None,
                         conta_contabil=f.get("conta_contabil", "").strip() or None,
                         valor_mensal=parse_num(f.get("valor_mensal")) or 0,
                         dia_emissao=dia_valido(f.get("dia_emissao")),
                         mes_reajuste=f.get("mes_reajuste", "").strip() or None,
                         indice_reajuste=f.get("indice_reajuste", "").strip() or None,
                         vigencia_inicio=f.get("vigencia_inicio") or None, vigencia_fim=f.get("vigencia_fim") or None,
                         metodo=metodo, escopo=escopo, escopo_unidade_id=und, obs=f.get("obs", "").strip() or None,
                         pendencia=f.get("pendencia", "").strip() or None, ativo=1 if f.get("ativo") else 0,
                         regra_de_id=origem["id"] if origem else None, padrao_id=padrao["id"] if padrao else None,
                         atualizado_em=dbm.now())
            d = dbm.get_db()
            if cid:
                d.execute(f"UPDATE contrato SET {', '.join(k + '=?' for k in dados)} WHERE id=?",
                          list(dados.values()) + [cid])
                acao = "editou serviço/contrato"
            else:
                dados["criado_em"] = dbm.now()
                cid = d.execute(f"INSERT INTO contrato({', '.join(dados)}) VALUES ({', '.join('?' * len(dados))})",
                                list(dados.values())).lastrowid
                acao = "criou serviço/contrato"
            if not padrao:  # com rateio padrão, a lista própria antiga fica guardada (não é usada)
                d.execute("DELETE FROM contrato_cc WHERE contrato_id=?", (cid,))
            if escopo == "lista" and not padrao:
                for ccid, peso, desc in linhas:
                    d.execute("INSERT INTO contrato_cc(contrato_id, centro_id, peso, descricao) VALUES (?,?,?,?)",
                              (cid, ccid, peso, desc))
            d.commit()
            audit(uname(), acao, "contrato", cid, f"{emp['nome']} · {criterio or ''} {servico} | "
                  + (f"usa o rateio padrão {padrao['nome']}" if padrao else
                     f"regra vinculada a {nome_servico(origem)}" if origem else
                     f"{metodo} | {len(linhas)} CCs" + (" | regra copiada" if modo == "copiar" else "")))
            flash("Serviço/contrato salvo.", "ok")
            return redirect(url_for("contrato_ver", cid=cid))
        f = dict(c) if c else {"ativo": 1, "metodo": "percentual", "escopo": "lista",
                               "empresa_id": request.args.get("empresa", "")}
        linhas_form = linhas_da_regra(cid) if c else []
        f["modo_regra"] = "padrao" if c and c["padrao_id"] else ("vincular" if c and c["regra_de_id"] else
                                                                 ("padrao" if not c else "propria"))
        f["regra_origem"] = c["regra_de_id"] if c else None
        copiar = request.args.get("copiar")
        if copiar and not c:  # "Duplicar serviço": parte de um serviço existente
            src = get_contrato(int(copiar))
            base = regra_efetiva(src)
            f.update(metodo=base["metodo"], escopo=base["escopo"], escopo_unidade_id=base["escopo_unidade_id"],
                     conta_contabil=src["conta_contabil"], servico=src["servico"], modo_regra="copiar",
                     regra_origem=src["id"], empresa_id=request.args.get("empresa") or src["empresa_id"])
            if src["padrao_id"]:
                f.update(modo_regra="padrao", padrao_id=src["padrao_id"])
            linhas_form = linhas_da_regra(base["id"])
        return render_template("contrato_form.html", c=c, f=f, unidades=unidades, ccs=ccs_datalist(), empresas=emps,
                               linhas_form=linhas_form, servicos_regra=servicos_para_regra(cid),
                               padroes_lista=h_pad.lista_padroes(True),
                               dependentes=q(SQL_CONTRATO + " WHERE c.regra_de_id=?", (cid,)) if cid else [])

    def linhas_da_regra(cid):
        out = []
        for r in q("""SELECT x.peso, x.descricao, cc.codigo, cc.nome FROM contrato_cc x
                      JOIN centro_custo cc ON cc.id=x.centro_id WHERE x.contrato_id=? ORDER BY x.id""", (cid,)):
            peso = fmt_edit(r["peso"], 6) if r["peso"] is not None else ""
            out.append((f"{r['codigo']} - {r['nome']}", peso, r["descricao"] or ""))
        return out

    def servicos_para_regra(cid=None):
        return q(SQL_CONTRATO + " WHERE c.id<>? AND c.regra_de_id IS NULL" + ORDEM_CONTRATO, (cid or 0,))

    @app.route("/api/contrato/<int:cid>/regra")
    @login_required("cadastros")
    def api_regra(cid):
        base = regra_efetiva(get_contrato(cid))
        return jsonify(metodo=base["metodo"], escopo=base["escopo"], escopo_unidade_id=base["escopo_unidade_id"],
                       linhas=linhas_da_regra(base["id"]))

    @app.route("/contratos/<int:cid>/converter-percentual", methods=["POST"])
    @login_required("cadastros")
    def contrato_converter(cid):
        """Congela a regra atual em percentuais fixos (útil para padronizar em %)."""
        c = get_contrato(cid)
        if c["regra_de_id"]:
            flash("Este serviço usa a regra de outro. Para mudar, edite e escolha 'Copiar regra'.", "erro")
            return redirect(url_for("contrato_ver", cid=cid))
        itens, _ = calcular(c, 100)
        if not itens:
            flash("Nada para converter.", "erro")
            return redirect(url_for("contrato_ver", cid=cid))
        d = dbm.get_db()
        d.execute("DELETE FROM contrato_cc WHERE contrato_id=?", (cid,))
        for it in itens:
            d.execute("INSERT INTO contrato_cc(contrato_id, centro_id, peso, descricao) VALUES (?,?,?,?)",
                      (cid, it["centro_id"], round(it["percentual"], 6), it.get("descricao")))
        d.execute("UPDATE contrato SET metodo='percentual', escopo='lista', atualizado_em=? WHERE id=?", (dbm.now(), cid))
        d.commit()
        audit(uname(), "converteu regra para percentual", "contrato", cid, nome_servico(c))
        flash("Regra convertida para percentuais fixos.", "ok")
        return redirect(url_for("contrato_ver", cid=cid))

    # ---------------- centros de custo ----------------
    @app.route("/centros")
    @login_required()
    def centros():
        a = request.args
        where, args = ["1=1"], []
        if a.get("busca"):
            where.append("(c.codigo LIKE ? OR c.nome LIKE ? OR c.nome_planisa LIKE ?)")
            args += [f"%{a['busca']}%"] * 3
        if a.get("unidade"):
            where.append("c.unidade_id=?")
            args.append(a["unidade"])
        if a.get("situacao", "ativos") == "ativos":
            where.append("c.ativo=1")
        elif a.get("situacao") == "inativos":
            where.append("c.ativo=0")
        rows = q(f"""SELECT c.*, u.nome AS unidade_nome, u.sigla FROM centro_custo c
                     LEFT JOIN unidade u ON u.id=c.unidade_id WHERE {' AND '.join(where)}
                     ORDER BY u.nome, c.nome""", args)
        tot_area = scalar("SELECT COALESCE(SUM(area_m2),0) FROM centro_custo WHERE ativo=1") or 0
        tot_energia = scalar("SELECT COALESCE(SUM(potencia_kw*horas_dia*dias_mes),0) FROM centro_custo WHERE ativo=1") or 0
        if a.get("exportar"):
            return xlsx("centros_de_custo.xlsx", "Centros de custo",
                        ["Código", "Centro de custo", "Nome Planisa", "Unidade", "Área total (m²)", "% da área",
                         "Área crítica", "Área semicrítica", "Área não crítica", "Potência (kW)", "Horas/dia",
                         "Dias/mês", "Consumo (kWh/mês)", "% energia", "Aparelhos de ar", "Ativo", "Obs"],
                        [[r["codigo"], r["nome"], r["nome_planisa"], r["unidade_nome"], r["area_m2"],
                          (r["area_m2"] or 0) / tot_area if tot_area and r["ativo"] else 0,
                          r["area_critica"], r["area_semicritica"], r["area_nao_critica"], r["potencia_kw"],
                          r["horas_dia"], r["dias_mes"], (r["potencia_kw"] or 0) * (r["horas_dia"] or 0) * (r["dias_mes"] or 0),
                          ((r["potencia_kw"] or 0) * (r["horas_dia"] or 0) * (r["dias_mes"] or 0)) / tot_energia
                          if tot_energia and r["ativo"] else 0,
                          r["qtd_ar"], "Sim" if r["ativo"] else "Não", r["obs"]] for r in rows], pct=[5, 13])
        totais = dict(area=sum(r["area_m2"] or 0 for r in rows), crit=sum(r["area_critica"] or 0 for r in rows),
                      semi=sum(r["area_semicritica"] or 0 for r in rows),
                      nao=sum(r["area_nao_critica"] or 0 for r in rows), kw=sum(r["potencia_kw"] or 0 for r in rows),
                      ar=sum(r["qtd_ar"] or 0 for r in rows))
        return render_template("centros.html", rows=rows, unidades=q("SELECT * FROM unidade ORDER BY nome"),
                               tot_area=tot_area, tot_energia=tot_energia, totais=totais)

    @app.route("/centros/agua", methods=["GET", "POST"])
    @login_required()
    def centros_agua():
        """Aba 'Rateio de água': base de água de cada CC, editável em lote."""
        if request.method == "POST":
            if not can("cadastros"):
                abort(403)
            d = dbm.get_db()
            mud, erros = [], []
            for r in q("SELECT id, codigo, nome, base_agua FROM centro_custo WHERE ativo=1"):
                txt = request.form.get(f"agua_{r['id']}", "").strip()
                v = parse_num(txt) if txt else 0
                if v is None or v < 0:
                    erros.append(f"Valor inválido no CC {r['codigo']}.")
                    continue
                if abs((r["base_agua"] or 0) - v) > 1e-9:
                    d.execute("UPDATE centro_custo SET base_agua=?, atualizado_em=? WHERE id=?", (v, dbm.now(), r["id"]))
                    mud.append(f"{r['codigo']}: {fmt_num(r['base_agua'] or 0, 4)} → {fmt_num(v, 4)}")
            if erros:
                d.rollback()
                for x in erros:
                    flash(x, "erro")
                return redirect(url_for("centros_agua"))
            unid = request.form.get("unidade_medida", "").strip()[:30]
            d.execute("INSERT INTO config(chave, valor) VALUES ('agua_unidade', ?) "
                      "ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor", (unid,))
            d.commit()
            if mud:
                audit(uname(), "alterou rateio de água", "centro_custo", None, f"{len(mud)} CC: " + "; ".join(mud)[:3000])
            flash(f"Rateio de água salvo ({len(mud)} centro(s) de custo alterado(s)).", "ok")
            return redirect(url_for("centros_agua", unidade=request.form.get("filtro_unidade") or None))
        rows = q("""SELECT c.*, u.nome AS unidade_nome FROM centro_custo c LEFT JOIN unidade u ON u.id=c.unidade_id
                    WHERE c.ativo=1 ORDER BY u.nome, c.nome""")
        total = sum(r["base_agua"] or 0 for r in rows)
        usam = q(SQL_CONTRATO + " WHERE c.ativo=1 AND COALESCE((SELECT metodo FROM rateio_padrao p WHERE p.id=c.padrao_id), c.metodo)='agua'" + ORDEM_CONTRATO)
        if request.args.get("exportar"):
            return xlsx("rateio_agua.xlsx", "Rateio de água",
                        ["Código", "Centro de custo", "Unidade", f"Base água ({cfg('agua_unidade', '') or 'peso'})",
                         "% do rateio", "Área (m²)"],
                        [[r["codigo"], r["nome"], r["unidade_nome"], r["base_agua"] or 0,
                          (r["base_agua"] or 0) / total if total else 0, r["area_m2"] or 0] for r in rows],
                        moeda=[3, 5], pct=[4])
        return render_template("centros_agua.html", rows=rows, total=total, usam=usam,
                               unidade_medida=cfg("agua_unidade", ""))

    @app.route("/centros/energia", methods=["GET", "POST"])
    @login_required()
    def centros_energia():
        """Aba 'Rateio de energia': kW, horas/dia e dias/mês de cada CC, editáveis em lote."""
        campos = ("potencia_kw", "horas_dia", "dias_mes")
        if request.method == "POST":
            if not can("cadastros"):
                abort(403)
            d = dbm.get_db()
            mud, erros = [], []
            for r in q("SELECT * FROM centro_custo WHERE ativo=1"):
                novos = {}
                for k in campos:
                    txt = request.form.get(f"{k}_{r['id']}", "").strip()
                    v = parse_num(txt) if txt else 0
                    if v is None or v < 0 or (k == "horas_dia" and v > 24) or (k == "dias_mes" and v > 31):
                        erros.append(f"Valor inválido no CC {r['codigo']} ({ {'potencia_kw': 'kW', 'horas_dia': 'h/dia', 'dias_mes': 'dias/mês'}[k] }).")
                        continue
                    novos[k] = v
                if len(novos) < 3:
                    continue
                if any(abs((r[k] or 0) - novos[k]) > 1e-9 for k in campos):
                    d.execute("UPDATE centro_custo SET potencia_kw=?, horas_dia=?, dias_mes=?, atualizado_em=? WHERE id=?",
                              (novos["potencia_kw"], novos["horas_dia"], novos["dias_mes"], dbm.now(), r["id"]))
                    mud.append(f"{r['codigo']}: {fmt_num(r['potencia_kw'] or 0)}kW×{fmt_num(r['horas_dia'] or 0, 1)}h×"
                               f"{fmt_num(r['dias_mes'] or 0, 0)}d → {fmt_num(novos['potencia_kw'])}kW×"
                               f"{fmt_num(novos['horas_dia'], 1)}h×{fmt_num(novos['dias_mes'], 0)}d")
            if erros:
                d.rollback()
                for x in erros[:15]:
                    flash(x, "erro")
                return redirect(url_for("centros_energia"))
            d.commit()
            if mud:
                audit(uname(), "alterou rateio de energia", "centro_custo", None, f"{len(mud)} CC: " + "; ".join(mud)[:3000])
            flash(f"Rateio de energia salvo ({len(mud)} centro(s) de custo alterado(s)).", "ok")
            return redirect(url_for("centros_energia"))
        rows = q("""SELECT c.*, u.nome AS unidade_nome FROM centro_custo c LEFT JOIN unidade u ON u.id=c.unidade_id
                    WHERE c.ativo=1 ORDER BY u.nome, c.nome""")
        total = sum((r["potencia_kw"] or 0) * (r["horas_dia"] or 0) * (r["dias_mes"] or 0) for r in rows)
        usam = q(SQL_CONTRATO + " WHERE c.ativo=1 AND COALESCE((SELECT metodo FROM rateio_padrao p WHERE p.id=c.padrao_id), c.metodo)='energia'" + ORDEM_CONTRATO)
        if request.args.get("exportar"):
            dados = []
            for r in rows:
                kwh = (r["potencia_kw"] or 0) * (r["horas_dia"] or 0) * (r["dias_mes"] or 0)
                dados.append([r["codigo"], r["nome"], r["unidade_nome"], r["potencia_kw"] or 0, r["horas_dia"] or 0,
                              r["dias_mes"] or 0, kwh, kwh / total if total else 0])
            return xlsx("rateio_energia.xlsx", "Rateio de energia",
                        ["Código", "Centro de custo", "Unidade", "Potência (kW)", "Horas/dia", "Dias/mês",
                         "Consumo (kWh/mês)", "% do rateio"], dados, moeda=[3, 6], pct=[7])
        return render_template("centros_energia.html", rows=rows, total=total, usam=usam)

    @app.route("/centros/novo", methods=["GET", "POST"])
    @app.route("/centros/<int:ccid>/editar", methods=["GET", "POST"])
    @login_required("cadastros")
    def centro_form(ccid=None):
        cc = q("SELECT * FROM centro_custo WHERE id=?", (ccid,), one=True) if ccid else None
        if ccid and not cc:
            abort(404)
        unidades = q("SELECT * FROM unidade ORDER BY nome")
        if request.method == "POST":
            f = request.form
            erros = []
            codigo = f.get("codigo", "").strip()
            nome = f.get("nome", "").strip()
            if not codigo or not nome:
                erros.append("Código e nome são obrigatórios.")
            if codigo and scalar("SELECT 1 FROM centro_custo WHERE codigo=? AND id<>?", (codigo, ccid or 0)):
                erros.append(f"Já existe um centro de custo com o código {codigo}.")
            nums = {}
            for k in ("area_critica", "area_semicritica", "area_nao_critica", "potencia_kw", "horas_dia", "dias_mes",
                      "qtd_ar", "area_m2", "base_agua"):
                v = parse_num(f.get(k))
                if f.get(k, "").strip() and v is None:
                    erros.append(f"Valor inválido em '{k}'.")
                nums[k] = v or 0
            soma_crit = nums["area_critica"] + nums["area_semicritica"] + nums["area_nao_critica"]
            if f.get("area_auto") and soma_crit:
                nums["area_m2"] = soma_crit
            if erros:
                for e in erros:
                    flash(e, "erro")
                return render_template("centro_form.html", cc=cc, f=f, unidades=unidades)
            dados = dict(codigo=codigo, nome=nome, nome_planisa=f.get("nome_planisa", "").strip() or None,
                         unidade_id=int(f["unidade_id"]) if f.get("unidade_id") else None,
                         ativo=1 if f.get("ativo") else 0, obs=f.get("obs", "").strip() or None,
                         atualizado_em=dbm.now(), **nums)
            dados["qtd_ar"] = int(dados["qtd_ar"])
            d = dbm.get_db()
            if ccid:
                antes = dict(cc)
                d.execute(f"UPDATE centro_custo SET {', '.join(k + '=?' for k in dados)} WHERE id=?",
                          list(dados.values()) + [ccid])
                mud = [f"{k}: {antes.get(k)} → {v}" for k, v in dados.items()
                       if k != "atualizado_em" and str(antes.get(k) if antes.get(k) is not None else "") != str(v if v is not None else "")]
                acao, det = "editou centro de custo", f"{codigo} | " + "; ".join(mud)[:900]
            else:
                cur = d.execute(f"INSERT INTO centro_custo({', '.join(dados)}) VALUES ({', '.join('?' * len(dados))})",
                                list(dados.values()))
                ccid = cur.lastrowid
                acao, det = "criou centro de custo", f"{codigo} - {nome}"
            d.commit()
            audit(uname(), acao, "centro_custo", ccid, det)
            flash("Centro de custo salvo. Os rateios automáticos (m², energia, ar) já usam os novos valores.", "ok")
            if request.args.get("volta") == "orc":
                return redirect(url_for("orc_centros", busca=codigo, situacao="todos"))
            return redirect(url_for("centros", busca=codigo))
        uso = q("""SELECT DISTINCT c.id, c.criterio, c.fornecedor FROM contrato_cc x JOIN contrato c ON c.id=x.contrato_id
                   WHERE x.centro_id=? ORDER BY c.fornecedor""", (ccid,)) if ccid else []
        return render_template("centro_form.html", cc=cc, f=cc or {"ativo": 1}, unidades=unidades, uso=uso,
                               ccs_todos=q("SELECT codigo, nome FROM centro_custo WHERE ativo=1 ORDER BY nome"))

    @app.route("/centros/<int:ccid>/substituir", methods=["POST"])
    @login_required("cadastros")
    def centro_substituir(ccid):
        """Troca este CC por outro em todas as regras de contrato (CC extinto, renomeado ou unificado)."""
        cc = q("SELECT * FROM centro_custo WHERE id=?", (ccid,), one=True)
        if not cc:
            abort(404)
        cod = request.form.get("destino", "").split(" ")[0].strip()
        dest = q("SELECT * FROM centro_custo WHERE codigo=?", (cod,), one=True)
        if not dest or dest["id"] == ccid:
            flash("Escolha um centro de custo de destino válido (diferente deste).", "erro")
            return redirect(url_for("centro_form", ccid=ccid))
        d = dbm.get_db()
        n = d.execute("UPDATE contrato_cc SET centro_id=? WHERE centro_id=?", (dest["id"], ccid)).rowcount
        if request.form.get("somar_area"):
            d.execute("""UPDATE centro_custo SET area_m2=area_m2+?, area_critica=area_critica+?,
                         area_semicritica=area_semicritica+?, area_nao_critica=area_nao_critica+?,
                         potencia_kw=potencia_kw+?, qtd_ar=qtd_ar+?, atualizado_em=? WHERE id=?""",
                      (cc["area_m2"] or 0, cc["area_critica"] or 0, cc["area_semicritica"] or 0,
                       cc["area_nao_critica"] or 0, cc["potencia_kw"] or 0, cc["qtd_ar"] or 0, dbm.now(), dest["id"]))
        if request.form.get("inativar"):
            d.execute("UPDATE centro_custo SET ativo=0, obs=?, atualizado_em=? WHERE id=?",
                      (f"Substituído por {dest['codigo']} em {date.today().strftime('%d/%m/%Y')}", dbm.now(), ccid))
        d.commit()
        audit(uname(), "substituiu centro de custo", "centro_custo", ccid,
              f"{cc['codigo']} → {dest['codigo']} em {n} linha(s) de contrato"
              + (" | somou m²/kW/ar" if request.form.get("somar_area") else "")
              + (" | origem inativada" if request.form.get("inativar") else ""))
        flash(f"CC {cc['codigo']} trocado por {dest['codigo']} em {n} linha(s) de contrato.", "ok")
        return redirect(url_for("centro_form", ccid=dest["id"]))

    # ---------------- importar planilha Planisa ----------------
    UPLOADS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "uploads")

    def _arquivo_imp(tok):
        if not re.fullmatch(r"[0-9a-f]{32}", tok or ""):
            return None
        return os.path.join(UPLOADS, tok + ".json")

    def montar_alteracoes(dados, vinculos=None):
        """Agrupa as linhas por CC e compara com o banco. vinculos = {indice: centro_id} escolhidos à mão."""
        from planisa import CAMPOS
        vinculos = vinculos or {}
        centros = {r["id"]: r for r in q("SELECT c.*, u.sigla FROM centro_custo c LEFT JOIN unidade u ON u.id=c.unidade_id")}
        novos_vals, origem, repetidos = {}, {}, set()
        for i, ln in enumerate(dados["linhas"]):
            cid = vinculos.get(i) or ln["centro_id"]
            if not cid or cid not in centros:
                continue
            if cid in novos_vals:
                repetidos.add(cid)
                for k, v in ln["valores"].items():
                    if k in ("horas_dia", "dias_mes"):
                        novos_vals[cid][k] = max(novos_vals[cid].get(k, 0), v)
                    else:
                        novos_vals[cid][k] = novos_vals[cid].get(k, 0) + v
            else:
                novos_vals[cid] = dict(ln["valores"])
            origem.setdefault(cid, []).append(ln["nome"])
        if dados.get("somar_area") and dados["tipo"] == "criticidade":
            for v in novos_vals.values():
                v["area_m2"] = v.get("area_critica", 0) + v.get("area_semicritica", 0) + v.get("area_nao_critica", 0)
        alteracoes = []
        for cid, vals in novos_vals.items():
            c = centros[cid]
            mud = [(k, CAMPOS[k], c[k] or 0, v) for k, v in vals.items() if abs((c[k] or 0) - (v or 0)) > 1e-9]
            alteracoes.append(dict(centro=c, mudancas=mud, origem=origem[cid], repetido=cid in repetidos))
        alteracoes.sort(key=lambda a: (not a["mudancas"], a["centro"]["nome"]))
        return alteracoes

    @app.route("/centros/importar", methods=["GET", "POST"])
    @login_required("cadastros")
    def centros_importar():
        from planisa import TIPOS, PlanilhaInvalida, casar, ler
        if request.method == "GET":
            return render_template("importar.html", TIPOS=TIPOS)
        arq = request.files.get("arquivo")
        if not arq or not arq.filename.lower().endswith((".xlsx", ".xlsm")):
            flash("Envie um arquivo Excel .xlsx.", "erro")
            return redirect(url_for("centros_importar"))
        os.makedirs(UPLOADS, mode=0o700, exist_ok=True)
        for f_ in os.listdir(UPLOADS):  # limpa prévias com mais de 1 dia
            p_ = os.path.join(UPLOADS, f_)
            if os.path.getmtime(p_) < datetime.now().timestamp() - 86400:
                os.remove(p_)
        tok = secrets.token_hex(16)
        xls = os.path.join(UPLOADS, tok + ".xlsx")
        arq.save(xls)
        try:
            if os.path.getsize(xls) > 15 * 1024 * 1024:
                raise PlanilhaInvalida("Arquivo maior que 15 MB.")
            tipo, linhas_, avisos = ler(xls)
        except PlanilhaInvalida as e:
            flash(str(e), "erro")
            return redirect(url_for("centros_importar"))
        finally:
            os.remove(xls)
        centros_ = q("SELECT id, codigo, nome, nome_planisa FROM centro_custo")
        dados = dict(tipo=tipo, arquivo=arq.filename, linhas=casar(linhas_, centros_), avisos=avisos,
                     somar_area=bool(request.form.get("somar_area")), usuario=current_user()["id"])
        import json
        with open(_arquivo_imp(tok), "w") as fh:
            json.dump(dados, fh)
        return redirect(url_for("centros_importar_previa", tok=tok))

    @app.route("/centros/importar/<tok>")
    @login_required("cadastros")
    def centros_importar_previa(tok):
        import json
        from planisa import TIPOS
        p_ = _arquivo_imp(tok)
        if not p_ or not os.path.exists(p_):
            flash("Prévia expirada. Envie a planilha novamente.", "erro")
            return redirect(url_for("centros_importar"))
        dados = json.load(open(p_))
        alteracoes = montar_alteracoes(dados)
        sem_cc = [(i, ln) for i, ln in enumerate(dados["linhas"]) if not ln["centro_id"]]
        aproximados = [ln for ln in dados["linhas"] if ln["como"] == "nome aproximado"]
        return render_template("importar_previa.html", tok=tok, dados=dados, TIPOS=TIPOS, alteracoes=alteracoes,
                               sem_cc=sem_cc, aproximados=aproximados, unidades=q("SELECT * FROM unidade ORDER BY nome"),
                               ccs=q("SELECT codigo, nome FROM centro_custo ORDER BY nome"),
                               n_mud=sum(1 for a in alteracoes if a["mudancas"]))

    @app.route("/centros/importar/<tok>/confirmar", methods=["POST"])
    @login_required("cadastros")
    def centros_importar_confirmar(tok):
        import json
        from planisa import TIPOS
        p_ = _arquivo_imp(tok)
        if not p_ or not os.path.exists(p_):
            flash("Prévia expirada. Envie a planilha novamente.", "erro")
            return redirect(url_for("centros_importar"))
        dados = json.load(open(p_))
        d = dbm.get_db()
        por_cod = {r["codigo"]: r["id"] for r in q("SELECT id, codigo FROM centro_custo")}
        vinculos, criados = {}, []
        for i, ln in enumerate(dados["linhas"]):
            if ln["centro_id"]:
                continue
            acao = request.form.get(f"acao_{i}", "ignorar")
            if acao == "vincular":
                cod = request.form.get(f"vinc_{i}", "").split(" ")[0].strip()
                if cod in por_cod:
                    vinculos[i] = por_cod[cod]
                    d.execute("UPDATE centro_custo SET nome_planisa=? WHERE id=? AND (nome_planisa IS NULL OR nome_planisa='')",
                              (ln["nome"], por_cod[cod]))
            elif acao == "criar":
                cod = (request.form.get(f"cod_{i}") or ln.get("codigo") or "").strip()
                if not cod or cod in por_cod:
                    flash(f"'{ln['nome']}': código '{cod}' vazio ou já existente. Linha não criada.", "erro")
                    continue
                und = request.form.get(f"und_{i}") or None
                cur = d.execute("""INSERT INTO centro_custo(codigo, nome, nome_planisa, unidade_id, ativo, atualizado_em)
                                   VALUES (?,?,?,?,1,?)""", (cod, ln["nome"], ln["nome"], und, dbm.now()))
                por_cod[cod] = vinculos[i] = cur.lastrowid
                criados.append(cod)
        d.commit()
        alteracoes = montar_alteracoes(dados, vinculos)
        n = 0
        for a in alteracoes:
            if not a["mudancas"]:
                continue
            sets = ", ".join(f"{k}=?" for k, _, _, _ in a["mudancas"])
            d.execute(f"UPDATE centro_custo SET {sets}, atualizado_em=? WHERE id=?",
                      [v for _, _, _, v in a["mudancas"]] + [dbm.now(), a["centro"]["id"]])
            audit(uname(), "atualizou CC pela Planisa", "centro_custo", a["centro"]["id"],
                  f"{a['centro']['codigo']} | " + "; ".join(f"{rot}: {fmt_num(ant)} → {fmt_num(nv)}"
                                                         for _, rot, ant, nv in a["mudancas"]))
            n += 1
        d.commit()
        audit(uname(), "importou planilha Planisa", "centro_custo", None,
              f"{TIPOS[dados['tipo']]} | arquivo {dados['arquivo']} | {n} CC alterados"
              + (f" | criados: {', '.join(criados)}" if criados else ""))
        os.remove(p_)
        flash(f"Importação concluída: {n} centro(s) de custo atualizado(s)"
              + (f", {len(criados)} criado(s)" if criados else "") + ".", "ok")
        return redirect(url_for("centros"))

    # ---------------- usuários ----------------
    @app.route("/usuarios")
    @login_required("usuarios")
    def usuarios():
        return render_template("usuarios.html", rows=q("SELECT * FROM usuario ORDER BY ativo DESC, nome"))

    @app.route("/usuarios/novo", methods=["GET", "POST"])
    @app.route("/usuarios/<int:uid>/editar", methods=["GET", "POST"])
    @login_required("usuarios")
    def usuario_form(uid=None):
        u = q("SELECT * FROM usuario WHERE id=?", (uid,), one=True) if uid else None
        if uid and not u:
            abort(404)
        if request.method == "POST":
            f = request.form
            erros = []
            nome, login_ = f.get("nome", "").strip(), f.get("login", "").strip().lower()
            perfil = f.get("perfil") if f.get("perfil") in PERFIS else "operador"
            if not nome or not re.fullmatch(r"[a-z0-9._-]{3,30}", login_):
                erros.append("Informe o nome e um login válido (3 a 30 letras minúsculas, números, ponto, hífen).")
            if scalar("SELECT 1 FROM usuario WHERE lower(login)=? AND id<>?", (login_, uid or 0)):
                erros.append("Este login já está em uso.")
            senha = f.get("senha", "")
            if not uid and not senha:
                erros.append("Defina uma senha inicial.")
            if senha and (err := senha_valida(senha)):
                erros.append(err)
            ativo = 1 if f.get("ativo") else 0
            if uid and uid == current_user()["id"] and (perfil != "admin" or not ativo):
                erros.append("Você não pode remover o seu próprio acesso de administrador.")
            if erros:
                for e in erros:
                    flash(e, "erro")
                return render_template("usuario_form.html", u=u, f=f)
            if uid:
                ex("UPDATE usuario SET nome=?, login=?, email=?, perfil=?, ativo=? WHERE id=?",
                   (nome, login_, f.get("email", "").strip() or None, perfil, ativo, uid))
                if senha:
                    ex("UPDATE usuario SET senha_hash=?, trocar_senha=1 WHERE id=?", (generate_password_hash(senha), uid))
                audit(uname(), "editou usuário", "usuario", uid,
                      f"{login_} perfil={perfil} ativo={ativo}" + (" (senha redefinida)" if senha else ""))
            else:
                uid = ex("""INSERT INTO usuario(nome, login, email, senha_hash, perfil, ativo, trocar_senha, criado_em)
                            VALUES (?,?,?,?,?,?,1,?)""",
                         (nome, login_, f.get("email", "").strip() or None, generate_password_hash(senha), perfil, ativo,
                          dbm.now()))
                audit(uname(), "criou usuário", "usuario", uid, f"{login_} perfil={perfil}")
            flash("Usuário salvo." + (" Ele deverá trocar a senha no primeiro acesso." if senha else ""), "ok")
            return redirect(url_for("usuarios"))
        return render_template("usuario_form.html", u=u, f=u or {"ativo": 1, "perfil": "operador"})

    # ---------------- auditoria e configurações ----------------
    @app.route("/auditoria")
    @login_required("usuarios")
    def auditoria():
        a = request.args
        where, args = ["1=1"], []
        if a.get("busca"):
            where.append("(usuario LIKE ? OR acao LIKE ? OR detalhe LIKE ?)")
            args += [f"%{a['busca']}%"] * 3
        pag = max(int(a.get("pag", 1) or 1), 1)
        total = scalar(f"SELECT COUNT(*) FROM auditoria WHERE {' AND '.join(where)}", args)
        rows = q(f"SELECT * FROM auditoria WHERE {' AND '.join(where)} ORDER BY id DESC LIMIT 100 OFFSET ?",
                 args + [(pag - 1) * 100])
        return render_template("auditoria.html", rows=rows, pag=pag, paginas=max((total + 99) // 100, 1))

    @app.route("/configuracoes", methods=["GET", "POST"])
    @login_required("config")
    def configuracoes():
        chaves = [("instituicao", "Nome da instituição"), ("setor", "Setor responsável"),
                  ("titulo_impresso", "Título do impresso"), ("rodape_impresso", "Rodapé do impresso")]
        if request.method == "POST":
            for k, _ in chaves:
                ex("INSERT INTO config(chave, valor) VALUES (?,?) ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor",
                   (k, request.form.get(k, "").strip()))
            audit(uname(), "alterou configurações", "config")
            flash("Configurações salvas.", "ok")
            return redirect(url_for("configuracoes"))
        unidades = q("""SELECT u.*, (SELECT COUNT(*) FROM centro_custo c WHERE c.unidade_id=u.id AND c.ativo=1) AS n
                        FROM unidade u ORDER BY nome""")
        return render_template("configuracoes.html", chaves=chaves, unidades=unidades)

    @app.route("/unidades/salvar", methods=["POST"])
    @login_required("config")
    def unidade_salvar():
        nome = request.form.get("nome", "").strip()
        sigla = request.form.get("sigla", "").strip().upper() or None
        uid = request.form.get("id")
        if not nome:
            flash("Informe o nome da unidade.", "erro")
        elif uid:
            ex("UPDATE unidade SET nome=?, sigla=? WHERE id=?", (nome, sigla, uid))
            audit(uname(), "editou unidade", "unidade", int(uid), nome)
        elif scalar("SELECT 1 FROM unidade WHERE nome=?", (nome,)):
            flash("Já existe essa unidade.", "erro")
        else:
            i = ex("INSERT INTO unidade(nome, sigla) VALUES (?,?)", (nome, sigla))
            audit(uname(), "criou unidade", "unidade", i, nome)
        return redirect(url_for("configuracoes"))

    # ---------------- excel genérico ----------------
    def xlsx(nome, aba, cab, linhas_, moeda=(), pct=()):
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        wb = Workbook()
        ws = wb.active
        ws.title = aba
        ws.append(cab)
        for j in range(1, len(cab) + 1):
            ws.cell(1, j).font = Font(bold=True, color="FFFFFF")
            ws.cell(1, j).fill = PatternFill("solid", fgColor="1F3A5F")
        for ln in linhas_:
            ws.append(ln)
        for j in moeda:
            for i in range(2, ws.max_row + 1):
                ws.cell(i, j + 1).number_format = '#,##0.00'
        for j in pct:
            for i in range(2, ws.max_row + 1):
                ws.cell(i, j + 1).number_format = '0.0000%'
        for j, _ in enumerate(cab, 1):
            ws.column_dimensions[ws.cell(1, j).column_letter].width = max(12, min(45, len(str(cab[j - 1])) + 6))
        ws.freeze_panes = "A2"
        bio = io.BytesIO()
        wb.save(bio)
        bio.seek(0)
        return send_file(bio, as_attachment=True, download_name=nome,
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    # ---------------- controle orçamentário (notas fiscais, protocolos, indicadores) ----------------
    import notas
    # ---------------- planilhas enviadas para o Claude (Configurações → Enviar planilhas) ----------------
    RECEBIDOS = os.path.join(os.path.dirname(os.path.abspath(dbm.DB_PATH)), "recebidos")
    EXT_OK = {"xlsx": b"PK\x03\x04", "xlsm": b"PK\x03\x04", "ods": b"PK\x03\x04", "docx": b"PK\x03\x04",
              "xls": b"\xd0\xcf\x11\xe0", "doc": b"\xd0\xcf\x11\xe0", "pdf": b"%PDF", "csv": None, "txt": None}

    def lista_recebidos():
        out = []
        if os.path.isdir(RECEBIDOS):
            for nome in sorted(os.listdir(RECEBIDOS), reverse=True):
                if nome.endswith(".info.json"):
                    continue
                cam = os.path.join(RECEBIDOS, nome)
                info = {}
                try:
                    with open(cam + ".info.json", encoding="utf-8") as fh:
                        info = json.load(fh)
                except (OSError, ValueError):
                    pass
                out.append(dict(arquivo=nome, nome=info.get("nome", nome), obs=info.get("obs", ""),
                                por=info.get("por", ""), em=info.get("em", ""), tamanho=os.path.getsize(cam)))
        return out

    @app.route("/planilhas", methods=["GET", "POST"])
    @login_required("cadastros")
    def planilhas_enviar():
        if request.method == "POST":
            obs = request.form.get("obs", "").strip()[:500]
            n = 0
            for fs in request.files.getlist("arquivo"):
                if not fs or not fs.filename:
                    continue
                orig = os.path.basename(fs.filename)
                ext = orig.rsplit(".", 1)[-1].lower() if "." in orig else ""
                dados = fs.read()
                magia = EXT_OK.get(ext, b"?")
                if ext not in EXT_OK or (magia and not dados.startswith(magia)):
                    flash(f"“{orig}”: envie Excel (.xlsx/.xls), CSV, ODS, PDF ou Word.", "erro")
                    continue
                if magia is None:
                    try:
                        dados.decode("utf-8")
                    except UnicodeDecodeError:
                        try:
                            dados.decode("latin-1")
                        except UnicodeDecodeError:
                            flash(f"“{orig}” não parece um arquivo de texto/CSV.", "erro")
                            continue
                os.makedirs(RECEBIDOS, mode=0o700, exist_ok=True)
                seguro = re.sub(r"[^\w.\- ()]", "_", orig)[:120]
                arq = f"{datetime.now():%Y%m%d-%H%M%S}_{secrets.token_hex(3)}_{seguro}"
                with open(os.path.join(RECEBIDOS, arq), "wb") as fh:
                    fh.write(dados)
                with open(os.path.join(RECEBIDOS, arq) + ".info.json", "w", encoding="utf-8") as fh:
                    json.dump(dict(nome=orig, obs=obs, por=uname(), em=dbm.now()), fh, ensure_ascii=False)
                audit(uname(), "enviou planilha", "planilha", None, f"{orig} ({len(dados) // 1024} KB) {obs}"[:500])
                n += 1
            if n:
                flash(f"{n} arquivo(s) recebido(s). Agora é só avisar o Claude que enviou — ele lê daqui.", "ok")
            voltar = request.form.get("voltar", "")
            if voltar in ("obras",):
                return redirect(url_for(voltar))
            return redirect(url_for("planilhas_enviar"))
        return render_template("planilhas.html", arquivos=lista_recebidos())

    @app.route("/planilhas/<path:arq>")
    @login_required("cadastros")
    def planilha_baixar(arq):
        if arq not in {a["arquivo"] for a in lista_recebidos()}:
            abort(404)
        info = next(a for a in lista_recebidos() if a["arquivo"] == arq)
        return send_file(os.path.join(RECEBIDOS, arq), as_attachment=True, download_name=info["nome"])

    @app.route("/planilhas/<path:arq>/remover", methods=["POST"])
    @login_required("cadastros")
    def planilha_remover(arq):
        if arq not in {a["arquivo"] for a in lista_recebidos()}:
            abort(404)
        os.remove(os.path.join(RECEBIDOS, arq))
        try:
            os.remove(os.path.join(RECEBIDOS, arq) + ".info.json")
        except FileNotFoundError:
            pass
        audit(uname(), "removeu planilha enviada", "planilha", None, arq)
        flash("Arquivo removido.", "ok")
        return redirect(url_for("planilhas_enviar"))

    padroes.registrar(app, h_pad)
    import parametros
    parametros.registrar(app, SimpleNamespace(login_required=login_required, uname=uname, can=can, parse_num=parse_num, xlsx=xlsx))
    obras.registrar(app, h_obras := SimpleNamespace(login_required=login_required, uname=uname, can=can,
                                                    parse_num=parse_num, xlsx=xlsx, fmt_date=fmt_date))
    notas.registrar(app, SimpleNamespace(login_required=login_required, uname=uname, current_user=current_user, can=can,
                                         xlsx=xlsx, parse_num=parse_num, fmt_num=fmt_num, fmt_date=fmt_date,
                                         fmt_edit=fmt_edit, MESES=MESES, cnpj_valido=cnpj_valido,
                                         fmt_cnpj=fmt_cnpj, gravar_rateio=gravar_rateio, nome_servico=nome_servico,
                                         obras_lista=h_obras.obras_lista, recursos_lista=h_obras.recursos_lista,
                                         fmt_comp=fmt_comp, competencia_ref=competencia_ref,
                                         contrato_por_id=lambda cid: q(SQL_CONTRATO + " WHERE c.id=?", (cid,), one=True)))
    return app


app = create_app()
