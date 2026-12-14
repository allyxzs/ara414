#!/usr/bin/env python3
"""ARA 414 — Trilho: auditor local de migrações de banco de dados.

Lê uma pasta de migrações (arquivos numerados, em geral ``.sql``) e confere,
só pelo texto — **nenhum SQL é executado, nenhum banco é acessado**:

- ordem e numeração (lacunas, duplicatas, ordem lexicográfica × numérica);
- reversibilidade (arquivo ``down`` pareado ou seção ``-- migrate:down``);
- operações destrutivas (``DROP``/``TRUNCATE``/``DELETE`` e ``UPDATE`` sem
  ``WHERE``), ignorando comentários e literais de texto;
- transações (``BEGIN``/``COMMIT``) e nomes fora do padrão da pasta.

Python 3, somente biblioteca padrão, 100% local: o servidor escuta apenas em
``127.0.0.1:4140`` e a leitura é da pasta indicada na própria máquina.

A demo é determinística: um conjunto embutido de migrações de exemplo passa
pelo mesmo analisador da varredura real.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape as xml_escape

VERSAO = "1.0.0"
PORTA_PADRAO = 4140
HOST = "127.0.0.1"
SLOGAN = "Nenhuma migração fora do trilho."
EXTENSOES = {".sql", ".py", ".js", ".ts", ".rb"}
LIMITE_BYTES = 2_000_000

SEVERIDADES = ("erro", "aviso", "info")
PESOS = {"erro": 10, "aviso": 4, "info": 1}

# ------------------------------------------------------------------- nomes

_RE_FLYWAY = re.compile(
    r"^V(\d+)__(.+?)(?:\.(up|down))?(\.[A-Za-z0-9]+)$")
_RE_NUMERADO = re.compile(r"^(\d+)([_\-. ]+)(.+?)(\.[A-Za-z0-9]+)$")
_RE_SO_NUMERO = re.compile(r"^(\d+)(\.[A-Za-z0-9]+)$")
_RE_DIRECAO = re.compile(
    r"(?:[._\-](up|down|rollback|revert|undo))$", re.IGNORECASE)
_DIRECOES_DOWN = {"down", "rollback", "revert", "undo"}


def analisar_nome(nome):
    """Decompõe o nome de um arquivo de migração.

    Devolve dict com numero (int|None), largura, slug, direcao
    ('up'|'down'|None), estilo ('flyway'|'numerado'|None) e problemas
    de forma detectáveis só pelo nome (sem comparar com a pasta).
    """
    base = Path(nome).name
    info = {"nome": base, "numero": None, "largura": 0, "slug": "",
            "direcao": None, "estilo": None, "separador": None,
            "problemas": []}
    m = _RE_FLYWAY.match(base)
    if m:
        info.update(numero=int(m.group(1)), largura=len(m.group(1)),
                    slug=m.group(2), direcao=m.group(3), estilo="flyway",
                    separador="__")
    else:
        m = _RE_NUMERADO.match(base)
        if m:
            info.update(numero=int(m.group(1)), largura=len(m.group(1)),
                        slug=m.group(3), estilo="numerado",
                        separador=m.group(2))
        else:
            m = _RE_SO_NUMERO.match(base)
            if m:
                info.update(numero=int(m.group(1)), largura=len(m.group(1)),
                            slug="", estilo="numerado", separador=None)
    if info["numero"] is None:
        info["problemas"].append("sem prefixo numérico")
        return info
    slug = info["slug"]
    d = _RE_DIRECAO.search(slug)
    if d and info["direcao"] is None:
        palavra = d.group(1).lower()
        info["direcao"] = "down" if palavra in _DIRECOES_DOWN else "up"
        slug = slug[:d.start()]
        info["slug"] = slug
    if not slug:
        info["problemas"].append("sem nome descritivo após o número")
    if " " in base:
        info["problemas"].append("contém espaços")
    if slug and slug != slug.lower():
        info["problemas"].append("nome descritivo com maiúsculas")
    if slug and not re.fullmatch(r"[A-Za-z0-9_\-]+", slug):
        info["problemas"].append("caracteres fora de [a-z0-9_-] no nome")
    if info["separador"] not in (None, "_", "__"):
        info["problemas"].append(
            "separador %r em vez de '_'" % info["separador"])
    return info


def eh_timestamp(numero, largura):
    """Números com 12+ dígitos são tratados como carimbo de data/hora."""
    return largura >= 12 or (numero is not None and numero >= 10 ** 11)


# ------------------------------------------------------------- texto / SQL

_RE_COMENTARIO_LINHA = re.compile(r"--[^\n]*")
_RE_COMENTARIO_BLOCO = re.compile(r"/\*.*?\*/", re.DOTALL)
_RE_LITERAL = re.compile(r"'(?:[^']|'')*'")
_RE_MARCADOR = re.compile(
    r"^\s*--\s*(?:migrate\s*:\s*)?(up|down|rollback|revert)\b", re.IGNORECASE)


def limpar_sql(texto):
    """Remove comentários e literais, preservando quebras de linha.

    Assim um ``DROP`` citado num comentário ou dentro de uma string não
    vira falso positivo, e os números de linha continuam válidos.
    """
    def apaga(m):
        return "".join("\n" if c == "\n" else " " for c in m.group(0))
    texto = _RE_COMENTARIO_BLOCO.sub(apaga, texto)
    texto = _RE_COMENTARIO_LINHA.sub(apaga, texto)
    texto = _RE_LITERAL.sub(apaga, texto)
    return texto


def secoes(texto):
    """Divide o arquivo em trechos (direcao, texto) pelos marcadores.

    Reconhece ``-- migrate:up`` / ``-- migrate:down`` (dbmate/golang-migrate
    de arquivo único) e ``-- down`` / ``-- rollback``. Sem marcador, devolve
    um único trecho com direção None.
    """
    trechos = []
    direcao = None
    linhas = []
    achou = False
    for linha in texto.splitlines(keepends=True):
        m = _RE_MARCADOR.match(linha)
        if m:
            achou = True
            if linhas:
                trechos.append((direcao, "".join(linhas)))
            palavra = m.group(1).lower()
            direcao = "down" if palavra in _DIRECOES_DOWN else "up"
            linhas = []
        else:
            linhas.append(linha)
    if linhas or not trechos:
        trechos.append((direcao, "".join(linhas)))
    return trechos if achou else [(None, texto)]


def _linha_de(texto, pos):
    return texto.count("\n", 0, pos) + 1


# (padrão, código, severidade na subida, rótulo da operação)
_DESTRUTIVAS = [
    (re.compile(r"\bDROP\s+(?:TABLE|DATABASE|SCHEMA)\b", re.I),
     "drop_estrutura", "erro", "DROP de tabela/banco/schema"),
    (re.compile(r"\bALTER\s+TABLE\b[^;]*\bDROP\s+(?:COLUMN\s+)?\w", re.I),
     "drop_coluna", "erro", "DROP de coluna"),
    (re.compile(r"\bTRUNCATE\b", re.I),
     "truncate", "erro", "TRUNCATE"),
    (re.compile(r"\bDROP\s+(?:INDEX|VIEW|SEQUENCE|TYPE|FUNCTION|TRIGGER)\b",
                re.I),
     "drop_objeto", "aviso", "DROP de índice/view/objeto"),
]
_RE_DELETE = re.compile(r"\bDELETE\s+FROM\b", re.I)
_RE_UPDATE = re.compile(r"\bUPDATE\s+\w", re.I)
_RE_WHERE = re.compile(r"\bWHERE\b", re.I)
_RE_WHERE_TAUTOLOGIA = re.compile(
    r"\bWHERE\s+(?:1\s*=\s*1|TRUE|1)\b", re.I)
_RE_CREATE = re.compile(
    r"\bCREATE\s+(?:UNIQUE\s+)?(TABLE|INDEX|VIEW)\s+(IF\s+NOT\s+EXISTS\s+)?",
    re.I)
_RE_CREATE_OR_REPLACE = re.compile(r"\bCREATE\s+OR\s+REPLACE\b", re.I)
_RE_BEGIN = re.compile(
    r"\b(?:BEGIN(?:\s+(?:TRANSACTION|WORK))?|START\s+TRANSACTION)\b", re.I)
_RE_COMMIT = re.compile(r"\b(?:COMMIT|END\s+TRANSACTION)\b", re.I)
_OPERACOES = [
    (re.compile(r"\bCREATE\s+(?:UNIQUE\s+)?TABLE\b", re.I), "CREATE TABLE"),
    (re.compile(r"\bCREATE\s+(?:UNIQUE\s+)?INDEX\b", re.I), "CREATE INDEX"),
    (re.compile(r"\bALTER\s+TABLE\b", re.I), "ALTER TABLE"),
    (re.compile(r"\bDROP\s+TABLE\b", re.I), "DROP TABLE"),
    (re.compile(r"\bDROP\s+INDEX\b", re.I), "DROP INDEX"),
    (re.compile(r"\bINSERT\s+INTO\b", re.I), "INSERT"),
    (re.compile(r"\bUPDATE\s+\w", re.I), "UPDATE"),
    (re.compile(r"\bDELETE\s+FROM\b", re.I), "DELETE"),
    (re.compile(r"\bTRUNCATE\b", re.I), "TRUNCATE"),
]


def comandos_de(texto_limpo):
    """Comandos separados por ';' (divisão simples, sem executar nada)."""
    return [c.strip() for c in texto_limpo.split(";") if c.strip()]


def analisar_conteudo(nome, texto, direcao_arquivo):
    """Analisa o texto de um arquivo; devolve métricas + achados locais."""
    achados = []

    def add(codigo, severidade, mensagem, linha=None):
        achados.append({"codigo": codigo, "severidade": severidade,
                        "arquivo": nome, "linha": linha,
                        "mensagem": mensagem})

    trechos = secoes(texto)
    tem_secao_down = any(d == "down" for d, _ in trechos)
    limpo_total = limpar_sql(texto)
    comandos = comandos_de(limpo_total)
    operacoes = []
    for padrao, rotulo in _OPERACOES:
        if padrao.search(limpo_total) and rotulo not in operacoes:
            operacoes.append(rotulo)

    if not comandos:
        add("arquivo_vazio", "erro",
            "Arquivo sem nenhum comando SQL (vazio ou só comentários).")
        return {"linhas": len(texto.splitlines()), "comandos": 0,
                "operacoes": operacoes, "transacao": "ausente",
                "tem_secao_down": tem_secao_down, "achados": achados}

    # --- destrutivas e idempotência, trecho a trecho (up × down)
    for direcao_trecho, trecho in trechos:
        direcao = direcao_trecho or direcao_arquivo or "up"
        limpo = limpar_sql(trecho)
        base_linha = _linha_de(texto, texto.find(trecho)) - 1 if trecho else 0
        for padrao, codigo, severidade, rotulo in _DESTRUTIVAS:
            for m in padrao.finditer(limpo):
                if direcao == "down":
                    # Derrubar na volta é a reversão esperada: só registra
                    # a operação, sem achado.
                    continue
                add(codigo, severidade,
                    "%s na migração de subida — perda de dados/estrutura "
                    "sem volta pelo próprio arquivo." % rotulo,
                    base_linha + _linha_de(limpo, m.start()))
        for comando in comandos_de(limpo):
            pos = limpo.find(comando[:40]) if comando else 0
            linha = base_linha + _linha_de(limpo, max(pos, 0))
            if _RE_DELETE.search(comando):
                if not _RE_WHERE.search(comando):
                    add("delete_sem_where",
                        "erro" if direcao != "down" else "aviso",
                        "DELETE sem WHERE apaga todas as linhas da tabela.",
                        linha)
                elif _RE_WHERE_TAUTOLOGIA.search(comando):
                    add("where_tautologico", "aviso",
                        "DELETE com WHERE sempre verdadeiro (1=1/TRUE).",
                        linha)
            if _RE_UPDATE.search(comando) and not _RE_WHERE.search(comando):
                add("update_sem_where", "aviso",
                    "UPDATE sem WHERE reescreve todas as linhas da tabela.",
                    linha)
        if direcao != "down":
            for m in _RE_CREATE.finditer(limpo):
                if not m.group(2) and not _RE_CREATE_OR_REPLACE.search(
                        limpo[max(0, m.start() - 20):m.start() + 30]):
                    add("create_sem_if_not_exists", "info",
                        "CREATE %s sem IF NOT EXISTS — rodar de novo "
                        "quebra (não é idempotente)." % m.group(1).upper(),
                        base_linha + _linha_de(limpo, m.start()))

    # --- transação
    begins = len(_RE_BEGIN.findall(limpo_total))
    commits = len(_RE_COMMIT.findall(limpo_total))
    if begins and commits >= begins:
        transacao = "completa"
    elif begins and commits < begins:
        transacao = "aberta"
        add("transacao_aberta", "erro",
            "BEGIN sem COMMIT correspondente — a transação fica aberta "
            "ou depende de quem executa fechar.")
    elif commits and not begins:
        transacao = "commit_sem_begin"
        add("commit_sem_begin", "aviso",
            "COMMIT sem BEGIN no arquivo — depende da transação de quem "
            "executa a migração.")
    else:
        transacao = "ausente"
        if len(comandos) >= 2:
            add("sem_transacao", "aviso",
                "%d comandos sem BEGIN/COMMIT — se um falhar no meio, os "
                "anteriores já valeram (salvo se a ferramenta envolver "
                "tudo numa transação)." % len(comandos))
        elif len(comandos) == 1:
            add("sem_transacao", "info",
                "Comando único sem BEGIN/COMMIT explícito.")

    linhas = len(texto.splitlines())
    if linhas > 500:
        add("migracao_longa", "aviso",
            "Migração com %d linhas — considere dividir em passos menores "
            "e revisáveis." % linhas)

    return {"linhas": linhas, "comandos": len(comandos),
            "operacoes": operacoes, "transacao": transacao,
            "tem_secao_down": tem_secao_down, "achados": achados}


# ------------------------------------------------------------- o conjunto

def _hora(numero, largura):
    """Número da migração como horário do quadro: 0007 -> '00:07'."""
    if numero is None:
        return "--:--"
    if eh_timestamp(numero, largura):
        s = str(numero)
        return "%s:%s" % (s[-6:-4] or "00", s[-4:-2] or "00")
    return "%02d:%02d" % (numero // 100, numero % 100)


def analisar_arquivos(arquivos, origem="exemplo"):
    """Analisa [(nome, texto), ...] e devolve o relatório completo.

    É o mesmo caminho para a demo embutida, para a pasta real e para a
    API — nenhum SQL é executado, só lido como texto.
    """
    achados = []

    def add(codigo, severidade, mensagem, arquivo=None, numero=None,
            linha=None):
        achados.append({"codigo": codigo, "severidade": severidade,
                        "arquivo": arquivo, "numero": numero,
                        "linha": linha, "mensagem": mensagem})

    registros = []
    for nome, texto in arquivos:
        nome = Path(nome).name
        info = analisar_nome(nome)
        conteudo = analisar_conteudo(nome, texto, info["direcao"])
        reg = dict(info)
        reg.update(conteudo)
        registros.append(reg)
        for a in conteudo["achados"]:
            add(a["codigo"], a["severidade"], a["mensagem"],
                arquivo=nome, numero=info["numero"], linha=a["linha"])

    numerados = [r for r in registros if r["numero"] is not None]
    sem_numero = [r for r in registros if r["numero"] is None]
    for r in sem_numero:
        add("nome_fora_do_padrao", "erro",
            "Nome fora do padrão: %s. Esperado algo como "
            "'0007_descricao.up.sql' ou 'V7__descricao.sql' — sem número, "
            "a ordem de execução é ambígua." % "; ".join(r["problemas"]),
            arquivo=r["nome"])

    # largura dominante entre os sequenciais (timestamps ficam de fora)
    sequenciais = [r for r in numerados
                   if not eh_timestamp(r["numero"], r["largura"])]
    carimbos = [r for r in numerados
                if eh_timestamp(r["numero"], r["largura"])]
    largura_padrao = None
    if sequenciais:
        largura_padrao = Counter(r["largura"]
                                 for r in sequenciais).most_common(1)[0][0]
    estilos = {r["estilo"] for r in numerados}
    if len(estilos) > 1:
        add("estilos_misturados", "aviso",
            "Estilos de nome misturados na mesma pasta (%s) — escolha um "
            "padrão só." % ", ".join(sorted(estilos)))
    if sequenciais and carimbos:
        add("numeracao_mista", "aviso",
            "Numeração sequencial e por carimbo de data/hora misturadas — "
            "a ordem entre os dois grupos é ambígua.")
        modo = "misto"
    elif carimbos:
        modo = "carimbo"
    else:
        modo = "sequencial"

    for r in numerados:
        problemas = list(r["problemas"])
        if (largura_padrao and not eh_timestamp(r["numero"], r["largura"])
                and r["largura"] != largura_padrao):
            problemas.append(
                "largura do número (%d) diferente do padrão da pasta (%d) — "
                "a ordem alfabética pode divergir da numérica"
                % (r["largura"], largura_padrao))
        if problemas:
            add("nome_fora_do_padrao", "aviso",
                "Nome fora do padrão da pasta: %s." % "; ".join(problemas),
                arquivo=r["nome"], numero=r["numero"])

    # agrupamento por número: subida, retorno, reversibilidade
    grupos = {}
    for r in numerados:
        grupos.setdefault(r["numero"], []).append(r)

    # duplicatas: mesmo número + mesma direção
    duplicatas = []
    for numero in sorted(grupos):
        por_direcao = Counter((r["direcao"] or "up") for r in grupos[numero])
        for direcao, qtd in sorted(por_direcao.items()):
            if qtd > 1:
                nomes = sorted(r["nome"] for r in grupos[numero]
                               if (r["direcao"] or "up") == direcao)
                duplicatas.append(numero)
                add("duplicata", "erro",
                    "Número %s duplicado na direção '%s': %s — duas "
                    "migrações disputam o mesmo lugar no trilho."
                    % (numero, direcao, ", ".join(nomes)), numero=numero)

    algum_retorno = any(r["direcao"] == "down" or r["tem_secao_down"]
                        for r in registros)
    migracoes = []
    for numero in sorted(grupos):
        membros = grupos[numero]
        subidas = [r for r in membros if (r["direcao"] or "up") == "up"]
        retornos = [r for r in membros if r["direcao"] == "down"]
        principal = (subidas or membros)[0]
        reversivel = bool(retornos) or any(r["tem_secao_down"]
                                           for r in membros)
        if retornos and not subidas:
            add("retorno_orfao", "erro",
                "Arquivo de retorno (down) sem a migração de subida "
                "correspondente: %s."
                % ", ".join(sorted(r["nome"] for r in retornos)),
                numero=numero)
        if subidas and not reversivel and algum_retorno:
            add("sem_retorno", "aviso",
                "Migração %s sem retorno (down): se precisar voltar, "
                "não há trilho de volta escrito."
                % principal["nome"], arquivo=principal["nome"],
                numero=numero)
        slugs_up = {r["slug"] for r in subidas if r["slug"]}
        slugs_down = {r["slug"] for r in retornos if r["slug"]}
        if slugs_up and slugs_down and slugs_up != slugs_down:
            add("par_divergente", "aviso",
                "Subida e retorno do número %s têm nomes diferentes "
                "(%s × %s) — confira se são mesmo um par."
                % (numero, ", ".join(sorted(slugs_up)),
                   ", ".join(sorted(slugs_down))), numero=numero)
        migracoes.append({
            "numero": numero,
            "rotulo": str(numero).zfill(principal["largura"]),
            "hora": _hora(numero, principal["largura"]),
            "destino": (principal["slug"] or "sem-nome").replace("_", " "),
            "arquivo_up": subidas[0]["nome"] if subidas else None,
            "arquivo_down": retornos[0]["nome"] if retornos else None,
            "reversivel": reversivel,
            "transacao": principal["transacao"],
            "operacoes": principal["operacoes"],
            "comandos": principal["comandos"],
            "linhas": principal["linhas"],
        })
    if numerados and not algum_retorno:
        add("sem_retornos", "aviso",
            "Nenhuma migração da pasta tem retorno (down) — voltar uma "
            "versão dependeria de escrever a reversão na hora do aperto.")

    # lacunas na sequência (só no modo sequencial)
    lacunas = []
    if modo == "sequencial" and grupos:
        numeros = sorted(grupos)
        if numeros[0] > 1:
            add("comeca_depois", "info",
                "A sequência começa no %d, não no 1 — pode ser pasta "
                "parcial ou migrações antigas arquivadas." % numeros[0],
                numero=numeros[0])
        faltando = [n for n in range(numeros[0], numeros[-1] + 1)
                    if n not in grupos]
        lacunas = faltando
        if len(faltando) <= 20:
            for n in faltando:
                add("lacuna", "erro",
                    "Lacuna na sequência: falta a migração %s — foi "
                    "apagada, renumerada ou nunca chegou?"
                    % str(n).zfill(largura_padrao or 4), numero=n)
        elif faltando:
            add("lacuna", "erro",
                "%d lacunas na sequência entre %d e %d (primeiras: %s…)."
                % (len(faltando), numeros[0], numeros[-1],
                   ", ".join(str(n) for n in faltando[:10])))

    # ordem alfabética × numérica (o que um `ls`/glob enxerga)
    ordenados_nome = [r["nome"] for r in sorted(
        numerados, key=lambda r: r["nome"])]
    ordenados_numero = [r["nome"] for r in sorted(
        numerados, key=lambda r: (r["numero"], r["direcao"] or "up",
                                  r["nome"]))]
    if ordenados_nome != ordenados_numero:
        for a, b in zip(ordenados_nome, ordenados_numero):
            if a != b:
                add("ordem_alfabetica", "aviso",
                    "A ordem alfabética dos arquivos diverge da numérica "
                    "(ex.: '%s' aparece onde '%s' deveria estar) — "
                    "ferramentas que ordenam por nome executam fora de "
                    "ordem. Preencha os números com zeros à esquerda."
                    % (a, b))
                break

    # situação de cada trem a partir dos achados do seu número
    pior = {}
    ordem_sev = {"erro": 3, "aviso": 2, "info": 1}
    for a in achados:
        if a["numero"] is not None:
            if ordem_sev[a["severidade"]] > ordem_sev.get(
                    pior.get(a["numero"]), 0):
                pior[a["numero"]] = a["severidade"]
    situacoes = {"erro": "DESVIO", "aviso": "ATRASADO",
                 "info": "OBSERVAÇÃO", None: "NO HORÁRIO"}
    for m in migracoes:
        m["situacao"] = situacoes[pior.get(m["numero"])]
        m["codigos"] = sorted({a["codigo"] for a in achados
                               if a["numero"] == m["numero"]})

    achados.sort(key=lambda a: (
        a["numero"] is None, a["numero"] or 0,
        ordem_sev[a["severidade"]] * -1, a["arquivo"] or "",
        a["linha"] or 0, a["codigo"]))
    contagem = Counter(a["severidade"] for a in achados)
    pontuacao = max(0, 100 - sum(PESOS[s] * contagem.get(s, 0)
                                 for s in SEVERIDADES))
    conceito = ("A" if pontuacao >= 90 else "B" if pontuacao >= 75 else
                "C" if pontuacao >= 60 else "D" if pontuacao >= 40 else "E")
    return {
        "versao": VERSAO, "slogan": SLOGAN, "origem": origem, "modo": modo,
        "total_arquivos": len(registros),
        "total_migracoes": len(migracoes),
        "pontuacao": pontuacao, "conceito": conceito,
        "resumo": {
            "erros": contagem.get("erro", 0),
            "avisos": contagem.get("aviso", 0),
            "infos": contagem.get("info", 0),
            "lacunas": lacunas,
            "duplicatas": sorted(set(duplicatas)),
            "sem_retorno": sum(1 for m in migracoes if not m["reversivel"]),
            "destrutivas": sum(1 for a in achados if a["codigo"] in (
                "drop_estrutura", "drop_coluna", "truncate",
                "delete_sem_where")),
        },
        "migracoes": migracoes,
        "arquivos": [{
            "nome": r["nome"], "numero": r["numero"], "slug": r["slug"],
            "direcao": r["direcao"] or ("ambas" if r["tem_secao_down"]
                                        else "up"),
            "linhas": r["linhas"], "comandos": r["comandos"],
            "transacao": r["transacao"], "operacoes": r["operacoes"],
            "reversivel": r["direcao"] == "down" or r["tem_secao_down"],
        } for r in sorted(registros,
                          key=lambda r: (r["numero"] is None,
                                         r["numero"] or 0, r["nome"]))],
        "achados": achados,
    }


# ---------------------------------------------------------------- exemplo

EXEMPLO = [
    ("0001_cria_usuarios.up.sql",
     "BEGIN;\n"
     "CREATE TABLE IF NOT EXISTS usuarios (\n"
     "  id INTEGER PRIMARY KEY,\n"
     "  nome TEXT NOT NULL,\n"
     "  criado_em TEXT NOT NULL\n"
     ");\n"
     "COMMIT;\n"),
    ("0001_cria_usuarios.down.sql",
     "BEGIN;\nDROP TABLE IF EXISTS usuarios;\nCOMMIT;\n"),
    ("0002_cria_pedidos.up.sql",
     "BEGIN;\n"
     "CREATE TABLE pedidos (\n"
     "  id INTEGER PRIMARY KEY,\n"
     "  usuario_id INTEGER NOT NULL REFERENCES usuarios(id),\n"
     "  total_centavos INTEGER NOT NULL\n"
     ");\n"
     "COMMIT;\n"),
    ("0002_cria_pedidos.down.sql",
     "BEGIN;\nDROP TABLE IF EXISTS pedidos;\nCOMMIT;\n"),
    ("0003_adiciona_email.up.sql",
     "ALTER TABLE usuarios ADD COLUMN email TEXT;\n"),
    ("0003_adiciona_email.down.sql",
     "BEGIN;\nALTER TABLE usuarios DROP COLUMN email;\nCOMMIT;\n"),
    ("0005_limpa_sessoes.up.sql",
     "BEGIN;\nDELETE FROM sessoes;\nCOMMIT;\n"),
    ("6_cria_indices.up.sql",
     "BEGIN;\n"
     "CREATE INDEX IF NOT EXISTS idx_pedidos_usuario\n"
     "  ON pedidos (usuario_id);\n"
     "COMMIT;\n"),
    ("6_cria_indices.down.sql",
     "BEGIN;\nDROP INDEX IF EXISTS idx_pedidos_usuario;\nCOMMIT;\n"),
]


def relatorio_exemplo():
    return analisar_arquivos(EXEMPLO, origem="exemplo embutido")


# ------------------------------------------------------------------ pasta

class ErroDeUso(Exception):
    """Erro de entrada do usuário (pasta inexistente etc.) -> HTTP 400."""


def scan_pasta(pasta):
    """Lê (só lê) os arquivos de migração do primeiro nível da pasta."""
    caminho = Path(pasta).expanduser()
    if not caminho.exists():
        raise ErroDeUso("pasta não encontrada: %s" % pasta)
    if not caminho.is_dir():
        raise ErroDeUso("não é uma pasta: %s" % pasta)
    arquivos = []
    ignorados = []
    for entrada in sorted(caminho.iterdir(), key=lambda p: p.name):
        if entrada.name.startswith("."):
            continue
        if entrada.is_dir():
            ignorados.append(entrada.name + "/")
            continue
        if entrada.suffix.lower() not in EXTENSOES:
            ignorados.append(entrada.name)
            continue
        dados = entrada.read_bytes()[:LIMITE_BYTES]
        arquivos.append((entrada.name,
                         dados.decode("utf-8", errors="replace")))
    if not arquivos:
        raise ErroDeUso(
            "nenhum arquivo de migração (%s) em %s"
            % (", ".join(sorted(EXTENSOES)), pasta))
    relatorio = analisar_arquivos(arquivos, origem=str(caminho))
    relatorio["ignorados"] = ignorados
    return relatorio


# ---------------------------------------------------------------- gráfico

_CORES_SITUACAO = {"NO HORÁRIO": "#2e7d4f", "OBSERVAÇÃO": "#7a8b99",
                   "ATRASADO": "#c47b12", "DESVIO": "#b23a2e"}


def grafico_svg(relatorio=None):
    """Mapa da linha: estações, desvio para as problemáticas, lacuna.

    Determinístico: mesmos dados, mesmos bytes (sem relógio nem acaso).
    """
    if relatorio is None:
        relatorio = relatorio_exemplo()
    migracoes = relatorio["migracoes"]
    lacunas = relatorio["resumo"]["lacunas"]
    # posições: migrações + lacunas intercaladas na ordem numérica
    paradas = [(m["numero"], m) for m in migracoes]
    paradas += [(n, None) for n in lacunas]
    paradas.sort(key=lambda p: p[0])
    largura, altura = 820, 320
    x0, x1, y_trilho = 70, 750, 150
    n = max(len(paradas), 1)
    passo = (x1 - x0) / max(n - 1, 1) if n > 1 else 0
    partes = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" '
        'viewBox="0 0 %d %d" role="img" '
        'aria-label="Mapa da linha de migrações do ARA 414">'
        % (largura, altura, largura, altura),
        '<rect width="%d" height="%d" fill="#efe7d3"/>' % (largura, altura),
        '<rect x="0" y="0" width="%d" height="54" fill="#1d3b2a"/>' % largura,
        '<text x="24" y="35" font-family="Georgia,serif" font-size="22" '
        'fill="#f4ecd8">ARA 414 — Trilho</text>',
        '<text x="796" y="35" text-anchor="end" '
        'font-family="ui-monospace,monospace" font-size="14" fill="#ffb52e">'
        'pontualidade %d/100 (%s)</text>'
        % (relatorio["pontuacao"], relatorio["conceito"]),
        '<text x="24" y="84" font-family="ui-monospace,monospace" '
        'font-size="12" fill="#4a4232">%s · %d migrações · %d erros · '
        '%d avisos · %d observações</text>'
        % (xml_escape(relatorio["origem"]), relatorio["total_migracoes"],
           relatorio["resumo"]["erros"], relatorio["resumo"]["avisos"],
           relatorio["resumo"]["infos"]),
    ]
    # dormentes e trilhos
    x = x0 - 30
    while x <= x1 + 30:
        partes.append('<rect x="%.1f" y="%d" width="7" height="26" '
                      'fill="#8a6f4d"/>' % (x, y_trilho - 13))
        x += 26
    for dy in (-7, 7):
        partes.append('<line x1="%d" y1="%d" x2="%d" y2="%d" '
                      'stroke="#3c4043" stroke-width="3"/>'
                      % (x0 - 40, y_trilho + dy, x1 + 40, y_trilho + dy))
    for i, (numero, m) in enumerate(paradas):
        cx = x0 + i * passo if n > 1 else (x0 + x1) / 2
        if m is None:  # lacuna: trilho interrompido
            partes.append(
                '<g stroke="#b23a2e" stroke-width="4" stroke-linecap="round">'
                '<line x1="%.1f" y1="%d" x2="%.1f" y2="%d"/>'
                '<line x1="%.1f" y1="%d" x2="%.1f" y2="%d"/></g>'
                % (cx - 11, y_trilho - 16, cx + 11, y_trilho + 16,
                   cx - 11, y_trilho + 16, cx + 11, y_trilho - 16))
            partes.append(
                '<text x="%.1f" y="%d" text-anchor="middle" '
                'font-family="ui-monospace,monospace" font-size="12" '
                'fill="#b23a2e">%s</text>'
                '<text x="%.1f" y="%d" text-anchor="middle" '
                'font-family="ui-monospace,monospace" font-size="10" '
                'fill="#b23a2e">lacuna</text>'
                % (cx, y_trilho + 44, str(numero).zfill(4),
                   cx, y_trilho + 60))
            continue
        cor = _CORES_SITUACAO[m["situacao"]]
        if m["situacao"] in ("DESVIO", "ATRASADO"):
            # desvio: ramal que sai do trilho principal
            partes.append(
                '<path d="M %.1f %d Q %.1f %d %.1f %d" fill="none" '
                'stroke="%s" stroke-width="3" stroke-dasharray="6 4"/>'
                % (cx - 46, y_trilho, cx - 8, y_trilho + 34, cx + 34,
                   y_trilho + 52, cor))
            cy = y_trilho + 52
        else:
            cy = y_trilho
        partes.append(
            '<circle cx="%.1f" cy="%d" r="13" fill="#fffdf4" '
            'stroke="%s" stroke-width="4"/>' % (cx, cy, cor))
        partes.append(
            '<text x="%.1f" y="%d" text-anchor="middle" '
            'font-family="ui-monospace,monospace" font-size="11" '
            'font-weight="bold" fill="#26302a">%s</text>'
            % (cx, cy + 4, xml_escape(m["rotulo"][-2:])))
        partes.append(
            '<text x="%.1f" y="%d" text-anchor="middle" '
            'font-family="ui-monospace,monospace" font-size="11" '
            'fill="#26302a">%s</text>'
            '<text x="%.1f" y="%d" text-anchor="middle" '
            'font-family="ui-monospace,monospace" font-size="9.5" '
            'fill="%s">%s</text>'
            % (cx, y_trilho - 34, xml_escape(m["destino"][:18]),
               cx, y_trilho - 20, cor, xml_escape(m["situacao"])))
        if not m["reversivel"]:
            partes.append(
                '<text x="%.1f" y="%d" text-anchor="middle" '
                'font-family="ui-monospace,monospace" font-size="9.5" '
                'fill="#c47b12">sem retorno</text>' % (cx, cy + 30))
    partes.append(
        '<text x="24" y="292" font-family="ui-monospace,monospace" '
        'font-size="11" fill="#4a4232">%s Nenhum SQL é executado: '
        'o Trilho só lê o texto.</text>' % xml_escape(SLOGAN))
    partes.append("</svg>")
    return "\n".join(partes) + "\n"


# --------------------------------------------------------------- texto CLI

def relatorio_texto(relatorio):
    linhas = []
    linhas.append("ARA 414 — Trilho · %s" % SLOGAN)
    linhas.append("Origem: %s · modo %s · %d arquivos · %d migrações"
                  % (relatorio["origem"], relatorio["modo"],
                     relatorio["total_arquivos"],
                     relatorio["total_migracoes"]))
    linhas.append("Pontualidade: %d/100 (%s) · %d erros · %d avisos · "
                  "%d observações"
                  % (relatorio["pontuacao"], relatorio["conceito"],
                     relatorio["resumo"]["erros"],
                     relatorio["resumo"]["avisos"],
                     relatorio["resumo"]["infos"]))
    linhas.append("")
    linhas.append("QUADRO DE PARTIDAS")
    linhas.append("  HORA   Nº     DESTINO                SITUAÇÃO     RETORNO")
    for m in relatorio["migracoes"]:
        linhas.append("  %s  %-6s %-22s %-12s %s"
                      % (m["hora"], m["rotulo"], m["destino"][:22],
                         m["situacao"],
                         "sim" if m["reversivel"] else "NÃO"))
    if relatorio["achados"]:
        linhas.append("")
        linhas.append("BILHETES (achados)")
        for a in relatorio["achados"]:
            onde = a["arquivo"] or ("migração %s" % a["numero"]
                                    if a["numero"] is not None else "pasta")
            if a["linha"]:
                onde += ":%d" % a["linha"]
            linhas.append("  [%s] %s — %s" % (a["severidade"].upper(),
                                               onde, a["mensagem"]))
    else:
        linhas.append("")
        linhas.append("Nenhum achado: linha livre, boa viagem.")
    return "\n".join(linhas) + "\n"


# ------------------------------------------------------------------- web
# A página é uma estação: placa esmaltada, relógio, quadro de partidas
# split-flap, trilhos com desvio, bilhetes picotados e a bilheteria.
# Fontes do sistema, nenhum recurso externo.

PAGINA = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ARA 414 — Trilho · estação de migrações</title>
<style>
  * { box-sizing: border-box; }
  body { margin: 0; font-family: Georgia, 'Times New Roman', serif;
    color: #26302a; background:
      repeating-linear-gradient(0deg, rgba(120,90,60,.10) 0 2px, transparent 2px 34px),
      repeating-linear-gradient(90deg, rgba(120,90,60,.07) 0 2px, transparent 2px 72px),
      linear-gradient(#e9dfc6, #ded0ae 72%, #c9b586); }
  .estacao { max-width: 1020px; margin: 0 auto; padding: 22px 18px 0; }
  /* placa esmaltada pendurada */
  .placa { position: relative; background: #1d3b2a; color: #f4ecd8;
    border: 4px solid #f4ecd8; outline: 3px solid #1d3b2a;
    border-radius: 6px; text-align: center; padding: 16px 12px 13px;
    box-shadow: 0 8px 18px rgba(40,32,16,.35); }
  .placa:before, .placa:after { content: ""; position: absolute; top: -22px;
    width: 5px; height: 22px; background: #4a4232; }
  .placa:before { left: 18%; } .placa:after { right: 18%; }
  .placa h1 { margin: 0; font-size: clamp(26px, 5vw, 42px);
    letter-spacing: .14em; font-weight: 700; }
  .placa h1 .num { color: #ffb52e; }
  .placa p { margin: 5px 0 0; font-style: italic; font-size: 16px;
    color: #d8e4d2; }
  .placa .plataforma { position: absolute; right: 14px; top: 12px;
    font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 11px;
    letter-spacing: .18em; border: 1.5px solid #ffb52e; color: #ffb52e;
    padding: 4px 8px; border-radius: 3px; }
  /* relógio + sinal + pontualidade */
  .sagu { display: flex; align-items: center; justify-content: center;
    gap: clamp(14px, 5vw, 54px); margin: 26px 0 18px; flex-wrap: wrap; }
  .relogio { width: 132px; height: 132px; border-radius: 50%;
    background: #fffdf4; border: 9px solid #26302a; position: relative;
    box-shadow: 0 6px 14px rgba(40,32,16,.35), inset 0 0 0 3px #d9cfb2; }
  .relogio .risco { position: absolute; left: 50%; top: 50%;
    width: 3px; height: 11px; background: #26302a; border-radius: 2px;
    transform-origin: 50% 0; }
  .relogio .ponteiro { position: absolute; left: 50%; bottom: 50%;
    transform-origin: 50% 100%; background: #26302a; border-radius: 3px; }
  #ph { width: 6px; height: 32px; margin-left: -3px; }
  #pm { width: 4px; height: 46px; margin-left: -2px; }
  #ps { width: 2px; height: 50px; margin-left: -1px; background: #b23a2e; }
  .relogio .eixo { position: absolute; left: 50%; top: 50%; width: 11px;
    height: 11px; margin: -5.5px; border-radius: 50%; background: #b23a2e; }
  .sinal { background: #22262b; border-radius: 14px; padding: 12px 10px;
    display: flex; flex-direction: column; gap: 9px; align-items: center;
    box-shadow: 0 6px 14px rgba(40,32,16,.4); border: 2px solid #3c4043; }
  .sinal i { width: 26px; height: 26px; border-radius: 50%;
    background: #3a3f45; display: block; }
  .sinal i.vermelho.aceso { background: #e0452f;
    box-shadow: 0 0 16px #e0452f; }
  .sinal i.ambar.aceso { background: #ffb52e; box-shadow: 0 0 16px #ffb52e; }
  .sinal i.verde.aceso { background: #3fae62; box-shadow: 0 0 16px #3fae62; }
  .sinal span { color: #cfd4d8; font-family: ui-monospace, monospace;
    font-size: 9px; letter-spacing: .2em; }
  .pontualidade { background: #fffdf4; border: 3px solid #26302a;
    border-radius: 8px; padding: 12px 22px; text-align: center;
    box-shadow: 0 6px 14px rgba(40,32,16,.3); transform: rotate(-1.2deg); }
  .pontualidade small { display: block; letter-spacing: .22em;
    font-family: ui-monospace, monospace; font-size: 10px; color: #6b6250; }
  .pontualidade strong { font-size: 44px; line-height: 1.05; }
  .pontualidade em { display: block; font-size: 13px; color: #6b6250; }
  /* quadro de partidas split-flap */
  .quadro { background: #14161a; border-radius: 12px; padding: 18px 18px 12px;
    border: 5px solid #2b2f36; position: relative;
    box-shadow: 0 14px 30px rgba(20,16,8,.5), inset 0 0 40px rgba(0,0,0,.6);
    font-family: ui-monospace, Menlo, Consolas, monospace; }
  .quadro .parafuso { position: absolute; width: 11px; height: 11px;
    border-radius: 50%; background: radial-gradient(circle at 35% 35%,
    #c9ced4, #6b7178 70%); }
  .quadro .parafuso:after { content: ""; position: absolute; left: 1px;
    right: 1px; top: 4.5px; height: 2px; background: #454a51;
    transform: rotate(38deg); }
  .p1 { top: 8px; left: 8px; } .p2 { top: 8px; right: 8px; }
  .p3 { bottom: 8px; left: 8px; } .p4 { bottom: 8px; right: 8px; }
  .quadro h2 { margin: 2px 0 4px; text-align: center; color: #f4ecd8;
    font-family: Georgia, serif; letter-spacing: .3em; font-size: 17px;
    font-weight: 600; }
  .quadro .origem { text-align: center; color: #8f97a1; font-size: 11.5px;
    margin-bottom: 14px; word-break: break-all; }
  .cabeca, .trem { display: grid; align-items: center; gap: 10px;
    grid-template-columns: 64px 58px 1fr 148px 92px; padding: 7px 8px; }
  .cabeca { color: #ffb52e; font-size: 11px; letter-spacing: .22em;
    border-bottom: 2px solid #2b2f36; }
  .trem { border-bottom: 1px solid #23262c; cursor: pointer; color: #e8e4d8;
    background: none; border-left: 0; border-right: 0; border-top: 0;
    width: 100%; text-align: left; font: inherit; }
  .trem:hover, .trem:focus-visible { background: #1c1f25; outline: none; }
  .trem .hora { color: #ffb52e; font-size: 17px; font-weight: 700; }
  .trem .numero { color: #9fb4a4; font-size: 13px; }
  .destino { display: flex; flex-wrap: wrap; gap: 2px; }
  .flap { display: inline-block; min-width: 15px; text-align: center;
    background: linear-gradient(#2e323a 49%, #1d2026 50%, #262a31 51%);
    color: #f2ead2; font-size: 14px; padding: 3px 1px; border-radius: 2px;
    animation: virar .5s both; }
  @keyframes virar { from { transform: rotateX(88deg); opacity: .2; }
    to { transform: rotateX(0); opacity: 1; } }
  .situacao { font-size: 12.5px; letter-spacing: .12em; font-weight: 700; }
  .situacao.ok { color: #57c47e; } .situacao.info { color: #9db4c4; }
  .situacao.aviso { color: #ffb52e; } .situacao.erro { color: #ff6a55;
    animation: piscar 1.1s steps(2) infinite; }
  @keyframes piscar { 50% { opacity: .35; } }
  .retorno { font-size: 12px; color: #9fb4a4; }
  .retorno.nao { color: #ffb52e; }
  @media (max-width: 680px) {
    .cabeca, .trem { grid-template-columns: 54px 1fr 108px; }
    .cabeca .some, .trem .numero, .trem .retorno { display: none; }
    .placa .plataforma { display: none; }
  }
  /* trilhos */
  .trilhos { margin: 6px 0 2px; }
  .trilhos svg { width: 100%; height: auto; display: block; }
  /* alavancas de filtro */
  .alavancas { display: flex; gap: 12px; justify-content: center;
    flex-wrap: wrap; margin: 14px 0 4px; }
  .alavanca { font-family: ui-monospace, monospace; font-size: 12.5px;
    letter-spacing: .08em; background: #26302a; color: #f4ecd8;
    border: 2px solid #141a16; border-radius: 999px; padding: 8px 16px 8px 30px;
    position: relative; cursor: pointer; }
  .alavanca:before { content: ""; position: absolute; left: 9px; top: 50%;
    width: 13px; height: 13px; margin-top: -6.5px; border-radius: 50%;
    background: #8f97a1; box-shadow: inset -2px -2px 3px rgba(0,0,0,.4); }
  .alavanca[aria-pressed="true"] { background: #1d3b2a;
    box-shadow: inset 0 2px 6px rgba(0,0,0,.5); }
  .alavanca[aria-pressed="true"]:before { background: #ffb52e;
    box-shadow: 0 0 9px #ffb52e; }
  /* bilhetes */
  .bilhetes { display: flex; flex-wrap: wrap; gap: 16px; margin: 20px 0 8px;
    justify-content: center; }
  .bilhete { width: 300px; background: #fdf6df; position: relative;
    padding: 14px 16px 13px 20px; border-radius: 4px;
    box-shadow: 0 5px 12px rgba(40,32,16,.3);
    font-family: ui-monospace, monospace; }
  .bilhete:nth-child(odd) { transform: rotate(-.8deg); }
  .bilhete:nth-child(even) { transform: rotate(.7deg); }
  .bilhete:before { content: ""; position: absolute; left: 7px; top: 0;
    bottom: 0; width: 0; border-left: 2px dashed #c9b586; }
  .bilhete .furo { position: absolute; right: 14px; top: 12px; width: 15px;
    height: 15px; border-radius: 50%; background: #ded0ae;
    box-shadow: inset 0 1px 3px rgba(40,32,16,.55); }
  .bilhete .carimbo { display: inline-block; font-size: 10.5px;
    letter-spacing: .2em; padding: 3px 8px; border: 2px solid currentColor;
    border-radius: 3px; transform: rotate(-3deg); font-weight: 700; }
  .bilhete.erro .carimbo { color: #b23a2e; }
  .bilhete.aviso .carimbo { color: #a86a0a; }
  .bilhete.info .carimbo { color: #4d6a7a; }
  .bilhete .onde { display: block; margin: 9px 0 5px; font-size: 12px;
    color: #6b6250; word-break: break-all; }
  .bilhete p { margin: 0; font-size: 13px; line-height: 1.5;
    font-family: Georgia, serif; }
  .linha-livre { text-align: center; font-style: italic; font-size: 17px;
    padding: 14px; }
  /* bilheteria */
  .bilheteria { margin: 30px auto 0; max-width: 640px; background: #274434;
    border: 4px solid #1d3b2a; border-radius: 10px 10px 0 0;
    padding: 18px 20px 20px; color: #f4ecd8;
    box-shadow: 0 10px 22px rgba(40,32,16,.35); }
  .bilheteria h2 { margin: 0 0 4px; text-align: center; letter-spacing: .3em;
    font-size: 16px; }
  .bilheteria p { margin: 0 0 14px; text-align: center; font-size: 13.5px;
    color: #cfe0cb; font-style: italic; }
  .janela { background:
      repeating-linear-gradient(90deg, transparent 0 34px,
        rgba(20,26,22,.85) 34px 39px),
      linear-gradient(#f7efda, #efe3c2);
    border: 3px solid #141a16; border-radius: 6px; padding: 16px 14px; }
  .janela label { display: block; font-family: ui-monospace, monospace;
    font-size: 11px; letter-spacing: .18em; color: #4a4232; margin-bottom: 7px; }
  .janela .fila { display: flex; gap: 9px; flex-wrap: wrap; }
  .janela input { flex: 1 1 260px; font-family: ui-monospace, monospace;
    font-size: 14px; padding: 10px 12px; border: 2px solid #8a6f4d;
    border-radius: 4px; background: #fffdf4; color: #26302a; }
  .janela button { font-family: Georgia, serif; font-size: 15px;
    background: #1d3b2a; color: #ffb52e; border: 2px solid #141a16;
    border-radius: 4px; padding: 10px 18px; cursor: pointer; }
  .janela button:hover { background: #274434; }
  .janela button.secundario { background: #f4ecd8; color: #1d3b2a; }
  #recado { min-height: 20px; margin-top: 11px; text-align: center;
    font-family: ui-monospace, monospace; font-size: 12.5px; color: #7a2d22; }
  .plataforma-chao { margin-top: 34px; height: 54px;
    background: linear-gradient(#f2c230 0 9px, #55504a 9px 13px, #6e6862 13px);
    border-top: 3px solid #45413c; }
  footer { text-align: center; padding: 14px 10px 22px; font-size: 13px;
    color: #5d5540; font-style: italic; }
</style>
</head>
<body>
<div class="estacao">
  <header class="placa">
    <span class="plataforma">PLATAFORMA 414</span>
    <h1>ARA <span class="num">414</span> · TRILHO</h1>
    <p>Nenhuma migração fora do trilho.</p>
  </header>

  <div class="sagu">
    <div class="sinal" aria-label="sinal da linha">
      <i id="luz-vermelha" class="vermelho"></i>
      <i id="luz-ambar" class="ambar"></i>
      <i id="luz-verde" class="verde"></i>
      <span>SINAL</span>
    </div>
    <div class="relogio" id="relogio" aria-label="relógio da estação">
      <div class="ponteiro" id="ph"></div>
      <div class="ponteiro" id="pm"></div>
      <div class="ponteiro" id="ps"></div>
      <div class="eixo"></div>
    </div>
    <div class="pontualidade">
      <small>PONTUALIDADE DA LINHA</small>
      <strong id="nota">—</strong>
      <em id="nota-detalhe">consultando o quadro…</em>
    </div>
  </div>

  <section class="quadro" aria-label="quadro de partidas">
    <span class="parafuso p1"></span><span class="parafuso p2"></span>
    <span class="parafuso p3"></span><span class="parafuso p4"></span>
    <h2>PARTIDAS · MIGRAÇÕES</h2>
    <div class="origem" id="origem">—</div>
    <div class="cabeca"><span>HORA</span><span class="some">Nº</span>
      <span>DESTINO</span><span>SITUAÇÃO</span>
      <span class="some">RETORNO</span></div>
    <div id="trens"></div>
  </section>

  <div class="trilhos" id="trilhos" aria-hidden="true"></div>

  <nav class="alavancas" aria-label="filtrar bilhetes">
    <button class="alavanca" data-filtro="todos" aria-pressed="true">TODOS OS BILHETES</button>
    <button class="alavanca" data-filtro="erro" aria-pressed="false">SÓ DESVIOS</button>
    <button class="alavanca" data-filtro="aviso" aria-pressed="false">SÓ ATRASOS</button>
    <button class="alavanca" data-filtro="sem_retorno" aria-pressed="false">SEM RETORNO</button>
  </nav>

  <section class="bilhetes" id="bilhetes" aria-label="bilhetes de achados"></section>

  <section class="bilheteria">
    <h2>BILHETERIA</h2>
    <p>Indique a pasta das suas migrações — o Trilho só lê o texto,
       nesta máquina, sem executar SQL algum.</p>
    <div class="janela">
      <label for="pasta">PASTA DAS MIGRAÇÕES (CAMINHO LOCAL)</label>
      <div class="fila">
        <input id="pasta" type="text" spellcheck="false"
               placeholder="/home/voce/projeto/db/migracoes">
        <button id="conferir" type="button">Conferir a linha</button>
        <button id="demo" type="button" class="secundario">Ver a demo</button>
      </div>
      <div id="recado" role="status"></div>
    </div>
  </section>
</div>
<div class="plataforma-chao"></div>
<footer>ARA 414 — Trilho · auditor local de migrações · roda só em
  127.0.0.1:4140 · nenhum SQL é executado, nenhum banco é acessado.</footer>

<script>
"use strict";
const $ = (s) => document.querySelector(s);
let relatorio = null, filtro = "todos";
const esc = (t) => String(t == null ? "" : t)
  .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
  .replace(/"/g, "&quot;");

/* relógio da estação */
(function relogio() {
  const caixa = $("#relogio");
  for (let i = 0; i < 12; i++) {
    const r = document.createElement("span");
    r.className = "risco";
    r.style.transform = "rotate(" + (i * 30) + "deg) translateY(-52px)";
    if (i % 3 === 0) { r.style.height = "15px"; r.style.width = "4px"; }
    caixa.appendChild(r);
  }
  function tic() {
    const d = new Date(), s = d.getSeconds() + d.getMilliseconds() / 1000;
    $("#ps").style.transform = "rotate(" + (s * 6) + "deg)";
    $("#pm").style.transform =
      "rotate(" + ((d.getMinutes() + s / 60) * 6) + "deg)";
    $("#ph").style.transform =
      "rotate(" + (((d.getHours() % 12) + d.getMinutes() / 60) * 30) + "deg)";
  }
  tic(); setInterval(tic, 250);
})();

function classeSituacao(s) {
  return s === "DESVIO" ? "erro" : s === "ATRASADO" ? "aviso"
    : s === "OBSERVAÇÃO" ? "info" : "ok";
}
const CORES = { "NO HORÁRIO": "#2e7d4f", "OBSERVAÇÃO": "#7a8b99",
                "ATRASADO": "#c47b12", "DESVIO": "#b23a2e" };

function flaps(texto) {
  return texto.toUpperCase().split("").map((c, i) =>
    '<span class="flap" style="animation-delay:' + (i * 35) + 'ms">' +
    esc(c === " " ? "\u00a0" : c) + "</span>").join("");
}

function desenhaTrilhos(r) {
  const paradas = r.migracoes.map(m => ({ n: m.numero, m }))
    .concat(r.resumo.lacunas.map(n => ({ n, m: null })))
    .sort((a, b) => a.n - b.n);
  const W = 980, y = 62, x0 = 60, x1 = W - 60;
  const passo = paradas.length > 1 ? (x1 - x0) / (paradas.length - 1) : 0;
  let s = '<svg viewBox="0 0 ' + W + ' 132" role="img">';
  for (let x = x0 - 34; x <= x1 + 34; x += 26)
    s += '<rect x="' + x + '" y="' + (y - 13) + '" width="7" height="26" fill="#8a6f4d"/>';
  [-7, 7].forEach(dy => {
    s += '<line x1="' + (x0 - 44) + '" y1="' + (y + dy) + '" x2="' + (x1 + 44) +
      '" y2="' + (y + dy) + '" stroke="#3c4043" stroke-width="3"/>';
  });
  paradas.forEach((p, i) => {
    const cx = paradas.length > 1 ? x0 + i * passo : W / 2;
    if (!p.m) {
      s += '<g stroke="#b23a2e" stroke-width="4" stroke-linecap="round">' +
        '<line x1="' + (cx - 11) + '" y1="' + (y - 16) + '" x2="' + (cx + 11) +
        '" y2="' + (y + 16) + '"/><line x1="' + (cx - 11) + '" y1="' + (y + 16) +
        '" x2="' + (cx + 11) + '" y2="' + (y - 16) + '"/></g>' +
        '<text x="' + cx + '" y="' + (y + 42) + '" text-anchor="middle" ' +
        'font-family="ui-monospace,monospace" font-size="11" fill="#b23a2e">' +
        String(p.n).padStart(4, "0") + " lacuna</text>";
      return;
    }
    const cor = CORES[p.m.situacao];
    let cy = y;
    if (p.m.situacao === "DESVIO" || p.m.situacao === "ATRASADO") {
      cy = y + 44;
      s += '<path d="M ' + (cx - 46) + " " + y + " Q " + (cx - 8) + " " +
        (y + 30) + " " + (cx + 34) + " " + cy + '" fill="none" stroke="' +
        cor + '" stroke-width="3" stroke-dasharray="6 4"/>';
    }
    s += '<circle cx="' + cx + '" cy="' + cy + '" r="12" fill="#fffdf4" ' +
      'stroke="' + cor + '" stroke-width="4"/>' +
      '<text x="' + cx + '" y="' + (cy + 4) + '" text-anchor="middle" ' +
      'font-family="ui-monospace,monospace" font-size="10" font-weight="bold" ' +
      'fill="#26302a">' + esc(p.m.rotulo.slice(-2)) + "</text>" +
      '<text x="' + cx + '" y="' + (y - 24) + '" text-anchor="middle" ' +
      'font-family="ui-monospace,monospace" font-size="10.5" fill="#4a4232">' +
      esc(p.m.destino.slice(0, 16)) + "</text>";
  });
  $("#trilhos").innerHTML = s + "</svg>";
}

function desenha(r) {
  relatorio = r;
  $("#origem").textContent = "origem: " + r.origem + " · modo " + r.modo +
    " · " + r.total_arquivos + " arquivos · " + r.total_migracoes +
    " migrações — clique num trem para ver os bilhetes dele";
  $("#nota").textContent = r.pontuacao + "/100";
  $("#nota-detalhe").textContent = "conceito " + r.conceito + " · " +
    r.resumo.erros + " desvios · " + r.resumo.avisos + " atrasos · " +
    r.resumo.infos + " observações";
  $("#luz-vermelha").className = "vermelho" + (r.resumo.erros ? " aceso" : "");
  $("#luz-ambar").className = "ambar" +
    (!r.resumo.erros && r.resumo.avisos ? " aceso" : "");
  $("#luz-verde").className = "verde" +
    (!r.resumo.erros && !r.resumo.avisos ? " aceso" : "");
  $("#trens").innerHTML = r.migracoes.map(m =>
    '<button type="button" class="trem" data-numero="' + m.numero + '">' +
    '<span class="hora">' + esc(m.hora) + '</span>' +
    '<span class="numero">' + esc(m.rotulo) + "</span>" +
    '<span class="destino">' + flaps(m.destino) + "</span>" +
    '<span class="situacao ' + classeSituacao(m.situacao) + '">' +
    esc(m.situacao) + "</span>" +
    '<span class="retorno' + (m.reversivel ? "" : " nao") + '">' +
    (m.reversivel ? "↩ com volta" : "✕ sem volta") + "</span></button>"
  ).join("");
  document.querySelectorAll(".trem").forEach(el =>
    el.addEventListener("click", () => mostraBilhetes(+el.dataset.numero)));
  desenhaTrilhos(r);
  mostraBilhetes(null);
}

function mostraBilhetes(numero) {
  let lista = relatorio.achados;
  if (numero !== null && numero !== undefined)
    lista = lista.filter(a => a.numero === numero);
  else if (filtro === "erro" || filtro === "aviso")
    lista = lista.filter(a => a.severidade === filtro);
  else if (filtro === "sem_retorno")
    lista = lista.filter(a => a.codigo === "sem_retorno" ||
                              a.codigo === "sem_retornos");
  if (!lista.length) {
    $("#bilhetes").innerHTML =
      '<p class="linha-livre">Nenhum bilhete aqui — linha livre, boa viagem.</p>';
    return;
  }
  const rotulo = { erro: "DESVIO", aviso: "ATRASO", info: "OBSERVAÇÃO" };
  $("#bilhetes").innerHTML = lista.map(a => {
    const onde = (a.arquivo || (a.numero != null
      ? "migração " + a.numero : "a pasta toda")) +
      (a.linha ? ":" + a.linha : "");
    return '<article class="bilhete ' + a.severidade + '">' +
      '<span class="furo"></span>' +
      '<span class="carimbo">' + rotulo[a.severidade] + " · " +
      esc(a.codigo.replace(/_/g, " ")) + "</span>" +
      '<span class="onde">' + esc(onde) + "</span>" +
      "<p>" + esc(a.mensagem) + "</p></article>";
  }).join("");
}

document.querySelectorAll(".alavanca").forEach(b =>
  b.addEventListener("click", () => {
    filtro = b.dataset.filtro;
    document.querySelectorAll(".alavanca").forEach(x =>
      x.setAttribute("aria-pressed", x === b ? "true" : "false"));
    if (relatorio) mostraBilhetes(null);
  }));

async function busca(url, opcoes) {
  const resp = await fetch(url, opcoes);
  const dados = await resp.json().catch(() => ({}));
  if (!resp.ok) throw new Error(dados.erro || ("HTTP " + resp.status));
  return dados;
}
async function carregaDemo() {
  $("#recado").textContent = "";
  desenha(await busca("/api/demo"));
}
$("#demo").addEventListener("click", () =>
  carregaDemo().catch(e => $("#recado").textContent = e.message));
$("#conferir").addEventListener("click", async () => {
  const pasta = $("#pasta").value.trim();
  if (!pasta) {
    $("#recado").textContent = "Indique a pasta na bilheteria primeiro.";
    return;
  }
  $("#recado").textContent = "Conferindo a linha…";
  try {
    desenha(await busca("/api/scan", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ pasta })
    }));
    $("#recado").textContent = "";
  } catch (e) { $("#recado").textContent = e.message; }
});
$("#pasta").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("#conferir").click();
});
carregaDemo().catch(e => $("#recado").textContent = e.message);
</script>
</body>
</html>
"""


