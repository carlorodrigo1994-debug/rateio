"""Regras e cálculo do rateio."""
from decimal import ROUND_FLOOR, Decimal

from db import q

METODOS = {
    "percentual": "Percentual fixo informado (%)",
    "peso": "Proporcional a pesos/quantidades da tabela",
    "area": "Proporcional à área total (m²)",
    "area_critica": "Proporcional à área crítica (m²)",
    "area_semicritica": "Proporcional à área semicrítica (m²)",
    "area_nao_critica": "Proporcional à área não crítica (m²)",
    "energia": "Proporcional ao consumo de energia (kW × h/dia × dias/mês)",
    "potencia": "Proporcional à potência instalada (kW)",
    "ar": "Proporcional ao nº de aparelhos de ar-condicionado",
    "agua": "Proporcional à base de água de cada CC (Centros de custo → Rateio de água)",
    "igual": "Divisão igual entre os centros de custo",
}
METODOS_TABELA = ("percentual", "peso")  # usam os valores digitados no contrato
ESCOPOS = {
    "abrangencia": "Todos os centros de custo ativos das unidades do rateio padrão",
    "lista": "Somente os centros de custo listados no contrato",
    "unidade": "Todos os centros de custo ativos de uma unidade",
    "todos": "Todos os centros de custo ativos",
}
BASE_LABEL = {
    "percentual": "% informado", "peso": "Peso", "area": "Área (m²)", "area_critica": "Área crítica (m²)",
    "area_semicritica": "Área semicrítica (m²)", "area_nao_critica": "Área não crítica (m²)",
    "energia": "Consumo (kWh/mês)", "potencia": "Potência (kW)", "ar": "Nº aparelhos", "agua": "Base água", "igual": "Cota",
}


def base_do_centro(metodo, cc):
    if metodo == "area":
        return cc["area_m2"] or 0
    if metodo == "area_critica":
        return cc["area_critica"] or 0
    if metodo == "area_semicritica":
        return cc["area_semicritica"] or 0
    if metodo == "area_nao_critica":
        return cc["area_nao_critica"] or 0
    if metodo == "energia":
        return (cc["potencia_kw"] or 0) * (cc["horas_dia"] or 0) * (cc["dias_mes"] or 0)
    if metodo == "potencia":
        return cc["potencia_kw"] or 0
    if metodo == "ar":
        return cc["qtd_ar"] or 0
    if metodo == "agua":
        return cc["base_agua"] or 0
    return 1


SQL_CC = """SELECT c.*, u.nome AS unidade_nome FROM centro_custo c
            LEFT JOIN unidade u ON u.id = c.unidade_id"""


TIPOS_SETOR = {"assistencial": "Assistencial", "apoio": "Apoio", "administrativo": "Administrativo"}
SQL_PADRAO = "SELECT p.*, 1 AS e_padrao, NULL AS escopo_unidade_id FROM rateio_padrao p"


def ids_unidades(txt):
    return [int(x) for x in (txt or "").split(",") if x.strip().isdigit()]


def linhas_base(contrato):
    """Devolve [(cc_row, base, descricao)] antes da normalização."""
    metodo, escopo = contrato["metodo"], contrato["escopo"]
    if "e_padrao" in contrato.keys():
        if metodo in METODOS_TABELA or escopo == "lista":
            rows = q(SQL_CC.replace("SELECT c.*", "SELECT c.*, pc.peso, pc.descricao") +
                     " JOIN rateio_padrao_cc pc ON pc.centro_id = c.id WHERE pc.padrao_id=? ORDER BY pc.id",
                     (contrato["id"],))
            return [(r, r["peso"] if metodo in METODOS_TABELA else base_do_centro(metodo, r), r["descricao"])
                    for r in rows]
        uns = ids_unidades(contrato["unidades"])
        sql, args = SQL_CC + " WHERE c.ativo=1", []
        if uns:
            sql += f" AND c.unidade_id IN ({','.join('?' * len(uns))})"
            args += uns
        if contrato["so_assistencial"]:
            sql += " AND c.tipo_setor='assistencial'"
        return [(r, base_do_centro(metodo, r), None) for r in q(sql + " ORDER BY u.nome, c.codigo", args)]
    if metodo in METODOS_TABELA or escopo == "lista":
        rows = q(SQL_CC.replace("SELECT c.*", "SELECT c.*, cc.peso, cc.descricao") +
                 " JOIN contrato_cc cc ON cc.centro_id = c.id WHERE cc.contrato_id=? ORDER BY cc.id",
                 (contrato["id"],))
        out = {}
        for r in rows:
            b = r["peso"] if metodo in METODOS_TABELA else base_do_centro(metodo, r)
            if r["id"] in out:  # mesmo CC repetido: soma
                cc, b0, d0 = out[r["id"]]
                out[r["id"]] = (cc, b0 + (b if metodo in METODOS_TABELA else 0), d0)
            else:
                out[r["id"]] = (r, b, r["descricao"])
        return list(out.values())
    if escopo == "unidade":
        rows = q(SQL_CC + " WHERE c.ativo=1 AND c.unidade_id=? ORDER BY c.codigo", (contrato["escopo_unidade_id"],))
    else:
        rows = q(SQL_CC + " WHERE c.ativo=1 ORDER BY u.nome, c.codigo")
    return [(r, base_do_centro(metodo, r), None) for r in rows]


