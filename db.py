"""Banco de dados (SQLite) do sistema de rateio."""
import os
import sqlite3
from datetime import datetime

from flask import g, has_app_context

DB_PATH = os.environ.get("RATEIO_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "rateio.db"))

SCHEMA = """
-- obras (reformas, construções) e recursos (fonte do dinheiro) para notas fiscais de obra
CREATE TABLE IF NOT EXISTS obra (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL UNIQUE,
    unidade_id INTEGER REFERENCES unidade(id),
    descricao TEXT,
    valor_previsto REAL,
    situacao TEXT DEFAULT 'andamento',   -- andamento / concluida
    ativo INTEGER DEFAULT 1,
    criado_em TEXT,
    atualizado_em TEXT
);
CREATE TABLE IF NOT EXISTS recurso (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL UNIQUE,
    descricao TEXT,
    valor_previsto REAL,
    ativo INTEGER DEFAULT 1,
    criado_em TEXT,
    atualizado_em TEXT
);

-- rateio padrão = tipo de custo + abrangência (unidades) + critério; os serviços das empresas usam um deles
CREATE TABLE IF NOT EXISTS tipo_custo (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL UNIQUE,
    ativo INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS rateio_padrao (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL UNIQUE,
    tipo_custo_id INTEGER REFERENCES tipo_custo(id),
    unidades TEXT,                 -- ids das unidades separados por vírgula ('' = todas)
    metodo TEXT NOT NULL DEFAULT 'percentual',
    escopo TEXT NOT NULL DEFAULT 'abrangencia',   -- 'abrangencia' (todos os CCs das unidades) ou 'lista'
    so_assistencial INTEGER DEFAULT 0,
    obs TEXT,
    pendencia TEXT,
    ativo INTEGER DEFAULT 1,
    criado_em TEXT,
    atualizado_em TEXT
);
CREATE TABLE IF NOT EXISTS rateio_padrao_cc (
    id INTEGER PRIMARY KEY,
    padrao_id INTEGER NOT NULL REFERENCES rateio_padrao(id) ON DELETE CASCADE,
    centro_id INTEGER NOT NULL REFERENCES centro_custo(id),
    peso REAL,
    descricao TEXT
);
CREATE INDEX IF NOT EXISTS ix_padrao_cc ON rateio_padrao_cc(padrao_id);

CREATE TABLE IF NOT EXISTS unidade (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL UNIQUE,
    sigla TEXT
);
CREATE TABLE IF NOT EXISTS centro_custo (
    id INTEGER PRIMARY KEY,
    codigo TEXT NOT NULL UNIQUE,
    nome TEXT NOT NULL,
    nome_planisa TEXT,
    unidade_id INTEGER REFERENCES unidade(id),
    area_m2 REAL DEFAULT 0,
    area_critica REAL DEFAULT 0,
    area_semicritica REAL DEFAULT 0,
    area_nao_critica REAL DEFAULT 0,
    potencia_kw REAL DEFAULT 0,
    horas_dia REAL DEFAULT 0,
    dias_mes REAL DEFAULT 0,
    qtd_ar INTEGER DEFAULT 0,
    ativo INTEGER DEFAULT 1,
    obs TEXT,
    atualizado_em TEXT
);
CREATE TABLE IF NOT EXISTS empresa (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL UNIQUE,
    razao_social TEXT,
    cnpj TEXT,
    contato TEXT,
    telefone TEXT,
    email TEXT,
    obs TEXT,
    ativo INTEGER DEFAULT 1,
    criado_em TEXT,
    atualizado_em TEXT
);
-- "contrato" = serviço contratado de uma empresa, com a sua própria regra de rateio
CREATE TABLE IF NOT EXISTS contrato (
    id INTEGER PRIMARY KEY,
    criterio TEXT,
    fornecedor TEXT NOT NULL,
    cnpj TEXT,
    objeto TEXT,
    conta_contabil TEXT,
    valor_mensal REAL DEFAULT 0,
    mes_reajuste TEXT,
    indice_reajuste TEXT,
    vigencia_inicio TEXT,
    vigencia_fim TEXT,
    metodo TEXT NOT NULL DEFAULT 'percentual',
    escopo TEXT NOT NULL DEFAULT 'lista',
    escopo_unidade_id INTEGER REFERENCES unidade(id),
    obs TEXT,
    pendencia TEXT,
    ativo INTEGER DEFAULT 1,
    criado_em TEXT,
    atualizado_em TEXT
);
CREATE TABLE IF NOT EXISTS contrato_cc (
    id INTEGER PRIMARY KEY,
    contrato_id INTEGER NOT NULL REFERENCES contrato(id) ON DELETE CASCADE,
    centro_id INTEGER NOT NULL REFERENCES centro_custo(id),
    peso REAL NOT NULL DEFAULT 0,
    descricao TEXT
);
CREATE INDEX IF NOT EXISTS ix_contrato_cc ON contrato_cc(contrato_id);
CREATE TABLE IF NOT EXISTS rateio (
    id INTEGER PRIMARY KEY,
    numero TEXT UNIQUE,
    contrato_id INTEGER REFERENCES contrato(id),
    criterio TEXT,
    fornecedor TEXT,
    conta_contabil TEXT,
    metodo TEXT,
    nf_numero TEXT,
    nf_data TEXT,
    competencia TEXT,
    valor_total REAL,
    observacao TEXT,
    status TEXT DEFAULT 'emitido',
    criado_por TEXT,
    criado_em TEXT,
    cancelado_por TEXT,
    cancelado_em TEXT,
    motivo_cancelamento TEXT
);
CREATE TABLE IF NOT EXISTS rateio_item (
    id INTEGER PRIMARY KEY,
    rateio_id INTEGER NOT NULL REFERENCES rateio(id) ON DELETE CASCADE,
    ordem INTEGER,
    cc_codigo TEXT,
    cc_nome TEXT,
    unidade TEXT,
    base REAL,
    percentual REAL,
    valor REAL
);
CREATE INDEX IF NOT EXISTS ix_rateio_item ON rateio_item(rateio_id);
-- cada nota (rateio) pode ter um ou mais serviços da mesma empresa, cada um com rateio próprio
CREATE TABLE IF NOT EXISTS rateio_servico (
    id INTEGER PRIMARY KEY,
    rateio_id INTEGER NOT NULL REFERENCES rateio(id) ON DELETE CASCADE,
    ordem INTEGER,
    contrato_id INTEGER REFERENCES contrato(id),
    criterio TEXT,
    servico TEXT,
    conta_contabil TEXT,
    metodo TEXT,
    valor REAL
);
CREATE INDEX IF NOT EXISTS ix_rateio_servico ON rateio_servico(rateio_id);
CREATE TABLE IF NOT EXISTS usuario (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL,
    login TEXT NOT NULL UNIQUE,
    email TEXT,
    senha_hash TEXT NOT NULL,
    perfil TEXT NOT NULL DEFAULT 'operador',
    ativo INTEGER DEFAULT 1,
    trocar_senha INTEGER DEFAULT 1,
    criado_em TEXT,
    ultimo_acesso TEXT
);
CREATE TABLE IF NOT EXISTS auditoria (
    id INTEGER PRIMARY KEY,
    quando TEXT,
    usuario TEXT,
    acao TEXT,
    entidade TEXT,
    entidade_id INTEGER,
    detalhe TEXT
);
CREATE TABLE IF NOT EXISTS anexo (
    id INTEGER PRIMARY KEY,
    rateio_id INTEGER NOT NULL REFERENCES rateio(id) ON DELETE CASCADE,
    nome_original TEXT,
    arquivo TEXT NOT NULL,
    tamanho INTEGER,
    enviado_por TEXT,
    enviado_em TEXT
);
CREATE TABLE IF NOT EXISTS nota_anexo (
    id INTEGER PRIMARY KEY,
    nota_id INTEGER NOT NULL REFERENCES nota_fiscal(id) ON DELETE CASCADE,
    nome_original TEXT,
    arquivo TEXT NOT NULL,
    tamanho INTEGER,
    enviado_por TEXT,
    enviado_em TEXT
);
CREATE INDEX IF NOT EXISTS ix_nota_anexo ON nota_anexo(nota_id);
CREATE TABLE IF NOT EXISTS config (
    chave TEXT PRIMARY KEY,
    valor TEXT
);
-- ===== Controle orçamentário: notas fiscais, protocolos =====
CREATE TABLE IF NOT EXISTS nf_categoria (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL UNIQUE,
    ativo INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS nota_fiscal (
    id INTEGER PRIMARY KEY,
    data_emissao TEXT NOT NULL,
    numero TEXT NOT NULL,
    fornecedor TEXT NOT NULL,
    empresa_id INTEGER REFERENCES empresa(id) ON DELETE SET NULL,
    categoria_id INTEGER REFERENCES nf_categoria(id),
    descricao TEXT,
    valor REAL NOT NULL DEFAULT 0,
    vencimento TEXT,
    tipo_doc TEXT DEFAULT 'contrato',
    oc_numero TEXT,
    data_protocolo TEXT,
    obs TEXT,
    situacao TEXT DEFAULT 'ok',
    modo_rateio TEXT,
    regra_contrato_id INTEGER REFERENCES contrato(id) ON DELETE SET NULL,
    rateio_id INTEGER REFERENCES rateio(id) ON DELETE SET NULL,
    protocolo_id INTEGER REFERENCES protocolo(id) ON DELETE SET NULL,
    criado_por TEXT,
    criado_em TEXT,
    atualizado_por TEXT,
    atualizado_em TEXT
);
CREATE INDEX IF NOT EXISTS ix_nf_emissao ON nota_fiscal(data_emissao);
CREATE INDEX IF NOT EXISTS ix_nf_protocolo ON nota_fiscal(data_protocolo);
CREATE TABLE IF NOT EXISTS nf_rateio (
    id INTEGER PRIMARY KEY,
    nf_id INTEGER NOT NULL REFERENCES nota_fiscal(id) ON DELETE CASCADE,
    ordem INTEGER,
    centro_id INTEGER REFERENCES centro_custo(id),
    cc_codigo TEXT,
    cc_nome TEXT,
    unidade TEXT,
    percentual REAL,
    valor REAL
);
CREATE INDEX IF NOT EXISTS ix_nf_rateio ON nf_rateio(nf_id);
CREATE TABLE IF NOT EXISTS protocolo (
    id INTEGER PRIMARY KEY,
    codigo TEXT NOT NULL UNIQUE,
    data_entrega TEXT,
    entregue_por TEXT,
    recebido_por TEXT,
    colunas TEXT,
    qtd INTEGER,
    total REAL,
    criado_por TEXT,
    criado_em TEXT
);
-- cópia dos dados de cada nota no momento do protocolo (a reimpressão sai idêntica)
CREATE TABLE IF NOT EXISTS protocolo_nf (
    id INTEGER PRIMARY KEY,
    protocolo_id INTEGER NOT NULL REFERENCES protocolo(id) ON DELETE CASCADE,
    nf_id INTEGER REFERENCES nota_fiscal(id) ON DELETE SET NULL,
    ordem INTEGER,
    dados TEXT
);
CREATE INDEX IF NOT EXISTS ix_protocolo_nf ON protocolo_nf(protocolo_id);
-- eventos avulsos do calendário (CCEE, feriados, lembretes)
CREATE TABLE IF NOT EXISTS calendario_evento (
    id INTEGER PRIMARY KEY,
    data TEXT NOT NULL,
    titulo TEXT NOT NULL,
    categoria TEXT NOT NULL DEFAULT 'lembrete',
    descricao TEXT,
    origem TEXT,
    criado_por TEXT,
    criado_em TEXT
);
CREATE INDEX IF NOT EXISTS ix_cal_evento ON calendario_evento(data);
-- tabela padrão: parâmetro de consumo de cada centro de custo por tipo (oxigênio %, vácuo %, energia kWh...)
CREATE TABLE IF NOT EXISTS param_tipo (
    id INTEGER PRIMARY KEY,
    nome TEXT NOT NULL UNIQUE,
    unidade TEXT NOT NULL DEFAULT '%',
    origem TEXT,
    ordem INTEGER DEFAULT 0,
    ativo INTEGER DEFAULT 1,
    atualizado_em TEXT
);
CREATE TABLE IF NOT EXISTS param_valor (
    tipo_id INTEGER NOT NULL REFERENCES param_tipo(id) ON DELETE CASCADE,
    centro_id INTEGER NOT NULL REFERENCES centro_custo(id) ON DELETE CASCADE,
    valor REAL NOT NULL,
    PRIMARY KEY (tipo_id, centro_id)
);
"""


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def connect(path=None):
    con = sqlite3.connect(path or DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA journal_mode=WAL")
    return con


def get_db():
    if not has_app_context():
        raise RuntimeError("sem contexto")
    if "db" not in g:
        g.db = connect()
    return g.db


def close_db(_exc=None):
    d = g.pop("db", None)
    if d is not None:
        d.close()


NOVAS_COLUNAS = {
    "contrato": [("empresa_id", "INTEGER REFERENCES empresa(id)"), ("servico", "TEXT"),
                 ("regra_de_id", "INTEGER REFERENCES contrato(id)"), ("dia_emissao", "INTEGER"),
                 ("padrao_id", "INTEGER REFERENCES rateio_padrao(id)")],
    "empresa": [("dia_emissao", "INTEGER"), ("contrato", "INTEGER DEFAULT 1")],  # 1 = tem contrato, 0 = sem contrato (O.C)
    "centro_custo": [("base_agua", "REAL"), ("tipo_setor", "TEXT")],  # assistencial / apoio / administrativo
    "rateio": [("empresa_id", "INTEGER REFERENCES empresa(id)"), ("empresa", "TEXT"), ("cnpj", "TEXT"),
               ("aprovado_por", "TEXT"), ("aprovado_em", "TEXT")],
    "rateio_item": [("servico_id", "INTEGER REFERENCES rateio_servico(id)")],
    # NF que gerou o próprio rateio (aba "Rateio" do lançamento de nota)
    "nota_fiscal": [("rateio_auto", "INTEGER DEFAULT 0"), ("competencia", "TEXT"),
                    ("obra_id", "INTEGER REFERENCES obra(id)"), ("recurso_id", "INTEGER REFERENCES recurso(id)"),
                    ("chave_acesso", "TEXT")],  # chave da NF-e/NFS-e lida do XML/PDF
}


def init_db(con=None):
    c = con or connect()
    c.executescript(SCHEMA)
    for tab, cols in NOVAS_COLUNAS.items():
        existentes = {r[1] for r in c.execute(f"PRAGMA table_info({tab})")}
        for nome, tipo in cols:
            if nome not in existentes:
                try:
                    c.execute(f"ALTER TABLE {tab} ADD COLUMN {nome} {tipo}")
                except sqlite3.OperationalError as e:  # outro processo do gunicorn criou ao mesmo tempo
                    if "duplicate column" not in str(e):
                        raise
    defaults = {
        "instituicao": "Hospital Erasto Gaertner",
        "setor": "Engenharia - Manutenção e Infraestrutura",
        "titulo_impresso": "Demonstrativo de Rateio de Custos",
        "rodape_impresso": "Documento gerado pelo Sistema de Gestão de Rateio.",
        "calendario_competencia": "mesma",  # "anterior": NF emitida no mês M refere-se à competência M-1
        "calendario_aviso_dias": "3",
    }
    for k, v in defaults.items():
        c.execute("INSERT OR IGNORE INTO config(chave, valor) VALUES (?,?)", (k, v))
    c.execute("INSERT OR IGNORE INTO nf_categoria(nome) SELECT 'Obras' WHERE EXISTS (SELECT 1 FROM nf_categoria)")
    if not c.execute("SELECT 1 FROM nf_categoria LIMIT 1").fetchone():
        for nome in ("Contratos", "Serviço", "Material", "Gases Medicinais", "Água", "Energia", "Obras"):
            c.execute("INSERT INTO nf_categoria(nome, ativo) VALUES (?,1)", (nome,))
    c.commit()
    if con is None:
        c.close()


def q(sql, args=(), one=False):
    cur = get_db().execute(sql, args)
    rows = cur.fetchall()
    return (rows[0] if rows else None) if one else rows


def scalar(sql, args=()):
    r = get_db().execute(sql, args).fetchone()
    return r[0] if r else None


def ex(sql, args=()):
    d = get_db()
    cur = d.execute(sql, args)
    d.commit()
    return cur.lastrowid


def cfg(chave, padrao=""):
    v = scalar("SELECT valor FROM config WHERE chave=?", (chave,))
    return v if v is not None else padrao


def audit(usuario, acao, entidade=None, entidade_id=None, detalhe=None):
    get_db().execute(
        "INSERT INTO auditoria(quando, usuario, acao, entidade, entidade_id, detalhe) VALUES (?,?,?,?,?,?)",
        (now(), usuario, acao, entidade, entidade_id, detalhe))
    get_db().commit()
