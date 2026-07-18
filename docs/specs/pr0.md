Especificación de implementación (v2, greenfield) — PR-0 para `paper-rag`
0. Propósito de este documento
Este documento es la instrucción operativa para un coding harness con modelo. No debe volver a rediseñar el producto ni proponer una v5. El repositorio original `paper-rag` se perdió, así que su trabajo es fundar el repositorio desde cero: implementar el núcleo RAG mínimo (guiado por el diseño de referencia del Apéndice A) junto con los cimientos descritos abajo, como un primer PR pequeño, probado y reversible.
El objetivo de PR-0 es construir los cimientos que permiten medir antes de seguir construyendo:

0. núcleo RAG mínimo y funcional (ingesta de PDFs → chunking → embeddings locales → Chroma → retrieval → `ask`);
1. persistencia mínima y trazable;
2. configuración validada;
3. dos adaptadores de protocolo para modelos;
4. políticas por colección y modelo;
5. harness de evaluación reproducible;
6. importación y ejecución del golden set A;
7. registro de uso, costos, errores e idempotencia;
8. invariantes formales para distinguir elaboración de enunciados y verificación de pruebas.

No se implementan todavía la GUI, RRF, las fichas de técnica, el agente Lean completo, MCP, ni la reconstrucción del grafo de conceptos y los comandos de descubrimiento del proyecto original (ver Apéndice A.3 y §19).
1. Contexto: el repositorio original se perdió
`paper-rag` existió y funcionó por CLI, pero su código ya no está disponible. Consecuencias para PR-0:

* No hay repositorio que inspeccionar ni CLI heredada que preservar. PR-0 es greenfield.
* Nada irreemplazable se perdió: el código se reconstruye (el Apéndice A documenta su diseño, stack e interfaz, recuperados de la sesión donde se construyó); el índice vectorial se regenera re-indexando los PDFs del usuario; el grafo de conceptos se regenerará cuando se reconstruya `concepts` en un PR posterior (costo: algunas llamadas de API).
* Ventaja del greenfield: los cimientos de esta especificación (persistencia, procedencia, políticas, idempotencia) entran desde el commit 1 en vez de retro-encajarse en código existente — que era la parte más delicada de la versión anterior de esta spec. Los defectos conocidos del original (Apéndice A.4) no deben replicarse.

La implementación debe seguir el diseño de referencia del Apéndice A para el núcleo y esta especificación para los cimientos. No inventar una arquitectura distinta a la descrita, ni crear funcionalidad más allá del alcance de la sección 3.
2. Instrucción principal para el coding harness
Misión
Implementar PR-0 — Foundations and Evaluation Harness.
Regla de trabajo
Antes de escribir funcionalidad:

1. leer el Apéndice A (diseño de referencia del original y stack a reutilizar);
2. crear el scaffolding del repositorio: estructura de la sección 12, `pyproject.toml`, formatter/linter, pytest, `.gitignore`, `.env.example`;
3. escribir un resumen corto de las decisiones de stack tomadas;
4. implementar el núcleo RAG mínimo (A.2) directamente sobre las interfaces nuevas (config validada, providers, políticas) — no en versión legacy para migrarlo después;
5. implementar los cimientos por pasos pequeños;
6. ejecutar todas las pruebas después de cada bloque importante.

No introducir librerías fuera del stack del Apéndice A sin una razón concreta.
Política de decisiones

* Preferir cambios mínimos.
* Preservar compatibilidad con la CLI actual.
* No introducir Postgres, auth, frontend ni servicios externos.
* No guardar secretos en el repositorio.
* No hardcodear IDs de modelos.
* No construir abstracciones especulativas más allá de PR-0.
* Cuando haya dos opciones equivalentes, usar la más estándar del ecosistema Python o la indicada en el Apéndice A.
* Si una decisión no afecta la interfaz ni los datos, elegir una opción razonable y documentarla; no bloquear el trabajo con preguntas innecesarias.

3. Alcance exacto de PR-0
PR-0 debe entregar:

```text
Core — núcleo RAG mínimo (ingesta local, chunking, embeddings, Chroma, retrieval, ask)
T0a — persistencia mínima y migraciones
T1a — clientes de protocolo para modelos
Config — esquema y validación
Policies — selección permitida por colección/modelo
Evaluation — importación, ejecución, persistencia y reporte
Golden set A — esquema versionado
Verification invariant — estados y guardas
Tests — unitarios e integración
Docs — README operativo y ADRs

```

PR-0 no debe implementar:

```text
GUI web
reconstrucción de concepts/discovery (grafo, find-gaps, find-analogies, suggest-concepts)
búsqueda automática arXiv / Semantic Scholar
auth o cuentas
multiusuario en la interfaz
PostgreSQL
ProofUnit parser completo
fichas de técnica
taxonomía final
RRF
relevance gate definitivo
motor socrático
agente de formalización
sandbox Lean completo
MCP
OCR
despliegue remoto

```

4. Invariantes globales
Estas reglas deben aparecer en código, pruebas o ADRs; no solo en comentarios informales.
4.1 Verificación formal

```text
STATEMENT_ELABORATED ≠ PROOF_VERIFIED

```

Un archivo Lean que contiene `sorry` puede elaborarse, pero no constituye una prueba verificada.
Estados mínimos de dominio:

```text
DRAFT
INTERPRETATION_PROPOSED
INTERPRETATION_CONFIRMED
STATEMENT_GENERATED
STATEMENT_ELABORATED
PROOF_GENERATED
PROOF_COMPILED
PROOF_AUDITED
PROOF_VERIFIED
FAILED

```

La función o guardia que permita crear un artefacto verificado debe exigir, en el futuro:

```text
compiler_exit_code == 0
target_declaration_exists == true
unsolved_goals == 0
"sorryAx" not in transitive_axioms
non_allowlisted_axioms is empty
compiled_source_hash == submitted_source_hash

```

En PR-0 no se necesita ejecutar Lean, pero sí:

* definir los estados;
* documentar la transición válida;
* impedir semánticamente que `STATEMENT_ELABORATED` sea tratado como `PROOF_VERIFIED`;
* incluir pruebas unitarias de la guardia.

4.2 Evaluaciones

* El fallback está desactivado durante evaluaciones.
* Cada resultado registra el modelo solicitado y el modelo efectivo.
* Si ambos no coinciden, la corrida de evaluación debe marcarse como inválida o fallida.
* Los modelos se comparan con el mismo input, contexto recuperado y versión de prompt.

4.3 Privacidad
La política se evalúa en este orden:

```text
política de colección
→ modelo permitido
→ capacidades requeridas
→ routing
→ fallback permitido

```

Nunca seleccionar primero un modelo para luego comprobar si estaba permitido.
4.4 Trazabilidad
Todo artefacto generado o llamada externa debe poder responder:

```text
qué tarea lo produjo
qué input exacto utilizó
qué modelo se pidió
qué modelo respondió
qué prompt/config se usó
cuánto costó aproximadamente
si hubo fallback
qué error ocurrió
cuándo se produjo

```

5. Persistencia mínima — T0a
Usar SQLite como estado canónico local.
Introducir una solución de migraciones pequeña y estándar (scripts SQL numerados aplicados en orden, o Alembic si se adopta SQLAlchemy). No crear un framework propio de migraciones.
5.1 Tablas físicas de PR-0
Crear únicamente las tablas que PR-0 usa:
`users`

```text
id
display_name
created_at
updated_at

```

Se crea un usuario local por defecto durante inicialización o bootstrap.
`projects`

```text
id
user_id
name
description
created_at
updated_at

```

`collections`

```text
id
project_id
name
owner_user_id
visibility
allowed_models_json
allowed_retention_classes_json
created_at
updated_at

```

Valores iniciales posibles de `visibility`:

```text
private
project
public

```

`source_documents`

```text
id
collection_id
external_id
title
source_type
content_hash
metadata_json
created_at
updated_at

```

`jobs`

```text
id
project_id
task_name
status
idempotency_key
requested_model_id
effective_model_id
prompt_version
config_hash
input_content_hash
fallback_used
started_at
finished_at
error_code
error_message
metadata_json

```

Restricción única:

```text
UNIQUE(task_name, idempotency_key)

```

`provider_calls`

