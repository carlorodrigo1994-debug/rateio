"""Cria os rateios padrão (tipo de custo + abrangência) a partir das regras dos serviços atuais e liga cada serviço ao seu.

- Regras idênticas viram UM rateio padrão (ex.: Copel, Tradener A2 e A3 do Erastinho → Energia elétrica · Erastinho).
- Confere, serviço por serviço, que o rateio antes e depois é idêntico (centavo a centavo). Se não for, desfaz tudo.
- Classifica o tipo do setor (assistencial/apoio/administrativo) dos CCs ainda sem classificação (sugestão para revisar).
- Soldamil: cria "Compressores de ar medicinal - Erasto + Erastinho" (partes iguais entre setores assistenciais).
- Ludfor (mercado de energia, todas as unidades): divide em Erasto e Erastinho, como Copel/Tradener.

Uso:  python migrar_padroes.py            (aplica)
      python migrar_padroes.py --desfazer (volta ao estado anterior; não apaga rateios já emitidos)
"""
import json
import sys

from flask import Flask

import db
from calculo import calcular, METODOS_TABELA

TIPOS = ["Energia elétrica", "Água e esgoto", "Gás natural", "Gás GLP", "Gases medicinais", "Vácuo e ar comprimido",
         "Ar comprimido medicinal", "Geradores", "Elevadores", "Climatização", "Engenharia clínica", "Sistema de incêndio",
         "Infraestrutura predial", "Refrigeradores"]
# tipo de custo de cada serviço atual (id do contrato → tipo)
TIPO_DO_SERVICO = {5: "Gás natural", 6: "Gases medicinais", 7: "Gases medicinais", 8: "Gases medicinais",
                   9: "Gases medicinais", 10: "Gases medicinais", 31: "Sistema de incêndio", 11: "Geradores",
                   12: "Geradores", 13: "Geradores", 15: "Geradores", 14: "Vácuo e ar comprimido",
                   32: "Energia elétrica", 33: "Energia elétrica", 36: "Energia elétrica", 37: "Energia elétrica",
                   38: "Energia elétrica", 39: "Energia elétrica", 40: "Energia elétrica", 23: "Climatização",
                   24: "Climatização", 16: "Elevadores", 17: "Elevadores", 18: "Elevadores", 19: "Infraestrutura predial",
                   20: "Refrigeradores", 25: "Refrigeradores", 21: "Engenharia clínica", 29: "Gases medicinais",
                   22: "Gases medicinais", 34: "Água e esgoto", 35: "Água e esgoto", 30: "Gás GLP", 26: "Gases medicinais",
                   27: "Gases medicinais", 28: "Gases medicinais"}
CURTO = {1: "Erasto", 2: "Erastinho", 3: "Hospice", 4: "Irati", 5: "Joinville", 6: "Paranaguá"}
QUEM = "Carlo Antunes"
VALOR_TESTE = 12345.67

# ---------- sugestão do tipo do setor (pelo nome) ----------
ADM = ["diretoria", "eventos", "gestão de contratos", "marketing", "jurídica", "projetos e estratégia", "comercial",
       "relacionamento", "controladoria", "contabilidade", "financeiro", "patrimônio", "repasse", "rh -", "cepep",
       "direção", "escritório de valor", "qualidade", "faturamento", "gerência", "administra", "lpcc", "rede feminina",
       "nara timm", "gestão de leitos", "enfermagem especialistas", "unidade avançada"]
APOIO = ["tecnologia da informação", "engenharia", "suprimentos", "farmácia", "manipulação", "fracionamento",
         "materiais esterilizados", "cme", "snd", "nutrição", "lactário", "cafeteria", "hotelaria", "lavanderia",
         "higiene", "morgue", "áreas comuns", "lava car", "recepção", "same", "segurança", "áreas técnicas",
         "serviços auxiliares", "espaço da família", "ccih", "serviço social"]
ASSIST = ["ala ", "ala tmo", "uti", "ui ", "tmo", "internamento", "centro cirúrgico", "endoscopia", "ambulatório",
          "pronto atendimento", "emergência", "observação", "pequenos procedimentos", "hematologia", "hospital dia",
          "anatomia", "cdi", "hemodiálise", "infusional", "radioterapia", "rxt", "tomografia", "análises clínicas",
          "patologia", "citometria", "fisioterapia", "fonoaudiologia", "audiometria", "banco de sangue",
          "radiologia", "psicologia", "centro médico", "especialidades", "odontologia", "internação"]


