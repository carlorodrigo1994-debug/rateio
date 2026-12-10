"""Controle orçamentário: notas fiscais, rateio por centro de custo, protocolos de entrega e indicadores."""
import csv
import io
import json
import os
import re
import secrets
import time
from datetime import date, datetime, timedelta

from flask import abort, flash, jsonify, redirect, render_template, request, send_file, session, url_for

from calculo import METODOS, calcular, distribuir
import db as dbm
import leitor_nf
from db import audit, cfg, ex, get_db, now, q, scalar

COLUNAS_PROTOCOLO = [
    ("n", "Nº"), ("emissao", "Data de emissão"), ("numero", "Nota Fiscal"), ("fornecedor", "Fornecedor"),
    ("categoria", "Categoria"), ("descricao", "Descrição"), ("valor", "Valor"), ("vencimento", "Vencimento"),
    ("doc", "Contrato/O.C"), ("cc", "Centro de custo"), ("obra", "Obra / recurso"),
]
COLUNAS_PADRAO = ["n", "emissao", "numero", "fornecedor", "categoria", "valor", "vencimento", "cc"]
MODOS = {"igual": "Partes iguais", "percentual": "Por percentual", "valor": "Por valor"}
MODO_LABEL = dict(MODOS, unico="Centro de custo único", regra="Rateio cadastrado da empresa")
MESES_ABREV = ["", "Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]

SQL_NF = """SELECT n.*, cat.nome AS categoria, p.codigo AS protocolo_codigo,
       (SELECT nome FROM obra WHERE id=n.obra_id) AS obra_nome, (SELECT nome FROM recurso WHERE id=n.recurso_id) AS recurso_nome,
       (SELECT group_concat(cc_codigo || ' - ' || cc_nome, ' / ') FROM nf_rateio WHERE nf_id=n.id) AS ccs,
       (SELECT COUNT(*) FROM nf_rateio WHERE nf_id=n.id) AS n_cc
FROM nota_fiscal n LEFT JOIN nf_categoria cat ON cat.id=n.categoria_id
LEFT JOIN protocolo p ON p.id=n.protocolo_id"""


def data_ok(s):
    s = (s or "").strip()
    try:
        return datetime.strptime(s, "%Y-%m-%d").strftime("%Y-%m-%d") if s else None
    except ValueError:
        return None


def doc_txt(n):
    return f"O.C {n['oc_numero'] or ''}".strip() if n["tipo_doc"] == "oc" else "Contrato"


def registrar(app, h):
    """h: namespace com login_required, uname, current_user, xlsx, parse_num, fmt_num, fmt_date, fmt_edit."""
    lr = h.login_required

    # ---------------- apoio ----------------
    def categorias(so_ativas=True):
        return q("SELECT * FROM nf_categoria" + (" WHERE ativo=1" if so_ativas else "") + " ORDER BY nome")

    def ccs_lista():
        return q("SELECT c.codigo, c.nome, u.sigla, c.ativo FROM centro_custo c LEFT JOIN unidade u ON u.id=c.unidade_id "
                 "WHERE c.ativo=1 ORDER BY c.nome")

    def fornecedores():
        return [r[0] for r in q("""SELECT nome FROM empresa WHERE ativo=1 UNION
                                   SELECT fornecedor FROM nota_fiscal ORDER BY 1""")]

    def servicos_regra():
        """Rateios cadastrados por empresa (serviços com regra), com um rótulo único para a busca."""
        rows = q("""SELECT c.id, c.criterio, c.servico, COALESCE(p.metodo, c.metodo) AS metodo, c.empresa_id,
                    e.nome AS empresa, p.nome AS padrao FROM contrato c
                    JOIN empresa e ON e.id=c.empresa_id LEFT JOIN rateio_padrao p ON p.id=c.padrao_id
                    WHERE c.ativo=1 AND e.ativo=1
                    ORDER BY e.nome, CAST(SUBSTR(c.criterio, 2) AS INTEGER), c.servico""")
        out, usados = [], set()
        for r in rows:
            rot = " · ".join(x for x in (r["empresa"], r["criterio"], r["servico"]) if x)
            if rot in usados:
                rot += f" (nº {r['id']})"
            usados.add(rot)
            out.append(dict(r, rotulo=rot, metodo_nome=(f"📐 {r['padrao']} — " if r["padrao"] else "")
                            + METODOS.get(r["metodo"], r["metodo"] or "")))
        return out

    def montar_rateio_cadastrado(f, valor):
        """Aba “Rateio”: lê os rateios cadastrados escolhidos (serviços de UMA empresa) e calcula.
        Devolve (dados, erros); dados = empresa, linhas do documento de rateio e linhas consolidadas por CC."""
        pares = [(i.strip(), v) for i, v in zip(f.getlist("rat_servico"), f.getlist("rat_valor")) if i.strip()]
        if not pares:
            return None, ["Busque e escolha o rateio cadastrado da empresa (ex.: digite “Copel”)."]
        erros, linhas, emp, vistos = [], [], None, set()
        for sid, v in pares:
            c = h.contrato_por_id(int(sid)) if sid.isdigit() else None
            if not c or not c["empresa_id"]:
                erros.append("Rateio escolhido não encontrado. Busque de novo.")
                continue
            if c["id"] in vistos:
                erros.append(f"O rateio “{h.nome_servico(c)}” foi escolhido duas vezes.")
                continue
            vistos.add(c["id"])
            if emp is None:
                emp = q("SELECT * FROM empresa WHERE id=?", (c["empresa_id"],), one=True)
            elif c["empresa_id"] != emp["id"]:
                erros.append("Todos os rateios de uma mesma nota precisam ser da mesma empresa.")
                continue
            if len(pares) == 1:
                val = valor
            else:
                val = h.parse_num(v)
                if not val or val <= 0:
                    erros.append(f"Informe o valor de “{h.nome_servico(c)}”.")
                    continue
                val = round(val, 2)
            linhas.append([c, val])
        if erros:
            return None, erros
        if len(linhas) > 1 and round(sum(v for _, v in linhas) * 100) != round((valor or 0) * 100):
            return None, [f"A soma dos valores dos serviços (R$ {h.fmt_num(sum(v for _, v in linhas))}) é diferente "
                          f"do valor da nota (R$ {h.fmt_num(valor or 0)})."]
        rat, cons = [], {}
        for c, val in linhas:
            itens, _ = calcular(c, val or 0)
            if not itens:
                return None, [f"O rateio “{h.nome_servico(c)}” ainda não tem centros de custo configurados. "
                              "Complete o cadastro em Rateios por empresa."]
            rat.append((c, val, itens))
            for it in itens:
                x = cons.setdefault(it["cc_codigo"], dict(centro_id=it.get("centro_id"), cc_codigo=it["cc_codigo"],
                                                          cc_nome=it["cc_nome"], unidade=it["unidade"], valor=0))
                x["valor"] += it["valor"]
        nf_linhas = sorted(cons.values(), key=lambda x: -x["valor"])
        for x in nf_linhas:
            x["valor"] = round(x["valor"], 2)
            x["percentual"] = x["valor"] / valor * 100 if valor else 0
        return dict(empresa=emp, rat=rat, linhas=nf_linhas, regra_id=rat[0][0]["id"]), []

    def cc_por_texto(txt):
        cod = (txt or "").split(" - ")[0].strip()
        if not cod:
            return None
        return q("""SELECT c.id, c.codigo, c.nome, c.ativo, u.nome AS unidade_nome FROM centro_custo c
                    LEFT JOIN unidade u ON u.id=c.unidade_id WHERE c.codigo=?""", (cod,), one=True)

    def get_nf(nid):
        n = q(SQL_NF + " WHERE n.id=?", (nid,), one=True)
        if not n:
            abort(404)
        return n

    def duplicadas(numero, fornecedor, nid=None):
        return q("""SELECT id, data_emissao, valor FROM nota_fiscal WHERE LOWER(TRIM(numero))=LOWER(TRIM(?))
                    AND LOWER(TRIM(fornecedor))=LOWER(TRIM(?)) AND id<>?""", (numero, fornecedor, nid or 0))

    def montar_rateio(f, valor):
        """Lê as linhas de centro de custo do formulário. Devolve (linhas, erros, modo, regra_id)."""
        erros, modo = [], f.get("modo_rateio") or "igual"
        if modo not in MODOS:
            modo = "igual"
        if modo == "regra":
            c = q("SELECT * FROM contrato WHERE id=?", (int(f.get("regra_contrato_id") or 0),), one=True)
            if not c:
                return [], ["Escolha o serviço cuja regra de rateio será usada."], modo, None
            itens, _ = calcular(c, valor or 0)
            if not itens:
                return [], ["O serviço escolhido não tem centros de custo na regra de rateio."], modo, c["id"]
            return [dict(centro_id=i["centro_id"], cc_codigo=i["cc_codigo"], cc_nome=i["cc_nome"],
                         unidade=i["unidade"], percentual=i["percentual"], valor=i["valor"]) for i in itens], [], modo, c["id"]
        pares = [(c.strip(), v) for c, v in zip(f.getlist("cc"), f.getlist("cc_val")) if c.strip()]
        ccs, vistos = [], set()
        for txt, v in pares:
            cc = cc_por_texto(txt)
            if not cc:
                erros.append(f"Centro de custo “{txt}” não encontrado. Escolha um da lista.")
                continue
            if cc["id"] in vistos:
                erros.append(f"O centro de custo {cc['codigo']} foi informado mais de uma vez.")
                continue
            vistos.add(cc["id"])
            ccs.append((cc, v))
        if erros or not ccs:
            return [], erros, modo, None
        if len(ccs) == 1:
            modo, bases = "unico", [1]
        elif modo == "igual":
            bases = [1] * len(ccs)
        elif modo == "percentual":
            bases = [h.parse_num(v) for _, v in ccs]
            if any(b is None or b <= 0 for b in bases):
                return [], ["Informe o percentual (maior que zero) de cada centro de custo."], modo, None
            if abs(sum(bases) - 100) > 0.0001:
                return [], [f"A soma dos percentuais é {h.fmt_num(sum(bases), 4)}% — precisa dar exatamente 100%."], modo, None
        else:  # valor
            bases = [h.parse_num(v) for _, v in ccs]
            if any(b is None or b <= 0 for b in bases):
                return [], ["Informe o valor (maior que zero) de cada centro de custo."], modo, None
            if round(sum(bases) * 100) != round((valor or 0) * 100):
                return [], [f"A soma dos valores dos centros de custo (R$ {h.fmt_num(sum(bases))}) é diferente "
                            f"do valor da nota (R$ {h.fmt_num(valor or 0)})."], modo, None
        valores = [round(b, 2) for b in bases] if modo == "valor" else distribuir(bases, valor or 0)
        soma_b = sum(bases)
        linhas = [dict(centro_id=cc["id"], cc_codigo=cc["codigo"], cc_nome=cc["nome"], unidade=cc["unidade_nome"] or "",
                       percentual=(valores[i] / valor * 100 if modo == "valor" and valor else bases[i] / soma_b * 100),
                       valor=valores[i]) for i, (cc, _) in enumerate(ccs)]
        return linhas, [], modo, None

    def ler_form(f):
        erros = []
        d = dict(
            data_emissao=data_ok(f.get("data_emissao")), numero=(f.get("numero") or "").strip(),
            fornecedor=re.sub(r"\s+", " ", (f.get("fornecedor") or "").strip()),
            categoria_id=int(f.get("categoria_id") or 0) or None, descricao=(f.get("descricao") or "").strip(),
            valor=h.parse_num(f.get("valor")), vencimento=data_ok(f.get("vencimento")),
            tipo_doc="oc" if f.get("tipo_doc") == "oc" else "contrato", oc_numero=(f.get("oc_numero") or "").strip(),
            data_protocolo=data_ok(f.get("data_protocolo")) or date.today().isoformat(),
            obs=(f.get("obs") or "").strip(), rateio_id=int(f.get("rateio_id") or 0) or None,
        )
        ch = leitor_nf.so_digitos(f.get("chave_acesso"))
        d["chave_acesso"] = ch if len(ch) in (44, 50) else None
        if not d["data_emissao"]:
            erros.append("Informe a data de emissão.")
        if not d["numero"]:
            erros.append("Informe o número da nota fiscal.")
        if not d["fornecedor"]:
            erros.append("Informe o fornecedor.")
        if not d["categoria_id"] or not scalar("SELECT 1 FROM nf_categoria WHERE id=?", (d["categoria_id"],)):
            erros.append("Escolha a categoria.")
        if d["valor"] is None or d["valor"] <= 0:
            erros.append("Informe o valor da nota (maior que zero).")
        else:
            d["valor"] = round(d["valor"], 2)
        if (f.get("vencimento") or "").strip() and not d["vencimento"]:
            erros.append("Data de vencimento inválida.")
        if d["tipo_doc"] == "oc" and not d["oc_numero"]:
            erros.append("Informe o número da O.C.")
        if d["tipo_doc"] == "contrato":
            d["oc_numero"] = ""
        if d["rateio_id"] and not scalar("SELECT 1 FROM rateio WHERE id=?", (d["rateio_id"],)):
            d["rateio_id"] = None
        d["empresa_id"] = scalar("SELECT id FROM empresa WHERE LOWER(nome)=LOWER(?)", (d["fornecedor"],))
        d["obra_id"] = d["recurso_id"] = None
        if f.get("e_obra"):
            d["obra_id"] = int(f.get("obra_id") or 0) or None
            d["recurso_id"] = int(f.get("recurso_id") or 0) or None
            if not d["obra_id"] or not scalar("SELECT 1 FROM obra WHERE id=?", (d["obra_id"],)):
                erros.append("Nota de obra: escolha a obra.")
            if not d["recurso_id"] or not scalar("SELECT 1 FROM recurso WHERE id=?", (d["recurso_id"],)):
                erros.append("Nota de obra: escolha o recurso (de onde vem o dinheiro).")
        return d, erros

    def linhas_do_form(f):
        return list(zip(f.getlist("cc"), f.getlist("cc_val")))

    def render_form(n, form, linhas, dups=()):
        import parametros
        return render_template("notas/form.html", n=n, form=form, linhas=linhas, dups=dups, categorias=categorias(),
                               tabela_padrao=parametros.dados_para_nota(), unidades_tp=q("SELECT id, nome FROM unidade ORDER BY id"),
                               ccs=ccs_lista(), fornecedores=fornecedores(), servicos=servicos_regra(), MODOS=MODOS,
                               METODOS=METODOS, emp_contrato={r["nome"].lower(): r["contrato"] for r in
                                                              q("SELECT nome, contrato FROM empresa WHERE ativo=1")},
                               comp_anterior=cfg("calendario_competencia", "mesma") == "anterior",
                               obras=h.obras_lista(True) if not n or not n["obra_id"] else
                               [o for o in h.obras_lista() if o["ativo"] or o["id"] == n["obra_id"]],
                               unidades_obra=q("SELECT id, nome FROM unidade ORDER BY id"),
                               recursos=h.recursos_lista(True) if not n or not n["recurso_id"] else
                               [r for r in h.recursos_lista() if r["ativo"] or r["id"] == n["recurso_id"]])

    # ---------------- lista ----------------
    def filtro_lista(a):
        where, args = ["1=1"], []
        if re.fullmatch(r"\d{4}-\d{2}", a.get("mes", "")):
            where.append("substr(n.data_emissao,1,7)=?")
            args.append(a["mes"])
        if a.get("fornecedor"):
            where.append("n.fornecedor LIKE ?")
            args.append(f"%{a['fornecedor'].strip()}%")
        if a.get("categoria"):
            where.append("n.categoria_id=?")
            args.append(a["categoria"])
        if a.get("cc"):
            where.append("n.id IN (SELECT nf_id FROM nf_rateio WHERE cc_codigo=?)")
            args.append(a["cc"].split(" - ")[0].strip())
        if data_ok(a.get("protocolo")):
            where.append("n.data_protocolo=?")
            args.append(data_ok(a["protocolo"]))
        if a.get("situacao") == "pendente":
            where.append("n.situacao='pendente'")
        elif a.get("situacao") == "sem_protocolo":
            where.append("n.protocolo_id IS NULL")
        elif a.get("situacao") == "protocolada":
            where.append("n.protocolo_id IS NOT NULL")
        if a.get("obra"):
            if a["obra"] == "todas":
                where.append("n.obra_id IS NOT NULL")
            else:
                where.append("n.obra_id=?")
                args.append(a["obra"])
        if a.get("recurso"):
            where.append("n.recurso_id=?")
            args.append(a["recurso"])
        if a.get("busca"):
            where.append("(n.numero LIKE ? OR n.descricao LIKE ? OR n.oc_numero LIKE ? OR n.obs LIKE ?)")
            args += [f"%{a['busca'].strip()}%"] * 4
        return " AND ".join(where), args

    @app.route("/notas")
    @lr()
    def notas():
        a = request.args
        w, args = filtro_lista(a)
        ordem = " ORDER BY n.data_emissao DESC, n.id DESC"
        exp = a.get("exportar")
        if exp in ("xlsx", "csv"):
            rows = q(SQL_NF + f" WHERE {w}" + ordem, args)
            cab = ["Data de emissão", "Nota Fiscal", "Fornecedor", "Categoria", "Descrição", "Valor (R$)", "Vencimento",
                   "Contrato/O.C", "Centro(s) de custo", "Data do protocolo", "Protocolo", "Situação", "Observação",
                   "Obra", "Recurso"]
            dados = [[h.fmt_date(r["data_emissao"]), r["numero"], r["fornecedor"], r["categoria"], r["descricao"],
                      r["valor"], h.fmt_date(r["vencimento"]), doc_txt(r), r["ccs"] or "", h.fmt_date(r["data_protocolo"]),
                      r["protocolo_codigo"] or "", "Pendente de revisão" if r["situacao"] == "pendente" else "OK",
                      r["obs"] or "", r["obra_nome"] or "", r["recurso_nome"] or ""] for r in rows]
            if exp == "xlsx":
                return h.xlsx("notas_fiscais.xlsx", "Notas fiscais", cab, dados, moeda=[5])
            bio = io.StringIO()
            w_ = csv.writer(bio, delimiter=";")
            w_.writerow(cab)
            for ln in dados:
                ln[5] = h.fmt_num(ln[5]).replace(".", "")
                w_.writerow(ln)
            out = io.BytesIO(("﻿" + bio.getvalue()).encode("utf-8"))
            return send_file(out, as_attachment=True, download_name="notas_fiscais.csv", mimetype="text/csv")
        if exp == "xlsx_cc":
            rows = q(f"""SELECT n.*, cat.nome AS categoria, r.cc_codigo, r.cc_nome, r.unidade, r.percentual, r.valor AS v_cc
                         FROM nota_fiscal n LEFT JOIN nf_categoria cat ON cat.id=n.categoria_id
                         LEFT JOIN nf_rateio r ON r.nf_id=n.id WHERE {w} ORDER BY n.data_emissao DESC, n.id DESC, r.ordem""",
                     args)
            return h.xlsx("notas_por_centro_de_custo.xlsx", "Notas por CC",
                          ["Data de emissão", "Nota Fiscal", "Fornecedor", "Categoria", "Contrato/O.C", "Código CC",
                           "Centro de custo", "Unidade", "% do rateio", "Valor rateado (R$)", "Valor da nota (R$)"],
                          [[h.fmt_date(r["data_emissao"]), r["numero"], r["fornecedor"], r["categoria"], doc_txt(r),
                            r["cc_codigo"] or "(pendente)", r["cc_nome"] or "", r["unidade"] or "",
                            (r["percentual"] or 0) / 100, r["v_cc"] if r["cc_codigo"] else r["valor"], r["valor"]]
                           for r in rows], moeda=[9, 10], pct=[8])
        pag = max(int(a.get("pag", 1) or 1), 1)
        total = scalar(f"SELECT COUNT(*) FROM nota_fiscal n WHERE {w}", args)
        soma = scalar(f"SELECT COALESCE(SUM(n.valor),0) FROM nota_fiscal n WHERE {w}", args)
        soma_cc = None
        if a.get("cc"):
            soma_cc = scalar(f"""SELECT COALESCE(SUM(r.valor),0) FROM nf_rateio r JOIN nota_fiscal n ON n.id=r.nf_id
                                 WHERE {w} AND r.cc_codigo=?""", args + [a["cc"].split(" - ")[0].strip()])
        rows = q(SQL_NF + f" WHERE {w}" + ordem + " LIMIT 50 OFFSET ?", args + [(pag - 1) * 50])
        pendentes = scalar("SELECT COUNT(*) FROM nota_fiscal WHERE situacao='pendente'")
        return render_template("notas/lista.html", rows=rows, total=total, soma=soma, soma_cc=soma_cc, pag=pag,
                               paginas=max((total + 49) // 50, 1), categorias=categorias(False), ccs=ccs_lista(),
                               fornecedores=fornecedores(), pendentes=pendentes, doc_txt=doc_txt,
                               obras=h.obras_lista(), recursos=h.recursos_lista())

    # ---------------- formulário ----------------
    @app.route("/notas/nova", methods=["GET", "POST"])
    @app.route("/notas/<int:nid>/editar", methods=["GET", "POST"])
    @lr("gerar")
    def nota_form(nid=None):
        n = get_nf(nid) if nid else None
        if request.method == "POST":
            f = request.form
            d, erros = ler_form(f)
            e_rat, rc = bool(f.get("e_rateio")), None
            if e_rat:
                linhas, modo, regra_id = [], "regra", None
                if not erros:
                    rc, erros_r = montar_rateio_cadastrado(f, d["valor"])
                    erros += erros_r
                if rc:
                    linhas, regra_id = rc["linhas"], rc["regra_id"]
                    d["fornecedor"], d["empresa_id"] = rc["empresa"]["nome"], rc["empresa"]["id"]
                comp = (f.get("competencia") or "").strip()
                if not re.fullmatch(r"\d{4}-\d{2}", comp):
                    comp = h.competencia_ref(d["data_emissao"][:7]) if d["data_emissao"] else None
                d["competencia"] = comp
                rid_atual = d["rateio_id"] or (n["rateio_id"] if n else None)
                if rc and d["numero"]:
                    velho = q("""SELECT r.id, r.numero FROM rateio r WHERE r.empresa_id=? AND LOWER(TRIM(r.nf_numero))=LOWER(TRIM(?))
                                 AND r.status='emitido' AND r.id<>? AND NOT EXISTS
                                 (SELECT 1 FROM nota_fiscal x WHERE x.rateio_id=r.id)""",
                              (rc["empresa"]["id"], d["numero"], rid_atual or 0), one=True)
                    if velho:
                        erros.append(f"A NF {d['numero']} desta empresa já tem o rateio {velho['numero']} emitido. "
                                     "Abra esse rateio (Rateios emitidos) e use “Enviar para o controle de NFs”, "
                                     "para não gerar dois rateios da mesma nota.")
            else:
                linhas, erros_r, modo, regra_id = montar_rateio(f, d["valor"]) if not erros else ([], [], None, None)
                erros += erros_r
                d["competencia"] = None
            dups = duplicadas(d["numero"], d["fornecedor"], nid) if d["numero"] and d["fornecedor"] else []
            if d["rateio_id"]:
                outra = scalar("SELECT id FROM nota_fiscal WHERE rateio_id=? AND id<>?", (d["rateio_id"], nid or 0))
                if outra:
                    erros.append("Este rateio já foi enviado para o controle de notas (veja a nota já lançada).")
            if erros or (dups and not f.get("confirma_dup")):
                for e in erros:
                    flash(e, "erro")
                if dups and not erros:
                    flash("Já existe nota com este número para este fornecedor. Confira abaixo e marque "
                          "“salvar mesmo assim” se for outra nota.", "aviso")
                form = dict(f.items())
                form["rat"] = list(zip(f.getlist("rat_servico"), f.getlist("rat_valor")))
                form["anexos_pend"] = [(t, session.get("nf_pend", {}).get(t, {}).get("nome", "arquivo"))
                                       for t in f.getlist("anexo_token") if t in session.get("nf_pend", {})]
                return render_form(n, form, linhas_do_form(f), dups)
            d.update(situacao="ok" if linhas or d["obra_id"] else "pendente", modo_rateio=modo if linhas else None,
                     regra_contrato_id=regra_id)
            con = get_db()
            agora, quem = now(), h.uname()
            msg_rat, aud_rat = None, None
            d["rateio_auto"] = n["rateio_auto"] if n else 0
            if e_rat:
                atual = q("SELECT id, numero, status FROM rateio WHERE id=?", (rid_atual,), one=True) if rid_atual else None
                obs_r = f"Lançado pelo controle de notas fiscais." + (f" {d['obs']}" if d["obs"] else "")
                if atual and atual["status"] == "emitido":
                    rid_r, num_r = h.gravar_rateio(rc["empresa"], rc["rat"], d["numero"], d["data_emissao"],
                                                   d["competencia"], obs_r, rid=atual["id"], commit=False)
                    msg_rat, aud_rat = f"Rateio {num_r} atualizado.", ("atualizou rateio pela nota fiscal", rid_r, num_r)
                else:
                    rid_r, num_r = h.gravar_rateio(rc["empresa"], rc["rat"], d["numero"], d["data_emissao"],
                                                   d["competencia"], obs_r, commit=False)
                    d["rateio_auto"] = 1
                    msg_rat, aud_rat = f"Rateio {num_r} gerado.", ("emitiu rateio pela nota fiscal", rid_r, num_r)
                d["rateio_id"] = rid_r
            elif n and n["rateio_auto"] and n["rateio_id"]:
                # a nota deixou de ser de rateio: o rateio que ela mesma gerou é cancelado (fica no histórico)
                r_ = q("SELECT numero, status FROM rateio WHERE id=?", (n["rateio_id"],), one=True)
                if r_ and r_["status"] == "emitido":
                    con.execute("""UPDATE rateio SET status='cancelado', cancelado_por=?, cancelado_em=?,
                                   motivo_cancelamento=? WHERE id=?""",
                                (quem, agora, f"NF {d['numero']} editada e deixou de ser nota de rateio", n["rateio_id"]))
                    msg_rat, aud_rat = f"O rateio {r_['numero']} foi cancelado (a nota não é mais de rateio).", \
                        ("cancelou rateio pela nota fiscal", n["rateio_id"], r_["numero"])
                d["rateio_id"], d["rateio_auto"] = None, 0
            campos = list(d.keys())
            if n:
                con.execute(f"UPDATE nota_fiscal SET {', '.join(k + '=?' for k in campos)}, atualizado_por=?, "
                            "atualizado_em=? WHERE id=?", [d[k] for k in campos] + [quem, agora, nid])
                con.execute("DELETE FROM nf_rateio WHERE nf_id=?", (nid,))
            else:
                nid = con.execute(f"INSERT INTO nota_fiscal({', '.join(campos)}, criado_por, criado_em) "
                                  f"VALUES ({', '.join('?' * len(campos))}, ?, ?)",
                                  [d[k] for k in campos] + [quem, agora]).lastrowid
            for i, ln in enumerate(linhas):
                con.execute("""INSERT INTO nf_rateio(nf_id, ordem, centro_id, cc_codigo, cc_nome, unidade, percentual, valor)
                               VALUES (?,?,?,?,?,?,?,?)""", (nid, i, ln["centro_id"], ln["cc_codigo"], ln["cc_nome"],
                                                             ln["unidade"], ln["percentual"], ln["valor"]))
            con.commit()
            n_anx = guardar_pendentes(nid, f.getlist("anexo_token"))
            det = f"NF {d['numero']} · {d['fornecedor']} · R$ {h.fmt_num(d['valor'])} · {len(linhas)} CC" + \
                (f" · {n_anx} arquivo(s) anexado(s)" if n_anx else "")
            audit(quem, "editou nota fiscal" if n else "lançou nota fiscal", "nota_fiscal", nid, det)
            if aud_rat:
                audit(quem, aud_rat[0], "rateio", aud_rat[1], f"{aud_rat[2]} · NF {d['numero']} · {d['fornecedor']} · "
                      f"R$ {h.fmt_num(d['valor'])} · " + "; ".join(h.nome_servico(c) for c, _, _ in rc["rat"]) if rc
                      else f"{aud_rat[2]} · NF {d['numero']}")
            if msg_rat:
                flash(msg_rat + (" Use o botão “🖨 Imprimir rateio” abaixo." if e_rat else ""), "ok")
            if not linhas and not d["obra_id"]:
                flash("Nota salva SEM centro de custo — ficou como “pendente de revisão”.", "aviso")
            elif n and n["protocolo_id"]:
                flash(f"Nota atualizada. O protocolo {n['protocolo_codigo']} já impresso continua com os dados originais.",
                      "aviso")
            else:
                flash("Nota fiscal salva.", "ok")
            if f.get("continuar"):
                return redirect(url_for("nota_form", data_protocolo=d["data_protocolo"]))
            if e_rat:
                return redirect(url_for("nota_ver", nid=nid))
            return redirect(url_for("nota_ver", nid=nid))

        # GET
        if n:
            form = dict(n)
            form["valor"] = h.fmt_num(n["valor"])
            rat = q("SELECT * FROM nf_rateio WHERE nf_id=? ORDER BY ordem", (nid,))
            modo = n["modo_rateio"] or "igual"
            form["modo_rateio"] = "igual" if modo == "unico" else modo
            linhas = [(f"{r['cc_codigo']} - {r['cc_nome']}",
                       h.fmt_edit(r["percentual"], 6) if modo == "percentual" else
                       h.fmt_num(r["valor"]) if modo == "valor" else "") for r in rat] if modo != "regra" else []
            if modo == "regra":
                form.update(e_rateio="1", modo_rateio="igual")
                sv = q("SELECT contrato_id, valor FROM rateio_servico WHERE rateio_id=? ORDER BY ordem",
                       (n["rateio_id"],)) if n["rateio_id"] else []
                form["rat"] = [(str(x["contrato_id"]), h.fmt_num(x["valor"])) for x in sv] or \
                    [(str(n["regra_contrato_id"] or ""), h.fmt_num(n["valor"]))]
                if not form.get("competencia") and n["rateio_id"]:
                    form["competencia"] = scalar("SELECT competencia FROM rateio WHERE id=?", (n["rateio_id"],))
            return render_form(n, form, linhas)
        form = dict(data_protocolo=data_ok(request.args.get("data_protocolo")) or date.today().isoformat(),
                    tipo_doc="contrato", modo_rateio="igual")
        if request.args.get("obra"):
            form.update(e_obra="1", categoria_id=scalar("SELECT id FROM nf_categoria WHERE nome='Obras'"))
            if request.args["obra"].isdigit() and scalar("SELECT 1 FROM obra WHERE id=? AND ativo=1",
                                                         (int(request.args["obra"]),)):
                form["obra_id"] = int(request.args["obra"])
        linhas = []
        # vindo de Empresas / Rateios por empresa / Calendário: já abre na aba “Rateio”
        sid, eid = request.args.get("servico", type=int), request.args.get("empresa", type=int)
        if sid or eid:
            if sid:
                c = h.contrato_por_id(sid)
                eid = c["empresa_id"] if c else eid
            e = q("SELECT id, nome FROM empresa WHERE id=?", (eid,), one=True) if eid else None
            if e:
                servs_e = [s for s in servicos_regra() if s["empresa_id"] == e["id"]]
                escolhido = [str(sid)] if sid and any(s["id"] == sid for s in servs_e) else \
                    ([str(servs_e[0]["id"])] if len(servs_e) == 1 else [])
                form.update(fornecedor=e["nome"], e_rateio="1" if servs_e else "",
                            rat=[(x, "") for x in escolhido], empresa_busca="" if escolhido else e["nome"],
                            categoria_id=scalar("SELECT id FROM nf_categoria WHERE nome='Contratos'"))
        rid = request.args.get("rateio", type=int)
        if rid:
            r = q("SELECT * FROM rateio WHERE id=?", (rid,), one=True)
            if not r:
                abort(404)
            ja = scalar("SELECT id FROM nota_fiscal WHERE rateio_id=?", (rid,))
            if ja:
                flash("Este rateio já está no controle de notas.", "aviso")
                return redirect(url_for("nota_ver", nid=ja))
            servs = q("SELECT servico FROM rateio_servico WHERE rateio_id=? ORDER BY ordem", (rid,))
            form.update(data_emissao=r["nf_data"] or (r["criado_em"] or "")[:10], numero=r["nf_numero"],
                        fornecedor=r["empresa"] or r["fornecedor"], valor=h.fmt_num(r["valor_total"]),
                        descricao=" + ".join(s["servico"] for s in servs if s["servico"]),
                        categoria_id=scalar("SELECT id FROM nf_categoria WHERE nome='Contratos'"),
                        obs=f"Rateio nº {r['numero']}", rateio_id=rid, modo_rateio="valor")
            cons = q("""SELECT cc_codigo, cc_nome, SUM(valor) AS v FROM rateio_item WHERE rateio_id=?
                        GROUP BY cc_codigo ORDER BY v DESC""", (rid,))
            linhas = [(f"{c['cc_codigo']} - {c['cc_nome']}", h.fmt_num(c["v"])) for c in cons]
        return render_form(None, form, linhas)

    @app.route("/api/notas/duplicada")
    @lr("gerar")
    def api_nf_duplicada():
        a = request.args
        rows = duplicadas(a.get("numero", ""), a.get("fornecedor", ""), a.get("id", type=int))
        return jsonify(dups=[dict(id=r["id"], data=h.fmt_date(r["data_emissao"]), valor=h.fmt_num(r["valor"]),
                                  url=url_for("nota_ver", nid=r["id"])) for r in rows])

    @app.route("/api/empresas/rapida", methods=["POST"])
    @lr("cadastros")
    def api_empresa_rapida():
        """Cadastro rápido de empresa direto da tela de lançamento de nota."""
        f = request.form
        nome = re.sub(r"\s+", " ", (f.get("nome") or "").strip())
        cnpj = (f.get("cnpj") or "").strip()
        if not nome:
            return jsonify(erro="Informe o nome da empresa."), 400
        existente = q("SELECT id, nome FROM empresa WHERE LOWER(nome)=LOWER(?)", (nome,), one=True)
        if existente:
            return jsonify(erro=f"A empresa “{existente['nome']}” já está cadastrada — é só escolher na lista."), 400
        if cnpj and not h.cnpj_valido(cnpj):
            return jsonify(erro="CNPJ inválido. Confira os números."), 400
        if cnpj:
            outra = q("SELECT nome FROM empresa WHERE REPLACE(REPLACE(REPLACE(cnpj,'.',''),'/',''),'-','')=?",
                      (re.sub(r"\D", "", cnpj),), one=True)
            if outra:
                return jsonify(erro=f"Este CNPJ já pertence à empresa “{outra['nome']}”."), 400
        agora = now()
        eid = ex("""INSERT INTO empresa(nome, razao_social, cnpj, contato, telefone, email, contrato, ativo, criado_em,
                    atualizado_em) VALUES (?,?,?,?,?,?,?,1,?,?)""",
                 (nome, (f.get("razao_social") or "").strip() or None, h.fmt_cnpj(cnpj) or None,
                  (f.get("contato") or "").strip() or None, (f.get("telefone") or "").strip() or None,
                  (f.get("email") or "").strip() or None, 0 if f.get("contrato") == "0" else 1, agora, agora))
        audit(h.uname(), "criou empresa", "empresa", eid, f"{nome} (pelo lançamento de nota fiscal)")
        return jsonify(ok=True, id=eid, nome=nome, contrato=0 if f.get("contrato") == "0" else 1)

    # ---------------- arquivo da nota (XML / PDF): leitura automática e anexos ----------------
    ANEXOS = os.path.join(os.path.dirname(os.path.abspath(dbm.DB_PATH)), "anexos")
    PEND = os.path.join(ANEXOS, "pendentes")
    MIME = {"pdf": "application/pdf", "xml": "application/xml", "png": "image/png", "jpg": "image/jpeg"}

    def tipo_anexo(dados, nome):
        t = leitor_nf.tipo_arquivo(dados, nome)
        if t:
            return t
        if dados[:4] == b"\x89PNG":
            return "png"
        if dados[:3] == b"\xff\xd8\xff":
            return "jpg"
        return None

    def nome_seguro(nome):
        return re.sub(r"[^\w.\- ()]", "_", os.path.basename(nome or "arquivo"))[:120] or "arquivo"

    def apaga_arquivo(arq):
        try:
            os.remove(os.path.join(ANEXOS, arq))
        except (FileNotFoundError, IsADirectoryError):
            pass

    def limpa_pendentes():
        """Arquivos lidos mas cuja nota nunca foi salva: apagados depois de 1 dia."""
        if not os.path.isdir(PEND):
            return
        limite = time.time() - 86400
        for x in os.listdir(PEND):
            c = os.path.join(PEND, x)
            if os.path.isfile(c) and os.path.getmtime(c) < limite:
                os.remove(c)

    def guardar_pendentes(nid, tokens):
        """Move os arquivos lidos nesta sessão para os anexos da nota."""
        pend, n = dict(session.get("nf_pend", {})), 0
        for t in dict.fromkeys(tokens):
            info = pend.pop(t, None)
            if not info or not re.fullmatch(r"[0-9a-f]{24}", t):
                continue
            orig = os.path.join(PEND, f"{t}.{info['tipo']}")
            if not os.path.exists(orig):
                continue
            arq = f"nf{nid}_{t}.{info['tipo']}"
            os.replace(orig, os.path.join(ANEXOS, arq))
            ex("""INSERT INTO nota_anexo(nota_id, nome_original, arquivo, tamanho, enviado_por, enviado_em)
                  VALUES (?,?,?,?,?,?)""", (nid, info["nome"], arq, os.path.getsize(os.path.join(ANEXOS, arq)),
                                           h.uname(), now()))
            n += 1
        session["nf_pend"] = pend
        return n

    def empresa_por_cnpj(cnpj, *nomes):
        if cnpj:
            e = q("""SELECT id, nome, contrato FROM empresa WHERE ativo=1 AND
                     REPLACE(REPLACE(REPLACE(COALESCE(cnpj,''),'.',''),'/',''),'-','')=?""", (cnpj,), one=True)
            if e:
                return e, "cnpj"
        for nm in nomes:
            if nm:
                e = q("""SELECT id, nome, contrato FROM empresa WHERE ativo=1 AND
                         (LOWER(nome)=LOWER(?) OR LOWER(COALESCE(razao_social,''))=LOWER(?))""", (nm, nm), one=True)
                if e:
                    return e, "nome"
        return None, None

    @app.route("/api/notas/ler-arquivo", methods=["POST"])
    @lr("gerar")
    def api_nf_ler():
        fs = request.files.get("arquivo")
        if not fs or not fs.filename:
            return jsonify(erro="Escolha o arquivo da nota (XML ou PDF)."), 400
        dados = fs.read(10 * 1024 * 1024 + 1)
        if len(dados) > 10 * 1024 * 1024:
            return jsonify(erro="Arquivo grande demais (máximo 10 MB)."), 400
        tipo = tipo_anexo(dados, fs.filename)
        if tipo not in ("xml", "pdf"):
            return jsonify(erro="Envie o XML ou o PDF da nota fiscal (fotos ainda não são lidas)."), 400
        try:
            r = leitor_nf.ler_arquivo(dados, fs.filename)
        except leitor_nf.ErroLeitura as e:
            return jsonify(erro=str(e)), 422
        except Exception:
            app.logger.exception("falha lendo nota %s", fs.filename)
            return jsonify(erro="Não consegui ler este arquivo. Preencha a nota à mão e anexe o arquivo depois."), 422
        # guarda o arquivo para anexar quando a nota for salva
        limpa_pendentes()
        os.makedirs(PEND, mode=0o700, exist_ok=True)
        token = secrets.token_hex(12)
        with open(os.path.join(PEND, f"{token}.{tipo}"), "wb") as fh:
            fh.write(dados)
        pend = dict(session.get("nf_pend", {}))
        pend[token] = dict(nome=nome_seguro(fs.filename), tipo=tipo)
        session["nf_pend"] = dict(list(pend.items())[-20:])

        emp, por = empresa_por_cnpj(r.get("cnpj"), r.get("nome_fantasia"), r.get("razao_social"))
        fornecedor = emp["nome"] if emp else (r.get("nome_fantasia") or r.get("razao_social") or "")
        nid_atual = request.form.get("id", type=int) or 0
        dups = []
        if r.get("chave"):
            dups = q("SELECT id, numero, data_emissao, valor, fornecedor FROM nota_fiscal WHERE chave_acesso=? AND id<>?",
                     (r["chave"], nid_atual))
        if not dups and r.get("numero") and fornecedor:
            dups = duplicadas(r["numero"], fornecedor, nid_atual or None)
        servs = [s for s in servicos_regra() if emp and s["empresa_id"] == emp["id"]]
        avisos = []
        if r.get("cancelada"):
            avisos.append("⚠ O arquivo indica que esta nota foi CANCELADA.")
        if r["origem"] == "pdf":
            avisos.append("Lido do PDF: confira número, data e valor antes de salvar.")
        if not r.get("valor"):
            avisos.append("Não achei o valor total — preencha à mão.")
        elif r.get("valor_liquido") and abs(r["valor_liquido"] - r["valor"]) >= 0.01:
            avisos.append(f"Preenchi o valor do serviço (R$ {h.fmt_num(r['valor'])}). O valor líquido, depois das "
                          f"retenções, é R$ {h.fmt_num(r['valor_liquido'])} — troque se o controle usar o líquido.")
        if r.get("cnpj") and not emp:
            avisos.append("Fornecedor ainda não cadastrado no sistema.")
        audit(h.uname(), "leu arquivo de nota fiscal", "nota_fiscal", nid_atual or None,
              f"{nome_seguro(fs.filename)} ({r['formato'].upper()}) · NF {r.get('numero') or '?'} · {fornecedor or '?'}")
        return jsonify(
            ok=True, token=token, arquivo=nome_seguro(fs.filename), origem=r["origem"], tipo=r.get("tipo"),
            numero=r.get("numero") or "", serie=r.get("serie") or "", data_emissao=r.get("data_emissao") or "",
            valor=h.fmt_num(r["valor"]) if r.get("valor") else "", vencimento=r.get("vencimento") or "",
            vencimentos=[h.fmt_date(v) for v in r.get("vencimentos", [])], descricao=r.get("descricao") or "",
            chave=r.get("chave") or "", cnpj=h.fmt_cnpj(r["cnpj"]) if r.get("cnpj") and len(r["cnpj"]) == 14 else "",
            razao_social=r.get("razao_social") or "", nome_fantasia=r.get("nome_fantasia") or "",
            fornecedor=fornecedor, empresa=dict(id=emp["id"], nome=emp["nome"], contrato=emp["contrato"], por=por,
                                               servicos=[s["rotulo"] for s in servs]) if emp else None,
            dups=[dict(id=x["id"], data=h.fmt_date(x["data_emissao"]), valor=h.fmt_num(x["valor"]),
                       url=url_for("nota_ver", nid=x["id"])) for x in dups],
            conferir=r.get("conferir", []), avisos=avisos, cancelada=bool(r.get("cancelada")))

    @app.route("/notas/<int:nid>/anexos", methods=["POST"])
    @lr("gerar")
    def nota_anexar(nid):
        get_nf(nid)
        n = 0
        for fs in request.files.getlist("arquivo"):
            if not fs or not fs.filename:
                continue
            dados = fs.read(10 * 1024 * 1024 + 1)
            tipo = tipo_anexo(dados, fs.filename)
            if not tipo or len(dados) > 10 * 1024 * 1024:
                flash(f"“{nome_seguro(fs.filename)}”: só PDF, XML, JPG ou PNG de até 10 MB.", "erro")
                continue
            os.makedirs(ANEXOS, mode=0o700, exist_ok=True)
            arq = f"nf{nid}_{secrets.token_hex(12)}.{tipo}"
            with open(os.path.join(ANEXOS, arq), "wb") as fh:
                fh.write(dados)
            ex("""INSERT INTO nota_anexo(nota_id, nome_original, arquivo, tamanho, enviado_por, enviado_em)
                  VALUES (?,?,?,?,?,?)""", (nid, nome_seguro(fs.filename), arq, len(dados), h.uname(), now()))
            n += 1
        if n:
            audit(h.uname(), "anexou arquivo à nota fiscal", "nota_fiscal", nid, f"{n} arquivo(s)")
            flash(f"{n} arquivo(s) anexado(s).", "ok")
        return redirect(url_for("nota_ver", nid=nid) + "#arquivos")

    @app.route("/notas/arquivo/<int:aid>")
    @lr()
    def nota_arquivo(aid):
        a = q("SELECT * FROM nota_anexo WHERE id=?", (aid,), one=True)
        if not a or not os.path.exists(os.path.join(ANEXOS, a["arquivo"])):
            abort(404)
        tipo = a["arquivo"].rsplit(".", 1)[-1]
        resp = send_file(os.path.join(ANEXOS, a["arquivo"]), mimetype=MIME.get(tipo, "application/octet-stream"),
                         as_attachment=(tipo == "xml" or request.args.get("baixar") == "1"),
                         download_name=a["nome_original"] or a["arquivo"])
        resp.headers["Content-Security-Policy"] = "sandbox"
        return resp

    @app.route("/notas/arquivo/<int:aid>/remover", methods=["POST"])
    @lr("gerar")
    def nota_arquivo_remover(aid):
        a = q("SELECT * FROM nota_anexo WHERE id=?", (aid,), one=True)
        if not a:
            abort(404)
        apaga_arquivo(a["arquivo"])
        ex("DELETE FROM nota_anexo WHERE id=?", (aid,))
        audit(h.uname(), "removeu arquivo da nota fiscal", "nota_fiscal", a["nota_id"], a["nome_original"])
        flash("Arquivo removido.", "ok")
        return redirect(url_for("nota_ver", nid=a["nota_id"]) + "#arquivos")

    @app.route("/notas/<int:nid>")
    @lr()
    def nota_ver(nid):
        n = get_nf(nid)
        rat = q("SELECT * FROM nf_rateio WHERE nf_id=? ORDER BY ordem", (nid,))
        regra = q("SELECT criterio, servico FROM contrato WHERE id=?", (n["regra_contrato_id"],), one=True) \
            if n["regra_contrato_id"] else None
        rateio = q("SELECT id, numero, status, competencia, criado_em, criado_por FROM rateio WHERE id=?",
                   (n["rateio_id"],), one=True) if n["rateio_id"] else None
        rat_servs = q("SELECT criterio, servico, metodo, valor FROM rateio_servico WHERE rateio_id=? ORDER BY ordem",
                      (n["rateio_id"],)) if rateio else []
        protos = q("""SELECT p.id, p.codigo, p.data_entrega FROM protocolo_nf x JOIN protocolo p ON p.id=x.protocolo_id
                      WHERE x.nf_id=? ORDER BY p.id""", (nid,))
        return render_template("notas/ver.html", n=n, rat=rat, regra=regra, rateio=rateio, protos=protos,
                               rat_servs=rat_servs, METODOS=METODOS, fmt_comp=h.fmt_comp,
                               MODO_LABEL=MODO_LABEL, doc_txt=doc_txt,
                               arquivos=q("SELECT * FROM nota_anexo WHERE nota_id=? ORDER BY id", (nid,)))

    @app.route("/notas/<int:nid>/excluir", methods=["POST"])
    @lr("cancelar")
    def nota_excluir(nid):
        n = get_nf(nid)
        for a_ in q("SELECT arquivo FROM nota_anexo WHERE nota_id=?", (nid,)):
            apaga_arquivo(a_["arquivo"])
        ex("DELETE FROM nota_anexo WHERE nota_id=?", (nid,))
        ex("DELETE FROM nota_fiscal WHERE id=?", (nid,))
        if n["rateio_auto"] and n["rateio_id"]:
            r_ = q("SELECT numero, status FROM rateio WHERE id=?", (n["rateio_id"],), one=True)
            if r_ and r_["status"] == "emitido":
                ex("""UPDATE rateio SET status='cancelado', cancelado_por=?, cancelado_em=?, motivo_cancelamento=?
                      WHERE id=?""", (h.uname(), now(), f"NF {n['numero']} excluída do controle de notas", n["rateio_id"]))
                audit(h.uname(), "cancelou rateio pela nota fiscal", "rateio", n["rateio_id"],
                      f"{r_['numero']} · NF {n['numero']} excluída")
                flash(f"O rateio {r_['numero']} gerado por esta nota foi cancelado (continua no histórico).", "aviso")
        audit(h.uname(), "excluiu nota fiscal", "nota_fiscal", nid,
              f"NF {n['numero']} · {n['fornecedor']} · R$ {h.fmt_num(n['valor'])} · emissão {h.fmt_date(n['data_emissao'])}")
        flash(f"Nota {n['numero']} ({n['fornecedor']}) excluída.", "ok")
        return redirect(url_for("notas"))

    # ---------------- categorias ----------------
    @app.route("/notas/categorias", methods=["GET", "POST"])
    @lr()
    def nf_categorias():
        if request.method == "POST":
            if not h.can("cadastros"):
                abort(403)
            f = request.form
            cid, nome = int(f.get("id") or 0), re.sub(r"\s+", " ", (f.get("nome") or "").strip())
            if f.get("acao") == "alternar" and cid:
                c = q("SELECT * FROM nf_categoria WHERE id=?", (cid,), one=True) or abort(404)
                ex("UPDATE nf_categoria SET ativo=? WHERE id=?", (0 if c["ativo"] else 1, cid))
                audit(h.uname(), ("desativou" if c["ativo"] else "reativou") + " categoria de NF", "nf_categoria", cid,
                      c["nome"])
            elif not nome:
                flash("Informe o nome da categoria.", "erro")
            elif scalar("SELECT 1 FROM nf_categoria WHERE LOWER(nome)=LOWER(?) AND id<>?", (nome, cid)):
                flash("Já existe uma categoria com esse nome.", "erro")
            elif cid:
                ant = scalar("SELECT nome FROM nf_categoria WHERE id=?", (cid,))
                ex("UPDATE nf_categoria SET nome=? WHERE id=?", (nome, cid))
                audit(h.uname(), "renomeou categoria de NF", "nf_categoria", cid, f"{ant} → {nome}")
                flash("Categoria atualizada.", "ok")
            else:
                i = ex("INSERT INTO nf_categoria(nome, ativo) VALUES (?,1)", (nome,))
                audit(h.uname(), "criou categoria de NF", "nf_categoria", i, nome)
                flash("Categoria criada.", "ok")
            return redirect(url_for("nf_categorias"))
        rows = q("""SELECT c.*, (SELECT COUNT(*) FROM nota_fiscal WHERE categoria_id=c.id) AS qtd,
                    (SELECT COALESCE(SUM(valor),0) FROM nota_fiscal WHERE categoria_id=c.id) AS total
                    FROM nf_categoria c ORDER BY c.ativo DESC, c.nome""")
        return render_template("notas/categorias.html", rows=rows)

    # ---------------- protocolos ----------------
    def linha_protocolo(n, i):
        rat = q("SELECT cc_codigo, cc_nome, percentual FROM nf_rateio WHERE nf_id=? ORDER BY ordem", (n["id"],))
        if not rat:
            cc = f"Obra: {n['obra_nome']}" if n["obra_nome"] else "(pendente)"
        elif len(rat) == 1:
            cc = f"{rat[0]['cc_codigo']} - {rat[0]['cc_nome']}"
        elif len(rat) <= 3:
            cc = " / ".join(f"{r['cc_codigo']} - {r['cc_nome']} ({h.fmt_num(r['percentual'], 2)}%)" for r in rat)
        else:
            maiores = sorted(rat, key=lambda r: -(r["percentual"] or 0))[:2]
            cc = f"Rateio entre {len(rat)} centros de custo — principais: " + \
                ", ".join(f"{r['cc_codigo']} - {r['cc_nome']} ({h.fmt_num(r['percentual'], 2)}%)" for r in maiores)
        return dict(n=i, emissao=h.fmt_date(n["data_emissao"]), numero=n["numero"], fornecedor=n["fornecedor"],
                    categoria=n["categoria"] or "", descricao=n["descricao"] or "", valor=n["valor"],
                    vencimento=h.fmt_date(n["vencimento"]), doc=doc_txt(n), cc=cc,
                    obra=f"{n['obra_nome']} · {n['recurso_nome'] or ''}" if n["obra_nome"] else "")

    def colunas_usuario():
        u = h.current_user()
        try:
            cols = json.loads(cfg(f"protocolo_colunas_u{u['id']}", "") or "null")
        except ValueError:
            cols = None
        return [c for c in (cols or COLUNAS_PADRAO) if c in dict(COLUNAS_PROTOCOLO)]

    @app.route("/protocolos")
    @lr()
    def protocolos():
        rows = q("SELECT * FROM protocolo ORDER BY id DESC LIMIT 300")
        sem = q("""SELECT data_protocolo AS d, COUNT(*) AS qtd, SUM(valor) AS total FROM nota_fiscal
                   WHERE protocolo_id IS NULL AND data_protocolo IS NOT NULL GROUP BY 1 ORDER BY 1 DESC LIMIT 15""")
        return render_template("notas/protocolos.html", rows=rows, sem=sem)

    @app.route("/protocolos/novo", methods=["GET", "POST"])
    @lr("gerar")
    def protocolo_novo():
        dia = data_ok(request.values.get("data")) or date.today().isoformat()
        if request.method == "POST":
            f = request.form
            ids = [int(x) for x in f.getlist("nf") if x.isdigit()]
            cols = [c for c, _ in COLUNAS_PROTOCOLO if c in f.getlist("col")]
            if not ids:
                flash("Marque pelo menos uma nota.", "erro")
            elif not cols:
                flash("Marque pelo menos uma coluna.", "erro")
            else:
                u = h.current_user()
                ex("INSERT OR REPLACE INTO config(chave, valor) VALUES (?,?)",
                   (f"protocolo_colunas_u{u['id']}", json.dumps(cols)))
                nfs = q(SQL_NF + f" WHERE n.id IN ({','.join('?' * len(ids))})"
                        " ORDER BY n.fornecedor COLLATE NOCASE, n.data_emissao, n.numero", ids)
                if not nfs:
                    abort(400, "Notas não encontradas.")
                con = get_db()
                ano = dia[:4]
                seq = int(cfg(f"seq_protocolo_{ano}", "0") or 0) + 1
                while scalar("SELECT 1 FROM protocolo WHERE codigo=?", (f"{ano}-{seq:04d}",)):
                    seq += 1
                codigo = f"{ano}-{seq:04d}"
                total = round(sum(n["valor"] for n in nfs), 2)
                pid = con.execute("""INSERT INTO protocolo(codigo, data_entrega, entregue_por, recebido_por, colunas, qtd,
                                     total, criado_por, criado_em) VALUES (?,?,?,?,?,?,?,?,?)""",
                                  (codigo, dia, (f.get("entregue_por") or "").strip(), (f.get("recebido_por") or "").strip(),
                                   json.dumps(cols), len(nfs), total, h.uname(), now())).lastrowid
                for i, n in enumerate(nfs, 1):
                    con.execute("INSERT INTO protocolo_nf(protocolo_id, nf_id, ordem, dados) VALUES (?,?,?,?)",
                                (pid, n["id"], i, json.dumps(linha_protocolo(n, i), ensure_ascii=False)))
                    con.execute("UPDATE nota_fiscal SET protocolo_id=? WHERE id=?", (pid, n["id"]))
                con.execute("INSERT OR REPLACE INTO config(chave, valor) VALUES (?,?)", (f"seq_protocolo_{ano}", str(seq)))
                con.commit()
                audit(h.uname(), "gerou protocolo de entrega", "protocolo", pid,
                      f"{codigo} · {len(nfs)} nota(s) · R$ {h.fmt_num(total)}")
                flash(f"Protocolo {codigo} gerado.", "ok")
                return redirect(url_for("protocolo_ver", pid=pid))
        nfs = q(SQL_NF + " WHERE n.data_protocolo=? ORDER BY n.fornecedor COLLATE NOCASE, n.data_emissao, n.numero", (dia,))
        marcadas = {int(x) for x in request.form.getlist("nf")} if request.method == "POST" else \
            {n["id"] for n in nfs if not n["protocolo_id"]}
        cols = request.form.getlist("col") if request.method == "POST" else colunas_usuario()
        return render_template("notas/protocolo_novo.html", dia=dia, nfs=nfs, marcadas=marcadas, cols=cols,
                               COLUNAS=COLUNAS_PROTOCOLO, doc_txt=doc_txt)

    def get_protocolo(pid):
        p = q("SELECT * FROM protocolo WHERE id=?", (pid,), one=True)
        if not p:
            abort(404)
        itens = [json.loads(r["dados"]) for r in q("SELECT dados FROM protocolo_nf WHERE protocolo_id=? ORDER BY ordem",
                                                   (pid,))]
        cols = [c for c in json.loads(p["colunas"] or "[]") if c in dict(COLUNAS_PROTOCOLO)] or COLUNAS_PADRAO
        return p, itens, cols

    @app.route("/protocolos/<int:pid>")
    @lr()
    def protocolo_ver(pid):
        p, itens, cols = get_protocolo(pid)
        return render_template("notas/protocolo_ver.html", p=p, itens=itens, cols=cols, NOMES=dict(COLUNAS_PROTOCOLO))

    @app.route("/protocolos/<int:pid>/imprimir")
    @lr()
    def protocolo_imprimir(pid):
        p, itens, cols = get_protocolo(pid)
        return render_template("notas/protocolo_imprimir.html", p=p, itens=itens, cols=cols, NOMES=dict(COLUNAS_PROTOCOLO))

    @app.route("/protocolos/<int:pid>/editar", methods=["GET", "POST"])
    @lr("gerar")
    def protocolo_editar(pid):
        p, itens, cols = get_protocolo(pid)
        linhas = q("SELECT id, nf_id, dados FROM protocolo_nf WHERE protocolo_id=? ORDER BY ordem", (pid,))
        atuais = [r["nf_id"] for r in linhas if r["nf_id"]]
        orfas = [dict(id=r["id"], **json.loads(r["dados"])) for r in linhas if not r["nf_id"]]  # nota já excluída
        if request.method == "POST":
            f = request.form
            ids = list(dict.fromkeys(int(x) for x in f.getlist("nf") if x.isdigit()))
            manter = {int(x) for x in f.getlist("manter") if x.isdigit()}
            cols_n = [c for c, _ in COLUNAS_PROTOCOLO if c in f.getlist("col")]
            dia = data_ok(f.get("data_entrega"))
            nfs = q(SQL_NF + f" WHERE n.id IN ({','.join('?' * len(ids))})"
                    " ORDER BY n.fornecedor COLLATE NOCASE, n.data_emissao, n.numero", ids) if ids else []
            ficam = [o for o in orfas if o["id"] in manter]
            if not dia:
                flash("Informe a data de entrega.", "erro")
            elif not nfs and not ficam:
                flash("O protocolo precisa de pelo menos uma nota. Para apagar tudo, use “Excluir protocolo”.", "erro")
            elif not cols_n:
                flash("Marque pelo menos uma coluna.", "erro")
            else:
                con = get_db()
                novos = {n["id"] for n in nfs}
                saem = [i for i in atuais if i not in novos]
                entram = [i for i in novos if i not in atuais]
                con.execute("DELETE FROM protocolo_nf WHERE protocolo_id=?", (pid,))
                total, i = 0, 0
                for n in nfs:
                    i += 1
                    total += n["valor"]
                    con.execute("INSERT INTO protocolo_nf(protocolo_id, nf_id, ordem, dados) VALUES (?,?,?,?)",
                                (pid, n["id"], i, json.dumps(linha_protocolo(n, i), ensure_ascii=False)))
                    con.execute("UPDATE nota_fiscal SET protocolo_id=?, data_protocolo=? WHERE id=?", (pid, dia, n["id"]))
                for o in ficam:
                    i += 1
                    total += o.get("valor") or 0
                    dados = {k: v for k, v in o.items() if k != "id"}
                    dados["n"] = i
                    con.execute("INSERT INTO protocolo_nf(protocolo_id, nf_id, ordem, dados) VALUES (?,NULL,?,?)",
                                (pid, i, json.dumps(dados, ensure_ascii=False)))
                for nid_ in saem:  # nota retirada: volta para o protocolo anterior dela, se houver, ou fica sem
                    con.execute("""UPDATE nota_fiscal SET protocolo_id=(SELECT MAX(x.protocolo_id) FROM protocolo_nf x
                                   WHERE x.nf_id=nota_fiscal.id AND x.protocolo_id<>?) WHERE id=? AND protocolo_id=?""",
                                (pid, nid_, pid))
                con.execute("""UPDATE protocolo SET data_entrega=?, entregue_por=?, recebido_por=?, colunas=?, qtd=?, total=?
                               WHERE id=?""", (dia, (f.get("entregue_por") or "").strip(),
                                               (f.get("recebido_por") or "").strip(), json.dumps(cols_n), i,
                                               round(total, 2), pid))
                con.commit()
                mud = []
                if entram:
                    mud.append(f"+{len(entram)} nota(s)")
                if saem or len(ficam) < len(orfas):
                    mud.append(f"-{len(saem) + len(orfas) - len(ficam)} nota(s)")
                if dia != p["data_entrega"]:
                    mud.append(f"data {h.fmt_date(p['data_entrega'])} → {h.fmt_date(dia)}")
                audit(h.uname(), "editou protocolo de entrega", "protocolo", pid,
                      f"{p['codigo']} · {i} nota(s) · R$ {h.fmt_num(total)}" + (" · " + ", ".join(mud) if mud else ""))
                flash(f"Protocolo {p['codigo']} atualizado. Reimprima para ter a versão nova.", "ok")
                return redirect(url_for("protocolo_ver", pid=pid))
            marcadas, cols, dia_f = set(ids), (cols_n or cols), f.get("data_entrega") or p["data_entrega"]
        else:
            marcadas, manter, dia_f = set(atuais), {o["id"] for o in orfas}, p["data_entrega"]
        do_prot = q(SQL_NF + f" WHERE n.id IN ({','.join('?' * len(atuais))})"
                    " ORDER BY n.fornecedor COLLATE NOCASE, n.data_emissao, n.numero", atuais) if atuais else []
        outras = q(SQL_NF + " WHERE n.protocolo_id IS NULL" + (f" AND n.id NOT IN ({','.join('?' * len(atuais))})"
                                                               if atuais else "")
                   + " ORDER BY (n.data_protocolo=?) DESC, n.data_protocolo DESC, n.fornecedor COLLATE NOCASE LIMIT 300",
                   atuais + [p["data_entrega"]])
        return render_template("notas/protocolo_editar.html", p=p, do_prot=do_prot, outras=outras, orfas=orfas,
                               marcadas=marcadas, manter=manter, cols=cols, dia=dia_f, COLUNAS=COLUNAS_PROTOCOLO,
                               doc_txt=doc_txt)

    @app.route("/protocolos/<int:pid>/excluir", methods=["POST"])
    @lr("cancelar")
    def protocolo_excluir(pid):
        p, itens, _ = get_protocolo(pid)
        con = get_db()
        con.execute("UPDATE nota_fiscal SET protocolo_id=(SELECT MAX(x.protocolo_id) FROM protocolo_nf x "
                    "WHERE x.nf_id=nota_fiscal.id AND x.protocolo_id<>?) WHERE protocolo_id=?", (pid, pid))
        con.execute("DELETE FROM protocolo WHERE id=?", (pid,))
        con.commit()
        audit(h.uname(), "excluiu protocolo de entrega", "protocolo", pid, f"{p['codigo']} · {len(itens)} nota(s)")
        flash(f"Protocolo {p['codigo']} excluído. As notas voltaram a ficar sem protocolo "
              "(o número não será reaproveitado).", "ok")
        return redirect(url_for("protocolos"))

    # ---------------- indicadores ----------------
    def indicadores_dados(a):
        hoje = date.today()
        ano = a.get("ano") if re.fullmatch(r"\d{4}", a.get("ano", "")) else str(hoje.year)
        mes = int(a.get("mes")) if (a.get("mes") or "").isdigit() and 1 <= int(a.get("mes")) <= 12 else None
        cc = (a.get("cc") or "").split(" - ")[0].strip()
        # "fato": uma linha por nota (valor cheio) ou, com filtro de CC, o valor rateado para aquele CC
        if cc:
            fato = """SELECT n.id, n.data_emissao, n.fornecedor, n.categoria_id, n.tipo_doc, n.vencimento, n.protocolo_id,
                             r.valor AS valor FROM nota_fiscal n JOIN nf_rateio r ON r.nf_id=n.id AND r.cc_codigo=?"""
            fargs = [cc]
        else:
            fato = """SELECT n.id, n.data_emissao, n.fornecedor, n.categoria_id, n.tipo_doc, n.vencimento, n.protocolo_id,
                             n.valor FROM nota_fiscal n"""
            fargs = []
        w, args = ["1=1"], []
        if a.get("categoria"):
            w.append("f.categoria_id=?")
            args.append(a["categoria"])
        if a.get("fornecedor"):
            w.append("f.fornecedor LIKE ?")
            args.append(f"%{a['fornecedor'].strip()}%")
        base = f"WITH f AS ({fato}) SELECT {{sel}} FROM f LEFT JOIN nf_categoria c ON c.id=f.categoria_id WHERE " + \
            " AND ".join(w)
        bargs = fargs + args
        per = " AND substr(f.data_emissao,1,7)=?" if mes else " AND substr(f.data_emissao,1,4)=?"
        pargs = [f"{ano}-{mes:02d}"] if mes else [ano]

        def sql(sel, extra="", ex_args=()):
            return q(base.format(sel=sel) + extra, bargs + list(ex_args))

        tot = sql("COALESCE(SUM(f.valor),0) AS v, COUNT(DISTINCT f.id) AS n", per, pargs)[0]
        # por mês: o ano todo + dezembro do ano anterior (para a variação de janeiro)
        meses = {r["m"]: r["v"] for r in sql("substr(f.data_emissao,1,7) AS m, SUM(f.valor) AS v",
                                             " AND substr(f.data_emissao,1,7) BETWEEN ? AND ? GROUP BY 1",
                                             [f"{int(ano) - 1}-12", f"{ano}-12"])}
        por_mes, ant = [], meses.get(f"{int(ano) - 1}-12", 0) or 0
        for m in range(1, 13):
            v = round(meses.get(f"{ano}-{m:02d}", 0) or 0, 2)
            por_mes.append(dict(m=m, nome=MESES_ABREV[m], v=v, var=((v - ant) / ant * 100) if ant else None,
                                futuro=(int(ano) == hoje.year and m > hoje.month) or int(ano) > hoje.year))
            ant = v
        max_mes = max([x["v"] for x in por_mes] + [0])
        var_mes = por_mes[mes - 1]["var"] if mes else None
        cat = sql("COALESCE(c.nome,'(sem categoria)') AS nome, SUM(f.valor) AS v, COUNT(DISTINCT f.id) AS n",
                  per + " GROUP BY 1 ORDER BY 2 DESC", pargs)
        forn = sql("f.fornecedor AS nome, SUM(f.valor) AS v, COUNT(DISTINCT f.id) AS n",
                   per + " GROUP BY f.fornecedor COLLATE NOCASE ORDER BY 2 DESC LIMIT 10", pargs)
        docs = {r["t"]: r for r in sql("f.tipo_doc AS t, SUM(f.valor) AS v, COUNT(DISTINCT f.id) AS n",
                                       per + " GROUP BY 1", pargs)}
        # top CC: sempre pelo valor rateado
        wcc, acc = list(w), list(args)
        wcc = [x.replace("f.", "n.") for x in wcc]
        if cc:
            wcc.append("r.cc_codigo=?")
            acc.append(cc)
        per_n = per.replace("f.", "n.")
        top_cc = q(f"""SELECT r.cc_codigo || ' - ' || r.cc_nome AS nome, r.cc_codigo AS cod, SUM(r.valor) AS v,
                       COUNT(DISTINCT n.id) AS n FROM nf_rateio r JOIN nota_fiscal n ON n.id=r.nf_id
                       WHERE {' AND '.join(wcc)}{per_n} GROUP BY r.cc_codigo ORDER BY 3 DESC LIMIT 10""", acc + pargs)
        sem_cc = None if cc else q(f"""SELECT COALESCE(SUM(n.valor),0) AS v, COUNT(*) AS n FROM nota_fiscal n
                                       WHERE {' AND '.join(wcc)}{per_n}
                                       AND NOT EXISTS (SELECT 1 FROM nf_rateio r WHERE r.nf_id=n.id)""", acc + pargs)[0]
        # vencimentos: independem do período (a partir de hoje)
        h0, h7, h30 = hoje.isoformat(), (hoje + timedelta(days=7)).isoformat(), (hoje + timedelta(days=30)).isoformat()
        venc = sql("f.id, f.vencimento, f.fornecedor, f.valor, f.protocolo_id",
                   " AND f.vencimento IS NOT NULL AND ((f.vencimento BETWEEN ? AND ?) OR "
                   "(f.vencimento < ? AND f.protocolo_id IS NULL)) ORDER BY f.vencimento", [h0, h30, h0])
        ids = [v["id"] for v in venc]
        det = {r["id"]: r for r in q(SQL_NF + f" WHERE n.id IN ({','.join('?' * len(ids))})", ids)} if ids else {}
        lista_venc = []
        for v in venc:
            n = det[v["id"]]
            st = "vencida" if v["vencimento"] < h0 else ("7" if v["vencimento"] <= h7 else "30")
            lista_venc.append(dict(n=n, valor=v["valor"], st=st,
                                   dias=(datetime.strptime(v["vencimento"], "%Y-%m-%d").date() - hoje).days))
        resumo_venc = {k: dict(n=sum(1 for x in lista_venc if x["st"] in ks), v=sum(x["valor"] for x in lista_venc if x["st"] in ks))
                       for k, ks in (("vencida", ("vencida",)), ("7", ("7",)), ("30", ("7", "30")))}
        return dict(ano=ano, mes=mes, cc=cc, total=round(tot["v"] or 0, 2), qtd=tot["n"] or 0,
                    ticket=(tot["v"] or 0) / tot["n"] if tot["n"] else 0, por_mes=por_mes, max_mes=max_mes,
                    var_mes=var_mes, cat=cat, forn=forn, docs=docs, top_cc=top_cc, sem_cc=sem_cc,
                    lista_venc=lista_venc, resumo_venc=resumo_venc,
                    periodo=(f"{h.MESES[mes]}/{ano}" if mes else f"Ano {ano}"))

    @app.route("/notas/indicadores")
    @lr()
    def nf_indicadores():
        d = indicadores_dados(request.args)
        if request.args.get("exportar"):
            return exportar_indicadores(d)
        anos = [r[0] for r in q("SELECT DISTINCT substr(data_emissao,1,4) FROM nota_fiscal ORDER BY 1 DESC")]
        if d["ano"] not in anos:
            anos = sorted(set(anos + [d["ano"], str(date.today().year)]), reverse=True)
        return render_template("notas/indicadores.html", d=d, anos=anos, categorias=categorias(False), ccs=ccs_lista(),
                               fornecedores=fornecedores(), MESES=h.MESES)

    def exportar_indicadores(d):
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
        wb = Workbook()
        moeda = '#,##0.00'

        def aba(titulo, cab, linhas, col_moeda=(), col_pct=(), primeira=False):
            ws = wb.active if primeira else wb.create_sheet()
            ws.title = titulo
            ws.append(cab)
            for j in range(1, len(cab) + 1):
                ws.cell(1, j).font = Font(bold=True, color="FFFFFF")
                ws.cell(1, j).fill = PatternFill("solid", fgColor="1F3A5F")
                ws.column_dimensions[ws.cell(1, j).column_letter].width = 16 if j > 1 else 42
            for ln in linhas:
                ws.append(ln)
            for i in range(2, ws.max_row + 1):
                for j in col_moeda:
                    ws.cell(i, j + 1).number_format = moeda
                for j in col_pct:
                    ws.cell(i, j + 1).number_format = '0.0%'
            ws.freeze_panes = "A2"

        filtros = [f"Período: {d['periodo']}"] + ([f"Centro de custo: {d['cc']} (valores rateados)"] if d["cc"] else [])
        aba("Resumo", ["Indicador", "Valor"],
            [[" · ".join(filtros), ""], ["Custo total (R$)", d["total"]], ["Quantidade de notas", d["qtd"]],
             ["Ticket médio (R$)", round(d["ticket"], 2)],
             ["Contratos (R$)", (d["docs"].get("contrato") or {"v": 0})["v"]],
             ["O.C (R$)", (d["docs"].get("oc") or {"v": 0})["v"]],
             ["Vencidas sem protocolo (R$)", d["resumo_venc"]["vencida"]["v"]],
             ["A vencer em 7 dias (R$)", d["resumo_venc"]["7"]["v"]],
             ["A vencer em 30 dias (R$)", d["resumo_venc"]["30"]["v"]]], col_moeda=[1], primeira=True)
        aba("Por mês", ["Mês", "Custo (R$)", "Variação vs mês anterior"],
            [[f"{h.MESES[x['m']]}/{d['ano']}", x["v"], (x["var"] / 100) if x["var"] is not None else ""] for x in d["por_mes"]],
            col_moeda=[1], col_pct=[2])
        aba("Por categoria", ["Categoria", "Custo (R$)", "Notas", "% do total"],
            [[r["nome"], r["v"], r["n"], (r["v"] / d["total"]) if d["total"] else 0] for r in d["cat"]], [1], [3])
        aba("Top fornecedores", ["Fornecedor", "Custo (R$)", "Notas"], [[r["nome"], r["v"], r["n"]] for r in d["forn"]], [1])
        linhas_cc = [[r["nome"], r["v"], r["n"]] for r in d["top_cc"]]
        if d["sem_cc"] and d["sem_cc"]["n"]:
            linhas_cc.append(["(sem centro de custo — pendente de revisão)", d["sem_cc"]["v"], d["sem_cc"]["n"]])
        aba("Top centros de custo", ["Centro de custo (valor rateado)", "Custo (R$)", "Notas"], linhas_cc, [1])
        aba("Contrato x OC", ["Tipo", "Custo (R$)", "Notas"],
            [[nome, (d["docs"].get(k) or {"v": 0})["v"] or 0, (d["docs"].get(k) or {"n": 0})["n"]]
             for k, nome in (("contrato", "Contrato"), ("oc", "O.C"))], [1])
        aba("Vencimentos", ["Situação", "Vencimento", "Fornecedor", "Nota Fiscal", "Valor (R$)", "Protocolo"],
            [[{"vencida": "Vencida (sem protocolo)", "7": "Vence em até 7 dias", "30": "Vence em até 30 dias"}[x["st"]],
              h.fmt_date(x["n"]["vencimento"]), x["n"]["fornecedor"], x["n"]["numero"], x["valor"],
              x["n"]["protocolo_codigo"] or ""] for x in d["lista_venc"]], [4])
        bio = io.BytesIO()
        wb.save(bio)
        bio.seek(0)
        nome = f"indicadores_{d['ano']}" + (f"-{d['mes']:02d}" if d["mes"] else "") + ".xlsx"
        return send_file(bio, as_attachment=True, download_name=nome,
                         mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