# ---------------------------------------------------------------- servidor

_ROTAS_GET = {"/", "/api/saude", "/api/demo", "/api/grafico.svg"}
_ROTAS_POST = {"/api/scan", "/api/analisar"}


def _analisar_payload(dados):
    if not isinstance(dados, dict):
        raise ErroDeUso("corpo JSON deve ser um objeto")
    arquivos = dados.get("arquivos")
    if not isinstance(arquivos, list) or not arquivos:
        raise ErroDeUso("informe 'arquivos': lista não vazia de "
                        "{nome, conteudo}")
    if len(arquivos) > 200:
        raise ErroDeUso("no máximo 200 arquivos por análise")
    pares = []
    for item in arquivos:
        if (not isinstance(item, dict)
                or not isinstance(item.get("nome"), str)
                or not isinstance(item.get("conteudo"), str)):
            raise ErroDeUso("cada arquivo precisa de 'nome' e 'conteudo' "
                            "(texto)")
        if len(item["conteudo"]) > 200_000:
            raise ErroDeUso("conteúdo grande demais: %s" % item["nome"])
        pares.append((item["nome"], item["conteudo"]))
    return analisar_arquivos(pares, origem="arquivos enviados à API")


class Manipulador(BaseHTTPRequestHandler):
    server_version = "ARA414/%s" % VERSAO

    def log_message(self, *args):  # silêncio: nada de log com caminhos
        pass

    def _responde(self, status, corpo, tipo="application/json; charset=utf-8"):
        if isinstance(corpo, (dict, list)):
            corpo = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
        elif isinstance(corpo, str):
            corpo = corpo.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(corpo)

    def _erro(self, status, mensagem):
        self._responde(status, {"erro": mensagem})

    def do_GET(self):
        rota = urlparse(self.path).path
        if rota in _ROTAS_POST:
            return self._erro(405, "método não permitido: use POST")
        if rota not in _ROTAS_GET:
            return self._erro(404, "rota não encontrada: %s" % rota)
        if rota == "/":
            return self._responde(200, PAGINA, "text/html; charset=utf-8")
        if rota == "/api/saude":
            return self._responde(200, {"ok": True, "versao": VERSAO,
                                        "slogan": SLOGAN, "host": HOST})
        if rota == "/api/demo":
            return self._responde(200, relatorio_exemplo())
        return self._responde(200, grafico_svg(), "image/svg+xml")

    def do_POST(self):
        rota = urlparse(self.path).path
        if rota in _ROTAS_GET:
            return self._erro(405, "método não permitido: use GET")
        if rota not in _ROTAS_POST:
            return self._erro(404, "rota não encontrada: %s" % rota)
        try:
            tamanho = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            tamanho = 0
        if tamanho <= 0 or tamanho > 5_000_000:
            return self._erro(400, "corpo JSON ausente ou grande demais")
        try:
            dados = json.loads(self.rfile.read(tamanho).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self._erro(400, "JSON inválido")
        try:
            if rota == "/api/scan":
                if not isinstance(dados, dict) or not isinstance(
                        dados.get("pasta"), str) or not dados["pasta"].strip():
                    raise ErroDeUso("informe 'pasta': caminho local da "
                                    "pasta de migrações")
                relatorio = scan_pasta(dados["pasta"].strip())
            else:
                relatorio = _analisar_payload(dados)
        except ErroDeUso as exc:
            return self._erro(400, str(exc))
        return self._responde(200, relatorio)

    def _metodo_nao_permitido(self):
        self._erro(405, "método não permitido: %s" % self.command)

    do_PUT = _metodo_nao_permitido
    do_DELETE = _metodo_nao_permitido
    do_PATCH = _metodo_nao_permitido


def criar_servidor(porta=PORTA_PADRAO):
    """Servidor só em 127.0.0.1 — nunca exposto à rede."""
    return ThreadingHTTPServer((HOST, porta), Manipulador)


def servir(porta=PORTA_PADRAO):
    servidor = criar_servidor(porta)
    print("ARA 414 — Trilho na plataforma http://%s:%d (Ctrl+C para sair)"
          % (HOST, porta))
    try:
        servidor.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        servidor.server_close()
    return 0


# --------------------------------------------------------------------- CLI

AJUDA = """ARA 414 — Trilho · %s
Auditor local de migrações de banco: lê o texto, nunca executa SQL.

Uso:
  bin/ara414 demo              quadro de partidas do exemplo embutido
  bin/ara414 scan <pasta>      confere a pasta de migrações indicada
  bin/ara414 scan <pasta> --json   relatório completo em JSON
  bin/ara414 serve [--porta N] estação web em 127.0.0.1 (padrão %d)
  bin/ara414 grafico [pasta]   mapa da linha em SVG (stdout)
  bin/ara414 help              esta ajuda
  bin/ara414 --version         versão

Códigos de saída do scan: 0 sem erros, 1 com erros (desvios), 2 uso errado.
""" % (SLOGAN, PORTA_PADRAO)


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("help", "--help", "-h"):
        print(AJUDA)
        return 0
    comando, resto = args[0], args[1:]
    if comando in ("--version", "version"):
        print("ARA 414 — Trilho %s" % VERSAO)
        return 0
    if comando == "demo":
        if resto:
            print("demo não recebe argumentos", file=sys.stderr)
            return 2
        sys.stdout.write(relatorio_texto(relatorio_exemplo()))
        return 0
    if comando == "scan":
        quer_json = "--json" in resto
        alvos = [a for a in resto if a != "--json"]
        if len(alvos) != 1:
            print("uso: bin/ara414 scan <pasta> [--json]", file=sys.stderr)
            return 2
        try:
            relatorio = scan_pasta(alvos[0])
        except ErroDeUso as exc:
            print("erro: %s" % exc, file=sys.stderr)
            return 2
        if quer_json:
            print(json.dumps(relatorio, ensure_ascii=False, indent=2))
        else:
            sys.stdout.write(relatorio_texto(relatorio))
        return 1 if relatorio["resumo"]["erros"] else 0
    if comando == "grafico":
        if len(resto) > 1:
            print("uso: bin/ara414 grafico [pasta]", file=sys.stderr)
            return 2
        try:
            relatorio = scan_pasta(resto[0]) if resto else None
        except ErroDeUso as exc:
            print("erro: %s" % exc, file=sys.stderr)
            return 2
        sys.stdout.write(grafico_svg(relatorio))
        return 0
    if comando == "serve":
        porta = PORTA_PADRAO
        if resto:
            if len(resto) == 2 and resto[0] == "--porta":
                try:
                    porta = int(resto[1])
                except ValueError:
                    porta = -1
                if not 1 <= porta <= 65535:
                    print("porta inválida: %s" % resto[1], file=sys.stderr)
                    return 2
            else:
                print("uso: bin/ara414 serve [--porta N]", file=sys.stderr)
                return 2
        return servir(porta)
    print("comando desconhecido: %s\n\n%s" % (comando, AJUDA),
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
