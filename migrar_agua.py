"""Ativa a aba 'Rateio de água': copia a área (m²) como base inicial e liga o A1 (Sanepar) a ela.

Só age se nenhum CC tiver base de água ainda (idempotente). Resultado do A1 fica igual ao de antes.
"""
import db


def migrar(con):
    db.init_db(con)
    if con.execute("SELECT COUNT(*) FROM centro_custo WHERE COALESCE(base_agua,0)>0").fetchone()[0]:
        return 0, 0
    n = con.execute("UPDATE centro_custo SET base_agua=area_m2 WHERE COALESCE(area_m2,0)>0").rowcount
    con.execute("INSERT INTO config(chave, valor) VALUES ('agua_unidade','m² (provisório)') "
                "ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor")
    a = con.execute("""UPDATE contrato SET metodo='agua', pendencia=?, atualizado_em=? WHERE criterio='A1' AND metodo='area'""",
                    ("Rateio de água ainda provisório: a base de cada CC foi preenchida com a área (m²). "
                     "Ajuste em Centros de custo → Rateio de água.", db.now())).rowcount
    con.execute("INSERT INTO auditoria(quando, usuario, acao, entidade, detalhe) VALUES (?,?,?,?,?)",
                (db.now(), "sistema", "criou rateio de água", "centro_custo",
                 f"base de água inicial = área (m²) em {n} CC; A1 ligado à aba de água: {a}"))
    con.commit()
    return n, a


if __name__ == "__main__":
    n, a = migrar(db.connect())
    print(f"OK: {n} CC com base de água inicial (= m²); serviço A1 ligado à aba de água: {'sim' if a else 'não'}")
