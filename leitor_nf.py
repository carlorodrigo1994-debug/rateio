"""Leitura automática de nota fiscal: XML (NF-e, NFS-e nacional, NFS-e ABRASF, CT-e) e PDF (DANFE / DANFSe).

ler_arquivo(bytes, nome) -> dict com os campos achados. Nada é gravado aqui.
XML: dados exatos. PDF: extração do texto + regras; os campos achados por regra vão em "conferir".
"""
import os
import re
import subprocess
import tempfile
from datetime import date

from defusedxml import ElementTree as DET


class ErroLeitura(Exception):
    pass


# ---------------------------------------------------------------- utilidades
def so_digitos(s):
    return re.sub(r"\D", "", s or "")


def cnpj_valido(d):
    d = so_digitos(d)
    if len(d) != 14 or len(set(d)) == 1:
        return False
    for n in (12, 13):
        s = sum(int(d[k]) * p for k, p in zip(range(n), ([5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2] if n == 12 else
                                                          [6, 5, 4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2])))
        dv = 11 - s % 11
        if (0 if dv >= 10 else dv) != int(d[n]):
            return False
    return True


def chave_nfe_valida(ch):
    """Chave de 44 dígitos (NF-e, CT-e, NFC-e): DV módulo 11."""
    if len(ch) != 44 or not ch.isdigit():
        return False
    pesos, s = [2, 3, 4, 5, 6, 7, 8, 9], 0
    for i, c in enumerate(reversed(ch[:43])):
        s += int(c) * pesos[i % 8]
    dv = 11 - s % 11
    return (0 if dv >= 10 else dv) == int(ch[43])


def data_iso(s):
    """'2026-03-10T10:00:00-03:00' / '2026-03-10' / '10/03/2026' -> '2026-03-10'."""
    s = (s or "").strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        y, mo, d = map(int, m.groups())
    else:
        m = re.match(r"(\d{2})/(\d{2})/(\d{4})", s)
        if not m:
            return None
        d, mo, y = map(int, m.groups())
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


def num_br(s):
    """'1.234,56' -> 1234.56 ; '1234.56' -> 1234.56"""
    s = (s or "").strip().replace("R$", "").replace(" ", "")
    if not s:
        return None
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def limpa(s, n=300):
    return re.sub(r"\s+", " ", (s or "").strip())[:n]


def resumo_itens(itens, n=300):
    itens = [limpa(i, 120) for i in itens if i and i.strip()]
    if not itens:
        return ""
    txt = itens[0] if len(itens) == 1 else "; ".join(itens[:3]) + (f" (+{len(itens) - 3} itens)" if len(itens) > 3 else "")
    return txt[:n]


# ---------------------------------------------------------------- XML
def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _filho(el, *caminho):
    """Busca por nome local (ignora namespace). caminho: nomes em sequência; cada passo procura em qualquer profundidade."""
    atual = el
    for nome in caminho:
        achou = None
        if atual is None:
            return None
        for x in atual.iter():
            if x is not atual and _local(x.tag) == nome:
                achou = x
                break
        atual = achou
    return atual


def _txt(el, *caminho):
    x = _filho(el, *caminho)
    return (x.text or "").strip() if x is not None and x.text else ""


def _todos(el, nome):
    return [x for x in el.iter() if _local(x.tag) == nome]