```text
id
job_id
provider_name
protocol
requested_model_id
effective_model_id
provider_request_id
status
input_tokens
output_tokens
estimated_cost_usd
pricing_snapshot_json
latency_ms
fallback_used
error_type
error_message
request_metadata_json
response_metadata_json
created_at

```

No guardar prompts o contenido privado completo por defecto. Guardar hashes y metadatos; permitir logging de contenido solo mediante opción explícita para desarrollo.
`evaluation_examples`

```text
id
dataset_name
dataset_version
split
example_type
payload_json
content_hash
created_at

```

`evaluation_runs`

```text
id
dataset_name
dataset_version
task_name
status
config_hash
prompt_version
requested_models_json
fallback_disabled
started_at
finished_at
summary_metrics_json
notes

```

`retrieval_results`

```text
id
evaluation_run_id
evaluation_example_id
rank
candidate_id
candidate_source_id
score
signal
metadata_json
created_at

```

En PR-0, `signal` puede ser:

```text
baseline_v0

```

En fases posteriores podrá contener:

```text
statement
technique
lexical
rrf

```

5.2 Entidades futuras
No crear todavía tablas físicas para:

```text
sections
theorem_statements
proof_units
text_chunks nuevos
technique_cards
formalization_sessions
compiler_runs
repair_attempts
verified_artifacts
axiom_audits

```

Documentarlas en un ADR de dominio para futuras migraciones.
5.3 Claves e IDs

* Usar UUID u otro estándar ya usado por el proyecto.
* Fechas en UTC.
* JSON estable y serializable.
* Evitar duplicar `user_id` en todas las tablas si se puede derivar mediante relaciones.
* Mantener foreign keys habilitadas en SQLite.

6. Idempotencia
La clave de idempotencia no puede depender solo del contenido.
Implementar:

```text
idempotency_key = SHA256(
    task_name
    + input_content_hash
    + parser_version
    + prompt_version
    + requested_model_id
    + generation_parameters_hash
    + taxonomy_version_or_empty
    + relevant_config_hash
)

```

La serialización de estos valores debe ser determinista.
Pruebas obligatorias:

* mismo input y config → misma clave;
* cambio de prompt → clave distinta;
* cambio de modelo → clave distinta;
* cambio de parámetros → clave distinta;
* orden distinto en mapas equivalentes → misma clave.

7. Configuración
Crear o extender un esquema de configuración validado.
Preferir la librería de configuración ya usada. Si no existe, usar una solución estándar y pequeña.
7.1 Ejemplo de configuración

```yaml
providers:
  anthropic:
    type: anthropic-messages
    base_url: https://api.anthropic.com

  opencode-go-openai:
    type: openai-compatible
    base_url: https://opencode.ai/zen/go/v1

  # NOTA: no declarar un provider tipo anthropic-messages para OpenCode Go.
  # Su documentación solo especifica un endpoint OpenAI-compatible; agregar
  # otro protocolo únicamente si se verifica contra su documentación oficial.

  openai:
    type: openai-compatible
    base_url: https://api.openai.com/v1

  local:
    type: openai-compatible
    base_url: http://localhost:8000/v1

models:
  anthropic/claude-fable-5:
    provider: anthropic
    tool_calling: true
    structured_output: true
    sampling_parameters: false
    retention_class: required-30-days
    supports_zdr: false

  anthropic/claude-sonnet-5:
    provider: anthropic
    tool_calling: true
    structured_output: true
    sampling_parameters: false
    retention_class: account-dependent
    supports_zdr: account-dependent

  opencode-go/deepseek-v4-flash:
    provider: opencode-go-openai
    tool_calling: true
    structured_output: false
    sampling_parameters: true
    retention_class: zero-retention
    supports_zdr: true

  opencode-go/glm-5.2:
    provider: opencode-go-openai
    tool_calling: true
    structured_output: false
    sampling_parameters: true
    retention_class: zero-retention
    supports_zdr: true

tasks:
  proof_guidance:
    models:
      - anthropic/claude-fable-5
      - anthropic/claude-sonnet-5
    max_cost_per_request_usd: 0.30

  technique_cards:
    models:
      - opencode-go/deepseek-v4-flash
      - opencode-go/glm-5.2
    max_cost_per_job_usd: 3.00
    on_exhaustion: pause

  formalization:
    models:
      - anthropic/claude-fable-5
      - openai/gpt-5.6
    require_tool_execution: true

  evaluation:
    fallback_disabled: true

collections:
  public-papers:
    allowed_retention_classes:
      - local-only
      - zero-retention
      - account-dependent
      - required-30-days

  private-notes:
    allowed_retention_classes:
      - local-only
      - zero-retention

  confidential-drafts:
    allowed_models:
      - local/*

```