def sugerir_tipo_setor(nome):
    n = nome.lower()
    if any(k in n for k in ADM) and not n.startswith("ambulatório"):
        return "administrativo"
    if any(k in n for k in APOIO):
        return "apoio"
    if any(k in n for k in ASSIST) or n == "ala a" or n == "ala b" or n == "ala d":
        return "assistencial"
    return "administrativo"


def nome_abr(uns, todas):
    if not uns or set(uns) >= set(todas):
        return "Todas as unidades"
    return " + ".join(CURTO.get(u, str(u)) for u in sorted(uns))


def resultado(con, cid):
    c = con.execute("SELECT * FROM contrato WHERE id=?", (cid,)).fetchone()
    itens, _ = calcular(c, VALOR_TESTE)
    return sorted((i["cc_codigo"], i["valor"]) for i in itens)


def aplicar(con):
    db.init_db(con)
    estado = json.loads(db.cfg("migracao_padroes", "") or "{}")
    if estado.get("feito"):
        print("Migração já aplicada antes. Nada a fazer.")
        return
    agora = db.now()
    todas = [r[0] for r in con.execute("SELECT id FROM unidade")]
    # 1) tipos de custo
    for t in TIPOS:
        con.execute("INSERT OR IGNORE INTO tipo_custo(nome) VALUES (?)", (t,))
    tipo_id = {r["nome"]: r["id"] for r in con.execute("SELECT id, nome FROM tipo_custo")}
    # 2) tipo do setor (só quem ainda não tem)
    n_ts = 0
    for r in con.execute("SELECT id, nome FROM centro_custo WHERE tipo_setor IS NULL").fetchall():
        con.execute("UPDATE centro_custo SET tipo_setor=? WHERE id=?", (sugerir_tipo_setor(r["nome"]), r["id"]))
        n_ts += 1
    # 3) rateios padrão a partir das regras próprias dos serviços ativos
    servs = con.execute("SELECT * FROM contrato WHERE ativo=1 AND padrao_id IS NULL ORDER BY id").fetchall()
    antes = {c["id"]: resultado(con, c["id"]) for c in servs}
    assin, criados, ligados = {}, [], []

    def criar_padrao(nome, tipo, uns, metodo, escopo, so_assist, linhas, obs=None, pend=None):
        base, k = nome, 2
        while con.execute("SELECT 1 FROM rateio_padrao WHERE nome=?", (nome,)).fetchone():
            nome = f"{base} ({k})"
            k += 1
        pid = con.execute("""INSERT INTO rateio_padrao(nome, tipo_custo_id, unidades, metodo, escopo, so_assistencial,
                             obs, pendencia, ativo, criado_em, atualizado_em) VALUES (?,?,?,?,?,?,?,?,1,?,?)""",
                          (nome, tipo_id[tipo], ",".join(map(str, uns)) if uns and set(uns) < set(todas) else "",
                           metodo, escopo, so_assist, obs, pend, agora, agora)).lastrowid
        for ccid, peso, desc in linhas:
            con.execute("INSERT INTO rateio_padrao_cc(padrao_id, centro_id, peso, descricao) VALUES (?,?,?,?)",
                        (pid, ccid, peso, desc))
        criados.append(pid)
        db.audit(QUEM, "criou rateio padrão", "rateio_padrao", pid, f"{nome} (migração)")
        return pid

    for c in servs:
        if c["regra_de_id"]:
            continue  # tratados depois (seguem a origem)
        tipo = TIPO_DO_SERVICO.get(c["id"])
        if not tipo:
            print(f"  ! sem tipo de custo definido: {c['id']} {c['servico']} — mantido com regra própria")
            continue
        metodo = c["metodo"]
        if metodo in METODOS_TABELA or c["escopo"] == "lista":
            escopo, mesc = "lista", {}
            for r in con.execute("""SELECT k.centro_id, k.peso, k.descricao FROM contrato_cc k WHERE k.contrato_id=?
                                    ORDER BY k.id""", (c["id"],)):
                if r["centro_id"] in mesc:  # repetido: mesmo critério do cálculo antigo
                    if metodo in METODOS_TABELA:
                        a = mesc[r["centro_id"]]
                        mesc[r["centro_id"]] = (a[0], (a[1] or 0) + (r["peso"] or 0), a[2])
                    continue
                mesc[r["centro_id"]] = (r["centro_id"], r["peso"], r["descricao"])
            linhas = list(mesc.values())
            uns = sorted({u[0] for u in con.execute(
                f"SELECT DISTINCT unidade_id FROM centro_custo WHERE id IN ({','.join('?' * len(linhas))})",
                [x[0] for x in linhas]) if u[0]}) if linhas else []
            chave_l = tuple(sorted((x[0], round(x[1] or 0, 6) if metodo in METODOS_TABELA else 0) for x in linhas))
        elif c["escopo"] == "unidade":
            escopo, linhas, uns, chave_l = "abrangencia", [], [c["escopo_unidade_id"]], ()
        else:
            escopo, linhas, uns, chave_l = "abrangencia", [], [], ()
        if c["id"] == 36:  # Ludfor: dividido em Erasto e Erastinho mais abaixo
            continue
        if not linhas and escopo == "lista":
            uns = {22: [4], 29: [4], 15: [4]}.get(c["id"], [])  # só onde o nome do serviço diz a unidade
        vazio = escopo == "lista" and not linhas
        chave = (tipo, metodo, escopo, tuple(uns), ("vazio", tuple(uns) or c["id"]) if vazio else chave_l)
        if chave not in assin:
            nome = f"{tipo} · {nome_abr(uns, todas)}" if (uns or linhas or escopo != "lista") else f"{tipo} · {c['servico']}"
            pend = None
            if not linhas and escopo == "lista":
                pend = "Sem centros de custo definidos: escolha os CCs (e % ou pesos) deste rateio."
            elif c["id"] in (34, 35):
                pend = c["pendencia"]
            elif c["id"] == 16:
                pend = ("Conferir: o serviço “Elevadores - HEG” tinha centros de custo de todas as unidades "
                        "(Irati, Joinville, Hospice...). Se for só do Erasto, ajuste a abrangência e a lista.")
            if con.execute("SELECT 1 FROM rateio_padrao WHERE nome=?", (nome,)).fetchone():
                nome = f"{nome} ({c['servico']})"
            assin[chave] = criar_padrao(nome, tipo, uns, metodo, escopo, 0, linhas,
                                        obs=f"Criado a partir da regra de {c['fornecedor']} · {c['criterio'] or ''} {c['servico']}",
                                        pend=pend)
        con.execute("UPDATE contrato SET padrao_id=?, atualizado_em=? WHERE id=?", (assin[chave], agora, c["id"]))
        ligados.append(c["id"])
    for c in servs:  # serviços que seguiam a regra de outro: passam a usar o padrão da origem
        if c["regra_de_id"]:
            pid = con.execute("SELECT padrao_id FROM contrato WHERE id=?", (c["regra_de_id"],)).fetchone()[0]
            if pid:
                con.execute("UPDATE contrato SET padrao_id=? WHERE id=?", (pid, c["id"]))
                ligados.append(c["id"])
    # 4) conferência: nenhum serviço pode mudar de valor
    dif = [cid for cid in ligados if resultado(con, cid) != antes[cid]]
    if dif:
        con.rollback()
        raise SystemExit(f"ERRO: rateio diferente após a migração nos serviços {dif}. Nada foi gravado.")
    # 5) Soldamil: compressores de ar medicinal Erasto + Erastinho (partes iguais, só assistenciais)
    novos_serv = []
    sold = con.execute("SELECT * FROM empresa WHERE nome='Soldamil'").fetchone()
    p_ar = criar_padrao("Ar comprimido medicinal · Erasto + Erastinho (assistenciais)", "Ar comprimido medicinal",
                        [1, 2], "igual", "abrangencia", 1, [],
                        obs="Partes iguais entre todos os setores assistenciais do Erasto e do Erastinho.")
    if sold:
        sid = con.execute("""INSERT INTO contrato(criterio, fornecedor, empresa_id, servico, metodo, escopo, padrao_id, ativo,
                             valor_mensal, obs, criado_em, atualizado_em) VALUES (NULL,?,?,?, 'igual', 'abrangencia', ?, 1, 0, ?, ?, ?)""",
                          (sold["nome"], sold["id"], "Compressores de ar medicinal - Erasto + Erastinho", p_ar,
                           "Distribuído em partes iguais para toda a assistência do Erasto e do Erastinho.", agora, agora)).lastrowid
        novos_serv.append(sid)
        db.audit(QUEM, "criou serviço/contrato", "contrato", sid, "Soldamil · Compressores de ar medicinal - Erasto + Erastinho")
    # 6) Ludfor: Erasto e Erastinho (usa os mesmos padrões de energia de Copel/Tradener)
    lud = con.execute("SELECT * FROM contrato WHERE id=36 AND ativo=1").fetchone()
    if lud:
        for uid in (1, 2):
            pid = con.execute("""SELECT id FROM rateio_padrao WHERE tipo_custo_id=? AND metodo='energia' AND escopo='abrangencia'
                                 AND unidades=? AND so_assistencial=0""", (tipo_id["Energia elétrica"], str(uid))).fetchone()
            pid = pid[0] if pid else criar_padrao(f"Energia elétrica · {CURTO[uid]}", "Energia elétrica", [uid], "energia",
                                                   "abrangencia", 0, [])
            nome = f"{lud['servico']} - {'Hospital Erasto Gaertner' if uid == 1 else 'Erastinho'}"
            sid = con.execute("""INSERT INTO contrato(criterio, fornecedor, empresa_id, servico, conta_contabil, metodo, escopo,
                                 padrao_id, ativo, valor_mensal, criado_em, atualizado_em)
                                 VALUES (?,?,?,?,?, 'energia', 'abrangencia', ?, 1, 0, ?, ?)""",
                              (lud["criterio"], lud["fornecedor"], lud["empresa_id"], nome, lud["conta_contabil"], pid,
                               agora, agora)).lastrowid
            novos_serv.append(sid)
            db.audit(QUEM, "criou serviço/contrato", "contrato", sid, f"{lud['fornecedor']} · {nome} (rateio por unidade)")
        con.execute("UPDATE contrato SET ativo=0, atualizado_em=? WHERE id=36", (agora,))
        db.audit(QUEM, "desativou serviço", "contrato", 36, "Ludfor · Mercado de energia (todas as unidades) → dividido por unidade")
    con.execute("INSERT INTO config(chave, valor) VALUES ('migracao_padroes', ?) ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor",
                (json.dumps(dict(feito=1, padroes=criados, ligados=ligados, novos_servicos=novos_serv,
                                 ludfor=bool(lud), em=agora)),))
    con.commit()
    db.audit(QUEM, "migrou para rateios padrão", "rateio_padrao", None,
             f"{len(criados)} rateios padrão; {len(ligados)} serviços ligados (valores conferidos); {n_ts} CCs classificados")
    print(f"OK: {len(criados)} rateios padrão criados, {len(ligados)} serviços ligados (todos com valores idênticos), "
          f"{n_ts} centros de custo classificados, novos serviços: {novos_serv}")


