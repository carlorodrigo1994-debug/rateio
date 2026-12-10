"""Leitura das planilhas de coleta da Planisa para atualizar os centros de custo."""
import difflib
import warnings

import openpyxl

from importar import acha_cab, codigo, norm, num

warnings.filterwarnings("ignore")

TIPOS = {
    "area": "Área (m²) geral",
    "criticidade": "Área (m²) x Nível de Criticidade",
    "energia": "Energia Elétrica - Potência instalada",
    "ar": "Nº de equipamentos de ar-condicionado",
}
CAMPOS = {
    "area_m2": "Área total (m²)", "area_critica": "Área crítica (m²)", "area_semicritica": "Área semicrítica (m²)",
    "area_nao_critica": "Área não crítica (m²)", "potencia_kw": "Potência (kW)", "horas_dia": "Horas/dia",
    "dias_mes": "Dias/mês", "qtd_ar": "Aparelhos de ar",
}


class PlanilhaInvalida(Exception):
    pass


def _rows(ws):
    return [list(r) for r in ws.iter_rows(values_only=True)]


def _ponderacao(rows, hi, cols):
    if "Pondera" not in cols:
        return ""
    for r in rows[hi + 1:hi + 6]:
        v = r[cols["Pondera"]]
        if v:
            return norm(v)
    return ""


def ler(caminho):
    """Lê a planilha e devolve (tipo, linhas, avisos).
    Cada linha: {"nome": str, "codigo": str|None, "valores": {campo: valor}}"""
    try:
        wb = openpyxl.load_workbook(caminho, data_only=True, read_only=True)
    except Exception as e:  # arquivo corrompido, não-xlsx etc.
        raise PlanilhaInvalida(f"Não consegui abrir o arquivo como Excel (.xlsx): {e}")
    avisos = []
    for ws in wb.worksheets:
        rows = _rows(ws)
        # --- energia: tem colunas Cod. / Descrição / Potência ---
        hi, cols = acha_cab(rows, "Cod", "Descri", "Pot")
        if hi is not None:
            linhas = []
            for r in rows[hi + 1:]:
                desc = r[cols["Descri"]] if cols["Descri"] < len(r) else None
                if not desc or norm(desc).startswith("orienta"):
                    continue
                cod = codigo(r[cols["Cod"]])
                p = cols["Pot"]
                kw = num(r[p])
                if kw is None and not cod:
                    continue
                if not cod:
                    avisos.append(f"'{desc}' ({kw or 0:g} kW) está sem código de centro de custo na planilha.")
                linhas.append({"nome": str(desc).strip(), "codigo": cod,
                               "valores": {"potencia_kw": kw or 0, "horas_dia": num(r[p + 1]) or 0,
                                           "dias_mes": num(r[p + 2]) or 0}})
            return "energia", linhas, avisos
        # --- criticidade ---
        hi, cols = acha_cab(rows, "Centro de custo", "Area Nao", "Area Semi", "Area Cri")
        if hi is not None:
            linhas = []
            for r in rows[hi + 1:]:
                nome = r[cols["Centro de custo"]]
                if not nome or norm(nome) == "total":
                    continue
                vals = {}
                for k, c in (("area_nao_critica", "Area Nao"), ("area_semicritica", "Area Semi"), ("area_critica", "Area Cri")):
                    v = num(r[cols[c]])
                    if v is None and r[cols[c]] not in (None, ""):
                        avisos.append(f"'{nome}': valor '{r[cols[c]]}' não é número ({CAMPOS[k]}); ignorado.")
                    vals[k] = v or 0
                linhas.append({"nome": str(nome).strip(), "codigo": None, "valores": vals})
            return "criticidade", linhas, avisos
        # --- relatório de coleta padrão: Competência | Ponderação | Centro de custo | Quantidade ---
        hi, cols = acha_cab(rows, "Centro de custo", "Quantidade")
        if hi is not None:
            _, c2 = acha_cab(rows[hi:hi + 1], "Pondera")
            cols.update(c2)
            pond = _ponderacao(rows, hi, cols)
            if "ar condicionado" in pond:
                tipo, campo = "ar", "qtd_ar"
            elif "area" in pond or "m2" in pond:
                tipo, campo = "area", "area_m2"
            else:
                raise PlanilhaInvalida(f"A planilha é de '{pond or 'ponderação desconhecida'}', que não é usada nos "
                                       "centros de custo. Aceito: Área (m²), Criticidade, Energia Elétrica e Ar-condicionado.")
            linhas = []
            for r in rows[hi + 1:]:
                nome = r[cols["Centro de custo"]]
                if not nome or norm(nome) == "total" or (r[0] and norm(r[0]) == "total"):
                    continue
                bruto = r[cols["Quantidade"]]
                v = num(bruto)
                if v is None and bruto not in (None, ""):
                    avisos.append(f"'{nome}': valor '{bruto}' não é número; linha ignorada.")
                    continue
                v = v or 0
                linhas.append({"nome": str(nome).strip(), "codigo": None,
                               "valores": {campo: int(round(v)) if campo == "qtd_ar" else v}})
            return tipo, linhas, avisos
        # --- tabela por código (ex.: aba A23 Local | Setor | C.C | Qtd) ---
        hi, cols = acha_cab(rows, "Setor", "C.C", "Qtd")
        if hi is not None and "climatiza" in norm(" ".join(str(x) for r in rows[:hi] for x in r if x) + ws.title):
            linhas = []
            for r in rows[hi + 1:]:
                cod = codigo(r[cols["C.C"]])
                if cod:
                    linhas.append({"nome": str(r[cols["Setor"]] or "").strip(), "codigo": cod,
                                   "valores": {"qtd_ar": int(num(r[cols["Qtd"]]) or 0)}})
            return "ar", linhas, avisos
    raise PlanilhaInvalida("Não reconheci o formato. Envie a planilha de coleta da Planisa (Área m², Criticidade, "
                           "Energia Elétrica ou Ar-condicionado) sem alterar os cabeçalhos.")