def ler_xml(dados):
    try:
        raiz = DET.fromstring(dados)
    except Exception:
        raise ErroLeitura("O arquivo XML está corrompido ou não é XML.")
    nomes = {_local(x.tag) for x in raiz.iter()}

    # ---------- NF-e / NFC-e ----------
    if "infNFe" in nomes:
        inf = _filho(raiz, "infNFe") if _local(raiz.tag) != "infNFe" else raiz
        ide, emit, tot = _filho(inf, "ide"), _filho(inf, "emit"), _filho(inf, "ICMSTot")
        chave = so_digitos(inf.get("Id")) or so_digitos(_txt(raiz, "chNFe"))
        venc = sorted(filter(None, (data_iso(_txt(d, "dVenc")) for d in _todos(inf, "dup"))))
        itens = [_txt(p, "xProd") for p in _todos(inf, "prod")]
        mod = _txt(ide, "mod")
        return dict(tipo="NFC-e" if mod == "65" else "NF-e", numero=_txt(ide, "nNF"), serie=_txt(ide, "serie"),
                    data_emissao=data_iso(_txt(ide, "dhEmi") or _txt(ide, "dEmi")),
                    cnpj=so_digitos(_txt(emit, "CNPJ") or _txt(emit, "CPF")),
                    razao_social=limpa(_txt(emit, "xNome"), 200), nome_fantasia=limpa(_txt(emit, "xFant"), 150),
                    valor=num_br(_txt(tot, "vNF")), vencimento=venc[0] if venc else None,
                    vencimentos=venc, descricao=resumo_itens(itens), n_itens=len(itens),
                    chave=chave if len(chave) == 44 else "", info=limpa(_txt(inf, "infCpl"), 500),
                    destinatario=limpa(_txt(_filho(inf, "dest"), "xNome"), 200),
                    cancelada=_txt(raiz, "cStat") in ("101", "135", "151", "155"))

    # ---------- NFS-e padrão nacional (ADN / gov.br) ----------
    if "infNFSe" in nomes:
        inf = _filho(raiz, "infNFSe") if _local(raiz.tag) != "infNFSe" else raiz
        emit = _filho(inf, "emit")
        dps = _filho(inf, "infDPS")
        chave = so_digitos(inf.get("Id"))
        desc = _txt(dps, "xDescServ") if dps is not None else ""
        liq = num_br(_txt(_filho(inf, "valores"), "vLiq"))
        valor = num_br(_txt(dps, "vServ") if dps is not None else "") or liq
        return dict(tipo="NFS-e", numero=_txt(inf, "nNFSe"), serie="",
                    data_emissao=data_iso((_txt(dps, "dhEmi") if dps is not None else "") or _txt(inf, "dhProc")),
                    cnpj=so_digitos(_txt(emit, "CNPJ") or _txt(emit, "CPF")),
                    razao_social=limpa(_txt(emit, "xNome"), 200), nome_fantasia=limpa(_txt(emit, "xFant"), 150),
                    valor=valor, valor_liquido=liq,
                    vencimento=None, vencimentos=[], descricao=limpa(desc), n_itens=1,
                    chave=chave if len(chave) == 50 else "", info="",
                    destinatario=limpa(_txt(_filho(dps, "toma"), "xNome"), 200) if dps is not None else "",
                    cancelada=False)

    # ---------- CT-e (frete) ----------
    if "infCte" in nomes:
        inf = _filho(raiz, "infCte") if _local(raiz.tag) != "infCte" else raiz
        ide, emit = _filho(inf, "ide"), _filho(inf, "emit")
        chave = so_digitos(inf.get("Id"))
        return dict(tipo="CT-e", numero=_txt(ide, "nCT"), serie=_txt(ide, "serie"),
                    data_emissao=data_iso(_txt(ide, "dhEmi")), cnpj=so_digitos(_txt(emit, "CNPJ")),
                    razao_social=limpa(_txt(emit, "xNome"), 200), nome_fantasia=limpa(_txt(emit, "xFant"), 150),
                    valor=num_br(_txt(_filho(inf, "vPrest"), "vTPrest")), vencimento=None, vencimentos=[],
                    descricao=limpa("Frete — " + _txt(ide, "natOp")), n_itens=1,
                    chave=chave if len(chave) == 44 else "", info="", destinatario="", cancelada=False)

    # ---------- NFS-e ABRASF (modelo usado por muitas prefeituras) ----------
    if "InfNfse" in nomes or "Nfse" in nomes or "CompNfse" in nomes:
        inf = _filho(raiz, "InfNfse") if _local(raiz.tag) != "InfNfse" else raiz
        if inf is None:
            inf = raiz
        prest = _filho(inf, "PrestadorServico")
        if prest is None:
            prest = _filho(inf, "Prestador")
        ident = _filho(inf, "IdentificacaoPrestador")
        cnpj = so_digitos(_txt(prest, "Cnpj") if prest is not None else "") or \
            so_digitos(_txt(ident, "Cnpj") if ident is not None else "") or so_digitos(_txt(inf, "Cnpj"))
        valores = _filho(inf, "Valores")
        base = valores if valores is not None else inf
        liq = num_br(_txt(base, "ValorLiquidoNfse"))
        valor = num_br(_txt(base, "ValorServicos")) or liq
        return dict(tipo="NFS-e", numero=_txt(inf, "Numero"), serie="",
                    data_emissao=data_iso(_txt(inf, "DataEmissao") or _txt(inf, "DataEmissaoRps")),
                    cnpj=cnpj, razao_social=limpa(_txt(prest, "RazaoSocial") if prest is not None else "", 200),
                    nome_fantasia=limpa(_txt(prest, "NomeFantasia") if prest is not None else "", 150),
                    valor=valor, valor_liquido=liq, vencimento=None, vencimentos=[],
                    descricao=limpa(_txt(inf, "Discriminacao")),
                    n_itens=1, chave="", info="", destinatario=limpa(_txt(_filho(inf, "Tomador"), "RazaoSocial"), 200)
                    if _filho(inf, "Tomador") is not None else "", cancelada=False,
                    codigo_verificacao=_txt(inf, "CodigoVerificacao"))

    raise ErroLeitura("Não reconheci este XML como nota fiscal (NF-e, NFS-e ou CT-e). "
                      "Confira se é o XML da nota e não outro arquivo.")


