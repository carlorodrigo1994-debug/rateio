"""DESFAZ o módulo de notas fiscais: apaga SOMENTE as tabelas novas (notas, rateio das notas, protocolos, categorias).
Não mexe em rateios, empresas, serviços nem centros de custo.  Faça backup antes!
Uso: .venv/bin/python desfazer_notas.py --confirmo
"""
import sys

import db

if "--confirmo" not in sys.argv:
    sys.exit("Isto apaga todas as notas fiscais e protocolos. Rode com --confirmo para continuar.")
con = db.connect()
con.execute("PRAGMA foreign_keys=OFF")
for t in ("protocolo_nf", "nf_rateio", "nota_anexo", "nota_fiscal", "protocolo", "nf_categoria", "obra", "recurso"):
    con.execute(f"DROP TABLE IF EXISTS {t}")
con.execute("DELETE FROM config WHERE chave LIKE 'seq_protocolo_%' OR chave LIKE 'protocolo_colunas_%'")
con.commit()
print("Tabelas do módulo de notas removidas. (Para não recriá-las, volte também o código do backup.)")