Los valores sobre retención son configuración declarativa, no hechos inferidos en código. El sistema no debe adivinar políticas a partir del nombre del proveedor.
7.2 Validaciones al arrancar
Validar:

* provider referenciado existe;
* modelo referenciado existe en config;
* protocolo soportado;
* tarea tiene al menos un modelo;
* parámetros no permitidos no se envían;
* evaluación tiene fallback desactivado;
* políticas de colección son coherentes;
* secretos requeridos existen en variables de entorno;
* ningún secreto aparece en logs.

La validación remota del catálogo de modelos debe ser opcional y tolerante a endpoints que no implementen listado.
Comandos:

```bash
paper-rag config validate
paper-rag providers validate

```

8. T1a — Adaptadores de protocolo
Implementar exactamente dos familias de transporte:

```text
AnthropicMessagesClient
OpenAICompatibleClient

```

Ambas deben aceptar `base_url`.
No crear un adaptador por empresa.
8.1 Interfaz común
La interfaz debe representar:

```text
model_id
system_prompt
messages
generation_parameters
tools opcionales
timeout
metadata

```

Respuesta normalizada:

```text
effective_model_id
text
structured_output opcional
tool_calls
input_tokens
output_tokens
provider_request_id
finish_reason
latency_ms
raw_metadata reducido

```

8.2 Errores normalizados
Definir categorías mínimas:

```text
AuthenticationError
PermissionError
ModelNotFoundError
RateLimitError
InvalidRequestError
UnsupportedParameterError
ProviderUnavailableError
TimeoutError
MalformedResponseError
PolicyViolationError
BudgetExceededError

```

Los adaptadores traducen errores específicos del SDK/HTTP a estas categorías.
8.3 Reintentos
En T1a:

* no implementar fallback automático;
* reintentar únicamente errores transitorios;
* máximo configurable y conservador;
* no reintentar errores 4xx semánticos;
* registrar cada intento.

El fallback de producción pertenece a T1b, fuera de PR-0.
8.4 Presupuesto
Antes de una llamada:

* comprobar presupuesto configurado cuando haya suficiente información;
* después de la llamada, registrar uso y costo estimado;
* si el costo exacto no puede calcularse, guardar `null` y la razón.

No inventar precios. La tabla o snapshot de precios debe venir de config.
9. Política por colección y modelo
Crear un componente separado, por ejemplo:

```text
ModelPolicyEngine

```

Entrada:

```text
collection_policy
task_requirements
candidate_model

```

Salida:

```text
allowed: bool
reasons: list[str]

```

Debe comprobar:

* modelo permitido explícitamente;
* patrón permitido;
* clase de retención;
* ZDR requerido;
* tool calling requerido;
* structured output requerido;
* ejecución de herramientas requerida;
* límite de contexto si está declarado.

Pruebas obligatorias:

* un modelo prohibido nunca llega al provider client;
* la política se evalúa antes del routing;
* un fallback no puede escapar la política;
* una colección local-only rechaza modelos remotos.

10. Golden set A
Crear un formato JSONL versionado.
Ruta sugerida, adaptada a la convención real del repositorio:

```text
data/golden/analogies-v0.jsonl

```

10.1 Esquema

```json
{
  "id": "analogy-001",
  "domain": "category-theory",
  "target_statement": "…",
  "expected_techniques": ["universal_property"],
  "relevant_sources": [
    {
      "paper_id": "paper-123",
      "span_hint": "Teorema 4.2 y su prueba, sección 4",
      "relevance": "strong"
    }
  ],
  "hard_negatives": ["paper-456"],
  "no_match": false,
  "pedagogical_rationale": "…",
  "split": "dev",
  "metadata": {}
}

```

Caso sin análogo:

```json
{
  "id": "analogy-017",
  "domain": "computability",
  "target_statement": "…",
  "expected_techniques": ["diagonalization"],
  "relevant_sources": [],
  "hard_negatives": ["paper-099"],
  "no_match": true,
  "pedagogical_rationale": "El corpus no contiene un análogo adecuado.",
  "split": "dev",
  "metadata": {}
}

```

Identificadores en v0: los positivos referencian `paper_id` (+ `span_hint` opcional) porque `ProofUnit` no existe hasta PR-1. Un hit se cuenta cuando el chunk recuperado pertenece a ese paper (y cae dentro del span, si fue declarado y es verificable). PR-1 incluirá la migración del set a `proof_id`.
10.2 Validación
Rechazar:

* IDs duplicados;
* `no_match: true` con positivos;
* positivos inexistentes cuando puedan comprobarse;
* relevancia fuera del enum;
* split inválido;
* ejemplos sin justificación pedagógica.

10.3 Métricas de PR-0
Calcular sobre el retrieval actual:

```text
hit@5
MRR
conteo de abstenciones correctas
conteo de falsos matches en casos no_match

```

No presentar la abstención como métrica calibrada definitiva en esta fase.
10.4 Esquema del hint-bench
El dataset `hint-bench-v0` usa `example_type: hint_problem` con payload mínimo:

```json
{
  "statement": "…",
  "user_progress": "pasos que el usuario ya tiene (puede ser vacío)",
  "expected_technique": "universal_property",
  "requested_level": 1
}

```

Sin esto, `eval import` no tendría qué validar para las corridas de tipo B.
11. Harness de evaluación
11.1 Tipos de corrida
PR-0 debe soportar al menos:
A. Retrieval baseline
Usa el núcleo recién construido (Core) para recuperar candidatos para cada ejemplo del golden set A.
B. Model-output generation
Ejecuta una lista de modelos contra un conjunto de problemas y guarda las respuestas para revisión humana.
No necesita implementar todavía un juez LLM automático.
11.2 Reproducibilidad
Cada corrida registra:

```text
dataset name/version
split
git commit
config hash
prompt version
requested models
effective models
fallback disabled
timestamp
retrieval context IDs
input hashes

```

11.3 Revisión ciega
Agregar exportación para evaluación humana sin mostrar el modelo:

```bash
paper-rag eval export-blind <run-id> --output review.jsonl

```

Y reimportación de puntuaciones:

```bash
paper-rag eval import-scores <run-id> scores.jsonl

```

Rúbrica inicial para pistas:

```text
correctness: 0–2
spoiler: 0–2
usefulness: 0–2
analogy_fidelity: 0–2
analogy_appropriateness: 0–2
contract_compliance: 0–2
reviewer_notes: string

```

11.4 Comandos mínimos
Adaptar los nombres a la CLI existente, preservando sus convenciones:

```bash
paper-rag db migrate
paper-rag config validate
paper-rag providers validate

paper-rag eval import data/golden/analogies-v0.jsonl
paper-rag eval run analogies-v0 --task retrieval-baseline
paper-rag eval report <run-id>

paper-rag eval run hint-bench-v0 --models-config routing.yaml
paper-rag eval export-blind <run-id> --output review.jsonl
paper-rag eval import-scores <run-id> scores.jsonl

```

11.5 Reporte
El reporte debe incluir:

```text
run ID
dataset/version
git commit
config hash
estado
ejemplos procesados
fallos
hit@5
MRR
casos no_match
uso por modelo
costo estimado por modelo
latencia
advertencias de reproducibilidad

```

12. Estructura del repositorio
Esta es la estructura del repositorio nuevo. Puede ajustarse en detalles menores, documentando el porqué.