# ---------------------------------------------------------------- PDF
RE_DATA = r"(\d{2}/\d{2}/\d{4})"
RE_VALOR = r"(?:R\$\s*)?(\d{1,3}(?:\.\d{3})*,\d{2})"
RE_CNPJ = r"\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}"


def texto_pdf(dados):
    with tempfile.TemporaryDirectory() as tmp:
        arq = os.path.join(tmp, "nota.pdf")
        with open(arq, "wb") as fh:
            fh.write(dados)
        try:
            r = subprocess.run(["pdftotext", "-layout", "-l", "3", "-enc", "UTF-8", arq, "-"],
                               capture_output=True, timeout=25)
        except subprocess.TimeoutExpired:
            raise ErroLeitura("O PDF demorou demais para ser lido.")
        if r.returncode != 0:
            raise ErroLeitura("Não consegui abrir o PDF (arquivo protegido ou corrompido).")
        return r.stdout.decode("utf-8", "replace")


def _depois(txt, rotulos, padrao, janela=220):
    """Primeiro `padrao` que aparece logo depois de algum dos rótulos (na mesma linha ou nas seguintes)."""
    for rot in rotulos:
        for m in re.finditer(rot, txt, re.I):
            achou = re.search(padrao, txt[m.end():m.end() + janela])
            if achou:
                return achou.group(1)
    return None


def _valor_na_coluna(txt, rotulo):
    """Em PDFs em formato de tabela (pdftotext -layout) o valor fica na linha de baixo, na mesma coluna do rótulo."""
    linhas = txt.splitlines()
    for i, ln in enumerate(linhas):
        m = re.search(rotulo, ln, re.I)
        if not m:
            continue
        for prox in linhas[i + 1:i + 4]:
            for v in re.finditer(RE_VALOR, prox):
                if abs(v.start() - m.start()) <= 25 or v.start() <= m.end() + 25 and v.end() >= m.start():
                    return v.group(1)
    return None


