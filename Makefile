.PHONY: demo scan serve test grafico assets

demo:
	./bin/ara414 demo

scan:
	./bin/ara414 scan exemplo/migracoes

serve:
	./bin/ara414 serve

test:
	PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v

grafico:
	./bin/ara414 grafico > assets/grafico.svg

assets:
	python3 tools/gerar_assets.py
