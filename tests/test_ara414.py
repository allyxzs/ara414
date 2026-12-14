#!/usr/bin/env python3
"""Testes do ARA 414 — Trilho: núcleo, API, CLI e gráfico byte a byte."""

import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))

import ara414  # noqa: E402
from ara414 import (  # noqa: E402
    ErroDeUso, analisar_arquivos, analisar_conteudo, analisar_nome,
    criar_servidor, grafico_svg, main, relatorio_exemplo, scan_pasta,
)


def codigos(relatorio):
    return [a["codigo"] for a in relatorio["achados"]]


def par(numero, slug, corpo_up="BEGIN;\nCREATE TABLE IF NOT EXISTS t "
                              "(id INTEGER);\nCOMMIT;\n"):
    return [("%04d_%s.up.sql" % (numero, slug), corpo_up),
            ("%04d_%s.down.sql" % (numero, slug),
             "BEGIN;\nDROP TABLE IF EXISTS t;\nCOMMIT;\n")]


class TestNomes(unittest.TestCase):
    def test_numerado_up_down(self):
        info = analisar_nome("0007_cria_usuarios.up.sql")
        self.assertEqual(info["numero"], 7)
        self.assertEqual(info["slug"], "cria_usuarios")
        self.assertEqual(info["direcao"], "up")
        self.assertEqual(info["problemas"], [])

    def test_rollback_vira_down(self):
        info = analisar_nome("0007_cria_usuarios_rollback.sql")
        self.assertEqual(info["direcao"], "down")
        self.assertEqual(info["slug"], "cria_usuarios")

    def test_flyway(self):
        info = analisar_nome("V12__adiciona_email.sql")
        self.assertEqual((info["numero"], info["estilo"]), (12, "flyway"))

    def test_sem_numero(self):
        info = analisar_nome("ajuste final.sql")
        self.assertIsNone(info["numero"])
        self.assertTrue(info["problemas"])

    def test_maiusculas_e_espacos(self):
        info = analisar_nome("0001_Cria Usuarios.sql")
        self.assertTrue(any("maiúsculas" in p for p in info["problemas"]))
        self.assertTrue(any("espaços" in p for p in info["problemas"]))

    def test_timestamp(self):
        self.assertTrue(ara414.eh_timestamp(20261214120000, 14))
        self.assertFalse(ara414.eh_timestamp(7, 4))


