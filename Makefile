.PHONY: install lint test pipeline pack all clean

install:
	python -m pip install -r requirements.txt

lint:
	python -m ruff check .

test:
	python -m pytest -q

pipeline:
	python scripts/run_pipeline.py --fresh

pack:
	python scripts/build_findings_pack.py

all: lint test pipeline pack

clean:
	rm -rf out/*.csv out/*.json out/*.md out/*.xlsx out/*.pptx out/*.db out/*.jsonl out/data
