[English](CONTRIBUTING.md) | Español

# Contribuir a Fontana

Gracias por echar un vistazo. Fontana es pequeño y tiene opiniones firmes: las contribuciones
son bienvenidas, pero lee esto antes de abrir un PR para que podamos evitar
idas y venidas innecesarias.

## Antes de empezar

- **Abre un issue primero** para cualquier cosa más grande que una errata o una
  corrección evidente. Cuesta 5 minutos comprobar si yo aceptaría la dirección
  antes de que dediques un fin de semana a ello.
- **Lee [docs/REVIEW.es.md](docs/REVIEW.es.md)**: recoge las decisiones de
  diseño que sostienen el proyecto y que no conviene refactorizar a la ligera.
- **Lee [docs/ARCHITECTURE.es.md](docs/ARCHITECTURE.es.md)** si vas a
  tocar el orquestador, la función de reserva o la capa de repositorios.
- **Problemas de seguridad**: *no* abras un issue público. Consulta
  [SECURITY.es.md](SECURITY.es.md).

## Preparar el entorno de desarrollo

```bash
git clone https://github.com/adrianpastora/fontana-llm.git
cd fontana-llm

# Option A — full stack via Docker (easiest)
docker compose up --build
# optional: cp backend/.env.example .env && python scripts/ensure_dotenv.py

# Option B — Python locally, Postgres via compose
python scripts/ensure_dotenv.py
docker compose up postgres -d
cd backend
pip install -r requirements.txt -r requirements-dev.txt
export FREEAI_DATABASE_URL="postgresql+asyncpg://freeai:$(grep POSTGRES_PASSWORD ../.env | cut -d= -f2)@localhost:5444/freeai"
export FREEAI_MASTER_KEY=devkey
python run.py
```

Más detalle en [docs/DEVELOPMENT.es.md](docs/DEVELOPMENT.es.md).

## Ejecutar los tests

```bash
cd backend
pytest             # full suite — Postgres via testcontainers (needs Docker)
pytest tests/test_crypto.py tests/test_auto_strategy.py \
       tests/test_known_models.py tests/test_schema_tool_calls.py
                   # 43 pure tests, no Docker needed
```

Los PR que toquen código de ejecución deben añadir o actualizar tests. Si
cambias un comportamiento que solo cubren los tests de integración, ejecuta
la suite completa en local antes de abrir el PR.

## Estilo y convenciones

- **Python**: PEP 8 con un límite orientativo de 100 caracteres por línea. No se
  impone ningún formateador: imita el código de alrededor.
- **JavaScript / HTML / CSS**: vanilla, sin paso de compilación. Que siga así.
- **Mensajes de commit**: modo imperativo, un resumen de una línea y, después, una línea
  en blanco con el detalle. Se usan prefijos (`fix:`, `feat:`, `security:`, `docs:`,
  `ui:`), pero no son obligatorios.
- **Docstrings**: los puntos de entrada más o menos públicos (handlers de FastAPI, métodos
  de repositorio, proveedores) los llevan. Los helpers no los necesitan si el nombre
  es evidente.
- **Comentarios**: explica el *porqué*, no el *qué*. Si el nombre de la función
  ya explica el qué, no hace falta comentario.

## Añadir un proveedor

Consulta [docs/DEVELOPMENT.es.md § 3](docs/DEVELOPMENT.es.md#3-añadir-un-proveedor).
En resumen: crea una subclase de `BaseProvider`, regístrala en `PROVIDER_REGISTRY`,
añade una tarjeta al catálogo de proveedores y escribe tests de integración en
`backend/tests/test_providers_*`.

## Añadir una estrategia

Las estrategias son datos, no código. Crea una desde la interfaz. Si quieres que la
nueva estrategia se incluya con el repositorio, añádela a `seed_builtins_if_missing`
en [backend/app/repositories/strategy_repo.py](backend/app/repositories/strategy_repo.py).

## Lista de comprobación del PR

- [ ] `pytest` pasa en local
- [ ] El comportamiento nuevo está cubierto por al menos un test
- [ ] Documentación actualizada si has cambiado un endpoint público o el esquema de configuración
- [ ] No queda ningún `console.log` / `print()`
- [ ] No hay cadenas en español en el texto de cara al usuario (el proyecto es
      solo en inglés; el asistente de configuración se tradujo en una pasada anterior)
- [ ] No hay secretos en los commits (tampoco en los fixtures de test)

## Lo que es poco probable que acepte

- Una migración de framework (React, Vue, Svelte) para el frontend.
- Cambiar la base de datos principal y dejar de usar Postgres.
- Sustituir `structlog`, el patrón repositorio o testcontainers por
  una pila alternativa «porque es más bonita».
- PR que añadan opciones de configuración sin un caso de uso concreto.

No son posturas dogmáticas: he explicado el razonamiento en
[REVIEW.es.md § 3](docs/REVIEW.es.md#3-decisiones-de-diseño-que-conviene-conservar).
Si tienes un argumento sólido a favor de alguna de ellas, abre un issue y lo
hablamos. Simplemente no esperes que el PR se acepte sin esa conversación.