class TestConteudo(unittest.TestCase):
    def achados(self, texto, direcao="up"):
        return analisar_conteudo("0001_x.up.sql", texto, direcao)["achados"]

    def test_delete_sem_where_erro_com_linha(self):
        a = self.achados("BEGIN;\nDELETE FROM sessoes;\nCOMMIT;\n")
        hit = [x for x in a if x["codigo"] == "delete_sem_where"]
        self.assertEqual(len(hit), 1)
        self.assertEqual(hit[0]["severidade"], "erro")
        self.assertEqual(hit[0]["linha"], 2)

    def test_delete_com_where_ok(self):
        a = self.achados("BEGIN;\nDELETE FROM s WHERE expira < 10;\n"
                         "COMMIT;\n")
        self.assertNotIn("delete_sem_where", [x["codigo"] for x in a])

    def test_where_tautologico(self):
        a = self.achados("DELETE FROM s WHERE 1=1;\n")
        self.assertIn("where_tautologico", [x["codigo"] for x in a])

    def test_update_sem_where_aviso(self):
        a = self.achados("BEGIN;\nUPDATE config SET valor = 1;\nCOMMIT;\n")
        hit = [x for x in a if x["codigo"] == "update_sem_where"]
        self.assertEqual(hit[0]["severidade"], "aviso")

    def test_drop_e_truncate_na_subida(self):
        a = self.achados("BEGIN;\nDROP TABLE legado;\nTRUNCATE logs;\n"
                         "COMMIT;\n")
        cs = [x["codigo"] for x in a]
        self.assertIn("drop_estrutura", cs)
        self.assertIn("truncate", cs)

    def test_drop_coluna(self):
        a = self.achados("BEGIN;\nALTER TABLE u DROP COLUMN email;\n"
                         "COMMIT;\n")
        self.assertIn("drop_coluna", [x["codigo"] for x in a])

    def test_drop_no_retorno_nao_e_achado(self):
        a = self.achados("BEGIN;\nDROP TABLE IF EXISTS u;\nCOMMIT;\n",
                         direcao="down")
        self.assertEqual(a, [])

    def test_comentario_e_literal_nao_disparam(self):
        texto = ("-- nunca faca DROP TABLE usuarios; nem DELETE FROM x\n"
                 "BEGIN;\nINSERT INTO log (msg) VALUES "
                 "('DROP TABLE y; DELETE FROM z');\nCOMMIT;\n")
        a = self.achados(texto)
        self.assertEqual([x for x in a if x["severidade"] == "erro"], [])

    def test_transacao_aberta(self):
        a = self.achados("BEGIN;\nCREATE TABLE IF NOT EXISTS t (id INT);\n")
        self.assertIn("transacao_aberta", [x["codigo"] for x in a])

    def test_sem_transacao_varios_comandos_aviso(self):
        a = self.achados("CREATE TABLE IF NOT EXISTS a (id INT);\n"
                         "CREATE TABLE IF NOT EXISTS b (id INT);\n")
        hit = [x for x in a if x["codigo"] == "sem_transacao"]
        self.assertEqual(hit[0]["severidade"], "aviso")

    def test_commit_sem_begin(self):
        a = self.achados("CREATE TABLE IF NOT EXISTS a (id INT);\nCOMMIT;\n")
        self.assertIn("commit_sem_begin", [x["codigo"] for x in a])

    def test_create_sem_if_not_exists_info(self):
        a = self.achados("BEGIN;\nCREATE TABLE pedidos (id INT);\nCOMMIT;\n")
        hit = [x for x in a if x["codigo"] == "create_sem_if_not_exists"]
        self.assertEqual(hit[0]["severidade"], "info")

    def test_arquivo_vazio(self):
        a = self.achados("-- só um comentário\n")
        self.assertIn("arquivo_vazio", [x["codigo"] for x in a])

    def test_secao_down_interna(self):
        texto = ("-- migrate:up\nBEGIN;\nCREATE TABLE IF NOT EXISTS t "
                 "(id INT);\nCOMMIT;\n-- migrate:down\nBEGIN;\n"
                 "DROP TABLE IF EXISTS t;\nCOMMIT;\n")
        r = analisar_conteudo("0001_t.sql", texto, None)
        self.assertTrue(r["tem_secao_down"])
        self.assertEqual([x for x in r["achados"]
                          if x["severidade"] == "erro"], [])


