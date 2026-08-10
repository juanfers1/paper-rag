# paper-rag

RAG local y trazable para artículos: PDF → chunks → embeddings locales → Chroma →
retrieval → respuesta con fuentes. PR-0 añade configuración validada, SQLite canónico,
dos protocolos de modelos, políticas por colección y un harness de evaluación reproducible.
PR-1 añade segmentación en ProofUnits, validación humana ciega, fichas de técnica y golden
sets con positivos a nivel de prueba. PR-2 añade tres retrievals locales, fusión RRF,
un relevance gate experimental y comparación reproducible contra el baseline. PR-3 añade tutoría
Socrática N1–N4 con escalamiento estricto, grounding congelado, guardia fail-closed y telemetría de
desbloqueo. PR-4 añade normalización y confirmación humana de enunciados, generación Lean con
`sorry` y elaboración sandboxed hasta `STATEMENT_ELABORATED`.

## Requisitos e instalación

- Python 3.12 o posterior.
- Acceso a internet durante la instalación y la primera descarga del modelo de embeddings.
- Claves de API solo si se usarán proveedores remotos.

La instalación es **congelada** (S02A / ADR-041): se instala el mismo grafo de
dependencias exacto que usa CI, con hashes. `--require-hashes` obliga a pip a no
resolver nada — cada artefacto queda fijado por digest — de modo que su entorno
local y CI no puedan discrepar en silencio sobre una versión.

Elija el lock de su plataforma: `requirements/macos-py312.txt` o
`requirements/linux-py312.txt`.

```bash
python3.12 -m venv .venv
source .venv/bin/activate

# Reemplace macos-py312 por linux-py312 según corresponda.
pip install --require-hashes -r requirements/macos-py312.txt
# El proyecto, sin volver a resolver dependencias.
pip install -e . --no-deps --no-build-isolation

pytest
ruff check .
ruff format --check .
mypy
```

Para cambiar una dependencia: edite `pyproject.toml`, regenere el lock **en la
plataforma correspondiente** y vuelva a verificar.

```bash
pip install pip-tools==7.6.0
python -m tools.regen_lock generate            # detecta la plataforma actual
python -m tools.lockfile verify --platform-id macos-py312
```

El lock de Linux lo genera CI (`.github/workflows/lockfile.yml`) en la misma
imagen que lo instala; descargue el artefacto `linux-py312-lock` y confírmelo.
Una declaración modificada invalida el lock por fingerprint, así que un lock
obsoleto falla en CI en lugar de pasar inadvertido.

Copie `.env.example` a `.env` y complete únicamente las claves necesarias. Nunca ponga
secretos en `config.yaml`.

## Inicio rápido

```bash
paper-rag db migrate
paper-rag config validate
paper-rag providers validate

paper-rag add-pdf ruta/al/articulo.pdf
paper-rag add-pdfs-dir data/raw_pdfs
paper-rag list-papers
paper-rag ask "¿Qué papel cumple la propiedad universal?"
```

Los embeddings se calculan localmente con `BAAI/bge-small-en-v1.5` por defecto. La
primera indexación descarga el modelo; después no consume una API de embeddings.

## ProofUnits y fichas de técnica

La segmentación es reanudable por artículo. Las unidades permanecen `proposed` hasta una
decisión humana explícita:

```bash
paper-rag segment run
paper-rag segment status
paper-rag segment export-review --output data/golden/segment-review.jsonl
# complete verdict/reviewer fields in the JSONL file
paper-rag segment import-review data/golden/segment-review.jsonl --threshold 0.8
paper-rag cards extract
```

Para migrar positivos de artículo/span a ProofUnits validados:

```bash
paper-rag golden migrate data/golden/analogies-v0.jsonl \
  --output data/golden/analogies-v1.jsonl
paper-rag eval import data/golden/analogies-v1.jsonl
paper-rag eval run analogies-v1 --task retrieval-baseline
```

Los positivos sin correspondencia verificable quedan en `needs-annotation.jsonl`; la
migración nunca adivina. Consulte el
[`runbook ×50`](docs/runbooks/pr1-segmentation-x50.md) para el ciclo operativo completo.

## Retrieval fusionado y gate experimental

Sincronice los índices derivados y ejecute baseline y fusión sobre el mismo dataset/split:

```bash
paper-rag index rebuild-lexical
paper-rag index sync-statements
paper-rag index sync-techniques
paper-rag eval run analogies-v1 --task retrieval-baseline
paper-rag eval run analogies-v1 --task retrieval-fusion
paper-rag eval compare BASELINE_RUN FUSION_RUN
paper-rag eval calibrate-gate FUSION_RUN
```

El gate se entrega en modo de observación y nunca aplica automáticamente los thresholds del
sweep. `ask` conserva `baseline` como default; `--mode fusion` permite probar el nuevo flujo. Si
el gate se abstiene, se registra un job trazable y no se construye ni llama ningún provider.
Consulte el [`runbook de PR-2`](docs/runbooks/pr2-reevaluation.md).