def ler_pdf(dados):
    txt = texto_pdf(dados)
    if len(re.sub(r"\s", "", txt)) < 40:
        raise ErroLeitura("Este PDF é uma imagem (nota escaneada ou foto) — não dá para ler o texto. "
                          "Use o XML da nota ou preencha à mão.")
    plano = re.sub(r"[ \t]+", " ", txt)
    r = dict(tipo="", numero="", serie="", data_emissao=None, cnpj="", razao_social="", nome_fantasia="",
             valor=None, vencimento=None, vencimentos=[], descricao="", n_itens=0, chave="", info="",
             destinatario="", cancelada=bool(re.search(r"\bCANCELAD[AO]\b", plano)))

    # chave de acesso: NF-e/CT-e (44 dígitos) ou NFS-e nacional (50 dígitos)
    for m in re.finditer(r"(?<!\d)((?:\d[ .]?){44,50})(?!\d)", plano):
        d = so_digitos(m.group(1))
        if len(d) == 44 and chave_nfe_valida(d):
            r["chave"] = d
            r["tipo"] = {"57": "CT-e", "65": "NFC-e"}.get(d[20:22], "NF-e")
            r["cnpj"], r["serie"], r["numero"] = d[6:20], str(int(d[22:25])), str(int(d[25:34]))
            break
        if len(d) == 50 and cnpj_valido(d[9:23]):
            r["chave"], r["tipo"] = d, "NFS-e"
            r["cnpj"], r["numero"] = d[9:23], str(int(d[23:36]))
            break
    if not r["tipo"]:
        r["tipo"] = "NFS-e" if re.search(r"NFS-?e|Nota Fiscal (?:Eletr[ôo]nica )?de Servi[çc]o|Prestador", plano, re.I) \
            else ("NF-e" if re.search(r"DANFE", plano, re.I) else "Nota fiscal")

    # número
    if not r["numero"]:
        n = _depois(plano, [r"N[úu]mero da NFS-?e", r"N[ºo°]\.? da NFS-?e", r"N[úu]mero da Nota", r"NFS-?e\s*N[ºo°]",
                            r"\bN[ºo°]\.?\s*(?=\d)", r"\bN[úu]mero\b"], r"(\d[\d.]{0,14})", 60)
        if n:
            r["numero"] = str(int(so_digitos(n))) if so_digitos(n) else ""

    # data de emissão
    r["data_emissao"] = data_iso(_depois(plano, [r"Data (?:e Hora )?(?:da |de )?Emiss[ãa]o", r"Emitida em",
                                                 r"DATA DA EMISS[ÃA]O", r"Emiss[ãa]o"], RE_DATA, 160) or "")
    if not r["data_emissao"]:
        m = re.search(RE_DATA, plano)
        r["data_emissao"] = data_iso(m.group(1)) if m else None

    # valor total
    v = None
    for rot in [r"VALOR TOTAL DA NOTA", r"VALOR TOTAL DA NFS-?e", r"Valor Total do Servi[çc]o", r"Valor do Servi[çc]o",
                r"VALOR TOTAL DOS SERVI[ÇC]OS", r"VALOR TOTAL", r"Valor L[íi]quido da NFS-?e", r"Valor L[íi]quido"]:
        v = _valor_na_coluna(txt, rot) or _depois(plano, [rot], RE_VALOR, 120)
        if v:
            break
    r["valor"] = num_br(v) if v else None
    liq = _depois(plano, [r"Valor L[íi]quido(?: da NFS-?e)?"], RE_VALOR, 120)
    r["valor_liquido"] = num_br(liq) if liq else None

    # vencimento(s)
    venc = _depois(plano, [r"Vencimento", r"VENC\.?"], RE_DATA, 80)
    r["vencimento"] = data_iso(venc) if venc else None

    # CNPJ do emitente/prestador: o da chave; senão o primeiro CNPJ válido do documento
    if not r["cnpj"]:
        bloco = plano
        m = re.search(r"(PRESTADOR|EMITENTE)", plano, re.I)
        if m:
            bloco = plano[m.start():]
        for c in re.findall(RE_CNPJ, bloco) + re.findall(RE_CNPJ, plano):
            if cnpj_valido(c):
                r["cnpj"] = so_digitos(c)
                break

    # nome do emitente
    nome = None
    m = re.search(r"RECEBEMOS DE\s+(.+?)\s+OS PRODUTOS", plano, re.I | re.S)
    if m:
        nome = m.group(1)
    if not nome:
        nome = _depois(plano, [r"(?:Nome|Raz[ãa]o Social)\s*/\s*Nome Empresarial", r"Raz[ãa]o Social\s*:?",
                               r"Nome\s*/\s*Raz[ãa]o Social\s*:?"], r"\s*([^\n]{3,120})", 140)
    r["razao_social"] = limpa(nome, 200) if nome else ""

    # descrição do serviço (NFS-e)
    d = _depois(txt, [r"Discrimina[çc][ãa]o dos Servi[çc]os", r"Descri[çc][ãa]o do Servi[çc]o", r"DISCRIMINA[ÇC][ÃA]O"],
                r"\s*([^\n]{5,300})", 400)
    r["descricao"] = limpa(d) if d else ""
    return r, txt


# ---------------------------------------------------------------- entrada
def tipo_arquivo(dados, nome):
    if dados[:4] == b"%PDF":
        return "pdf"
    cab = dados[:200].lstrip(b"\xef\xbb\xbf \r\n\t")
    if cab.startswith(b"<"):
        return "xml"
    return None


def ler_arquivo(dados, nome=""):
    """Devolve dict: origem ('xml'|'pdf'), campos..., conferir (lista de campos achados por regra)."""
    t = tipo_arquivo(dados, nome)
    if t == "xml":
        r = ler_xml(dados)
        r.update(origem="xml", conferir=[])
    elif t == "pdf":
        r, _ = ler_pdf(dados)
        r.update(origem="pdf", conferir=[k for k in ("numero", "data_emissao", "valor", "razao_social", "descricao",
                                                     "vencimento") if r.get(k)])
    else:
        raise ErroLeitura("Envie o XML ou o PDF da nota fiscal.")
    if r.get("cnpj") and len(r["cnpj"]) == 14 and not cnpj_valido(r["cnpj"]):
        r["cnpj"] = ""
    r["formato"] = t
    return r