class TestConjunto(unittest.TestCase):
    def test_exemplo_ancoras(self):
        r = relatorio_exemplo()
        self.assertEqual(r["pontuacao"], 66)
        self.assertEqual(r["conceito"], "C")
        self.assertEqual(r["total_arquivos"], 9)
        self.assertEqual(r["total_migracoes"], 5)
        self.assertEqual(r["resumo"]["erros"], 2)
        self.assertEqual(r["resumo"]["avisos"], 3)
        self.assertEqual(r["resumo"]["infos"], 2)
        self.assertEqual(r["resumo"]["lacunas"], [4])
        self.assertEqual(r["resumo"]["sem_retorno"], 1)
        self.assertEqual(r["resumo"]["destrutivas"], 1)
        situacoes = {m["numero"]: m["situacao"] for m in r["migracoes"]}
        self.assertEqual(situacoes[1], "NO HORÁRIO")
        self.assertEqual(situacoes[5], "DESVIO")
        self.assertEqual(situacoes[6], "ATRASADO")
        horas = {m["numero"]: m["hora"] for m in r["migracoes"]}
        self.assertEqual(horas[5], "00:05")

    def test_exemplo_deterministico(self):
        self.assertEqual(relatorio_exemplo(), relatorio_exemplo())

    def test_lacuna_e_duplicata(self):
        arquivos = par(1, "a") + par(1, "b") + par(3, "c")
        r = analisar_arquivos(arquivos)
        self.assertIn("duplicata", codigos(r))
        self.assertEqual(r["resumo"]["lacunas"], [2])
        self.assertEqual(r["resumo"]["duplicatas"], [1])

    def test_retorno_orfao(self):
        r = analisar_arquivos(par(1, "a") + [
            ("0002_b.down.sql", "BEGIN;\nDROP TABLE b;\nCOMMIT;\n")])
        self.assertIn("retorno_orfao", codigos(r))

    def test_sem_retorno_por_migracao(self):
        r = analisar_arquivos(par(1, "a") + [
            ("0002_b.up.sql",
             "BEGIN;\nCREATE TABLE IF NOT EXISTS b (id INT);\nCOMMIT;\n")])
        self.assertIn("sem_retorno", codigos(r))
        self.assertNotIn("sem_retornos", codigos(r))

    def test_nenhum_retorno_aviso_unico(self):
        r = analisar_arquivos([
            ("0001_a.up.sql",
             "BEGIN;\nCREATE TABLE IF NOT EXISTS a (id INT);\nCOMMIT;\n"),
            ("0002_b.up.sql",
             "BEGIN;\nCREATE TABLE IF NOT EXISTS b (id INT);\nCOMMIT;\n")])
        self.assertEqual(codigos(r).count("sem_retornos"), 1)
        self.assertNotIn("sem_retorno", codigos(r))

    def test_arquivo_unico_com_down_interno_e_reversivel(self):
        r = analisar_arquivos([(
            "0001_t.sql",
            "-- migrate:up\nBEGIN;\nCREATE TABLE IF NOT EXISTS t "
            "(id INT);\nCOMMIT;\n-- migrate:down\nBEGIN;\n"
            "DROP TABLE IF EXISTS t;\nCOMMIT;\n")])
        self.assertTrue(r["migracoes"][0]["reversivel"])
        self.assertEqual(r["pontuacao"], 100)

    def test_timestamp_sem_lacuna(self):
        arquivos = [
            ("20260101090000_a.up.sql",
             "BEGIN;\nCREATE TABLE IF NOT EXISTS a (id INT);\nCOMMIT;\n"),
            ("20260101090000_a.down.sql",
             "BEGIN;\nDROP TABLE IF EXISTS a;\nCOMMIT;\n"),
            ("20260315143000_b.up.sql",
             "BEGIN;\nCREATE TABLE IF NOT EXISTS b (id INT);\nCOMMIT;\n"),
            ("20260315143000_b.down.sql",
             "BEGIN;\nDROP TABLE IF EXISTS b;\nCOMMIT;\n")]
        r = analisar_arquivos(arquivos)
        self.assertEqual(r["modo"], "carimbo")
        self.assertEqual(r["resumo"]["lacunas"], [])
        self.assertNotIn("lacuna", codigos(r))

    def test_ordem_alfabetica_diverge(self):
        arquivos = [
            ("2_b.up.sql",
             "BEGIN;\nCREATE TABLE IF NOT EXISTS b (id INT);\nCOMMIT;\n"),
            ("10_c.up.sql",
             "BEGIN;\nCREATE TABLE IF NOT EXISTS c (id INT);\nCOMMIT;\n")]
        r = analisar_arquivos(arquivos)
        self.assertIn("ordem_alfabetica", codigos(r))

    def test_nome_sem_numero_erro(self):
        r = analisar_arquivos(par(1, "a") + [
            ("ajuste.sql", "UPDATE config SET v = 1 WHERE id = 1;\n")])
        hit = [a for a in r["achados"]
               if a["codigo"] == "nome_fora_do_padrao"
               and a["severidade"] == "erro"]
        self.assertEqual(len(hit), 1)

    def test_par_divergente(self):
        r = analisar_arquivos([
            ("0001_cria_a.up.sql",
             "BEGIN;\nCREATE TABLE IF NOT EXISTS a (id INT);\nCOMMIT;\n"),
            ("0001_apaga_b.down.sql",
             "BEGIN;\nDROP TABLE IF EXISTS b;\nCOMMIT;\n")])
        self.assertIn("par_divergente", codigos(r))

    def test_pontuacao_nunca_negativa(self):
        arquivos = [("x.sql", "DROP TABLE a;\n")] * 30
        r = analisar_arquivos(arquivos)
        self.assertGreaterEqual(r["pontuacao"], 0)