## Tutoría Socrática

Inicie una sesión, solicite pistas de un nivel a la vez y registre el primer nivel suficiente:

```bash
paper-rag socratic start "ENUNCIADO" --progress "PROGRESO ACTUAL"
paper-rag socratic hint SESSION_ID
paper-rag socratic unblocked SESSION_ID --level N2
paper-rag socratic show SESSION_ID
paper-rag socratic report --output reports/socratic.md
```

La escalada máxima es +1; una violación de contrato se oculta sin retry automático. Consulte el
[`runbook de PR-3`](docs/runbooks/pr3-socratic-loop.md).

## Formalización del enunciado y Lean

La identidad de formalización requiere un proyecto Lake fijado por el propietario, pero S06 nunca
lo monta ni ejecuta Lean en el host. Configure `formalization.lean_project_dir` para procedencia y
un `formalization.lean_oci_image` revisado y fijado como `repositorio@sha256:...`; la imagen contiene
las dependencias y los puntos de entrada de compilación/auditoría. paper-rag no descarga la imagen,
Lean ni Mathlib. La capacidad permanece deshabilitada hasta el levantamiento explícito del gate de
S01. Luego ejecute:

```bash
paper-rag formalize start "ENUNCIADO INFORMAL"
paper-rag formalize confirm SESSION_ID
# o: paper-rag formalize confirm SESSION_ID --edit interpretation.json
paper-rag formalize generate SESSION_ID
paper-rag formalize elaborate SESSION_ID
paper-rag formalize show SESSION_ID
paper-rag formalize report --output reports/formalization.md
```

La confirmación humana es obligatoria. El compilador real rechaza toolchains ausentes o distintos
del pin, ejecuta el código generado con timeout/límites/aislamiento de red y persiste la evidencia
antes de permitir `STATEMENT_ELABORATED`. Ese estado solo afirma que el enunciado elabora; no afirma
que exista una prueba. Consulte el
[`runbook de PR-4`](docs/runbooks/pr4-statement-formalization.md).
## Evaluación


Importe y ejecute el golden set de analogías:

```bash
paper-rag eval import data/golden/analogies-v0.jsonl
paper-rag eval run analogies-v0 --task retrieval-baseline
paper-rag eval report 1 --output reports/run-1.md
```

Para el hint bench, cree un archivo de routing explícito:

```yaml
# routing.yaml
models:
  - opencode-go/deepseek-v4-flash
  - opencode-go/glm-5.2
collection: public-papers
```

```bash
paper-rag eval import data/golden/hint-bench-v0.jsonl
paper-rag eval run hint-bench-v0 --task model-output --models-config routing.yaml
paper-rag eval export-blind 2 --output review.jsonl
paper-rag eval import-scores 2 scores.jsonl
```

Todas las evaluaciones desactivan fallback. Si el modelo efectivo difiere del solicitado,
la corrida queda `invalid`. PR-0 tampoco hace fallback automático en producción: la spec
lo reserva para T1b.

## Configurar providers y modelos

`config.yaml` contiene solo datos no secretos:

```yaml
providers:
  local:
    type: openai-compatible
    base_url: http://localhost:8000/v1
    requires_api_key: false

models:
  local/my-model:
    provider: local
    model_name: upstream-model-name
    retention_class: local-only

tasks:
  ask:
    models: [local/my-model]
```

Los únicos tipos de transporte son `anthropic-messages` y `openai-compatible`. Para un
provider remoto, use `api_key_env` o la convención `<PROVIDER>_API_KEY`. Añada precios
solo desde un snapshot verificado, en USD por millón de tokens; si faltan, el costo se
guarda como `null` con su razón.

Las colecciones pueden restringir modelos mediante IDs/patrones, clases de retención y
ZDR. La política filtra esas restricciones y las capacidades antes de elegir un modelo.

## Estado, privacidad y alcance

- SQLite: `data/paper_rag.sqlite3`.
- Chroma: `data/chroma_db/`.
- PDFs de entrada sugeridos: `data/raw_pdfs/`.
- Los prompts completos no se guardan en `provider_calls`; se guardan hashes y metadata.
- Las salidas de evaluación sí se persisten para revisión humana explícita.
- Un `STATEMENT_ELABORATED` nunca equivale a `PROOF_VERIFIED`; la guardia de dominio
  exige compilación, cero goals, auditoría de axiomas y hashes iguales.

Pendiente después de PR-4: GUI, OCR, conceptos/discovery, arXiv/Semantic Scholar, gate definitivo,
pesos/fusión aprendida, taxonomía final, generación/reparación/auditoría de pruebas Lean,
`PROOF_VERIFIED`, MCP y despliegue remoto. Consulte
[`docs/operating-guide.md`](docs/operating-guide.md) para operar y auditar evaluaciones.
