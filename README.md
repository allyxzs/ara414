# ARA 414 — Trilho

![logo](assets/logo.svg)

**Nenhuma migração fora do trilho.**

![demo](assets/demo.gif)

O ARA 414 é o **auditor de migrações de banco** da família 4xx: ele lê a
pasta das suas migrações na sua própria máquina e monta o quadro de
partidas da linha — cada migração é um trem com horário (o número), destino
(o nome) e situação (**NO HORÁRIO**, **OBSERVAÇÃO**, **ATRASADO** ou
**DESVIO**) — conferindo ordem, lacunas, duplicatas, reversibilidade,
operações destrutivas, transações e nomes fora do padrão. **Nenhum SQL é
executado e nenhum banco é acessado**: o Trilho só lê o texto dos arquivos.
Python 3 só com a biblioteca padrão, 100% local, servidor apenas em
`127.0.0.1:4140`.

![print](assets/print.png)

![gráfico](assets/grafico.svg)

## O que é conferido

| Conferência | O que procura |
|---|---|
| Numeração | Lacunas na sequência (`0004` faltando), números duplicados na mesma direção, sequência que não começa no 1, mistura de numeração sequencial com carimbo de data/hora |
| Ordem | Ordem alfabética dos arquivos divergindo da numérica (o clássico `10_` antes de `2_` sem zeros à esquerda) |
| Reversibilidade | Migração de subida sem retorno (`down` pareado ou seção `-- migrate:down`), retorno órfão sem subida, par subida/retorno com nomes divergentes, pasta inteira sem nenhum retorno |
| Operações destrutivas | `DROP TABLE/DATABASE/SCHEMA`, `DROP COLUMN`, `TRUNCATE` e `DELETE` sem `WHERE` na subida (erro); `UPDATE` sem `WHERE`, `WHERE 1=1` e `DROP INDEX/VIEW` (aviso). Derrubar no retorno é a reversão esperada e não vira achado; comentários e literais de texto são ignorados, sem falso positivo |
| Transações | `BEGIN` sem `COMMIT` (erro), vários comandos sem `BEGIN/COMMIT`, `COMMIT` sem `BEGIN` |
| Nomes | Arquivo sem prefixo numérico (erro), largura do número diferente do padrão da pasta, espaços, maiúsculas, separador fora do padrão, estilos misturados (`V7__x.sql` × `0007_x.sql`) |
| Higiene | Arquivo vazio ou só com comentários, `CREATE TABLE/INDEX` sem `IF NOT EXISTS` (não idempotente), migração com mais de 500 linhas |

Padrões de nome reconhecidos: `0007_descricao.up.sql` /
`0007_descricao.down.sql`, `0007_descricao_rollback.sql`,
`V7__descricao.sql` (Flyway), carimbos `20261214120000_descricao.sql` e
arquivo único com seções `-- migrate:up` / `-- migrate:down`
(dbmate/golang-migrate). Extensões lidas: `.sql`, `.py`, `.js`, `.ts`,
`.rb` — sempre como texto, nunca executadas. A varredura é do primeiro
nível da pasta (sem recursão); os demais arquivos e subpastas aparecem em
`ignorados` no relatório JSON.

A **pontualidade** da linha vai de 0 a 100: começa em 100 e desconta 10 por
erro (desvio), 4 por aviso (atraso) e 1 por observação, com conceito de A
(≥ 90) a E (< 40).

## Valores-âncora da demo

O exemplo embutido (o mesmo da pasta [`exemplo/migracoes`](exemplo/migracoes),
9 arquivos, 5 migrações) é determinístico e produz sempre:

- **Pontualidade 66/100, conceito C** — 2 erros, 3 avisos, 2 observações;
- **lacuna** na sequência: falta a migração `0004`;
- **desvio** às 00:05: `0005_limpa_sessoes.up.sql` faz `DELETE FROM sessoes`
  sem `WHERE` e ainda não tem retorno;
