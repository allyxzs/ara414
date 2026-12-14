# Changelog

## 1.0.0 — 2026-12-14

- Primeira versão do ARA 414 — Trilho, auditor local de migrações de banco.
- Leitura somente de texto (nenhum SQL executado): ordem, lacunas,
  duplicatas, reversibilidade (down pareado ou seção `-- migrate:down`),
  operações destrutivas, transações e nomes fora do padrão.
- CLI `demo` / `scan <pasta> [--json]` / `serve` / `grafico` / `help`,
  API JSON local em `127.0.0.1:4140` e estação web com quadro de partidas
  split-flap, trilhos com desvio, bilhetes picotados e bilheteria.
- Exemplo embutido determinístico (pontualidade 66/100) e pasta
  `exemplo/migracoes` equivalente para o `scan`.
