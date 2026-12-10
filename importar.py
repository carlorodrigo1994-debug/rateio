"""Importa as planilhas originais (pasta planilhas/) para o banco.

Uso:  .venv/bin/python importar.py [--reset]
Gera o relatório importacao_relatorio.txt com tudo que precisa de conferência.
"""
import difflib
import glob
import os
import re
import sys
import unicodedata
import warnings

import openpyxl

import db

warnings.filterwarnings("ignore")
BASE = os.path.dirname(os.path.abspath(__file__))
PASTA = os.path.join(BASE, "planilhas")
REL = []


def rel(secao, msg):
    REL.append((secao, msg))


def norm(s):
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    s = s.replace("/", "-")
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


SIGLAS = {"CDI", "TMO", "UTI", "SND", "CME", "RH", "SESMT", "CCIH", "TI", "CEPEP", "RXT", "CMIV", "SUS", "PA",
          "CELOG", "MKT", "SAME", "HEG", "OPME", "DRG", "LPCC", "RFCC", "UI", "NSP", "CTCA", "BEX"}
MINUSC = {"de", "da", "do", "das", "dos", "e", "a", "o", "em"}


def titulo(s):
    out = []
    for i, w in enumerate(str(s).split()):
        core = w.strip("()-/,.")
        if core.upper() in SIGLAS or (len(core) == 1 and core.lower() != "e"):
            out.append(w.upper())
        elif i and w.lower() in MINUSC:
            out.append(w.lower())
        else:
            out.append(w[:1].upper() + w[1:].lower())
    return " ".join(out)


def num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).replace(".", "").replace(",", ".")) if "," in str(v) else float(v)
    except ValueError:
        return None


def codigo(v):
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    s = str(v).strip()
    return s if re.fullmatch(r"\d{1,6}", s) else None


def arquivo(padrao):
    a = glob.glob(os.path.join(PASTA, padrao))
    if not a:
        raise SystemExit(f"Planilha não encontrada: {padrao}")
    return openpyxl.load_workbook(a[0], data_only=True)


def linhas(ws):
    return [list(r) for r in ws.iter_rows(values_only=True)]


def acha_cab(rows, *rotulos):
    """Acha a linha de cabeçalho que contém todos os rótulos; devolve (indice_linha, {rotulo: coluna})."""
    for i, r in enumerate(rows):
        cols = {}
        for j, c in enumerate(r):
            if c is None:
                continue
            nc = norm(c)
            for rot in rotulos:
                if rot not in cols and nc.startswith(norm(rot)):
                    cols[rot] = j
        if len(cols) == len(rotulos):
            return i, cols
    return None, {}


UNIDADES = {
    "HOSPITAL ERASTO GAERTNER": ("Hospital Erasto Gaertner", "HEG"),
    "ERASTINHO": ("Erastinho", "ERASTINHO"),
    "HOSPICE ERASTO GAERTNER": ("Hospice Erasto Gaertner", "HOSPICE"),
    "UNIDADE IRATI": ("Unidade Irati", "IRATI"),
    "UNIDADE ERASTO GAERTNER DE JOINVILLE": ("Unidade Joinville", "JOINVILLE"),
    "UNIDADE AVANÇADA PARANAGUÁ": ("Unidade Avançada Paranaguá", "PARANAGUÁ"),
}


def unidade_por_nome(nome):
    n = norm(nome)
    for chave, sig in (("erastinho", "ERASTINHO"), ("hospice", "HOSPICE"), ("irati", "IRATI"),
                       ("joinville", "JOINVILLE"), ("paranagua", "PARANAGUÁ")):
        if chave in n:
            return sig
    return "HEG"


