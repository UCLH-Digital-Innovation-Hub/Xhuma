# Xhuma - GP Connect to CCDA middleware service

[![Python version](https://img.shields.io/badge/Python-%3E%3D3.13-3776AB?logo=python&logoColor=white)](https://github.com/UCLH-Digital-Innovation-Hub/Xhuma/blob/main/pyproject.toml)
[![Coverage status](https://coveralls.io/repos/github/UCLH-Digital-Innovation-Hub/Xhuma/badge.svg?branch=main)](https://coveralls.io/github/UCLH-Digital-Innovation-Hub/Xhuma?branch=main)
[![CI](https://github.com/UCLH-Digital-Innovation-Hub/Xhuma/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/UCLH-Digital-Innovation-Hub/Xhuma/actions/workflows/ci.yml?query=branch%3Amain)
[![CodeQL](https://github.com/UCLH-Digital-Innovation-Hub/Xhuma/actions/workflows/codeql.yml/badge.svg?branch=main)](https://github.com/UCLH-Digital-Innovation-Hub/Xhuma/actions/workflows/codeql.yml?query=branch%3Amain)
[![Deployment](https://github.com/UCLH-Digital-Innovation-Hub/Xhuma/actions/workflows/matrix-deploy.yml/badge.svg?branch=main)](https://github.com/UCLH-Digital-Innovation-Hub/Xhuma/actions/workflows/matrix-deploy.yml?query=branch%3Amain)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Managed with uv](https://img.shields.io/badge/managed%20with-uv-DE5FE9?logo=uv&logoColor=white)](https://docs.astral.sh/uv/)
[![Lint: Ruff](https://img.shields.io/badge/lint-Ruff-D7FF64?logo=ruff&logoColor=000000)](https://docs.astral.sh/ruff/)
[![Imports: Ruff](https://img.shields.io/badge/imports-Ruff-D7FF64?logo=ruff&logoColor=000000)](https://docs.astral.sh/ruff/rules/unsorted-imports/)

## Overview

Xhuma converts GP Connect structured records into CCDA (Consolidated Clinical Document Architecture) documents. It implements IHE ITI profiles through a FastAPI service, with Redis caching and PostgreSQL audit storage.

For deployment and operations, start with the [Operator's Manual](docs/operations/operators_manual.md) or the [deployment quick-start guide](docs/operations/deployment_for_tired_humans.md). See the [Documentation Index](docs/README.md) for full engineering and operational documentation.

### Contents

- [Technical architecture](#technical-architecture)
- [System flow](#system-flow)
- [Prerequisites](#prerequisites)
- [Development](#development)
- [Configuration](#configuration)
- [Local deployment](#local-deployment)
- [Azure deployment (NHS TRE)](#azure-deployment-nhs-tre)
- [Redis configuration](#redis-configuration)
- [API documentation](#api-documentation)
- [Testing](#testing)
- [Branch strategy](#branch-strategy)
- [Contributing](#contributing)
- [Licence](#licence)

### Key features

- Stateless application instances for scalability
- Redis caching of patient demographics, directory routing details, terminology and CCDA documents
- PostgreSQL audit records for clinical requests
- IHE ITI profile implementation (ITI-55, ITI-38, ITI-39)
- FHIR to CCDA conversion
- JWT authentication for NHS APIs
- SOAP message handling for healthcare interoperability
- Structured medication dose mapping from AMP/VMP prescriptions using dm+d

## Technical architecture

For detailed documentation, see:

- [Documentation Index](docs/README.md)
- [Technical architecture](docs/architecture/technical_architecture.md)
- [Network architecture](docs/architecture/network_architecture.md)
- [Data flow](docs/architecture/data_flow.md)
- [Technical resources](docs/architecture/technical_resources.md)
- [Structured dose mapping](docs/clinical-mapping/dm+d_mapping.md)
- [Freetext mapping](docs/clinical-mapping/freetext_mapping.md)
- [Observability & Diagnostics](docs/operations/observability.md)

## System flow

```mermaid
sequenceDiagram
    participant EHR
    box Xhuma
    participant API as FastAPI
    participant Cache as Redis
    end
    box NHS APIs
    participant PDS
    participant SDS
    participant GP as GP Connect
    end

    EHR->>API: ITI-55 request: Discover patient
    API->>Cache: Find cached PDS patient
    Cache-->>API: Patient demographics or cache miss
    opt Patient not cached
        API->>PDS: Get patient demographics
        PDS-->>API: Patient demographics
        API->>Cache: Cache PDS patient
    end
    API-->>EHR: ITI-55 response: Patient discovery response

    EHR->>API: ITI-38 request: Query documents
    API->>Cache: Find cached document
    Cache-->>API: Document ID or cache miss
    opt Document not cached
        API->>Cache: Find cached PDS patient
        Cache-->>API: Patient demographics or cache miss
        opt Patient not cached
            API->>PDS: Get patient demographics
            PDS-->>API: Patient demographics
            API->>Cache: Cache PDS patient
        end
        API->>API: Read patient's GP practice
        API->>Cache: Find cached SDS routing details
        Cache-->>API: GP Connect routing details or cache miss
        opt Routing details not cached
            API->>SDS: Resolve GP Connect endpoint
            SDS-->>API: GP Connect routing details
            API->>Cache: Cache SDS routing details
        end
        API->>GP: Get structured record
        GP-->>API: FHIR bundle
        API->>API: Convert FHIR to CCDA
        API->>Cache: Store CCDA and document ID
    end
    API-->>EHR: ITI-38 response: Document metadata and ID

    EHR->>API: ITI-39: Retrieve document
    API->>Cache: Get CCDA by document ID
    Cache-->>API: Cached CCDA
    API-->>EHR: ITI-39: CCDA document
```

## Prerequisites

- Python 3.13 or later and [uv](https://docs.astral.sh/uv/) for development and testing
- Git for cloning the repository and installing pre-commit hooks
- Docker with Docker Compose for the container deployment below
- NHS API access credentials, a registered signing key and Spine certificates for live NHS calls
- NHS Terminology Server credentials if dm+d terminology lookups are required; see [Terminology services](#terminology-services)

The default tests run directly with uv and do not require Docker or live NHS credentials.

## Development

Clone the repository and install the development dependencies from the lockfile:

```bash
git clone https://github.com/UCLH-Digital-Innovation-Hub/Xhuma.git
cd Xhuma
uv sync --locked --dev
```

Install pre-commit hooks once per checkout:

```bash
uv run --locked pre-commit install
```

The hooks run automatically on `git commit`. To run all hooks manually:

```bash
uv run --locked pre-commit run --all-files
```

The hooks check YAML, trailing whitespace and final newlines, and run Ruff linting, import sorting and formatting. Ruff uses a 120-character line limit and [Black's code style](https://docs.astral.sh/ruff/formatter/).

Ruff checks the whole repository using the version in `uv.lock` and the rules in `pyproject.toml`, matching CI. The hooks apply fixes where possible; review and stage those edits before retrying the commit. To run the same read-only checks as CI:

```bash
uv run --locked ruff check .
uv run --locked ruff format --check .
```

When changing dependencies in `pyproject.toml`, run `uv lock` and commit the updated `uv.lock`. See [Testing](#testing) for local test commands and [Local deployment](#local-deployment) for running the service.

## National Imaging Registry MVP

See the [NIR workflow](docs/nir_workflow.md) for the discovery and retrieval
steps, diagrams, environment settings and code responsibilities.

The NIR consumer lives in `app/nir`; its IHE models, SOAP query builders and
response parsers live in `app/soap/nir_*`. It can be used independently of the
existing GP Connect routes, PDS lookups, Redis and relay.

Set `NIR_ENV=sandbox` (or `dev`) to use the open sandbox while GP Connect uses
`ENV=int`. NIR reads only its own settings: `NIR_ENV`, `NIR_BASE_URL` (optional
override), `NIR_TIMEOUT`, `NIR_TLS_CERT_PATH`, `NIR_TLS_KEY_PATH` and
`NIR_CA_BUNDLE_PATH`. Compose already loads these from `.env`.

To query the three NHS-published test patients and check their document
identifiers, run from the repository root:

```bash
NIR_ENV=sandbox uv run --locked python -m app.nir.sandbox
# Also retrieve the reports/manifests and check that document bytes are returned:
NIR_ENV=sandbox uv run --locked python -m app.nir.sandbox --retrieve
```

The check exits with a nonzero status if a request fails or any published
document is missing. It also reports additional sandbox documents. It prints
document identifiers and byte counts; it does not save document contents. When running Python locally,
export any optional `NIR_*` settings first; the client does not load `.env`.

NIR application tests live alongside the ordinary tests in `app/tests` and run in
default CI/deployment collection. To run just these tests:

```bash
uv run --locked pytest app/tests/test_nir_*.py
```

Evidence-generation helper tests and live questionnaire scenarios remain opt-in
under `app/tests/nir`; see the
[evidence instructions](app/tests/nir/README.md). For the data, SOAP and SAML
model boundaries, see the [model guide](docs/nir_workflow.md#nir-models-and-serialization).

```python
from app.nir import NIRClient


async def get_imaging_reports(nhs_number: str):
    async with NIRClient() as client:
        query = await client.query_documents(nhs_number)
        if not query.success:
            raise RuntimeError(query.errors)
        return await client.retrieve_documents(query.documents)
```

| Client method | NIR endpoint |
| --- | --- |
| `health()` | `GET /health` |
| `query_documents(nhs_number)` | `POST /xca/iti-38` |
| `retrieve_documents(documents)` | `POST /xca/iti-39` |
| `retrieve_imaging_documents(studies)` | `POST /xcai/rad-75` |
| `get_wsdl(transaction)` | `GET /xca/iti-38/service.wsdl`, `/xca/iti-39/service.wsdl`, `/xcai/rad-75/service.wsdl` |
| `get_schema(transaction, schema_file)` | `GET /xca/iti-38/schema/{schema_file}`, `/xca/iti-39/schema/{schema_file}`, `/xcai/rad-75/schema/{schema_file}` |

`transaction` is `iti38`, `iti39` or `rad75`; schema paths can include directories
such as `ebRS/rs.xsd`. Retrieval returns typed documents with binary `content`,
including MTOM attachments. RAD-75 takes `NIRImagingStudyRequest` and
`NIRImagingSeriesRequest` models from `app.soap.nir_models`, with study, series and
document identifiers obtained from the DICOM manifest; manifest decoding is not
part of this MVP.

Generated ITI-39 requests are sent separately for each home community and their
results combined. This supports patients with documents in multiple imaging
networks; supplied signed envelopes are sent as supplied. Sandbox verification
on 13 October 2026 found and retrieved 1, 2 and 4 documents for the three patients
(the third includes two additional documents). The published RAD-75 image
example, health endpoint and all WSDL/schema endpoint families also responded
successfully.

For `NIR_ENV=int` or `production`, configure dedicated NIR mTLS certificates.
The transaction methods also require a caller-supplied, signed WS-Security
envelope through `soap_envelope=...`; `send_soap(transaction, envelope)` is
available for prepared envelopes. This MVP builds unsigned sandbox requests and
does not generate XUA assertions or message signatures. INT requires NIR
onboarding, certificate trust and IP allow listing.

Sources: [NIR API specification](https://digital.nhs.uk/developer/api-catalogue/national-imaging-registry-api)
and [NIR test data](https://digital.nhs.uk/developer/api-catalogue/national-imaging-registry-api/test-data).

## Configuration

Copy the example configuration for a local deployment:

```bash
cp .env.example .env
```

Replace the placeholder credentials in `.env`. The table summarises the main settings; [.env.example](.env.example) also includes DNS, telemetry and proxy settings. Defaults below refer to the supplied Compose configuration or example where indicated.

| Setting | Purpose | Default or example | Required when |
| --- | --- | --- | --- |
| `ENV` | NHS environment selection | `dev`; use `int` for integration | Always; the current GP Connect client supports `dev` and `int` |
| `API_KEY` | Xhuma inbound API authentication secret | No usable default | Running the service |
| `NHS_API_KEY` | NHS API Platform credential/application identifier (used for PDS OAuth iss/sub and SDS apikey header) | No usable default | Making upstream NHS PDS/SDS calls |
| `JWTKEY` | PEM private key registered with the NHS API platform | Development fallback: `keys/test-1.pem` | Making live NHS calls |
| `ORG_CODE` | Originating care organisation's ODS code | Set for the care organisation | Running the service |
| `ORG_ASID` | Xhuma's registered Spine system ASID | Set for the registered system | Running the service |
| `XHUMA_ODS_CODE` | Xhuma's own ODS code | `Z6G1Z` in the example | Resolving the GP Connect JWT issuer |
| `XHUMA_MHS_PARTY_KEY` | Xhuma's registered MHS party key | Discovered through SDS if omitted | Only if configuring it explicitly |
| `REGISTRY_ID` | Stable document registry identifier | Generated UUID if omitted | Set explicitly when a stable registry identity is needed |
| `REDIS_HOST`, `REDIS_PORT`, `REDIS_DB` | Redis connection | `redis`, `6379`, `0` in Compose | Running the service |
| `REDIS_PASSWORD` | Redis authentication | Replace the example value | Using the supplied Compose Redis service |
| `PDS_CACHE_HMAC_SECRET` | Secret for pseudonymous patient cache keys | Falls back to `API_KEY` | Set a dedicated secret for deployed environments |
| `PDS_CACHE_HOURS`, `SDS_CACHE_HOURS`, `CCDA_EXPIRY_HOURS` | Cache lifetimes in hours | `24`, `12`, `4` | Optional overrides |
| `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB` | Audit database connection | `postgres`, `5432`, `xhuma` in Compose | Running the service |
| `POSTGRES_USER`, `POSTGRES_PASSWORD` | Audit database credentials | `postgres`; replace the example password | Running the service |
| `DATABASE_URL` | Complete async PostgreSQL connection URL; overrides `POSTGRES_*` in the application | Otherwise built from `POSTGRES_*` with TLS required | Local non-TLS PostgreSQL; or when supplying a connection URL |
| `AUDIT_FAIL_OPEN` | Local-development escape hatch allowing service to continue when audit persistence fails | `false` | Local non-prod development only; ignored when `ENV=prod` |
| `GPCON_PORT` | Published application port on the Docker host | `80` | Optional override |
| `DMD_CLIENT_ID`, `DMD_CLIENT_SECRET` | NHS Terminology Server client credentials | No usable default | Live dm+d terminology lookups |

PostgreSQL stores clinical audit records and must be available for clinical requests. Audit persistence failures are fail-closed in deployed environments (`ENV=prod` is always fail-closed). Compose runs Alembic migrations before starting the application.

Direct GP Connect calls also require `keys/nhs_certs/client_cert.pem`, `client_key.pem` and `nhs_bundle.pem`. Compose mounts the `keys/` directory read-only. For deployed certificate and secret management, follow the [Operator's Manual](docs/operations/operators_manual.md).

### Terminology services

If medication conversion requires live dm+d lookups, register for an [NHS Terminology Server system-to-system account](https://digital.nhs.uk/services/terminology-server/how-to-access-the-terminology-server/request-a-system-to-system-account/content). The registration page includes the account request form. Configure the supplied client credentials as `DMD_CLIENT_ID` and `DMD_CLIENT_SECRET` in `.env` or your deployment's secret store. These credentials are separate from the NHS API key and are required when the application calls the Terminology Server.

## Local deployment

After configuring `.env`, set a database URL for the supplied local PostgreSQL container, which does not configure TLS. Replace the password below with the same value as `POSTGRES_PASSWORD`; URL-encode any special characters:

```dotenv
ENV=dev
DATABASE_URL=postgresql+asyncpg://postgres:your_postgres_password_here@postgres:5432/xhuma
```

Start the application and its dependencies:

```bash
docker compose up -d --build xhuma
```

With the default `GPCON_PORT=80`, the service is available at [http://localhost](http://localhost). If you set `GPCON_PORT=8000`, use `http://localhost:8000` instead.

To start the full stack, including the bundled Nginx proxy, configure its hostnames, TLS certificates and client CA paths from `.env.example`, and set `GPCON_PORT` to a free port such as `8000` so Nginx can bind host ports 80 and 443:

```bash
docker compose up -d --build
```

Point the public site at `NGINX_PUBLIC_SERVER_NAME` and the relay agent at `NGINX_RELAY_SERVER_NAME`. The separate relay hostname allows Nginx to require its dedicated client CA at the TLS layer. See the [Operator's Manual](docs/operations/operators_manual.md) for deployed TLS and relay configuration.

### Key Management and JWK Rotation

For Azure deployment, Azure Key Vault is the authoritative source of truth for JWT signing keys. Configure `KEY_VAULT_URL` with the shared vault URI (e.g., `https://your-shared-vault.vault.azure.net`). The application accesses Key Vault directly using its App Service system-assigned managed identity (`Get` and `List` secret permissions on the shared Key Vault):

- **Key Vault as Source of Truth:** The application lists enabled versions of the `jwtkey` secret, ignoring disabled, expired, or not-yet-valid versions, and orders them by creation time.
- **Current + Previous Version Publication:** The `/jwk` endpoint dynamically publishes at most the two newest enabled versions: `[current, previous]`. New assertions (e.g. for PDS authentication) are signed exclusively with the newest (current) active key version.
- **Operator-Controlled Rotation Sequence:**
  1. Operator creates secret version N+1 in Key Vault.
  2. The application detects version N+1 and publishes both N+1 and N on `/jwk`.
  3. Outbound PDS assertions sign using version N+1.
  4. After NHS verifies version N+1 and the agreed cache grace period elapses, the operator disables version N in Key Vault.
  5. The application detects the disabled status and publishes only version N+1 on `/jwk`.
- **Multi-Instance and Restart Consistency:** Multiple application instances (e.g. App instance A and B) and restarts evaluate the exact same Key Vault state independently. Rotation state does not depend on worker-local in-memory state or worker restart timing.
- **Fail-Closed Failure Semantics:** If `KEY_VAULT_URL` is configured and Key Vault is unavailable or returns an error, signing fails closed immediately. The application will not fall back to local/test keys under any circumstance when Key Vault is configured.

For local testing and offline CI, leave `KEY_VAULT_URL` unset and supply `JWTKEY` via environment variable, or use the dev fallback key `keys/test-1.pem` with `ENV=dev` or `ENV=local`.

## Azure deployment (NHS TRE)

Terraform and GitHub Actions deploy Xhuma to the NHS Azure TRE. Target definitions and branch mappings are maintained in [infra/targets.json](infra/targets.json).

### Infrastructure

Target infrastructure includes an Azure App Service for containers, managed Redis, PostgreSQL audit storage, a local Key Vault and Azure Monitor. Shared resources, including the shared Key Vault and public JWKS, have separate Terraform ownership and state.

### CI/CD pipelines and deployment

- The [matrix deployment workflow](.github/workflows/matrix-deploy.yml) is the unified deployment pipeline across all environments, mapping branches to targets via [infra/targets.json](infra/targets.json):
  - `dev` → Play
  - `int` → INT
  - `main` → PRD
- Deployments use target-specific Terraform state, immutable container image digests, distinct Plan/Apply approval gates, guarded shared Key Vault network reconciliation, and fail-closed migration guards for brownfield environments.
- Historical environment migrations and state adoptions are preserved in the [INT cutover record](docs/assurance/evidence/2026-10-06-int-matrix-cutover.md) and [PRD state reconciliation record](docs/assurance/evidence/2026-10-09-prd-state-reconciliation.md).

Use the [Operator's Manual](docs/operations/operators_manual.md) for GitHub environment setup, Azure deployment credentials, Key Vault population, shared infrastructure adoption and deployment verification. The [deployment quick-start guide](docs/operations/deployment_for_tired_humans.md) gives a shorter walkthrough.

### Observability

Azure Monitor OpenTelemetry correlates logs and traces in Application Insights. Terraform configures `APPLICATIONINSIGHTS_CONNECTION_STRING`; managed Redis metrics are available through Azure Monitor. Cross-target operational diagnostics are supported by the shared Query Pack (`xhuma-operational-diagnostics`); see the [Observability & Diagnostics Guide](docs/operations/observability.md).

## Redis configuration

The supplied local Redis configuration uses:

- A 256 MB cache limit with the `volatile-lru` eviction policy
- RDB snapshots and append-only file (AOF) persistence
- Password authentication and connection limits

The application uses connection pooling and automatic retries. Local metrics can be viewed through Prometheus and Grafana when running the full Compose stack. Configure cache lifetimes using the settings in [Configuration](#configuration).

## API documentation

For the default local application port:

- [Swagger UI](http://localhost/docs)
- [ReDoc](http://localhost/redoc)

If you change `GPCON_PORT`, include that port in the URLs. For Azure or the Nginx proxy, use your configured service URL with `/docs` or `/redoc`.

## Testing

Install development dependencies and run tests directly with uv:

```bash
uv sync --locked --dev
uv run --locked pytest
```

Docker is not required. Tests use fixtures and mocks for NHS calls. An optional Redis integration test starts a local `redis-server` if it is installed and skips otherwise.

To run a focused test module:

```bash
uv run --locked pytest app/tests/test_pds.py
```

To run the unit-test coverage command used by CI:

```bash
uv run --locked coverage run -m pytest --ignore=app/tests/test_api_fuzzing.py --ignore=app/tests/test_fuzzing.py
uv run --locked coverage report
```

The default pytest configuration excludes [SCAL tests](app/tests/scal/) and API fuzzing. Live NHS integration tests in the SCAL directory require the relevant NHS environment, credentials, certificates and test data. These need separate setup and are not part of the default local test run.

## Branch strategy

Promotion across environments follows a strict PR-based progression:

```text
feature/* → dev → int → main
              │      │      │
              ▼      ▼      ▼
            Play    INT    PRD
```

- `feature/*`: Feature branches opened against `dev` via pull requests
- `dev`: Active development and feature integration; deploys to the Play target via the matrix deployment workflow
- `int`: Integration and stabilisation; promoted via pull request from `dev` and deploys to the INT target via the matrix deployment workflow
- `main`: Production releases; promoted via pull request from `int` and deploys to the PRD target via the matrix deployment workflow

## Contributing

1. Create a feature branch from `dev`.
2. Implement changes and add or update relevant tests.
3. Run the tests and pre-commit checks above.
4. Create a pull request to `dev`.

## Licence

This project is licensed under the [MIT licence](LICENSE).