class TestPasta(unittest.TestCase):
    def test_scan_exemplo_do_repo(self):
        r = scan_pasta(str(RAIZ / "exemplo" / "migracoes"))
        self.assertEqual(r["pontuacao"], 66)
        self.assertEqual(r["total_arquivos"], 9)

    def test_scan_ignora_nao_migracoes(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "0001_a.up.sql").write_text(
                "BEGIN;\nCREATE TABLE IF NOT EXISTS a (id INT);\nCOMMIT;\n")
            Path(tmp, "README.md").write_text("# oi\n")
            Path(tmp, "sub").mkdir()
            r = scan_pasta(tmp)
            self.assertEqual(r["total_arquivos"], 1)
            self.assertIn("README.md", r["ignorados"])
            self.assertIn("sub/", r["ignorados"])

    def test_scan_pasta_inexistente(self):
        with self.assertRaises(ErroDeUso):
            scan_pasta("/nao/existe/mesmo")

    def test_scan_arquivo_no_lugar_de_pasta(self):
        with self.assertRaises(ErroDeUso):
            scan_pasta(str(RAIZ / "README.md")) \
                if (RAIZ / "README.md").exists() else scan_pasta(__file__)

    def test_scan_pasta_vazia(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ErroDeUso):
                scan_pasta(tmp)


class TestGrafico(unittest.TestCase):
    def test_grafico_byte_a_byte(self):
        esperado = (RAIZ / "assets" / "grafico.svg").read_bytes()
        self.assertEqual(grafico_svg().encode("utf-8"), esperado)

    def test_grafico_contem_lacuna_e_nota(self):
        svg = grafico_svg()
        self.assertIn("lacuna", svg)
        self.assertIn("66/100", svg)
        self.assertIn("ARA 414", svg)


class TestApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servidor = criar_servidor(0)
        cls.porta = cls.servidor.server_address[1]
        cls.fio = threading.Thread(target=cls.servidor.serve_forever,
                                   daemon=True)
        cls.fio.start()

    @classmethod
    def tearDownClass(cls):
        cls.servidor.shutdown()
        cls.servidor.server_close()

    def pede(self, rota, metodo="GET", corpo=None):
        dados = None
        cabecalhos = {}
        if corpo is not None:
            dados = corpo if isinstance(corpo, bytes) else \
                json.dumps(corpo).encode("utf-8")
            cabecalhos["Content-Type"] = "application/json"
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.porta, rota),
            data=dados, headers=cabecalhos, method=metodo)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def test_host_so_local(self):
        self.assertEqual(self.servidor.server_address[0], "127.0.0.1")
        self.assertEqual(ara414.HOST, "127.0.0.1")
        self.assertEqual(ara414.PORTA_PADRAO, 4140)

    def test_pagina_estacao(self):
        status, corpo = self.pede("/")
        self.assertEqual(status, 200)
        self.assertIn("PARTIDAS", corpo)
        self.assertIn("BILHETERIA", corpo)
        self.assertNotIn("http://", corpo.replace(
            "http://127.0.0.1:4140", ""))
        self.assertNotIn("https://", corpo)

    def test_saude_e_demo(self):
        status, corpo = self.pede("/api/saude")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(corpo)["ok"])
        status, corpo = self.pede("/api/demo")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(corpo)["pontuacao"], 66)

    def test_grafico_api(self):
        status, corpo = self.pede("/api/grafico.svg")
        self.assertEqual(status, 200)
        self.assertTrue(corpo.startswith("<svg"))

    def test_404(self):
        status, corpo = self.pede("/api/nao-existe")
        self.assertEqual(status, 404)
        self.assertIn("erro", json.loads(corpo))

    def test_405(self):
        self.assertEqual(self.pede("/api/demo", "POST", {})[0], 405)
        self.assertEqual(self.pede("/api/scan", "GET")[0], 405)
        self.assertEqual(self.pede("/api/demo", "PUT", {})[0], 405)
        self.assertEqual(self.pede("/api/demo", "DELETE")[0], 405)

    def test_scan_ok_e_400(self):
        status, corpo = self.pede(
            "/api/scan", "POST",
            {"pasta": str(RAIZ / "exemplo" / "migracoes")})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(corpo)["pontuacao"], 66)
        self.assertEqual(self.pede("/api/scan", "POST", {})[0], 400)
        self.assertEqual(self.pede(
            "/api/scan", "POST", {"pasta": "/nao/existe"})[0], 400)
        self.assertEqual(self.pede("/api/scan", "POST", b"{quebrado")[0],
                         400)

    def test_analisar_ok_e_400(self):
        status, corpo = self.pede("/api/analisar", "POST", {"arquivos": [
            {"nome": "0001_a.up.sql",
             "conteudo": "BEGIN;\nDELETE FROM a;\nCOMMIT;\n"}]})
        self.assertEqual(status, 200)
        self.assertIn("delete_sem_where", codigos(json.loads(corpo)))
        self.assertEqual(self.pede("/api/analisar", "POST",
                                   {"arquivos": []})[0], 400)
        self.assertEqual(self.pede("/api/analisar", "POST",
                                   {"arquivos": [{"nome": "x"}]})[0], 400)


class TestCli(unittest.TestCase):
    def roda(self, args):
        saida, erro = io.StringIO(), io.StringIO()
        with redirect_stdout(saida), redirect_stderr(erro):
            codigo = main(args)
        return codigo, saida.getvalue(), erro.getvalue()

    def test_demo_exit_0(self):
        codigo, saida, _ = self.roda(["demo"])
        self.assertEqual(codigo, 0)
        self.assertIn("QUADRO DE PARTIDAS", saida)
        self.assertIn("66/100", saida)

    def test_help_e_versao(self):
        self.assertEqual(self.roda(["help"])[0], 0)
        codigo, saida, _ = self.roda(["--version"])
        self.assertEqual(codigo, 0)
        self.assertIn(ara414.VERSAO, saida)

    def test_scan_com_erros_exit_1(self):
        codigo, saida, _ = self.roda(
            ["scan", str(RAIZ / "exemplo" / "migracoes")])
        self.assertEqual(codigo, 1)
        self.assertIn("DESVIO", saida)

    def test_scan_json(self):
        codigo, saida, _ = self.roda(
            ["scan", str(RAIZ / "exemplo" / "migracoes"), "--json"])
        self.assertEqual(codigo, 1)
        self.assertEqual(json.loads(saida)["pontuacao"], 66)

    def test_scan_limpo_exit_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            for nome, texto in par(1, "a"):
                Path(tmp, nome).write_text(texto)
            codigo, saida, _ = self.roda(["scan", tmp])
            self.assertEqual(codigo, 0)
            self.assertIn("100/100", saida)

    def test_uso_errado_exit_2(self):
        self.assertEqual(self.roda(["scan"])[0], 2)
        self.assertEqual(self.roda(["scan", "/nao/existe"])[0], 2)
        self.assertEqual(self.roda(["voar"])[0], 2)
        self.assertEqual(self.roda(["serve", "--porta", "abc"])[0], 2)

    def test_grafico_cli(self):
        codigo, saida, _ = self.roda(["grafico"])
        self.assertEqual(codigo, 0)
        self.assertEqual(saida, grafico_svg())


if __name__ == "__main__":
    unittest.main()