def desfazer(con):
    estado = json.loads(db.cfg("migracao_padroes", "") or "{}")
    if not estado.get("feito"):
        print("Nada a desfazer.")
        return
    con.execute("UPDATE contrato SET padrao_id=NULL")
    for sid in estado.get("novos_servicos", []):
        if con.execute("SELECT 1 FROM rateio_servico WHERE contrato_id=?", (sid,)).fetchone():
            con.execute("UPDATE contrato SET ativo=0 WHERE id=?", (sid,))  # já tem rateio emitido: só desativa
        else:
            con.execute("DELETE FROM contrato WHERE id=?", (sid,))
    if estado.get("ludfor"):
        con.execute("UPDATE contrato SET ativo=1 WHERE id=36")
    con.execute("DELETE FROM rateio_padrao_cc")
    con.execute("DELETE FROM rateio_padrao")
    con.execute("DELETE FROM config WHERE chave='migracao_padroes'")
    con.commit()
    db.audit(QUEM, "desfez migração para rateios padrão", "rateio_padrao", None, "")
    print("Desfeito. (Tipo do setor dos CCs e tipos de custo foram mantidos; não afetam nenhum cálculo antigo.)")


if __name__ == "__main__":
    app = Flask(__name__)
    with app.app_context():
        c = db.get_db()
        desfazer(c) if "--desfazer" in sys.argv else aplicar(c)
