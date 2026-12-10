"""Controle orçamentário → Centros de custo e tabela padrão.

Tabela padrão = parâmetro de consumo de cada centro de custo por tipo (ex.: Centro Cirúrgico: oxigênio 1,8%,
vácuo 30%, energia 10 kWh). No lançamento da nota, “Preencher pela tabela padrão” usa esses valores para montar o
rateio em % (proporcional ao valor de cada centro de custo).
"""
import json

from flask import flash, redirect, render_template, request, url_for

from db import audit, get_db, now, q, scalar

UNIDADES_MEDIDA = ["%", "kWh/mês", "m³/mês", "m²", "pontos", "peso", "un"]


def tipos(so_ativos=True):
    return q("SELECT * FROM param_tipo" + (" WHERE ativo=1" if so_ativos else "") + " ORDER BY ordem, nome")


def dados_para_nota():
    """Tipos ativos com os centros de custo (ativos) que têm valor — usado no lançamento da nota."""
    out = []
    for t in tipos():
        itens = q("""SELECT c.codigo, c.nome, c.unidade_id, v.valor FROM param_valor v
                     JOIN centro_custo c ON c.id=v.centro_id WHERE v.tipo_id=? AND c.ativo=1 AND v.valor>0
                     ORDER BY v.valor DESC""", (t["id"],))
        if itens:
            out.append(dict(id=t["id"], nome=t["nome"], unidade=t["unidade"],
                            itens=[dict(cc=f"{r['codigo']} - {r['nome']}", un=r["unidade_id"], v=r["valor"]) for r in itens]))
    return out


def fontes_importacao():
    """De onde dá para puxar uma coluna da tabela padrão."""
    f = [("energia", "Cadastro: consumo de energia (kW × h/dia × dias/mês)"),
         ("area", "Cadastro: área total (m²)"),
         ("agua", "Cadastro: base de água"),
         ("ar", "Cadastro: quantidade de aparelhos de ar")]
    for p in q("""SELECT p.id, p.nome, COUNT(x.id) AS n FROM rateio_padrao p JOIN rateio_padrao_cc x ON x.padrao_id=p.id
                  WHERE x.peso>0 GROUP BY p.id ORDER BY p.nome"""):
        f.append((f"padrao:{p['id']}", f"Rateio padrão: {p['nome']} ({p['n']} centros)"))
    return f


def valores_da_fonte(fonte):
    """Devolve {centro_id: valor} e o rótulo da fonte."""
    rot = dict(fontes_importacao()).get(fonte)
    if not rot:
        return None, None
    if fonte.startswith("padrao:"):
        rows = q("SELECT centro_id AS id, SUM(peso) AS v FROM rateio_padrao_cc WHERE padrao_id=? AND peso>0 GROUP BY centro_id",
                 (int(fonte.split(":")[1]),))
    else:
        expr = {"energia": "potencia_kw*horas_dia*dias_mes", "area": "area_m2", "agua": "base_agua", "ar": "qtd_ar"}[fonte]
        rows = q(f"SELECT id, {expr} AS v FROM centro_custo WHERE ativo=1 AND COALESCE({expr},0)>0")
    return {r["id"]: r["v"] for r in rows}, rot


def em_percentual(vals, casas=4):
    """Converte valores em % que somam exatamente 100 (sobra do arredondamento vai para o maior)."""
    soma = sum(vals.values())
    if not soma:
        return {}
    pct = {k: round(v / soma * 100, casas) for k, v in vals.items()}
    dif = round(100 - sum(pct.values()), casas)
    if dif:
        maior = max(pct, key=pct.get)
        pct[maior] = round(pct[maior] + dif, casas)
    return pct