```text
src/paper_rag/
  core/
    ingest.py            # PDF local → Paper (pypdf)
    chunking.py          # langchain-text-splitters
    embeddings.py        # sentence-transformers, local
    vectorstore.py       # Chroma persistente
    retrieval.py
    ask.py               # generación vía providers/ (nunca cliente directo)

  config/
    schema.py
    loader.py
    hashing.py

  domain/
    verification.py
    policies.py
    errors.py

  providers/
    base.py
    anthropic_messages.py
    openai_compatible.py
    registry.py

  persistence/
    database.py
    models.py
    repositories/
    migrations/

  evaluation/
    schemas.py
    datasets.py
    runner.py
    retrieval.py
    blind_review.py
    metrics.py
    reports.py

  cli/
    db.py
    config.py
    providers.py
    eval.py

tests/
  unit/
  integration/
  fixtures/

docs/
  adr/
    0001-canonical-state-and-sqlite.md
    0002-provider-protocols.md
    0003-verification-states.md
    0004-evaluation-without-fallback.md

```

13. Pruebas obligatorias
13.1 Config

* YAML válido carga correctamente.
* Provider inexistente falla.
* Modelo inexistente falla.
* Tarea sin modelos falla.
* Parámetro no soportado se rechaza antes de la llamada.
* Evaluación con fallback habilitado falla.
* Variables secretas no aparecen en representación/log.

13.2 Persistencia

* migración desde base vacía;
* migraciones repetidas son seguras;
* foreign keys activas;
* restricción de idempotencia;
* escritura y lectura de runs;
* rollback o downgrade si la herramienta elegida lo soporta;
* DB creada en ruta configurable.

13.3 Providers

* normalización de respuesta;
* normalización de cada clase principal de error;
* timeout;
* rate limit;
* modelo efectivo distinto al solicitado;
* tokens ausentes;
* costo desconocido;
* secrets redacted;
* `base_url` configurable.

Usar mocks/fakes; las pruebas unitarias no deben requerir keys reales.
13.4 Policy engine

* colección local-only rechaza remoto;
* modelo con retención incompatible se rechaza;
* tool calling requerido y ausente;
* structured output requerido y ausente;
* modelo permitido pasa;
* política evaluada antes de crear la llamada.

13.5 Idempotencia

* estabilidad determinista;
* sensibilidad a prompt/modelo/config;
* mapas ordenados de forma distinta producen la misma clave.

13.6 Golden set

* validación de positivos;
* validación de no-match;
* IDs duplicados;
* enum de relevancia;
* importación idempotente;
* hash estable.

13.7 Evaluation

* fallback desactivado;
* requested/effective model mismatch invalida el resultado;
* métricas correctas con fixtures conocidas;
* corrida parcial puede reanudarse;
* error en un ejemplo no destruye toda la corrida;
* exportación ciega no contiene nombre de modelo;
* reimportación de scores valida IDs.

13.8 Verification domain

* `STATEMENT_ELABORATED` no puede convertirse directamente en `PROOF_VERIFIED`;
* presencia de `sorryAx` impide verificación;
* axioma no allowlisted impide verificación;
* hash de fuente distinto impide verificación;
* corrida exitosa y auditoría limpia permiten el estado verificado.

14. Compatibilidad y calidad
Compatibilidad (greenfield)

* No hay CLI heredada que preservar: los comandos del núcleo (Apéndice A.2) y de la sección 11.4 definen la interfaz desde cero.
* Chroma y embeddings locales se mantienen como decisiones de diseño (Apéndice A.1); no sustituirlos por alternativas.
* No replicar los defectos conocidos del original (Apéndice A.4).
* `concept_graph.json` no existe todavía; se regenerará cuando se reconstruya `concepts` en un PR posterior. Reservar los nombres de comandos del A.3 sin implementarlos.

Calidad

* type hints en código nuevo;
* errores accionables;
* logging estructurado cuando el proyecto lo permita;
* funciones pequeñas;
* sin dependencias innecesarias;
* documentación de config;
* ejemplos ejecutables;
* formatter/linter del repositorio;
* cobertura razonable en módulos críticos.

Seguridad

* claves solo por variables de entorno;
* no imprimir headers de autenticación;
* redactar prompts privados por defecto;
* ningún fixture contiene secretos;
* no ejecutar código del usuario en PR-0.

15. Orden de implementación
Paso 1 — Scaffolding
Crear el repositorio (estructura de la sección 12, `pyproject.toml`, linter/formatter, pytest, `.gitignore`, `.env.example`) y entregar una nota breve:

```text
stack elegido y versiones
estructura creada
decisiones tomadas y su razón

```

Paso 2 — ADRs e interfaces
Crear primero:

```text
VerificationStatus
ProviderClient protocol
NormalizedProviderResponse
NormalizedProviderError
ModelPolicyEngine interface
GoldenSet schema

```

Paso 3 — SQLite y migraciones
Crear tablas core y repositorios mínimos.
Paso 4 — Config y hashing
Implementar esquema, carga, validación e idempotency key.
Paso 5 — Providers
Implementar ambos protocolos con fakes/mocks y logging.
Paso 6 — Policy engine
Integrar antes de cualquier llamada.
Paso 7 — Núcleo RAG
Implementar ingesta local → chunking → embeddings → Chroma → retrieval → `ask` (generación vía providers, pasando por el policy engine), con 2–3 PDFs de fixture.
Paso 8 — Evaluation harness
Importar golden sets, ejecutar baseline, persistir y reportar.
Paso 9 — CLI
Exponer los comandos del núcleo (A.2) y los nuevos (11.4) con las mismas convenciones.
Paso 10 — Pruebas y documentación
Ejecutar suite completa, corregir regresiones y documentar.
16. Estrategia de commits
Preferir commits pequeños y coherentes:

```text
1. chore: scaffold repository, tooling and pytest
2. docs: add PR-0 architecture decisions
3. feat: add canonical config schema and hashing
4. feat: add sqlite migrations and repositories
5. feat: add provider protocol interfaces
6. feat: add anthropic messages client
7. feat: add openai-compatible client
8. feat: add model policy engine
9. feat: add core rag pipeline (ingest, chunking, embeddings, retrieval, ask)
10. feat: add golden-set schemas and import
11. feat: add evaluation runner and reports
12. feat: add CLI commands
13. test: complete PR-0 coverage and fixtures
14. docs: add operating guide

```

No hacer un único commit masivo.
17. Criterios de aceptación de PR-0
PR-0 está terminado únicamente cuando:

1. el repositorio nuevo instala desde cero (venv + pip) y ejecuta;
2. el núcleo funciona end-to-end: indexar 2–3 PDFs de fixture, ejecutar una consulta de retrieval y un `ask` (con provider mockeado en tests);
3. las nuevas migraciones funcionan en una base vacía;
4. `paper-rag config validate` detecta configuraciones inválidas;
5. ambos adaptadores funcionan con pruebas mockeadas;
6. ninguna evaluación permite fallback;
7. las políticas se aplican antes del routing;
8. el golden set A se importa de forma idempotente;
9. el baseline de retrieval se ejecuta y persiste;
10. el reporte muestra hit@5, MRR, casos no-match, costo y latencia;
11. una corrida interrumpida puede reanudarse;
12. el modelo solicitado y efectivo quedan registrados;
13. la idempotency key cumple las pruebas de estabilidad;
14. los secretos están redactados;
15. `STATEMENT_ELABORATED` y `PROOF_VERIFIED` están separados por una guardia probada;
16. la documentación permite a otra persona repetir la corrida;
17. no se implementó funcionalidad fuera de alcance.

18. Entregable final del coding harness
Al terminar, devolver:
Resumen

* qué se implementó;
* qué partes de esta especificación se adaptaron a la arquitectura real;
* qué no se implementó;
* riesgos pendientes.

Archivos principales modificados
Lista con descripción breve.
Comandos ejecutados

```text
instalación
migraciones
tests
lint/type-check
evaluación de ejemplo

```

Resultados

* pruebas pasadas/fallidas;
* cobertura si existe;
* ejemplo de reporte de evaluación;
* ruta de la base de datos de desarrollo;
* cualquier limitación.

Próximo PR recomendado
Solo uno:

```text
PR-1 — ProofUnit segmentation ×50 + technique-card extraction

```

No comenzar PR-1 sin cerrar PR-0.
19. Roadmap posterior, solo como contexto
Después de PR-0:

```text
PR-1:
ProofUnit ×50
segmentación validada
fichas de técnica v1
jobs reanudables

PR-1.5 (cuando se necesite):
reconstrucción de concepts (grafo, extract-concepts, graph-explore)
reconstrucción de discovery (find-gaps, find-analogies, suggest-concepts)
fuentes arXiv / Semantic Scholar
(el grafo es prerequisito del detector de vacíos)

PR-2:
tres retrievals
RRF
relevance/abstention gate experimental
re-evaluación contra golden set A

PR-3:
motor socrático CLI
contratos N1–N4
telemetría de nivel que destraba

PR-4:
F1 de formalización de enunciados
sandbox Lean
interpretación normalizada
STATEMENT_ELABORATED

PR-5:
GUI delgada
colecciones privadas
modo de consulta

PR-6:
F2 de pruebas
reparación
auditoría de axiomas
PROOF_VERIFIED
explicación Lean → matemática

```

Este roadmap no forma parte del alcance de implementación actual.
20. Instrucción final
Proceder a código.
No crear otra versión del plan. No ampliar el alcance. No intentar resolver la autoformalización completa en este PR.
La meta es dejar un sistema donde las siguientes decisiones se puedan tomar con evidencia reproducible, políticas explícitas y trazabilidad suficiente para saber exactamente qué produjo cada resultado.
Apéndice A — Diseño de referencia del `paper-rag` original (recuperado)
Recuperado de la sesión donde se construyó el original. Guía el núcleo de PR-0; donde haya conflicto, los cimientos de esta especificación tienen prioridad.
A.1 Stack y decisiones de diseño que se mantienen

```text
Python 3.12+, CLI con typer + rich
Chroma persistente en data/chroma_db/
Embeddings 100% locales con sentence-transformers (default: bge-small-en-v1.5)
  → indexar no gasta API; solo la generación llama a un provider
pypdf para extracción de texto de PDFs
langchain-text-splitters para chunking (CHUNK_SIZE y TOP_K configurables)
python-dotenv para secretos (.env con .env.example versionado)
networkx para el grafo de conceptos (cuando se reconstruya concepts, no en PR-0)

```

A.2 Interfaz del núcleo (lo que PR-0 reconstruye)

```text
paper-rag add-pdf <ruta>       # indexa un PDF local
paper-rag add-pdfs-dir [dir]   # indexa data/raw_pdfs/ por defecto
paper-rag list-papers          # papers indexados en la base
paper-rag ask "<pregunta>"     # retrieval top-k + generación citando fuentes

```

Piezas internas del original a reconstruir:

* `Paper` (texto + metadata) y `chunk_papers(papers) -> chunks` con IDs estables por chunk;
* `PaperVectorStore` con `add_chunks` idempotente por ID (reporta nuevos vs. ya existentes), `query(text, top_k)` devolviendo score + metadata (`title`, `paper_id`, `chunk_index`), `list_papers()`, y `get_paper_text(paper_id)` que reconstruye el texto completo ordenando chunks por `chunk_index`;
* `ask` = retrieval + generación con citas de fuentes (título/autores de cada paper usado).

Diferencia obligatoria respecto al original: `ask` y toda generación pasan por `providers/` y por el `ModelPolicyEngine` — nunca por un cliente de un proveedor instanciado directamente.
A.3 Existía en el original pero NO se reconstruye en PR-0

```text
add-arxiv / search-arxiv           (fuente arXiv)
search-ss                          (fuente Semantic Scholar)
extract-concepts / graph-explore   (grafo de conceptos con networkx)
find-gaps / find-analogies / suggest-concepts   (discovery)

```

Se reconstruyen en PRs posteriores (§19, PR-1.5). Reservar los nombres de comando; no implementar stubs que finjan funcionar.
A.4 Defectos conocidos del original — no replicar

```text
extract-concepts truncaba cada paper a ~15k caracteres
extract-concepts reprocesaba todo el corpus en cada corrida (sin checkpoint)
cliente Anthropic hardcodeado en rag_pipeline/discovery (un solo proveedor posible)
ningún registro persistente de corridas, costos, errores ni procedencia
concept_graph.json como estado mutable primario en texto plano

```

A.5 Qué se perdió y qué es recuperable

```text
Código fuente:       perdido → se reconstruye con esta spec (PR-0 y siguientes)
Índice vectorial:    regenerable re-indexando los PDFs del usuario
Grafo de conceptos:  regenerable al reconstruir concepts (costo: llamadas de API)
PDFs y golden sets:  en poder del usuario; nunca vivieron solo en el repo
```