def main():
    reset = "--reset" in sys.argv
    if reset and os.path.exists(db.DB_PATH):
        for suf in ("", "-wal", "-shm"):
            if os.path.exists(db.DB_PATH + suf):
                os.remove(db.DB_PATH + suf)
    con = db.connect()
    db.init_db(con)
    if con.execute("SELECT COUNT(*) FROM centro_custo").fetchone()[0] and not reset:
        raise SystemExit("O banco já tem dados. Use --reset para reimportar do zero (APAGA tudo).")

    # ---------------- unidades ----------------
    uid = {}
    for nome, sig in UNIDADES.values():
        con.execute("INSERT OR IGNORE INTO unidade(nome, sigla) VALUES (?,?)", (nome, sig))
        uid[sig] = con.execute("SELECT id FROM unidade WHERE sigla=?", (sig,)).fetchone()[0]

    wb_c = arquivo("Engenharia Infra Rela*")

    # ---------------- centros de custo: cadastro mestre (aba A19 - MANUTEH) ----------------
    ccs = {}  # codigo -> dict
    rows = linhas(wb_c["A19 - MANUTEH"])
    hi, cols = acha_cab(rows, "Local", "Setor", "C.C")
    for r in rows[hi + 1:]:
        cod = codigo(r[cols["C.C"]])
        if not cod:
            continue
        local = str(r[cols["Local"]]).strip()
        sig = UNIDADES.get(local, (None, unidade_por_nome(local)))[1]
        ccs[cod] = dict(codigo=cod, nome=titulo(r[cols["Setor"]]), unidade=sig, nome_planisa=None,
                        area_m2=0, area_critica=0, area_semicritica=0, area_nao_critica=0,
                        potencia_kw=0, horas_dia=0, dias_mes=0, qtd_ar=0, obs=None)
    rel("Centros de custo", f"{len(ccs)} centros de custo lidos do cadastro da aba 'A19 - MANUTEH' (com unidade).")

    # ---------------- energia (potência instalada) ----------------
    wb_e = arquivo("Energia Eletrica*")
    rows = linhas(wb_e.worksheets[0])
    hi, cols = acha_cab(rows, "Cod", "Descri", "Pot")
    planisa_por_nome = {}
    sem_cod = []
    for r in rows[hi + 1:]:
        desc = r[cols["Descri"]]
        if not desc or norm(desc).startswith("orienta"):
            continue
        cod = codigo(r[cols["Cod"]])
        kw = num(r[cols["Pot"]]) or 0
        h, d = num(r[cols["Pot"] + 1]) or 0, num(r[cols["Pot"] + 2]) or 0
        desc = str(desc).strip()
        if not cod:
            if kw:
                sem_cod.append(f"{desc} ({kw:g} kW)")
            continue
        planisa_por_nome[norm(desc)] = cod
        if cod in ccs:
            sim = difflib.SequenceMatcher(None, norm(desc), norm(ccs[cod]["nome"])).ratio()
            if sim < 0.45:
                rel("CONFERIR - código com nomes diferentes",
                    f"Código {cod}: no cadastro = '{ccs[cod]['nome']}', na planilha de Energia = '{desc}'. "
                    f"Mantido o nome do cadastro; a potência ({kw:g} kW) foi lançada nesse código.")
            ccs[cod]["nome_planisa"] = desc
        else:
            ccs[cod] = dict(codigo=cod, nome=desc, unidade=unidade_por_nome(desc), nome_planisa=desc,
                            area_m2=0, area_critica=0, area_semicritica=0, area_nao_critica=0,
                            potencia_kw=0, horas_dia=0, dias_mes=0, qtd_ar=0, obs=None)
            rel("Centros de custo", f"Novo CC vindo da planilha de Energia: {cod} - {desc}")
        ccs[cod]["potencia_kw"] += kw
        ccs[cod]["horas_dia"], ccs[cod]["dias_mes"] = h, d
    for s in sem_cod:
        rel("CONFERIR - sem código de CC", f"Energia: '{s}' não tem código de centro de custo e ficou de fora.")

    def cc_por_nome_planisa(nome):
        n = norm(nome)
        if n in planisa_por_nome:
            return planisa_por_nome[n]
        m = difflib.get_close_matches(n, planisa_por_nome.keys(), n=1, cutoff=0.88)
        return planisa_por_nome[m[0]] if m else None

    # ---------------- área m² (geral) ----------------
    rows = linhas(arquivo("Área (m²) (GERAL)*").worksheets[0])
    hi, cols = acha_cab(rows, "Compet", "Centro de custo", "Quantidade")
    for r in rows[hi + 1:]:
        nome = r[cols["Centro de custo"]]
        if not nome or not r[cols["Compet"]] or norm(r[cols["Compet"]]) == "total":
            continue
        v = num(r[cols["Quantidade"]])
        cod = cc_por_nome_planisa(nome)
        if not cod:
            rel("CONFERIR - área sem CC", f"Área (m²): '{nome}' = {r[cols['Quantidade']]} m² não foi ligado a nenhum código.")
            continue
        if v is None:
            rel("CONFERIR - área sem número", f"Área (m²): '{nome}' (CC {cod}) está como '{r[cols['Quantidade']]}'. Ficou 0.")
            continue
        ccs[cod]["area_m2"] = v

    # ---------------- área por criticidade ----------------
    for pad in ("(ERASTO)*", "(ERASTINHO)*"):
        rows = linhas(arquivo(pad).worksheets[0])
        hi, cols = acha_cab(rows, "Centro de custo", "Area Nao", "Area Semi", "Area Cri")
        for r in rows[hi + 1:]:
            nome = r[cols["Centro de custo"]]
            if not nome or norm(nome) == "total":
                continue
            cod = cc_por_nome_planisa(nome)
            if not cod:
                rel("CONFERIR - área sem CC", f"Criticidade: '{nome}' não foi ligado a nenhum código.")
                continue
            ccs[cod]["area_nao_critica"] = num(r[cols["Area Nao"]]) or 0
            ccs[cod]["area_semicritica"] = num(r[cols["Area Semi"]]) or 0
            ccs[cod]["area_critica"] = num(r[cols["Area Cri"]]) or 0

    # ---------------- ar condicionado (aba A23, por código) ----------------
    rows = linhas(wb_c["A23 - AR CONDICIONADO"])
    hi, cols = acha_cab(rows, "Local", "Setor", "C.C", "Qtd")
    for r in rows[hi + 1:]:
        cod = codigo(r[cols["C.C"]])
        if cod and cod in ccs:
            ccs[cod]["qtd_ar"] = int(num(r[cols["Qtd"]]) or 0)

    agora = db.now()
    ccid = {}
    for c in sorted(ccs.values(), key=lambda x: x["codigo"].zfill(6)):
        cur = con.execute(
            """INSERT INTO centro_custo(codigo, nome, nome_planisa, unidade_id, area_m2, area_critica, area_semicritica,
               area_nao_critica, potencia_kw, horas_dia, dias_mes, qtd_ar, ativo, atualizado_em)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,?)""",
            (c["codigo"], c["nome"], c["nome_planisa"], uid[c["unidade"]], c["area_m2"], c["area_critica"],
             c["area_semicritica"], c["area_nao_critica"], c["potencia_kw"], c["horas_dia"], c["dias_mes"],
             c["qtd_ar"], agora))
        ccid[c["codigo"]] = cur.lastrowid

    for c_ in ("2501", "2200"):
        if c_ in ccid:
            con.execute("UPDATE centro_custo SET ativo=0, obs='Inativo segundo a planilha de Energia' WHERE codigo=?", (c_,))
            rel("Centros de custo", f"CC {c_} marcado como INATIVO (planilha indica inativo/inativar).")

    # ---------------- contratos (aba BASE) ----------------
    rows = linhas(wb_c["BASE"])
    hi, cols = acha_cab(rows, "Crit", "Prestador", "Conta", "Valor", "Mes", "% Reaj", "Obs")
    contratos = {}
    for r in rows[hi + 1:]:
        crit = r[cols["Crit"]]
        if not crit or not re.fullmatch(r"A\d+", str(crit).strip()):
            continue
        crit = str(crit).strip()
        reaj = r[cols["% Reaj"]]
        if isinstance(reaj, float):
            reaj = f"{reaj * 100:.2f}%".replace(".", ",")
        contratos[crit] = dict(
            criterio=crit, fornecedor=str(r[cols["Prestador"]]).strip(), conta=r[cols["Conta"]],
            valor=num(r[cols["Valor"]]) or 0, mes=r[cols["Mes"]], reaj=reaj,
            obs=(str(r[cols["Obs"]]).strip() if r[cols["Obs"]] else None))

    def novo_contrato(crit, metodo, escopo="lista", unidade=None, pendencia=None):
        c = contratos[crit]
        cur = con.execute(
            """INSERT INTO contrato(criterio, fornecedor, conta_contabil, valor_mensal, mes_reajuste, indice_reajuste,
               metodo, escopo, escopo_unidade_id, obs, pendencia, ativo, criado_em, atualizado_em)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,1,?,?)""",
            (crit, c["fornecedor"], c["conta"], c["valor"], c["mes"], c["reaj"], metodo, escopo,
             uid.get(unidade) if unidade else None, c["obs"], pendencia, agora, agora))
        if pendencia:
            rel("PENDENTE - regra de rateio", f"{crit} {c['fornecedor']}: {pendencia}")
        return cur.lastrowid

    def add_cc(cid, cod, peso, desc=None, crit=""):
        cod = codigo(cod)
        if not cod or cod not in ccid:
            rel("CONFERIR - linha ignorada", f"{crit}: centro de custo '{cod}' ({desc}) não existe no cadastro.")
            return
        con.execute("INSERT INTO contrato_cc(contrato_id, centro_id, peso, descricao) VALUES (?,?,?,?)",
                    (cid, ccid[cod], peso, (str(desc).strip() if desc else None)))

    def de_aba(crit, aba, col_cc, col_peso, metodo="peso", col_desc=None, pendencia=None):
        rows = linhas(wb_c[aba])
        hi, cols = acha_cab(rows, *[x for x in (col_cc, col_peso, col_desc) if x])
        cid = novo_contrato(crit, metodo, pendencia=pendencia)
        n = 0
        for r in rows[hi + 1:]:
            raw = r[cols[col_cc]]
            peso = num(r[cols[col_peso]])
            desc = r[cols[col_desc]] if col_desc else None
            if raw is None and not peso:
                continue
            if raw is None or norm(raw) in ("", "total"):
                continue
            if desc and norm(desc).startswith(("total", "da nota", "valor unit")):
                continue
            if not peso:
                continue
            if not codigo(raw):
                rel("CONFERIR - linha ignorada",
                    f"{crit} (aba '{aba}'): linha '{desc or ''}' com CC '{raw}' e peso {peso:g}. CC inválido, ficou de fora.")
                continue
            add_cc(cid, raw, peso, desc, crit)
            n += 1
        return cid

    # Regras por critério
    novo_contrato("A1", "area", "todos", pendencia="Planilha diz 'manter o rateio existente', mas esse rateio não veio. "
                  "Configurado provisoriamente por ÁREA (m²) de todos os CCs. Confirme.")
    for a in ("A2", "A3", "A4"):
        novo_contrato(a, "energia", "todos")
    de_aba("A5", "A5 - COMPAGAS", "Centro de custo", "Chuveiro", col_desc="Localiza")
    rel("CONFERIR - linha ignorada", "A5 Compagás: vestiários masculino e feminino de colaboradores (32 de 272 pontos) "
        "estão com CC '?' na planilha; ficaram de fora e o restante foi redistribuído.")
    de_aba("A6", "A6 - PREVENTIVA TANQUE ERASTO", "Centro de Custo", "Consumo Estimado (m3", col_desc="Setor do Hospital")
    novo_contrato("A7", "peso", pendencia="Sem planilha de rateio para consumo de oxigênio em cilindro.")
    de_aba("A8", "A8 - O2 Air Líquide", "Centro de Custo", "Consumo Estimado (m3", col_desc="Setor do Hospital")
    cid = novo_contrato("A9", "percentual")
    add_cc(cid, "24", 100, "Aplicação direta Paranaguá", "A9")
    de_aba("A10", "A10 - Cilindros Air Líquide", "Centro de Custo", "Takeo Ox", col_desc="Setores Erasto")
    rel("CONFERIR - regra", "A10: usada a coluna 'Takeo Ox' (quantidade) como peso. Na aba, Hospice está com "
        "Ambulatório=1052 e Internamento=1053 (invertido em relação às outras abas) e o Centro Cirúrgico do "
        "Erastinho está como 6070 (Centro Infusional). Importado como está.")
    de_aba("A11", "A11 - GERADOR ERASTO", "Codigo da Area", "Quant", col_desc="Area")
    de_aba("A12", "A12 - GERADOR ERASTINHO", "Codigo da Area", "Quant", col_desc="Area")
    de_aba("A13", "A13 - GERADOR HOSPICE", "Codigo da Area", "Quant", col_desc="Area")
    de_aba("A14", "A14 - Vácuo Cit compressores", "Centro de custo", "Consumo Estimado (m3", col_desc="Setor do Hospital")
    novo_contrato("A15", "percentual", pendencia="Aplicação direta Irati: informe o centro de custo de Irati.")
    de_aba("A16", "A16 - PREV. ELEVADOR HEG", "C.C", "Qtd", col_desc="Setor")
    rel("CONFERIR - regra", "A16 Elevador HEG: a aba tem o mesmo conteúdo da A19 (114 CCs de todas as unidades, "
        "inclusive Irati/Joinville/Paranaguá). Confirme se o elevador do HEG deve ser dividido assim.")
    de_aba("A17", "A-17 PREV. ELEVADOR ERASTINHO", "Codigo da Area", "Quant", col_desc="Area")
    cid = novo_contrato("A18", "igual", "unidade", unidade="HOSPICE",
                        pendencia="'Aplicação direta Hospice'. Configurado provisoriamente em partes iguais entre os CCs "
                                  "do Hospice. Se for um CC só, ajuste.")
    de_aba("A19", "A19 - MANUTEH", "C.C", "Qtd", col_desc="Setor")
    novo_contrato("A20", "peso", pendencia="Planilha diz 'já tem rateio', mas o rateio não veio nas planilhas.")

    # A21 Medicalking: valores por CC; grupos "2521,2525,..." divididos igualmente
    rows = linhas(wb_c["A21 - MEDICALKING"])
    hi, cols = acha_cab(rows, "Unidade", "Centro_de_Custo", "Setor", "Valor")
    cid = novo_contrato("A21", "peso")
    for r in rows[hi + 1:]:
        raw, val = r[cols["Centro_de_Custo"]], num(r[cols["Valor"]])
        if raw is None or not val:
            continue
        cods = re.findall(r"\d+", str(raw))
        for c_ in cods:
            add_cc(cid, c_, val / len(cods), r[cols["Setor"]] if len(cods) == 1 else f"{r[cols['Setor']]} (grupo)", "A21")
    rel("CONFERIR - regra", "A21 Medicalking: peso = valor em R$ por CC da planilha. Grupos (CDI, Irati, Joinville) "
        "foram divididos em partes iguais entre os códigos do grupo.")

    cid = novo_contrato("A22", "percentual", pendencia="Aplicação direta Irati: informe o centro de custo de Irati.")
    novo_contrato("A23", "ar", "todos")
    de_aba("A24", "A24 - QUIMITEC", "Centro de custo", "Valor", col_desc="Setor")
    cid = novo_contrato("A25", "percentual")
    add_cc(cid, "2555", 100, "Banco de Sangue", "A25")
    de_aba("A26", "A26 - LOCAÇÃO TANQUE HOSPICE", "Codigo da Area", "Quant", col_desc="Area")
    de_aba("A27", "A27 - RATEIO OXIGENIO HOSPICE", "Codigo da Area", "Quant", col_desc="Area")
    de_aba("A28", "A28 - PREVENTIVA HOSPICE", "Codigo da Area", "Quant", col_desc="Area")
    novo_contrato("A29", "percentual", pendencia="Aplicação direta Irati: informe o centro de custo de Irati.")
    de_aba("A30", "A30 - Ultragaz", "Codigo da Area", "Quant", col_desc="Area")

    con.commit()
    import migrar_empresas
    migrar_empresas.migrar(con)
    n_cc = con.execute("SELECT COUNT(*) FROM centro_custo").fetchone()[0]
    n_ct = con.execute("SELECT COUNT(*) FROM contrato").fetchone()[0]
    with open(os.path.join(BASE, "importacao_relatorio.txt"), "w") as fh:
        fh.write(f"Importação {agora}: {n_cc} centros de custo, {n_ct} contratos.\n\n")
        sec = None
        for s, m in sorted(REL, key=lambda x: x[0]):
            if s != sec:
                fh.write(f"\n== {s} ==\n")
                sec = s
            fh.write(f"- {m}\n")
    print(f"OK: {n_cc} centros de custo, {n_ct} contratos. Relatório em importacao_relatorio.txt")
    con.close()


if __name__ == "__main__":
    main()