def regra_efetiva(contrato):
    """Se o serviço usa a regra de outro (vinculada), devolve o serviço de origem; senão, ele mesmo."""
    vistos = set()
    c = contrato
    while c is not None and "e_padrao" not in c.keys() and c["id"] not in vistos:
        if "padrao_id" in c.keys() and c["padrao_id"]:
            p = q(SQL_PADRAO + " WHERE p.id=?", (c["padrao_id"],), one=True)
            return p if p is not None else c
        if not ("regra_de_id" in c.keys() and c["regra_de_id"]):
            break
        vistos.add(c["id"])
        origem = q("SELECT * FROM contrato WHERE id=?", (c["regra_de_id"],), one=True)
        if origem is None:
            break
        c = origem
    return c


def distribuir(bases, valor_total):
    """Divide valor_total proporcionalmente às bases, fechando exatamente no total (centavos).
    Os centavos que sobram vão para as maiores frações cortadas (método do maior resto)."""
    soma = sum(Decimal(str(b)) for b in bases)
    if not bases or soma <= 0:
        return [0.0] * len(bases)
    total_c = int((Decimal(str(valor_total)) * 100).quantize(Decimal(1)))
    brutos = [Decimal(str(b)) / soma * total_c for b in bases]
    pisos = [int(x.to_integral_value(rounding=ROUND_FLOOR)) for x in brutos]
    resto = total_c - sum(pisos)
    ordem = sorted(range(len(bases)), key=lambda i: brutos[i] - pisos[i], reverse=True)
    for i in ordem[:resto]:
        pisos[i] += 1
    return [p / 100 for p in pisos]


def calcular(contrato, valor_total):
    """Calcula o rateio. Retorna (itens, avisos). Valores fecham exatamente no total (centavos)."""
    avisos = []
    contrato = regra_efetiva(contrato)
    linhas = [(cc, float(b or 0), d) for cc, b, d in linhas_base(contrato)]
    linhas = [x for x in linhas if x[1] > 0]
    soma = sum(b for _, b, _ in linhas)
    if not linhas or soma <= 0:
        return [], ["Este contrato não tem centros de custo com base de rateio maior que zero."]
    if contrato["metodo"] == "percentual" and abs(soma - 100) > 0.0001:
        avisos.append(f"A soma dos percentuais do contrato é {soma:.4f}% (diferente de 100%). "
                      "Os percentuais foram ajustados proporcionalmente.")
    inativos = [cc["codigo"] for cc, _, _ in linhas if not cc["ativo"]]
    if inativos:
        avisos.append("Centros de custo inativos presentes na regra: " + ", ".join(inativos))

    valores = distribuir([b for _, b, _ in linhas], valor_total)
    itens = []
    for i, (cc, b, d) in enumerate(linhas):
        itens.append({
            "centro_id": cc["id"], "cc_codigo": cc["codigo"], "cc_nome": cc["nome"],
            "unidade": cc["unidade_nome"] or "", "descricao": d, "base": b,
            "percentual": b / soma * 100, "valor": valores[i],
        })
    itens.sort(key=lambda x: (-x["percentual"], x["cc_codigo"]))
    return itens, avisos