def casar(linhas, centros):
    """Liga cada linha da planilha a um centro de custo. centros = lista de rows do banco.
    Devolve a lista de linhas com 'centro_id' (ou None) e 'como' (código/nome/aproximado)."""
    por_cod = {c["codigo"]: c for c in centros}
    # 1º: nome da Planisa (prioridade). 2º: nome do cadastro, só se for único (nomes como
    # "Centro Cirúrgico" existem em várias unidades e não podem ser ligados automaticamente).
    por_nome, ambiguos = {}, set()
    for c in centros:
        if c["nome_planisa"]:
            n = norm(c["nome_planisa"])
            if n in por_nome and por_nome[n]["id"] != c["id"]:
                ambiguos.add(n)
            por_nome[n] = c
    contagem = {}
    for c in centros:
        contagem[norm(c["nome"])] = contagem.get(norm(c["nome"]), 0) + 1
    for c in centros:
        n = norm(c["nome"])
        if n in por_nome:
            continue
        if contagem[n] > 1:
            ambiguos.add(n)
        else:
            por_nome[n] = c
    for n in ambiguos:
        por_nome.pop(n, None)
    out = []
    for ln in linhas:
        ln = dict(ln)
        c, como = None, None
        if ln.get("codigo") and ln["codigo"] in por_cod:
            c, como = por_cod[ln["codigo"]], "código"
        elif norm(ln["nome"]) in por_nome:
            c, como = por_nome[norm(ln["nome"])], "nome"
        else:
            m = difflib.get_close_matches(norm(ln["nome"]), por_nome.keys(), n=1, cutoff=0.88)
            if m:
                c, como = por_nome[m[0]], "nome aproximado"
        ln["centro_id"] = c["id"] if c else None
        ln["como"] = como
        out.append(ln)
    return out