def registrar(app, h):
    lr = h.login_required

    def unidades():
        return q("SELECT * FROM unidade ORDER BY id")

    # ---------------- centros de custo ----------------
    @app.route("/orcamento/centros")
    @lr()
    def orc_centros():
        a = request.args
        where, args = ["1=1"], []
        if a.get("busca"):
            where.append("(c.codigo LIKE ? OR c.nome LIKE ? OR c.nome_planisa LIKE ?)")
            args += [f"%{a['busca'].strip()}%"] * 3
        if a.get("unidade"):
            where.append("c.unidade_id=?")
            args.append(a["unidade"])
        sit = a.get("situacao", "ativos")
        if sit == "ativos":
            where.append("c.ativo=1")
        elif sit == "inativos":
            where.append("c.ativo=0")
        rows = q(f"""SELECT c.*, u.nome AS unidade_nome, u.sigla FROM centro_custo c
                     LEFT JOIN unidade u ON u.id=c.unidade_id WHERE {' AND '.join(where)} ORDER BY u.id, c.nome""", args)
        ts = tipos()
        vals = {}
        for r in q("SELECT v.centro_id, v.tipo_id, v.valor FROM param_valor v JOIN param_tipo t ON t.id=v.tipo_id WHERE t.ativo=1"):
            vals.setdefault(r["centro_id"], {})[r["tipo_id"]] = r["valor"]
        if a.get("exportar"):
            return h.xlsx("centros_de_custo.xlsx", "Centros de custo",
                          ["Código", "Centro de custo", "Unidade", "Tipo do setor", "Ativo"] + [f"{t['nome']} ({t['unidade']})" for t in ts],
                          [[r["codigo"], r["nome"], r["unidade_nome"], r["tipo_setor"] or "", "Sim" if r["ativo"] else "Não"]
                           + [vals.get(r["id"], {}).get(t["id"]) for t in ts] for r in rows])
        cont = dict(total=scalar("SELECT COUNT(*) FROM centro_custo"), ativos=scalar("SELECT COUNT(*) FROM centro_custo WHERE ativo=1"),
                    com_param=scalar("""SELECT COUNT(DISTINCT v.centro_id) FROM param_valor v JOIN centro_custo c ON c.id=v.centro_id
                                        JOIN param_tipo t ON t.id=v.tipo_id WHERE c.ativo=1 AND t.ativo=1"""))
        return render_template("orcamento/centros.html", rows=rows, unidades=unidades(), tipos=ts, vals=vals, cont=cont)

    # ---------------- tabela padrão ----------------
    @app.route("/orcamento/tabela-padrao", methods=["GET", "POST"])
    @lr()
    def orc_tabela():
        if request.method == "POST":
            if not h.can("cadastros"):
                flash("Seu perfil não pode alterar a tabela padrão.", "erro")
                return redirect(url_for("orc_tabela"))
            try:
                dados = json.loads(request.form.get("dados") or "{}")
            except ValueError:
                dados = None
            if not isinstance(dados, dict):
                flash("Não foi possível ler os valores enviados. Tente de novo.", "erro")
                return redirect(url_for("orc_tabela"))
            ids_t = {r["id"] for r in tipos(False)}
            ids_c = {r["id"] for r in q("SELECT id FROM centro_custo")}
            d, mud, erros = get_db(), 0, []
            for tid, linhas in dados.items():
                if not str(tid).isdigit() or int(tid) not in ids_t or not isinstance(linhas, dict):
                    continue
                for cid, txt in linhas.items():
                    if not str(cid).isdigit() or int(cid) not in ids_c:
                        continue
                    txt = str(txt or "").strip()
                    v = h.parse_num(txt) if txt else None
                    if txt and (v is None or v < 0):
                        erros.append(txt)
                        continue
                    ant = scalar("SELECT valor FROM param_valor WHERE tipo_id=? AND centro_id=?", (int(tid), int(cid)))
                    if not v:
                        if ant is not None:
                            d.execute("DELETE FROM param_valor WHERE tipo_id=? AND centro_id=?", (int(tid), int(cid)))
                            mud += 1
                    elif ant is None or abs(ant - v) > 1e-9:
                        d.execute("INSERT INTO param_valor(tipo_id, centro_id, valor) VALUES (?,?,?) "
                                  "ON CONFLICT(tipo_id, centro_id) DO UPDATE SET valor=excluded.valor", (int(tid), int(cid), v))
                        mud += 1
            d.commit()
            if mud:
                audit(h.uname(), "alterou tabela padrão", "param_valor", None, f"{mud} valor(es)")
            if erros:
                flash(f"{len(erros)} valor(es) inválido(s) foram ignorados: {', '.join(erros[:5])}.", "aviso")
            flash(f"Tabela padrão salva — {mud} valor(es) alterado(s)." if mud else "Nada mudou.", "ok")
            return redirect(url_for("orc_tabela", **{k: v for k, v in request.args.items()}))

        ts = tipos(False)
        ativos = [t for t in ts if t["ativo"]]
        rows = q("""SELECT c.id, c.codigo, c.nome, c.ativo, c.unidade_id, u.nome AS unidade_nome, u.sigla FROM centro_custo c
                    LEFT JOIN unidade u ON u.id=c.unidade_id
                    WHERE c.ativo=1 OR EXISTS (SELECT 1 FROM param_valor v WHERE v.centro_id=c.id)
                    ORDER BY u.id, c.nome""")
        vals = {}
        for r in q("SELECT * FROM param_valor"):
            vals.setdefault(r["centro_id"], {})[r["tipo_id"]] = r["valor"]
        if request.args.get("exportar"):
            return h.xlsx("tabela_padrao.xlsx", "Tabela padrão",
                          ["Código", "Centro de custo", "Unidade"] + [f"{t['nome']} ({t['unidade']})" for t in ativos],
                          [[r["codigo"], r["nome"], r["unidade_nome"]] + [vals.get(r["id"], {}).get(t["id"]) for t in ativos]
                           for r in rows if any(vals.get(r["id"], {}).get(t["id"]) for t in ativos)])
        return render_template("orcamento/tabela.html", rows=rows, tipos=ativos, todos_tipos=ts, vals=vals,
                               unidades=unidades(), fontes=fontes_importacao(), MEDIDAS=UNIDADES_MEDIDA)

    @app.route("/orcamento/tabela-padrao/tipo", methods=["POST"])
    @lr("cadastros")
    def orc_tipo():
        f = request.form
        tid = int(f.get("id") or 0) or None
        if f.get("excluir") and tid:
            t = q("SELECT * FROM param_tipo WHERE id=?", (tid,), one=True)
            if t:
                n = scalar("SELECT COUNT(*) FROM param_valor WHERE tipo_id=?", (tid,))
                get_db().execute("DELETE FROM param_tipo WHERE id=?", (tid,))
                get_db().commit()
                audit(h.uname(), "excluiu tipo da tabela padrão", "param_tipo", tid, f"{t['nome']} ({n} valores)")
                flash(f"Tipo “{t['nome']}” excluído.", "ok")
            return redirect(url_for("orc_tabela"))
        nome = " ".join((f.get("nome") or "").split())
        medida = f.get("unidade") if f.get("unidade") in UNIDADES_MEDIDA else "%"
        if not nome:
            flash("Informe o nome do tipo (ex.: Oxigênio).", "erro")
            return redirect(url_for("orc_tabela"))
        if scalar("SELECT 1 FROM param_tipo WHERE LOWER(nome)=LOWER(?) AND id<>?", (nome, tid or 0)):
            flash(f"Já existe o tipo “{nome}”.", "erro")
            return redirect(url_for("orc_tabela"))
        d = get_db()
        if tid:
            d.execute("UPDATE param_tipo SET nome=?, unidade=?, ativo=?, atualizado_em=? WHERE id=?",
                      (nome, medida, 1 if f.get("ativo") else 0, now(), tid))
            acao = "editou tipo da tabela padrão"
        else:
            ordem = (scalar("SELECT MAX(ordem) FROM param_tipo") or 0) + 1
            tid = d.execute("INSERT INTO param_tipo(nome, unidade, ordem, ativo, atualizado_em) VALUES (?,?,?,1,?)",
                            (nome, medida, ordem, now())).lastrowid
            acao = "criou tipo na tabela padrão"
        d.commit()
        audit(h.uname(), acao, "param_tipo", tid, f"{nome} ({medida})")
        flash(f"Tipo “{nome}” salvo.", "ok")
        return redirect(url_for("orc_tabela"))

    @app.route("/orcamento/tabela-padrao/importar", methods=["POST"])
    @lr("cadastros")
    def orc_importar():
        f = request.form
        t = q("SELECT * FROM param_tipo WHERE id=?", (int(f.get("tipo_id") or 0),), one=True)
        vals, rot = valores_da_fonte(f.get("fonte") or "")
        if not t or vals is None:
            flash("Escolha o tipo e de onde puxar os valores.", "erro")
            return redirect(url_for("orc_tabela"))
        if not vals:
            flash("A fonte escolhida não tem nenhum valor.", "aviso")
            return redirect(url_for("orc_tabela"))
        if f.get("converter"):
            vals = em_percentual(vals)
        else:
            vals = {k: round(v, 4) for k, v in vals.items()}
        d = get_db()
        origem = rot + (" — convertido em %" if f.get("converter") else "")
        somar = bool(f.get("somar"))
        if not somar:
            d.execute("DELETE FROM param_valor WHERE tipo_id=?", (t["id"],))
        d.executemany("INSERT INTO param_valor(tipo_id, centro_id, valor) VALUES (?,?,?) "
                      "ON CONFLICT(tipo_id, centro_id) DO UPDATE SET valor=excluded.valor",
                      [(t["id"], cid, v) for cid, v in vals.items() if v > 0])
        if somar and t["origem"]:
            origem = f"{t['origem']} + {origem}"
        d.execute("UPDATE param_tipo SET origem=?, atualizado_em=? WHERE id=?", (origem, now(), t["id"]))
        d.commit()
        audit(h.uname(), "importou valores na tabela padrão", "param_tipo", t["id"], f"{t['nome']} ← {origem} ({len(vals)} CCs)")
        flash(f"“{t['nome']}”: {len(vals)} centro(s) de custo preenchido(s) a partir de {rot}.", "ok")
        return redirect(url_for("orc_tabela"))
