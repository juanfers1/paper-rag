# PR-0 stack summary

- Python 3.12+, setuptools y layout `src/`: instalación editable estándar y un solo CLI.
- Typer + Rich: interfaz de terminal; ninguna librería imprime directamente.
- Pydantic v2 + PyYAML + python-dotenv: config no secreta validada y secretos solo por env.
- `sqlite3` + SQL numerado: estado canónico legible, migraciones pequeñas y FKs activas.
- SDKs oficiales Anthropic/OpenAI: exactamente dos protocolos, con `base_url` configurable.
- pypdf + langchain text splitters: extracción completa y chunking determinista.
- sentence-transformers + Chroma: embeddings locales e índice persistente regenerable.
- pytest + Ruff: suite sin red por defecto, lint y formato con una sola herramienta.

Decisiones de límite: no hay fallback automático en PR-0 (spec §8.3); no hay ORM, GUI,
OCR, Lean runtime ni servicios de estado externos. Los precios solo existen si el usuario
configura un snapshot verificable.
