# PR-0 operating guide

## 1. Estado local

`config.yaml` define las rutas. Con la configuración incluida:

- `data/paper_rag.sqlite3`: estado canónico, jobs, llamadas y evaluaciones;
- `data/chroma_db/`: índice regenerable desde los PDFs;
- `data/raw_pdfs/`: bandeja de entrada sugerida;
- `reports/`: reportes Markdown opcionales.

Ejecute `paper-rag db migrate` antes del primer uso. El comando crea de forma idempotente
el usuario, proyecto y colección locales. Las foreign keys están activas y las migraciones
aplicadas quedan en `schema_migrations`.

## 2. Trazabilidad de generación

Cada llamada pasa por `PolicyEngine` y `ProviderRegistry`:

1. se filtran política de colección, modelo y capacidades;
2. se resuelve un modelo autorizado;
3. se comprueba el presupuesto si existe pricing verificable;
4. cada intento de transporte se guarda en `provider_calls`;
5. el job enlazado guarda tarea, hashes, modelo solicitado/efectivo, prompt/config y error.

No se almacenan prompts completos por defecto. `request_metadata_json` contiene hashes,
parámetros derivados y números de intento. Un costo desconocido queda `NULL`, nunca cero
por suposición.

## 3. Baseline de retrieval

```bash
paper-rag eval import data/golden/analogies-v0.jsonl
paper-rag eval run analogies-v0 --task retrieval-baseline --split dev
paper-rag eval report <run-id>
```

El importador valida todo el JSONL antes de escribir: IDs únicos, splits y relevancia,
consistencia de `no_match`, justificación pedagógica y positivos existentes cuando el
corpus permite comprobarlos. Una reimportación idéntica no crea filas nuevas.

La corrida guarda commit Git, hash de config, prompt version, input hashes y chunk IDs. Si
queda `running` por una interrupción, el mismo comando la reanuda y omite ejemplos ya
persistidos. Un error individual se registra y no elimina los demás resultados.

Métricas PR-0:

- `hit_at_5`: fracción de positivos con un paper/span correcto en los cinco primeros;
- `mrr`: rango recíproco medio del primer positivo;
- `correct_abstentions`: casos `no_match` sin candidatos;
- `false_matches`: casos `no_match` con al menos un candidato.

La abstención aún no es una métrica calibrada ni un relevance gate definitivo.

## 4. Comparación de modelos y revisión ciega

```bash
paper-rag eval run hint-bench-v0 --task model-output --models-config routing.yaml
paper-rag eval export-blind <run-id> --output review.jsonl
paper-rag eval import-scores <run-id> scores.jsonl
```

Cada modelo recibe exactamente el mismo input, contexto y prompt version por ejemplo. No
hay fallback. El resultado registra modelos solicitado/efectivo, tokens, costo, latencia,
record ID, hashes y contexto. Cualquier mismatch vuelve inválida toda la corrida.

La exportación ciega usa `review_id` y candidatos anonimizados; no contiene nombres de
modelo o provider. El score JSONL exige valores 0–2 para `correctness`, `spoiler`,
`usefulness`, `analogy_fidelity`, `analogy_appropriateness` y `contract_compliance`, más
`reviewer_notes`. IDs ajenos a la corrida se rechazan antes de escribir.

## 5. Diagnóstico

- `config validate` falla: corrija referencias o variables secretas indicadas.
- `providers validate` falla: compruebe `base_url`, protocolo y la variable `api_key_env`.
- PDF sin texto: OCR está fuera de PR-0; use un PDF con capa de texto.
- Costo `null`: falta pricing verificado o el provider no devolvió tokens.
- Corrida `invalid`: revise `requested_models_json` y `effective_models_json`.
- Resultado retrieval inesperado: regenere Chroma reindexando los PDFs y conserve SQLite
  si necesita mantener procedencia histórica.

## 6. Verificación del checkout

```bash
python -m pytest
python -m ruff check .
python -m ruff format --check .
paper-rag --help
```

Las pruebas por defecto no usan red ni descargan modelos reales. Las rutas reales se
reservan para tests marcados `external`.

## 7. Operación PR-1

La segmentación, revisión humana, extracción de fichas y migración del golden set se documentan
paso a paso en [`runbooks/pr1-segmentation-x50.md`](runbooks/pr1-segmentation-x50.md). El flujo es
reanudable por artículo/unidad y conserva los PDFs originales porque los offsets de ProofUnit se
interpretan contra el texto de la versión de parser registrada.

## 8. Operación PR-2

Los índices `chunk_fts`, `statements` y `technique_cards_idx` son estado derivado y regenerable.
Manténgalos con `paper-rag index rebuild-lexical|sync-statements|sync-techniques`. La evaluación
`retrieval-fusion` persiste los tres ranklists, candidatos RRF, rangos por señal, decisión del gate
y snapshot completo de sus thresholds. `eval compare` solo admite el mismo dataset/split y muestra
la procedencia por columna; `eval calibrate-gate` produce una curva dev que nunca modifica config.

El modo predeterminado de `ask` sigue siendo baseline. En `--mode fusion`, una abstención termina
antes de construir el registry del provider: queda un job `ask` exitoso con la decisión en
metadata y cero filas nuevas en `provider_calls`. El procedimiento completo está en
[`runbooks/pr2-reevaluation.md`](runbooks/pr2-reevaluation.md).

## 9. Operación PR-3

El bucle socrático usa retrieval fusion congelado por sesión, contratos N1–N4, guard determinista
fail-closed, escalamiento estricto de un nivel y un tope de costo de USD 1.00 por defecto. Los
comandos `paper-rag socratic start|hint|unblocked|show|list|report` y la evaluación
`--task socratic-hints` están documentados, junto con la revisión humana ciega, en
[`runbooks/pr3-socratic-loop.md`](runbooks/pr3-socratic-loop.md).
