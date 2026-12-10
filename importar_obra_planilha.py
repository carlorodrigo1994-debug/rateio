"""Importa a planilha 'Acompanhamento custos Medicina Nuclear' (aba Geral) como notas de obra.
Uso: python importar_obra_planilha.py ARQUIVO.xlsx   |   python importar_obra_planilha.py --desfazer"""
import sys, datetime, openpyxl
import db
from flask import Flask

MARCA = "importação planilha Medicina Nuclear"
OBRA = "Medicina Nuclear"
REC = {"BRDE": "BRDE Medicina Nuclear", "Próprio": "Recurso próprio"}


def main():
    app = Flask(__name__)
    with app.app_context():
        con = db.get_db()
        if sys.argv[1] == "--desfazer":
            n = con.execute("DELETE FROM nota_fiscal WHERE criado_por=?", (MARCA,)).rowcount
            con.commit(); db.audit("Sistema", "desfez importação", "obra", None, f"{n} notas removidas ({MARCA})")
            print("removidas", n); return
        if db.scalar("SELECT COUNT(*) FROM nota_fiscal WHERE criado_por=?", (MARCA,)):
            sys.exit("Planilha já importada (use --desfazer antes).")
        agora = db.now()
        obra = db.scalar("SELECT id FROM obra WHERE nome=?", (OBRA,))
        cat = db.scalar("SELECT id FROM nf_categoria WHERE nome='Obras'")
        rid = {}
        for k, nome in REC.items():
            r = db.scalar("SELECT id FROM recurso WHERE nome=?", (nome,))
            if not r:
                r = con.execute("INSERT INTO recurso(nome, ativo, criado_em, atualizado_em) VALUES (?,1,?,?)",
                                (nome, agora, agora)).lastrowid
            rid[k] = r
        con.execute("""UPDATE recurso SET valor_previsto=14658300, descricao=COALESCE(descricao,
                       'Contrato BRDE 51 — R$ 10.208.300,00 + R$ 4.450.000,00 (out/2026), conforme aba Recurso da planilha')
                       WHERE id=? AND valor_previsto IS NULL""", (rid["BRDE"],))
        ws = openpyxl.load_workbook(sys.argv[1], data_only=True)["Geral"]
        vistos, total, n = {}, 0, 0
        for i, r in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            data, serv, forn, nf, valor, oc, obs, rec = r[:8]
            if not forn or valor in (None, "") or not nf:
                continue
            avisos = []
            if isinstance(data, (int, float)):
                data = datetime.datetime(1899, 12, 30) + datetime.timedelta(days=int(data))
                avisos.append("data convertida do nº de série do Excel")
            if data.year < 2000:
                avisos.append(f"data inválida na planilha ({data:%d/%m/%Y}) — gravada 24/08/2026, conferir")
                data = datetime.datetime(2026, 8, 24)
            elif data < datetime.datetime(2025, 6, 1):
                avisos.append(f"data {data:%d/%m/%Y} fora do período da obra — conferir (seria 2026?)")
            chave = (str(nf).strip(), str(forn).strip().lower()[:8], valor)
            if chave in vistos:
                avisos.append(f"mesma NF/fornecedor/valor da linha {vistos[chave]} — possível duplicidade, conferir")
            vistos.setdefault(chave, i)
            oc_txt = str(oc).strip() if oc is not None else ""
            e_oc = oc_txt.isdigit()
            partes = [x for x in [str(obs).strip() if obs not in (None, "") else "",
                                  "" if e_oc else oc_txt, f"planilha linha {i}"] + avisos if x]
            con.execute("""INSERT INTO nota_fiscal(data_emissao, numero, fornecedor, categoria_id, descricao, valor, tipo_doc,
                           oc_numero, obs, situacao, obra_id, recurso_id, criado_por, criado_em, atualizado_em)
                           VALUES (?,?,?,?,?,?,?,?,?, 'ok', ?,?,?,?,?)""",
                        (data.strftime("%Y-%m-%d"), str(nf).strip(), str(forn).strip(), cat, str(serv or "").strip() or None,
                         round(float(valor), 2), "oc" if e_oc else "contrato", oc_txt if e_oc else "",
                         " · ".join(partes), obra, rid.get((rec or "").strip()), MARCA, agora, agora))
            n += 1; total += valor
            if avisos: print(f"linha {i}: NF {nf} {forn} R$ {valor} -> " + "; ".join(avisos))
        con.commit()
        db.audit("Thiago Augusto Dranka (via Claude)", "importou planilha", "obra", obra, f"{n} notas, R$ {total:,.2f} ({MARCA})")
        print("importadas", n, "total", round(total, 2))


if __name__ == "__main__":
    main()