- **atraso** às 00:06: `6_cria_indices` usa largura 1 num padrão de largura 4;
- observações: `CREATE TABLE pedidos` sem `IF NOT EXISTS` e o `ALTER TABLE`
  solitário da `0003` sem transação explícita.

## Como rodar

Requer Python 3.12 (só biblioteca padrão; Pillow apenas para regerar os
assets de imagem em `tools/`).

```sh
./bin/ara414 demo                          # quadro de partidas do exemplo
./bin/ara414 scan caminho/das/migracoes    # confere a sua pasta
./bin/ara414 scan caminho/das/migracoes --json
./bin/ara414 serve                         # estação em http://127.0.0.1:4140
./bin/ara414 grafico > assets/grafico.svg  # mapa da linha (SVG)
./bin/ara414 help
make test                                  # suíte de testes
```

Códigos de saída do `scan`: `0` sem erros, `1` com desvios (erros), `2` uso
errado ou pasta inválida — dá para plugar no CI do seu projeto.

## API local

Servidor somente em `127.0.0.1:4140` (nunca exposto à rede), JSON em
UTF-8, erros como `{"erro": "..."}` com 400/404/405 conforme o caso.

| Rota | Método | O que devolve |
|---|---|---|
| `/` | GET | A estação: placa, relógio, quadro split-flap, trilhos com desvio, bilhetes e bilheteria |
| `/api/saude` | GET | `{"ok": true, "versao": ..., "slogan": ..., "host": "127.0.0.1"}` |
| `/api/demo` | GET | Relatório do exemplo embutido |
| `/api/grafico.svg` | GET | Mapa da linha da demo em SVG |
| `/api/scan` | POST `{"pasta": "/caminho/local"}` | Relatório da pasta indicada |
| `/api/analisar` | POST `{"arquivos": [{"nome": ..., "conteudo": ...}]}` | Relatório dos textos enviados (até 200 arquivos) |

O relatório traz `pontuacao`, `conceito`, `resumo` (erros, avisos,
observações, lacunas, duplicatas, sem retorno, destrutivas), `migracoes`
(horário, destino, situação, reversibilidade, operações), `arquivos` e
`achados` (código, severidade, arquivo, linha e mensagem em pt-BR).

## Privacidade

Tudo roda na sua máquina: sem rede externa, sem telemetria, sem conta. O
servidor escuta só em `127.0.0.1`, a varredura lê apenas a pasta que você
indicar (arquivos até 2 MB, primeiro nível) e nenhum conteúdo sai daí. O
SQL das migrações é tratado como texto comum — nunca é executado, e nenhum
banco de dados é aberto.

## Limitações

- É uma auditoria **textual e heurística**, não um parser SQL completo: a
  divisão de comandos por `;` é simples, e construções exóticas (SQL
  dinâmico, `DO $$ ... $$`, strings com `;` dentro de dollar-quoting)
  podem gerar falso positivo ou negativo. Confira os bilhetes antes de
  agir — eles apontam arquivo e linha justamente para isso.
- Não sabe qual ferramenta você usa (Rails, Django, Flyway, Alembic…):
  se a sua ferramenta envolve cada migração numa transação automaticamente
  ou gera o retorno sozinha, os avisos de transação/retorno podem ser
  ruído conhecido do seu fluxo.
- Não valida a semântica contra o esquema real (tabelas/colunas que
  existem, tipos, chaves) — isso exigiria conectar no banco, o que o
  Trilho deliberadamente não faz.
- A varredura não é recursiva: aponte para a pasta exata das migrações.

## Estrutura

```
bin/ara414            lançador (demo/scan/serve/grafico/help)
src/ara414.py         núcleo, estação web, API e gráfico (só stdlib)
tests/test_ara414.py  testes do núcleo, da API, da CLI e do gráfico
exemplo/migracoes/    as 9 migrações do exemplo embutido
tools/gerar_assets.py gera demo.gif e print.png (820×460, Pillow)
assets/               logo.svg, demo.gif, print.png, grafico.svg
```

## Licença

MIT © 2026 allyxzs — veja [LICENSE](LICENSE).
