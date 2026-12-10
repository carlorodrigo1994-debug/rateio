"""Obras e recursos: cadastro e acompanhamento do gasto das notas fiscais de obra."""
import re

from flask import abort, flash, jsonify, redirect, render_template, request, url_for

from db import audit, get_db, now, q, scalar

SITUACOES = {"andamento": "Em andamento", "concluida": "Concluída"}


def registrar(app, h):
    lr = h.login_required

    def limpa(s, n=150):
        return re.sub(r"\s+", " ", (s or "").strip())[:n]

    def obras_lista(so_ativas=False):
        return q("""SELECT o.*, u.nome AS unidade_nome,
                    (SELECT COALESCE(SUM(n.valor),0) FROM nota_fiscal n WHERE n.obra_id=o.id) AS gasto,
                    (SELECT COUNT(*) FROM nota_fiscal n WHERE n.obra_id=o.id) AS n_notas
                    FROM obra o LEFT JOIN unidade u ON u.id=o.unidade_id"""
                 + (" WHERE o.ativo=1" if so_ativas else "") + " ORDER BY o.ativo DESC, o.nome")

    def recursos_lista(so_ativos=False):
        return q("""SELECT r.*, (SELECT COALESCE(SUM(n.valor),0) FROM nota_fiscal n WHERE n.recurso_id=r.id) AS gasto,
                    (SELECT COUNT(*) FROM nota_fiscal n WHERE n.recurso_id=r.id) AS n_notas
                    FROM recurso r""" + (" WHERE r.ativo=1" if so_ativos else "") + " ORDER BY r.ativo DESC, r.nome")

    h.obras_lista, h.recursos_lista = obras_lista, recursos_lista

    def salvar_obra(f, oid=None):
        """Valida e grava uma obra. Devolve (id, erro)."""
        nome = limpa(f.get("nome"))
        if not nome:
            return None, "Informe o nome da obra."
        if scalar("SELECT 1 FROM obra WHERE LOWER(nome)=LOWER(?) AND id<>?", (nome, oid or 0)):
            return None, f"Já existe uma obra chamada “{nome}”."
        vp = h.parse_num(f.get("valor_previsto")) if (f.get("valor_previsto") or "").strip() else None
        if vp is not None and vp < 0:
            return None, "Valor previsto inválido."
        uid = int(f.get("unidade_id") or 0) or None
        dados = dict(nome=nome, unidade_id=uid, descricao=limpa(f.get("descricao"), 500) or None, valor_previsto=vp,
                     situacao=f.get("situacao") if f.get("situacao") in SITUACOES else "andamento",
                     ativo=0 if f.get("ativo") == "0" else 1, atualizado_em=now())
        con = get_db()
        if oid:
            con.execute(f"UPDATE obra SET {', '.join(k + '=?' for k in dados)} WHERE id=?", list(dados.values()) + [oid])
            acao = "editou obra"
        else:
            dados["criado_em"] = now()
            oid = con.execute(f"INSERT INTO obra({', '.join(dados)}) VALUES ({', '.join('?' * len(dados))})",
                              list(dados.values())).lastrowid
            acao = "criou obra"
        con.commit()
        audit(h.uname(), acao, "obra", oid, nome)
        return oid, None

    def salvar_recurso(f, rid=None):
        nome = limpa(f.get("nome"))
        if not nome:
            return None, "Informe o nome do recurso."
        if scalar("SELECT 1 FROM recurso WHERE LOWER(nome)=LOWER(?) AND id<>?", (nome, rid or 0)):
            return None, f"Já existe um recurso chamado “{nome}”."
        vp = h.parse_num(f.get("valor_previsto")) if (f.get("valor_previsto") or "").strip() else None
        if vp is not None and vp < 0:
            return None, "Valor inválido."
        dados = dict(nome=nome, descricao=limpa(f.get("descricao"), 500) or None, valor_previsto=vp,
                     ativo=0 if f.get("ativo") == "0" else 1, atualizado_em=now())
        con = get_db()
        if rid:
            con.execute(f"UPDATE recurso SET {', '.join(k + '=?' for k in dados)} WHERE id=?", list(dados.values()) + [rid])
            acao = "editou recurso"
        else:
            dados["criado_em"] = now()
            rid = con.execute(f"INSERT INTO recurso({', '.join(dados)}) VALUES ({', '.join('?' * len(dados))})",
                              list(dados.values())).lastrowid
            acao = "criou recurso"
        con.commit()
        audit(h.uname(), acao, "recurso", rid, nome)
        return rid, None

    # ---------------- página principal ----------------
    @app.route("/obras", methods=["GET", "POST"])
    @lr()
    def obras():
        if request.method == "POST":
            if not h.can("cadastros"):
                abort(403)
            f = request.form
            tipo, ident = f.get("tipo"), int(f.get("id") or 0) or None
            if tipo == "obra":
                _, erro = salvar_obra(f, ident)
            elif tipo == "recurso":
                _, erro = salvar_recurso(f, ident)
            else:
                abort(400)
            flash(erro or ("Obra salva." if tipo == "obra" else "Recurso salvo."), "erro" if erro else "ok")
            return redirect(url_for("obras", _anchor="recursos" if tipo == "recurso" else None))
        cruz = q("""SELECT n.obra_id, n.recurso_id, SUM(n.valor) AS v FROM nota_fiscal n
                    WHERE n.obra_id IS NOT NULL GROUP BY n.obra_id, n.recurso_id""")
        return render_template("obras/lista.html", obras=obras_lista(), recursos=recursos_lista(), cruz=cruz,
                               unidades=q("SELECT * FROM unidade ORDER BY id"), SITUACOES=SITUACOES,
                               editar_obra=request.args.get("editar_obra", type=int),
                               editar_recurso=request.args.get("editar_recurso", type=int))

    @app.route("/obras/<int:oid>")
    @lr()
    def obra_ver(oid):
        o = q("SELECT o.*, u.nome AS unidade_nome FROM obra o LEFT JOIN unidade u ON u.id=o.unidade_id WHERE o.id=?",
              (oid,), one=True)
        if not o:
            abort(404)
        notas_ = q("""SELECT n.*, r.nome AS recurso_nome, c.nome AS categoria FROM nota_fiscal n
                      LEFT JOIN recurso r ON r.id=n.recurso_id LEFT JOIN nf_categoria c ON c.id=n.categoria_id
                      WHERE n.obra_id=? ORDER BY n.data_emissao DESC, n.id DESC""", (oid,))
        por_rec, por_forn, por_mes = {}, {}, {}
        for n in notas_:
            por_rec[n["recurso_nome"] or "(sem recurso)"] = por_rec.get(n["recurso_nome"] or "(sem recurso)", 0) + n["valor"]
            por_forn[n["fornecedor"]] = por_forn.get(n["fornecedor"], 0) + n["valor"]
            m = (n["data_emissao"] or "")[:7]
            por_mes[m] = por_mes.get(m, 0) + n["valor"]
        total = sum(n["valor"] for n in notas_)
        if request.args.get("exportar"):
            return h.xlsx(f"obra_{oid}.xlsx", "Notas da obra",
                          ["Data de emissão", "Nota Fiscal", "Fornecedor", "Recurso", "Descrição", "Valor (R$)",
                           "Vencimento", "Protocolo"],
                          [[h.fmt_date(n["data_emissao"]), n["numero"], n["fornecedor"], n["recurso_nome"] or "",
                            n["descricao"] or "", n["valor"], h.fmt_date(n["vencimento"]), h.fmt_date(n["data_protocolo"])]
                           for n in notas_], moeda=[5])
        return render_template("obras/ver.html", o=o, notas=notas_, total=total, SITUACOES=SITUACOES,
                               por_rec=sorted(por_rec.items(), key=lambda x: -x[1]),
                               por_forn=sorted(por_forn.items(), key=lambda x: -x[1])[:10],
                               por_mes=sorted(por_mes.items()))

    # ---------------- cadastro rápido (tela de lançamento de nota) ----------------
    @app.route("/api/obras/rapida", methods=["POST"])
    @lr("cadastros")
    def api_obra_rapida():
        f = request.form
        if f.get("tipo") == "recurso":
            ident, erro = salvar_recurso(f)
        else:
            ident, erro = salvar_obra(f)
        if erro:
            return jsonify(erro=erro), 400
        return jsonify(ok=True, id=ident, nome=limpa(f.get("nome")))
