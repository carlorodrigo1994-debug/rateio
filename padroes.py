"""Rateios padrão: tipo de custo + abrangência (unidades) + critério. Os serviços das empresas usam um deles.
Também: tipo do setor dos centros de custo (assistencial / apoio / administrativo)."""
import re

from flask import abort, flash, redirect, render_template, request, url_for

from calculo import (BASE_LABEL, METODOS, METODOS_TABELA, SQL_PADRAO, TIPOS_SETOR, calcular, ids_unidades)
from db import audit, get_db, now, q, scalar

SIGLA_CURTA = {"HEG": "Erasto", "ERASTINHO": "Erastinho"}


def nome_abrangencia(ids, unidades):
    """ids = lista de ids de unidade; unidades = linhas da tabela unidade."""
    todas = [u["id"] for u in unidades]
    if not ids or set(ids) >= set(todas):
        return "Todas as unidades"
    por_id = {u["id"]: u for u in unidades}
    nomes = [SIGLA_CURTA.get(por_id[i]["sigla"], por_id[i]["nome"]) for i in sorted(ids, key=lambda x: (x > 2, x))
             if i in por_id]
    return " + ".join(nomes)


def registrar(app, h):
    lr = h.login_required

    def unidades():
        return q("SELECT * FROM unidade ORDER BY id")

    def tipos(so_ativos=False):
        return q("SELECT * FROM tipo_custo" + (" WHERE ativo=1" if so_ativos else "") + " ORDER BY nome")

    def get_padrao(pid):
        p = q(SQL_PADRAO.replace("SELECT p.*", "SELECT p.*, t.nome AS tipo_nome") +
              " LEFT JOIN tipo_custo t ON t.id=p.tipo_custo_id WHERE p.id=?", (pid,), one=True)
        if not p:
            abort(404)
        return p

    def lista_padroes(so_ativos=False):
        rows = q("""SELECT p.*, t.nome AS tipo_nome,
                    (SELECT COUNT(*) FROM rateio_padrao_cc x WHERE x.padrao_id=p.id) AS n_lista,
                    (SELECT COUNT(*) FROM contrato c WHERE c.padrao_id=p.id AND c.ativo=1) AS n_serv
                    FROM rateio_padrao p LEFT JOIN tipo_custo t ON t.id=p.tipo_custo_id"""
                 + (" WHERE p.ativo=1" if so_ativos else "") + " ORDER BY t.nome, p.nome")
        un = unidades()
        return [dict(r, abrangencia=nome_abrangencia(ids_unidades(r["unidades"]), un)) for r in rows]

    h.lista_padroes = lista_padroes
    app.jinja_env.globals["TIPOS_SETOR"] = TIPOS_SETOR

    # ---------------- lista + tipos de custo ----------------
    @app.route("/padroes", methods=["GET", "POST"])
    @lr()
    def padroes():
        if request.method == "POST":
            if not h.can("cadastros"):
                abort(403)
            f = request.form
            if f.get("acao") == "novo_tipo":
                nome = re.sub(r"\s+", " ", f.get("nome", "").strip())[:80]
                if not nome:
                    flash("Informe o nome do tipo de custo.", "erro")
                elif scalar("SELECT 1 FROM tipo_custo WHERE LOWER(nome)=LOWER(?)", (nome,)):
                    flash("Esse tipo de custo já existe.", "erro")
                else:
                    tid = get_db().execute("INSERT INTO tipo_custo(nome) VALUES (?)", (nome,)).lastrowid
                    get_db().commit()
                    audit(h.uname(), "criou tipo de custo", "tipo_custo", tid, nome)
                    flash(f"Tipo de custo “{nome}” criado.", "ok")
            elif f.get("acao") == "renomear_tipo":
                tid, nome = int(f.get("id") or 0), re.sub(r"\s+", " ", f.get("nome", "").strip())[:80]
                if nome and not scalar("SELECT 1 FROM tipo_custo WHERE LOWER(nome)=LOWER(?) AND id<>?", (nome, tid)):
                    get_db().execute("UPDATE tipo_custo SET nome=? WHERE id=?", (nome, tid))
                    get_db().commit()
                    audit(h.uname(), "renomeou tipo de custo", "tipo_custo", tid, nome)
                    flash("Tipo de custo renomeado.", "ok")
                else:
                    flash("Nome vazio ou já existente.", "erro")
            return redirect(url_for("padroes"))
        a = request.args
        rows = lista_padroes()
        if a.get("tipo"):
            rows = [r for r in rows if str(r["tipo_custo_id"]) == a["tipo"]]
        if a.get("unidade"):
            uid = int(a["unidade"])
            rows = [r for r in rows if not ids_unidades(r["unidades"]) or uid in ids_unidades(r["unidades"])]
        sit = a.get("situacao", "ativos")
        if sit != "todos":
            rows = [r for r in rows if bool(r["ativo"]) == (sit == "ativos")]
        servs = q("""SELECT c.id, c.criterio, c.servico, c.padrao_id, e.nome AS empresa FROM contrato c
                     LEFT JOIN empresa e ON e.id=c.empresa_id WHERE c.ativo=1 AND c.padrao_id IS NOT NULL
                     ORDER BY e.nome, c.servico""")
        sem_padrao = q("""SELECT c.id, c.criterio, c.servico, e.nome AS empresa FROM contrato c
                          LEFT JOIN empresa e ON e.id=c.empresa_id WHERE c.ativo=1 AND c.padrao_id IS NULL
                          ORDER BY e.nome, c.servico""")
        return render_template("padroes/lista.html", rows=rows, tipos=tipos(), unidades=unidades(), servs=servs,
                               sem_padrao=sem_padrao, METODOS=METODOS)

    # ---------------- ver / simular ----------------
    @app.route("/padroes/<int:pid>")
    @lr()
    def padrao_ver(pid):
        p = get_padrao(pid)
        valor = h.parse_num(request.args.get("valor")) or 10000.0
        itens, avisos = calcular(p, valor)
        por_un = {}
        for it in itens:
            u = por_un.setdefault(it["unidade"] or "-", [0, 0, 0])
            u[0] += it["percentual"]
            u[1] += it["valor"]
            u[2] += 1
        servs = q("""SELECT c.*, e.nome AS empresa_nome FROM contrato c LEFT JOIN empresa e ON e.id=c.empresa_id
                     WHERE c.padrao_id=? ORDER BY c.ativo DESC, e.nome, c.servico""", (pid,))
        return render_template("padroes/ver.html", p=p, itens=itens, avisos=avisos, valor=valor, por_un=por_un,
                               servs=servs, METODOS=METODOS, BASE_LABEL=BASE_LABEL,
                               abrangencia=nome_abrangencia(ids_unidades(p["unidades"]), unidades()))

    # ---------------- formulário ----------------
    @app.route("/padroes/novo", methods=["GET", "POST"])
    @app.route("/padroes/<int:pid>/editar", methods=["GET", "POST"])
    @lr("cadastros")
    def padrao_form(pid=None):
        p = get_padrao(pid) if pid else None
        un = unidades()
        if request.method == "POST":
            f = request.form
            erros = []
            tid = int(f.get("tipo_custo_id") or 0)
            if not scalar("SELECT 1 FROM tipo_custo WHERE id=?", (tid,)):
                erros.append("Escolha o tipo de custo.")
            uns = sorted({int(x) for x in f.getlist("unidade") if x.isdigit()})
            if not uns:
                erros.append("Marque pelo menos uma unidade da abrangência.")
            metodo = f.get("metodo") if f.get("metodo") in METODOS else "percentual"
            escopo = "lista" if metodo in METODOS_TABELA or f.get("escopo") == "lista" else "abrangencia"
            so_assist = 1 if f.get("so_assistencial") and escopo == "abrangencia" else 0
            nome = re.sub(r"\s+", " ", f.get("nome", "").strip())[:150]
            if not nome and tid and uns:
                nome = f"{scalar('SELECT nome FROM tipo_custo WHERE id=?', (tid,))} · {nome_abrangencia(uns, un)}"
            if not nome:
                erros.append("Informe o nome do rateio padrão.")
            elif scalar("SELECT 1 FROM rateio_padrao WHERE LOWER(nome)=LOWER(?) AND id<>?", (nome, pid or 0)):
                erros.append(f"Já existe um rateio padrão chamado “{nome}”. Diferencie o nome.")
            linhas = []
            if escopo == "lista":
                mapa = {r["codigo"]: r for r in q("SELECT id, codigo, unidade_id FROM centro_custo")}
                vistos = set()
                for cc_txt, peso_txt, desc in zip(f.getlist("cc"), f.getlist("peso"), f.getlist("desc")):
                    cc_txt = cc_txt.strip()
                    if not cc_txt and not peso_txt.strip():
                        continue
                    cod = cc_txt.split(" ")[0].strip()
                    if cod not in mapa:
                        erros.append(f"Centro de custo “{cc_txt}” não encontrado. Escolha da lista.")
                        continue
                    if cod in vistos:
                        erros.append(f"O centro de custo {cod} aparece mais de uma vez.")
                        continue
                    vistos.add(cod)
                    if uns and mapa[cod]["unidade_id"] not in uns:
                        erros.append(f"O centro de custo {cod} é de outra unidade (fora da abrangência marcada).")
                        continue
                    peso = h.parse_num(peso_txt) if metodo in METODOS_TABELA else 1
                    if metodo in METODOS_TABELA and (peso is None or peso < 0):
                        erros.append(f"Valor inválido para o CC {cod}.")
                        continue
                    linhas.append((mapa[cod]["id"], peso, desc.strip() or None))
                if metodo == "percentual" and linhas and abs(sum(x[1] for x in linhas) - 100) > 0.01:
                    erros.append(f"A soma dos percentuais é {h.fmt_num(sum(x[1] for x in linhas), 4)}%. "
                                 "Precisa fechar em 100%.")
                if not linhas and not f.get("pendencia", "").strip():
                    erros.append("Inclua os centros de custo (ou descreva a pendência).")
            if erros:
                for x in erros:
                    flash(x, "erro")
                form = dict(f.items())
                form["unidades_sel"] = uns
                return render_template("padroes/form.html", p=p, f=form, unidades=un, tipos=tipos(),
                                       ccs=ccs_lista(), METODOS=METODOS,
                                       linhas_form=list(zip(f.getlist("cc"), f.getlist("peso"), f.getlist("desc"))))
            dados = dict(nome=nome, tipo_custo_id=tid, unidades=",".join(map(str, uns)) if len(uns) < len(un) else "",
                         metodo=metodo, escopo=escopo, so_assistencial=so_assist, obs=f.get("obs", "").strip() or None,
                         pendencia=f.get("pendencia", "").strip() or None, ativo=1 if f.get("ativo") else 0,
                         atualizado_em=now())
            con = get_db()
            if pid:
                con.execute(f"UPDATE rateio_padrao SET {', '.join(k + '=?' for k in dados)} WHERE id=?",
                            list(dados.values()) + [pid])
                acao = "editou rateio padrão"
            else:
                dados["criado_em"] = now()
                pid = con.execute(f"INSERT INTO rateio_padrao({', '.join(dados)}) VALUES ({', '.join('?' * len(dados))})",
                                  list(dados.values())).lastrowid
                acao = "criou rateio padrão"
            con.execute("DELETE FROM rateio_padrao_cc WHERE padrao_id=?", (pid,))
            for ccid, peso, desc in linhas:
                con.execute("INSERT INTO rateio_padrao_cc(padrao_id, centro_id, peso, descricao) VALUES (?,?,?,?)",
                            (pid, ccid, peso, desc))
            con.commit()
            audit(h.uname(), acao, "rateio_padrao", pid,
                  f"{nome} | {metodo} | {escopo}{' só assistenciais' if so_assist else ''} | {len(linhas)} CC na lista")
            flash("Rateio padrão salvo. Os serviços ligados a ele já usam a regra nova.", "ok")
            return redirect(url_for("padrao_ver", pid=pid))
        if p:
            f = dict(p)
            f["unidades_sel"] = ids_unidades(p["unidades"]) or [u["id"] for u in un]
            linhas_form = [(f"{r['codigo']} - {r['nome']}",
                            h.fmt_edit(r["peso"], 6) if p["metodo"] in METODOS_TABELA else "", r["descricao"] or "")
                           for r in q("""SELECT c.codigo, c.nome, pc.peso, pc.descricao FROM rateio_padrao_cc pc
                                         JOIN centro_custo c ON c.id=pc.centro_id WHERE pc.padrao_id=? ORDER BY pc.id""",
                                      (pid,))]
        else:
            f = {"ativo": 1, "metodo": "igual", "escopo": "abrangencia", "unidades_sel": [],
                 "tipo_custo_id": request.args.get("tipo", "")}
            linhas_form = []
        return render_template("padroes/form.html", p=p, f=f, unidades=un, tipos=tipos(), ccs=ccs_lista(),
                               METODOS=METODOS, linhas_form=linhas_form)

    def ccs_lista():
        return q("""SELECT c.id, c.codigo, c.nome, c.unidade_id, c.tipo_setor, u.sigla FROM centro_custo c
                    LEFT JOIN unidade u ON u.id=c.unidade_id WHERE c.ativo=1 ORDER BY c.codigo""")

    # ---------------- tipo do setor (centros de custo) ----------------
    @app.route("/centros/tipo-setor", methods=["GET", "POST"])
    @lr()
    def centros_tipo_setor():
        if request.method == "POST":
            if not h.can("cadastros"):
                abort(403)
            con, mud = get_db(), []
            for r in q("SELECT id, codigo, tipo_setor FROM centro_custo WHERE ativo=1"):
                v = request.form.get(f"ts_{r['id']}")
                v = v if v in TIPOS_SETOR else None
                if v != r["tipo_setor"]:
                    con.execute("UPDATE centro_custo SET tipo_setor=?, atualizado_em=? WHERE id=?", (v, now(), r["id"]))
                    mud.append(f"{r['codigo']}: {TIPOS_SETOR.get(r['tipo_setor'], '-')} → {TIPOS_SETOR.get(v, '-')}")
            con.commit()
            if mud:
                audit(h.uname(), "alterou tipo do setor", "centro_custo", None, f"{len(mud)} CC: " + "; ".join(mud)[:3000])
            flash(f"Tipo do setor salvo ({len(mud)} alteração(ões)). Os rateios “só assistenciais” já usam a nova "
                  "classificação.", "ok")
            return redirect(url_for("centros_tipo_setor", unidade=request.form.get("filtro_unidade") or None))
        rows = q("""SELECT c.*, u.nome AS unidade_nome, u.sigla FROM centro_custo c LEFT JOIN unidade u ON u.id=c.unidade_id
                    WHERE c.ativo=1 ORDER BY u.id, c.nome""")
        cont = {k: sum(1 for r in rows if r["tipo_setor"] == k) for k in TIPOS_SETOR}
        cont[None] = sum(1 for r in rows if r["tipo_setor"] not in TIPOS_SETOR)
        usam = [p for p in lista_padroes(True) if p["so_assistencial"]]
        return render_template("centros_tipo_setor.html", rows=rows, cont=cont, unidades=unidades(), usam=usam)
