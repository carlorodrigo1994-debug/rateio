"""Cria o cadastro de empresas a partir dos contratos A1..A30 e converte os rateios já emitidos.

Idempotente: pode rodar mais de uma vez.  Uso: .venv/bin/python migrar_empresas.py
"""
import db

# critério -> (empresa, serviço)
MAPA = {
    "A1": ("Sanepar", "Água e esgoto"),
    "A2": ("Tradener", "Assessoria em energia elétrica"),
    "A3": ("Tradener", "Venda de energia elétrica"),
    "A4": ("Copel", "Uso do sistema de distribuição"),
    "A5": ("Compagás", "Gás natural"),
    "A6": ("Air Liquide", "Manutenção preventiva do tanque - HEG"),
    "A7": ("Air Liquide", "Consumo de oxigênio em cilindro"),
    "A8": ("Air Liquide", "Consumo de oxigênio líquido"),
    "A9": ("Air Liquide", "Locação de cilindro - Paranaguá"),
    "A10": ("Air Liquide", "Locação de cilindros - HEG/Erastinho"),
    "A11": ("Alphagen Geradores", "Manutenção de geradores - HEG"),
    "A12": ("Alphagen Geradores", "Manutenção de geradores - Erastinho"),
    "A13": ("Alphagen Geradores", "Manutenção de geradores - Hospice"),
    "A14": ("Cit", "Manutenção de compressores e vácuo"),
    "A15": ("Electrogera", "Manutenção de gerador - Irati"),
    "A16": ("Joss Elevadores", "Manutenção de elevadores - HEG"),
    "A17": ("Joss Elevadores", "Manutenção de elevadores - Erastinho"),
    "A18": ("Joss Elevadores", "Manutenção de elevadores - Hospice"),
    "A19": ("Manuteh", "Sistema operacional de infraestrutura"),
    "A20": ("Marcos Osires Nunes", "Manutenção preventiva de refrigeradores"),
    "A21": ("Medicalking", "Engenharia clínica"),
    "A22": ("Soldamil", "Manutenção de compressor e vácuo - Irati"),
    "A23": ("I9 Climatização", "Manutenção de climatização"),
    "A24": ("Quimitec", "Limpeza de dutos"),
    "A25": ("Master Serviços", "Qualificação térmica de refrigeradores - Banco de Sangue"),
    "A26": ("White Martins", "Locação de tanque - Hospice"),
    "A27": ("White Martins", "Abastecimento de oxigênio - Hospice"),
    "A28": ("White Martins", "Manutenção de tanque - Hospice"),
    "A29": ("Oxileo", "Oxigênio - Irati"),
    "A30": ("Ultragaz", "Gás GLP - Hospice"),
}


def migrar(con):
    db.init_db(con)
    agora = db.now()
    emp_id = {r["nome"]: r["id"] for r in con.execute("SELECT id, nome FROM empresa")}

    def empresa(nome):
        if nome not in emp_id:
            emp_id[nome] = con.execute("INSERT INTO empresa(nome, ativo, criado_em, atualizado_em) VALUES (?,1,?,?)",
                                       (nome, agora, agora)).lastrowid
        return emp_id[nome]

    n = 0
    for c in con.execute("SELECT * FROM contrato WHERE empresa_id IS NULL").fetchall():
        nome, serv = MAPA.get((c["criterio"] or "").upper(), (c["fornecedor"], c["objeto"] or c["conta_contabil"] or "Serviço"))
        eid = empresa(nome)
        con.execute("UPDATE contrato SET empresa_id=?, servico=COALESCE(servico, ?), fornecedor=? WHERE id=?",
                    (eid, serv, nome, c["id"]))
        n += 1
    # rateios emitidos no formato antigo (um contrato por rateio) -> um serviço por nota
    r_ = 0
    for r in con.execute("SELECT * FROM rateio WHERE id NOT IN (SELECT rateio_id FROM rateio_servico)").fetchall():
        c = con.execute("SELECT * FROM contrato WHERE id=?", (r["contrato_id"],)).fetchone()
        serv = c["servico"] if c else r["fornecedor"]
        eid = c["empresa_id"] if c else None
        enome = MAPA.get((r["criterio"] or "").upper(), (r["fornecedor"], None))[0]
        sid = con.execute("""INSERT INTO rateio_servico(rateio_id, ordem, contrato_id, criterio, servico, conta_contabil,
                             metodo, valor) VALUES (?,0,?,?,?,?,?,?)""",
                          (r["id"], r["contrato_id"], r["criterio"], serv, r["conta_contabil"], r["metodo"],
                           r["valor_total"])).lastrowid
        con.execute("UPDATE rateio_item SET servico_id=? WHERE rateio_id=?", (sid, r["id"]))
        con.execute("UPDATE rateio SET empresa_id=?, empresa=? WHERE id=?", (eid, enome, r["id"]))
        r_ += 1
    con.commit()
    return n, r_, len(emp_id)


if __name__ == "__main__":
    con = db.connect()
    n, r_, e = migrar(con)
    print(f"OK: {n} contrato(s) ligados a empresas, {r_} rateio(s) convertidos, {e} empresas no cadastro.")
