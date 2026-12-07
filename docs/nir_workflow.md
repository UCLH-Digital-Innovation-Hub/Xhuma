# National Imaging Registry workflow

## Overview

The National Imaging Registry (NIR) consumer discovers a patient's imaging
documents and retrieves reports, DICOM manifests or individual images. NIR
queries participating imaging networks and returns their document references;
Xhuma uses those references for the next request.

The MVP provides an async Python client in `app/nir`. Its IHE models, SOAP
builders and response parsers live in `app/soap/nir_*`. It can run independently
of the existing GP Connect routes, PDS lookups, Redis and relay. An opt-in
integration also connects the existing inbound ITI-38 and ITI-39 routes to NIR;
see [application integration](#application-integration). NIR documents retain
their original format; they are not converted to C-CDA.

## Basic flow

```mermaid
flowchart TD
    A[Patient NHS number] --> B[ITI-38 document discovery]
    B --> C[Document references and MIME types]
    C --> D[ITI-39 report or manifest retrieval]
    D --> E[Report or DICOM manifest bytes]
    E --> F{DICOM manifest?}
    F -->|No| G[Caller uses the report bytes]
    F -->|Yes| H[Caller reads the imaging identifiers from the manifest]
    H --> I[RAD-75 image retrieval]
    I --> J[DICOM image bytes]
```

ITI-38 finds documents but does not return their content. ITI-39 retrieves
selected documents, which may include a report or a DICOM manifest. RAD-75
retrieves individual images using the study, series and image identifiers from
the manifest. Manifest decoding is handled by the caller in this MVP.

## Document discovery with ITI-38

`NIRClient.query_documents(nhs_number)` builds a SOAP request and sends it to
`/xca/iti-38`. The sandbox builder checks that the NHS number contains ten
digits and has a valid check digit. This validates the identifier's format;
it does not perform a PDS demographics lookup.

The stored query is `FindDocuments`. It requests approved entries and uses
`LeafClass` so the response includes document metadata. The patient identifier
is sent in IHE CX format, including the NHS number assigning authority:

```text
'9694116422^^^&2.16.840.1.113883.2.1.4.1&ISO'
```

The XML serializer escapes the ampersands. Discovery leaves the query's target
home community unset so NIR can query the participating networks.

Each result becomes a `NIRDocumentReference` with the following fields:

| Field | Purpose |
| --- | --- |
| `home_community_id` | Identifies the imaging community holding the document. |
| `repository_unique_id` | Identifies the repository within that community. |
| `document_unique_id` | Identifies the document to retrieve. |
| `mime_type` | Describes the content, such as `application/pdf` or `application/dicom`. |

The three identifiers together form the retrieval address. The registry entry's
UUID is a separate metadata identifier and is not used as the document UID.
A document UID may occur in more than one community, so the client retains the
community and repository identifiers throughout the workflow.

## Document retrieval with ITI-39

`NIRClient.retrieve_documents(query.documents)` uses the discovery references
to request content from `/xca/iti-39`. Generated sandbox requests are grouped
by home community. During sandbox verification, a mixed-community request
returned routing errors; sending each community's documents separately worked.
This grouping reflects the observed NIR behavior.

```mermaid
flowchart TD
    A[ITI-38 document references] --> B[Group by home community]
    B --> C[Build an ITI-39 SOAP request for each group]
    C --> D[Wrap the SOAP envelope in MTOM]
    D --> E[Send to NIR and parse the response]
    E --> F{All community responses successful?}
    F -->|Yes| G[Return combined document bytes]
    F -->|No, some documents returned| H[Return PartialSuccess with documents and errors]
    F -->|No documents returned| I[Return Failure with errors]
```

MTOM carries a SOAP envelope and binary attachments in a MIME multipart
message. The SOAP root identifies each document and refers to its attachment
through an XOP `cid:` reference. The parser matches that reference to the
attachment's `Content-ID` and preserves the decoded payload as `bytes`.
It also accepts inline base64 document content.

Each returned `NIRRetrievedDocument` contains the retrieval identifiers,
MIME type and binary `content`. A PDF and a DICOM object remain binary; callers
choose how to store or interpret them. Missing attachments, unexpected XML,
invalid base64 and malformed MIME messages are rejected or reported as errors.

If a community returns a registry failure, the combined result retains
documents returned by other communities and reports partial success. HTTP
or transport exceptions raise immediately rather than returning that combined
result. Supplied signed envelopes are sent as supplied, without rebuilding or
splitting their signed content.

## Image retrieval with RAD-75

`NIRClient.retrieve_imaging_documents(studies)` sends an MTOM request to
`/xcai/rad-75`. `NIRImagingStudyRequest` groups series by their study instance
UID, and `NIRImagingSeriesRequest` groups document references by their series
instance UID. The document UID identifies the requested image instance.

The request also lists acceptable DICOM transfer syntaxes. The default is
`1.2.840.10008.1.2.1`; callers can supply `transfer_syntax_uids` when they need
another supported syntax. The response uses the same binary document model and
parser as ITI-39.

## Environment configuration

`NIRConfig.from_env()` reads only `NIR_*` settings. For example, GP Connect can
use `ENV=int` while NIR uses `NIR_ENV=sandbox`. NIR does not borrow GP Connect
credentials, certificates or relay settings.

| Setting | Purpose |
| --- | --- |
| `NIR_ENV` | Selects `sandbox`, `int` or `production`; `dev` selects sandbox. |
| `NIR_BASE_URL` | Optionally overrides the URL selected by the NIR environment. |
| `NIR_TIMEOUT` | Sets the HTTP timeout in seconds; defaults to 30. |
| `NIR_TLS_CERT_PATH` and `NIR_TLS_KEY_PATH` | Configure NIR client authentication with mTLS. |
| `NIR_CA_BUNDLE_PATH` | Optionally supplies the server trust bundle; otherwise system CAs are used. |

The open sandbox accepts the generated unsigned requests. INT and production
require dedicated NIR mTLS credentials and a caller-prepared signed WS-Security
envelope through `soap_envelope=...`. The client does not generate or validate
XUA signatures. INT access also requires the NIR onboarding arrangements,
including certificate trust and IP allow listing.

Compose loads the settings from `.env`. Local Python commands use exported
environment variables; the NIR client does not load `.env` itself.

## Incoming ITI-38 to signed NIR request

Xhuma's signing workflow uses the authenticated user context from an
incoming ITI-38 to issue a new SAML assertion for its outgoing NIR ITI-38.
Xhuma becomes the assertion issuer and signs with its own signing key. The
upstream identity remains the subject of the assertion.

The application implements this in [`app/nir/security.py`](../app/nir/security.py)
when NIR discovery is enabled. The separate synthetic test harness
[`saml_evidence.py`](../app/tests/nir/saml_evidence.py) supplies Q23 evidence.
`NIRClient` transports prepared envelopes; verification and issuance belong
to the caller.

```mermaid
sequenceDiagram
    participant U as Upstream clinical system
    participant X as Xhuma
    participant S as Xhuma assertion signer
    participant N as NIR
    U->>X: ITI-38 with SAML user context
    X->>X: Use shared GP SAML validation and patient access
    X->>S: Caller context and NIR destination
    S->>S: Create fresh assertion and sign with Xhuma key
    S-->>X: Signed assertion
    X->>N: New ITI-38 envelope containing signed assertion
    N-->>X: Query response
    Note over U,N: Enabled application flow; existing Q23 evidence uses a synthetic upstream harness
```

### Establish trust in the incoming context

The enabled route uses the same `extract_saml_attributes` helper as the GP-only
SOAP routes, including `SAML_TRUSTED_ISSUER` and the required user, organisation
and role attributes. Existing mTLS middleware and network allowlists remain the
caller authentication boundary. NIR adds no incoming signature, certificate,
audience, assertion-lifetime or MessageID replay checks. mTLS authenticates the
transport; it does not deduplicate application requests resent by a trusted caller.

The ITI-38 patient comes from the query. ITI-39 resolves the patient from the
cached GP document or caller-scoped external discovery association. Both repeat
PDS patient restrictions before returning documents or calling NIR. An incoming
SAML resource-id is not used as patient authority.

The Q23 harness separately verifies synthetic assertions. That evidence exercises
an optional signed-caller scenario, not a requirement of the application routes.
It does not establish the deployed transport, access or audit boundary.

### Create the outgoing assertion

The application issues a fresh assertion from caller context. The standalone
Q23 harness additionally verifies its synthetic input:

| Field | Outgoing treatment |
| --- | --- |
| Subject `NameID` | Use the shared parser's subject-id; preserve supplied NameID qualifiers. |
| Authentication statement | Preserve the authentication time and method; issuing a new assertion is not a new login. |
| Role, purpose, organisation and originating community | Copy the allowlisted supplied claims. The originating community is distinct from a target image repository's community. |
| Issuer | Set to Xhuma's assertion-issuer identity, rather than retaining the upstream issuer. |
| Assertion ID | Generate a fresh unique ID. |
| Issue time and validity | Set fresh UTC issue time and `NotBefore`. The application caps expiry at five minutes and signing-certificate expiry. The separate harness also caps it at incoming expiry. |
| Audience | Set to the NIR gateway base URL for the destination environment. |
| Signature | Sign the newly created assertion with Xhuma's key using RSA-SHA256, SHA256 and exclusive canonicalization. |

The harness reads the patient identifier and NHS assigning authority from the
incoming query and builds a fresh FindDocuments request using the existing
ITI-38 builder. This supports the specific synthetic scenario; it does not
implement forwarding arbitrary incoming query types or filters. The new SOAP
envelope has its own destination and message ID. The signed assertion is placed
inside `soap:Header/wsse:Security` and passed to
`NIRClient.query_documents(patient, soap_envelope=outgoing)` without rewriting
its signed XML. The harness verifies the outgoing signature and checks that the
mapped user context was preserved before sending it.

For the full journey, the harness selects a KOS reference from the ITI-38
results, retrieves it via ITI-39, and derives an image request for RAD-75 from
the manifest. It reuses the same signed NIR assertion unchanged in all three
envelopes, verifying its signature and validity before each send. Each
transaction has its own addressing and MessageID. The harness fails if the
assertion expires; production renewal requires fresh authorized context.

### Signing credentials and deployment

The evidence harness generates separate ephemeral upstream and Xhuma test keys.
It exports only their public certificates; private keys remain in memory.
These credentials prove local signing and verification, not NIR certificate
trust. The actual Xhuma signing certificate and issuer identity are being agreed
with NIR. Production acceptance requires the appropriate NIR trust arrangement
and INT verification before claiming security conformance.

SOAP signing and mTLS serve separate purposes. `NIR_TLS_CERT_PATH` and
`NIR_TLS_KEY_PATH` configure transport authentication. Separate
`NIR_SIGNING_KEY_PATH` and `NIR_SIGNING_CERT_PATH` configure application assertion
signing. Keys are loaded at startup; certificate rotation requires restarting
the application. Deployment secret storage and NIR trust must be configured
by the operator.

The Q23 harness signs the assertion only. It does not add the separate SOAP
message signature covering the body, timestamp and assertion, and therefore
includes complete ITI-38, ITI-39 and RAD-75 envelopes in the combined Q23
evidence for Q23/Q25 review. It does not claim a separate message signature
or NIR certificate trust. Refer to the
[NIR XUA and WS-Security requirements](https://digital.nhs.uk/developer/api-catalogue/national-imaging-registry-api/xca-saml-requirements-guide/xca-saml-and-ws-security-requirements)
when validating the deployment security envelope.

The public sandbox returned a successful query response to this signed test
request. That response does not establish that NIR validated the test signature
or trusts its certificate. Commands, artifacts, applicability and remaining
evidence requirements are maintained with the
[NIR test evidence notes](../app/tests/nir/README.md#q23-synthetic-incoming-to-outgoing-assertion-evidence).

## Calling the client

```python
from app.nir import NIRClient


async def retrieve_patient_documents(nhs_number: str):
    # Reuse one HTTP client and close its connections when the work finishes.
    async with NIRClient() as client:
        query = await client.query_documents(nhs_number)
        if not query.success:
            raise RuntimeError(query.errors)
        if not query.documents:
            return []

        retrieval = await client.retrieve_documents(query.documents)
        if not retrieval.success:
            # Partial results remain available in retrieval.documents.
            raise RuntimeError(retrieval.errors)
        return retrieval.documents
```

HTTP status and IHE status are checked separately. An HTTP 200 response can
contain a SOAP fault or a registry failure. Callers should inspect `.success`
and `.errors` before treating returned documents as a complete successful
result. An empty successful discovery result is valid; retrieval requires at
least one selected document.

`health()`, `get_wsdl(transaction)` and `get_schema(transaction, schema_file)`
provide the supporting endpoints. The transaction names are `iti38`, `iti39`
and `rad75`. Schema paths may include directories such as `ebRS/rs.xsd`.

## Risks and mitigations

A successful query establishes that NIR processed the request without reported
protocol errors.
It does not establish a complete imaging history or clinical acceptance of the
retrieved content. An empty response and a partial response need to remain
distinct from a confirmed absence of imaging records.

The MVP validates request identifiers, parses protocol failures and preserves
binary content. Patient demographics, access decisions, audit integration and
receiving-system interpretation need to be supplied and validated by the
application using this client.

| Risk/Problem | Handling or validation requirement |
| ------------ | ---------------------------------- |
| Valid NHS number used for the wrong patient | The builder checks format and checksum only. Validate patient identity and demographics before querying, and verify the returned document's patient association before use; this MVP does not perform those checks. |
| Empty discovery mistaken for no imaging history | Treat an empty successful response as no documents returned by this query. Do not infer that the patient has never had imaging or that every imaging network was searched successfully. |
| HTTP 200 mistaken for complete success | Inspect `.success` and `.errors`. SOAP faults, registry errors and warnings make the parsed result unsuccessful even when transport succeeded. HTTP and transport errors raise exceptions. |
| Some communities fail while others return documents | Generated ITI-39 requests are grouped by community. Registry failures retain successful documents with partial status and errors; HTTP or transport failures raise immediately. The caller must distinguish available content from a complete retrieval. |
| Registry UUID or duplicate document UID used to retrieve the wrong object | Use the discovery entry's document unique ID with its home community and repository IDs. Preserve the full three-part address; do not deduplicate by document UID alone. |
| Missing or malformed payload accepted as a valid report or image | The parser reports missing attachment references and rejects malformed MIME, invalid base64 and unexpected document XML. The sandbox checker also requires every discovered reference and a nonempty payload. Normal client results do not independently verify expected document counts, content hashes or DICOM validity. |
| DICOM manifest mistaken for the requested images | ITI-39 may return a manifest. The caller must decode it and use its study, series and image instance identifiers for RAD-75; automatic manifest decoding is outside this MVP. |
| Sandbox success mistaken for INT authentication readiness | NIR settings and certificates are separate from GP Connect. INT requires its own mTLS setup, onboarding and prepared signed WS-Security envelopes. High-level INT calls require a supplied envelope, but the client does not validate the caller's signature or security claims. |
| Existing GP Connect access controls or audit assumed to apply to NIR | The NIR consumer is independent of those routes and does not call their access or audit functions. Integrate authenticated user context, patient access checks and audit recording before clinical use. |
| Published test data differs from the current sandbox | Require the full published reference addresses and report additional documents separately. Record discrepancies rather than replacing returned identifiers with expected values; sandbox documents can change. |
| Receiving system cannot interpret a report, image or transfer syntax | Preserve the supplied MIME type and binary content. Verify document identity, supported DICOM transfer syntaxes, display and interpretation in the receiving system; successful retrieval alone does not demonstrate that support. |
| Offline checks mistaken for live acceptance | NIR application tests run in default CI collection. Run the opt-in questionnaire suite separately for live sandbox evidence; neither mocked tests nor sandbox results establish INT or receiving-system acceptance. |

## Validation

The separate NIR unit tests cover environment isolation, request construction,
endpoint routing, full retrieval identifiers, community grouping, protocol
errors and preservation of binary payloads. They also check that missing or
malformed content is not reported as a complete success.

The sandbox checker verifies the published patient references and retrieves
nonempty payloads when `--retrieve` is supplied. The recorded sandbox exercise
also covered the RAD-75 sample and the health, WSDL and schema endpoint families.
These checks establish the exercised sandbox behavior. INT authentication,
patient association, audit recording and receiving-system import and display
still need their own integration validation.

## Sandbox patient checks

```bash
NIR_ENV=sandbox uv run --locked python -m app.nir.sandbox --health --retrieve
```

The checker queries all three published patients, compares their full retrieval
addresses and optionally retrieves every discovered document. It requires all
published references and nonempty retrieved payloads, reports extra documents,
and returns a nonzero exit status if a check fails. Output includes metadata and
byte counts; document contents are not printed or saved.

| NHS number | Published documents | Retrieved in the sandbox on 13 October 2026 |
| --- | --- | --- |
| `9694116422` | One PDF. | One document. |
| `9898841141` | One DICOM manifest and one PDF. | Two documents. |
| `9932549118` | One text document and one DICOM document in separate communities. | Four documents, including two extras. |

The additional documents do not fail the check as long as the published
references are present. Comparing the full retrieval address also prevents a
document with the same UID in another community from satisfying an expectation.

## Code responsibilities

| File | Responsibility |
| --- | --- |
| `app/nir/config.py` | Read and validate independent NIR environment and TLS settings. |
| `app/nir/client.py` | Call the discovery, retrieval and supporting endpoints. |
| `app/nir/processing.py` | Group document references and combine retrieval results. |
| `app/nir/sandbox.py` | Run the published patient checks and summarize results. |
| `app/soap/nir_models.py` | Represent document references, imaging requests and parsed responses. |
| `app/soap/nir_queries.py` | Build SOAP envelopes and MTOM request wrappers. |
| `app/soap/nir_responses.py` | Parse registry metadata, SOAP faults and document payloads. |
| `app/tests/test_nir_*.py` | Run client, SOAP, sandbox-checker and integration regressions in default collection. |
| `app/tests/nir/` | Keep evidence-generation helpers, their tests and live questionnaire scenarios outside default collection. |

## NIR models and serialization

The model layers have different responsibilities. Application code should use
the request builders and security functions rather than treating model
construction as protocol validation or authorization.

| Module | Models and purpose | Important boundary |
| --- | --- | --- |
| `app/soap/nir_models.py` | `NIRDocumentReference`, `NIRRetrievedDocument`, study/series requests and parsed query/retrieval results. | Application-facing identifiers and bytes; no XML aliases or full registry metadata. |
| `app/soap/nir_request_models.py` | WS-Addressing header, ITI-38 query slots, ITI-39 document requests and RAD-75 study/series requests. | Generated wire XML, assembled by `nir_queries.py`; does not sign or send requests. |
| `app/nir/saml_models.py` | Subject, bearer confirmation, conditions, assertion and WS-Security header. | Outgoing assertion assembly from shared caller context; signing policy remains in `security.py`. |
| `app/soap/models.py` | Shared `XmlModel`, `SoapEnvelope`, response models and `XOPDocument`/`XOPInclude`. | Reuses the existing SOAP serialization convention; XOP references point to separately assembled MIME parts. |

### Addresses, content and result status

`NIRDocumentReference` holds the complete address: `home_community_id`,
`repository_unique_id` and `document_unique_id`. Preserve all three from discovery
through retrieval. The document unique ID differs from the registry entry's XML
ID; for RAD-75 it identifies the image SOP Instance. `mime_type` is optional
metadata, not a routing key. These models require nonempty address strings but
do not establish patient access or prove that a repository exists.

`NIRRetrievedDocument` adds `content: bytes`. This is decoded document content,
not the SOAP envelope or base64 text. Current retrieval buffers it in memory;
the model is not a file or streaming interface. Use
`document.model_dump(exclude={"content"})` for metadata summaries to avoid
including document bytes. MIME type and payload-format validation are separate.

`NIRQueryResponse` and `NIRRetrieveResponse` retain status and diagnostics as
well as available documents. Their `success` property requires the Success URI
and no errors (including reported warnings). A partial result can still contain
usable documents. A successful query can be empty; a retrieval's `success`
alone does not check nonempty payloads or correspondence with every requested
address. The integrated ITI-39 route performs that address comparison separately.

`NIRImagingStudyRequest` contains one or more `NIRImagingSeriesRequest` objects,
each with addressed image references. `build_rad75_request` preserves this tree
and accepts transfer-syntax preferences separately. Constructing these models
does not decode a KOS manifest or trigger retrieval of its images.

### Generated SOAP XML

`nir_queries.py` maps application models into wire models and wraps the chosen
body in `SoapEnvelope`. `XmlModel.to_xml_dict()` emits aliases and omits `None`;
`xmltodict.unparse()` escapes values and produces XML. An alias such as
`@studyInstanceUID` becomes an attribute, whereas `xds:DocumentRequest` names an
element. Namespace declarations live on the relevant payload. The outgoing
header creates a fresh MessageID and carries Action, ReplyTo and To.

For example, `build_iti39_request([reference], endpoint)` copies only the three
address fields into `DocumentRequest`, even if `reference` is a retrieved
document with MIME type and content. `NIRClient.send_soap` later sets HTTP
Content-Type and wraps ITI-39/RAD-75 XML in MTOM. The wire models do not perform
transport, enforce the inbound batch limit or select authorized documents.

### SAML assembly and signing

`read_context` uses the shared GP Connect issuer and attribute parser. Incoming
signature, audience and lifetime checks are not added by NIR.
`sign_outgoing` supplies a new assertion ID, Xhuma issuer, NIR audience and a
validity window bounded by five minutes and the signing
certificate expiry. Reissuance retains the original authentication event.

NameID, authentication and filtered attribute elements remain XML fragments.
Their model fields use `exclude=True` so dictionary serialization cannot flatten
their namespaces or extension content. `WSSecurity.to_element()` deep-copies
them into the generated SAML structure in the required child order. The signature
placeholder reserves SignXML's position after Issuer; it is not a signature.

The caller attaches the assembled WS-Security header to the final SOAP envelope
before signing the assertion. Do not serialize signed XML back through Pydantic
or xmltodict, or pretty-print it after signing. These models neither verify
incoming claims nor produce a SOAP-body signature. Full external registry
metadata likewise stays as XML in the integrated discovery route rather than
being reconstructed from the reduced reference models.

## Development tests

NIR application tests live in `app/tests/test_nir_*.py` and run in default collection
alongside the existing application tests, including in CI and the Docker test
service. They cover the client, SOAP builders/parsers, sandbox checker and
integrated routes using mocked I/O and synthetic documents/certificates.

Run just the NIR application tests when working on the integration:

```bash
uv run --locked pytest app/tests/test_nir_*.py
```

`pytest.ini` continues to exclude `app/tests/nir/`, which holds the live
questionnaire scenarios, evidence-generation helpers and their offline tests.
Run helper tests explicitly using the commands in the evidence notes. Conformance runs
also require `NIR_RUN_CONFORMANCE=1`. The sandbox command above exercises the
live NHS sandbox separately. Offline helper tests write only temporary test
artefacts, not submission evidence.

For scenario instructions, questionnaire applicability, captured results and the
consolidation review, see the [NIR test evidence notes](../app/tests/nir/README.md).

## Application integration

The existing ITI-38 and ITI-39 routes use the integration only when
`NIR_DISCOVERY_ENABLED=true` at startup. The default is `false`: no NIR
credentials are loaded and GP-only routes keep their existing behaviour.
Invalid enabled configuration stops startup instead of silently omitting NIR.

```dotenv
NIR_DISCOVERY_ENABLED=true
NIR_ENV=sandbox
NIR_TIMEOUT=30
NIR_RETRIEVAL_TTL=900
NIR_ISSUER=https://your-xhuma-issuer.example
NIR_SIGNING_KEY_PATH=/run/secrets/nir-signing-key.pem
NIR_SIGNING_CERT_PATH=/run/secrets/nir-signing-cert.pem
```

The issuer URL is a placeholder: use Xhuma's agreed NIR identity. Signing uses
a matching RSA key/certificate (at least 2048 bits). Incoming SAML uses the existing
`SAML_TRUSTED_ISSUER` configuration and GP Connect validation. Existing transport
and network controls apply independently of the NIR flag. INT/production require
`NIR_TLS_CERT_PATH` and `NIR_TLS_KEY_PATH` for outbound mTLS; optional
`NIR_CA_BUNDLE_PATH` controls NIR server trust. Do not use fixture identities for deployment.

NIR requires an outgoing authentication statement. The signer preserves it when
supplied by the caller; it does not invent a user's login. If it is absent, the
NIR source reports unavailable and an otherwise successful GP result is returned
as PartialSuccess. Outgoing patient resource-id is generated from the query or
cached document patient, regardless of any incoming resource claim.

### Play deployment

`infra/env/play.tfvars` enables NIR discovery with `nir_env = "sandbox"`.
GP Connect continues to use its separate `env = "int"` setting. INT and PRD
deployment targets leave `nir_discovery_enabled` at its default `false`.
The Play deployment is sourced from `dev`, so changes on the `nir` branch do
not take effect until merged and deployed through the matrix workflow.

Before deploying the enabled integration, provision these three secrets in
Play's target-local vault, `xhuma-app-play-kv`:

| Secret | App setting | Required value |
| --- | --- | --- |
| `nir-signing-key` | `NIR_SIGNING_KEY` | Xhuma's PEM RSA private key, matching the signing certificate. |
| `nir-signing-cert` | `NIR_SIGNING_CERT` | Currently valid PEM signing certificate for that key. |
| `nir-issuer` | `NIR_ISSUER` | Xhuma's outgoing assertion issuer. |

Bootstrap the two outgoing signing secrets with the operator script after the
vault exists. Use an Azure CLI login with secret **Get/Set** permissions and
network access to the target-local vault (the application's read-only identity
is insufficient):

```bash
az login
uv run --locked python scripts/deploy/ensure_nir_signing.py \
  --vault-name xhuma-app-play-kv --environment sandbox \
  --common-name "Xhuma Play NIR signing"
```

The script generates a 3072-bit RSA private key and matching self-signed signing
certificate, valid for 365 days by default (`--days` accepts 1–365). It stores PEM
directly in Key Vault without temporary files or secret output. A valid existing
pair is reused without creating new secret versions. If a certificate write was
interrupted, rerunning completes the certificate using the stored key. An
existing certificate without its key, invalid or mismatched material, disabled
secrets, expired credentials and access failures stop provisioning for manual
review. It never rotates an existing key or renews an existing certificate.

Run only one provisioning process per vault at a time: the two secret writes
are not atomic. Complete provisioning before enabling/deploying NIR, then let
the deployment workflow refresh and verify the App Service references. This is
an operator command, not an automatic startup or deployment step. Renewal must
coordinate the key/certificate and App Service refresh/restart; the application
loads the pair at startup.

Self-signed generation is restricted to `--environment sandbox`; it does not
establish INT/production trust. Provision approved credentials separately for
those environments. The script leaves `jwtkey` alone. Supply `nir-issuer`
separately; it is a configuration identifier, currently stored in Key Vault.
No separate incoming certificate, issuer or audience secrets are required.

Terraform installs Key Vault references, not secret contents. App Service
resolves them using its existing managed-identity access to the local vault.
The deployment workflow checks all three references when the live NIR flag is
enabled, as well as its existing shared-vault checks, before the image deployment
job proceeds. Missing or unresolved references fail that check; startup also
rejects unresolved values, mismatched keys and expired certificates.

PEM app settings are parsed directly in memory. Mounted-file deployments can
continue using `NIR_SIGNING_KEY_PATH` and `NIR_SIGNING_CERT_PATH` instead.
Set exactly one source for each item; configuring both a PEM value and its path
is an error. Both actual PEM newlines and literal
`\n` escapes are accepted. Keep secret material out of source control and logs.

The public sandbox requires no outbound NIR client TLS certificate. Incoming
GP-compatible SAML validation, patient access checks and Play's existing transport
and network settings still apply.

After deployment, inspect only the non-secret settings to confirm the intended
configuration:

```bash
az webapp config appsettings list --resource-group rg-xhuma-play --name xhuma-app-play \
  --query "[?name=='NIR_DISCOVERY_ENABLED' || name=='NIR_ENV'].{name:name,value:value}" -o table
```

Expect `NIR_DISCOVERY_ENABLED=true` and `NIR_ENV=sandbox`. Confirm successful
application startup and an authorized ITI-38/ITI-39 sandbox journey as well;
app settings alone do not prove runtime operation. Provisioning these secrets
and applying the deployment are external steps, not effects of editing tfvars.

```mermaid
flowchart TD
    A[Incoming ITI-38] --> B[Shared GP SAML parser and supported query]
    B --> C[PDS access checks]
    C --> D[GP cache or existing GP stages]
    C --> E[Fresh Xhuma assertion and NIR ITI-38]
    D --> F[Combine complete metadata and source errors]
    E --> F
    F --> G[Cache retrieval associations and audit]
    G --> H[Correlated discovery response]
    H --> I[Consumer sends ITI-39 to Xhuma]
    I --> J[Shared GP SAML parser and cached patient access]
    J --> K[Local GP cache or NIR ITI-39 by home community]
    K --> L[Audit and return binary MTOM response]
```

| Code | Responsibility |
| --- | --- |
| `app/bootstrap/lifespan.py`, `app/nir/config.py` | Load the deployment switch and validate credentials once at startup. |
| `app/soap/soap.py` | Dispatch enabled requests to the coordinator; keep legacy handling when disabled. |
| `app/nir/security.py` | Construct `DiscoveryContext` using shared GP validation and issue signed outgoing assertions. |
| `app/nir/saml_models.py` | Model generated SAML fields while copying caller identity, authentication and coded-claim XML intact before signing. |
| `app/soap/nir_request_models.py` | Model outgoing ITI-38, ITI-39 and RAD-75 bodies and addressing using the existing `XmlModel` convention. |
| `app/soap/discovery.py` | Validate queries, check access, query both sources concurrently, preserve full registry metadata and route retrieval. |
| `app/gpconnect_stages/patient.py` | Share patient restriction checks while keeping GP registration resolution in the GP source. |
| `app/soap/responses/iti_38.py` | Expose GP metadata separately from the legacy outer SOAP response. |
| `app/soap/responses/iti_39.py` | Reuse audited direct/callback delivery, preserving binary MTOM bytes. |

Generated XML follows the existing Pydantic `XmlModel` → `to_xml_dict()` →
`xmltodict.unparse()` pattern. Shared SOAP response models support repeated
documents/errors and XOP references. Binary attachments remain bytes outside
the XML models. Complete external registry entries and errors remain XML so
unknown metadata, namespaces and element order survive combination.

The SAML models build the outgoing assertion and insert caller NameID,
authentication and attribute elements. Signing happens after that assertion is
attached to the final envelope; signed XML never passes through Pydantic again.

The context is created per request by `read_context` using the shared SOAP SAML
parser. The route adds the query or cached document patient. No inbound assertion
signature or lifetime is enforced and no inbound token is cached. The feature
flag is deployment configuration held in `app.state.nir_discovery`.

The enabled query path uses the same ITI-38 request model and NHS-number
validation as GP-only discovery. It accepts additional statuses (including
DeferredCreation), filters, return types and targeted communities. Patient IDs
may be plain NHS numbers or composite identifiers, including the Epic test
assigning authority ending in `.99`; the extracted NHS number must pass its
checksum. Missing or invalid patient IDs return the existing GP registry errors.
The outbound NIR query is constructed afresh using the resolved NHS number with
assigning authority `2.16.840.1.113883.2.1.4.1`, matching the signed SAML resource
ID. It always requests untargeted FindDocuments with LeafClass and Approved
status, with fresh addressing and a signed assertion. Incoming filters, statuses,
return types, query IDs and targeted communities are not forwarded to NIR.
GP discovery retains its existing patient-based behavior.
NIR response slots, classifications, associations and original retrieval
addresses are preserved. Colliding metadata
XML IDs and their references are renamed together; document unique IDs are not.

Both sources run after shared access checks, even on a GP cache hit. Each source
has the configured timeout. Missing GP registration or a source outage can
produce partial results; missing shared patient access cannot. Security denials
and audit failures stop the whole request, cancelling outstanding discovery work.

| Source outcome | Combined response |
| --- | --- |
| Both complete, including empty matches | Success. |
| One available and one unavailable, or a reported partial result | PartialSuccess with usable entries and source errors. |
| Both fail | Failure with source errors. |
| Identity/access/security or audit failure | No document response is released. |

Consumers send ITI-39 to **Xhuma**, retaining the original home community,
repository and document unique IDs. Xhuma reads local GP documents from Redis
and forwards external requests to NIR, grouped by home community. Discovery
records the patient against the full external address and caller/organisation
for `NIR_RETRIEVAL_TTL` seconds (default 900, maximum 86400). Expired or
unknown addresses require rediscovery. Every retrieval repeats patient access
checks; routing state does not replace authorization. No assertion is cached.

ITI-39 accepts 1–100 distinct complete addresses, checks returned addresses,
and preserves binary payloads in MIME/XOP parts. Mixed requests retain usable
documents when a source is unavailable. Existing asynchronous ReplyTo allowlists
and audit-before-delivery apply. Retrieval is buffered in memory; this does not
provide streaming, durable callback retries, manifest decoding or inbound RAD-75.
A retrieved KOS manifest is a document, not automatic retrieval of its images.

Application tests run in default collection:

```bash
uv run --locked pytest app/tests/test_nir_*.py
```

They use shared SAML fixture attributes, temporary test certificates, mocked PDS,
Redis and HTTP, with real signing and parsing. Existing Q23 sandbox artefacts do
not demonstrate this integrated route, trusted INT signing or receiver import.
Extend evidence through the real receiver and INT before making those claims.
The receiving system must be configured to route external communities through
Xhuma and support the returned document formats.

## Remaining development and onboarding

The report/KOS discovery and retrieval slice above is implemented behind the
flag. Broader query support, image delivery and live deployment acceptance remain.
The following items describe that remaining work.

### 5. Decode manifests and build image delivery

Identify DICOM Key Object Selection manifests by SOP Class UID, rather than
assuming every `application/dicom` object is a manifest. Extract the study,
series and referenced SOP instance UIDs, together with the retrieval location
or configured AE-title mapping needed for RAD-75. The image repository may
differ from the repository that supplied the manifest. Check patient association
using identifier issuers: a DICOM Patient ID may be local and differ from the
NHS number.

Use a durable worker queue for large image retrievals. Add streaming support to
the current client, which buffers complete responses, and stage content in
protected temporary files or object storage. Bound study size, batch size,
concurrency and storage use; validate the retrieved instances and transfer
syntaxes, then stream the final MTOM response to the receiving organisation.
Define retries, cancellation, expiry and cleanup for failed or abandoned jobs.

Agree delivery semantics before building the worker interface. A synchronous
IHE request needs its connection held open for the response. An agreed IHE
asynchronous exchange needs the appropriate acknowledgement and a correlated
SOAP callback to a configured endpoint, with delivery retries; a JSON job ID
would require a separately agreed API. Do not assume NIR supports an upstream
callback: a worker can make ordinary request/response calls to NIR. See the
[IHE asynchronous exchange rules](https://profiles.ihe.net/ITI/TF/Volume2/ch-V.html#V.5).

Determine final retrieval status before emitting the response's SOAP root.
Once streaming has begun, a later failure cannot change an already-sent success
status. Record interrupted transfers and distinguish successful retrieval from
successful delivery in the audit trail. Agree what evidence establishes delivery,
including any receiver acknowledgement, and record import/display acceptance
separately from completion of the server's stream.

### 6. Complete NHS onboarding and obtain INT access

Use the [NIR onboarding guidance](https://digital.nhs.uk/services/national-imaging-registry/nir-onboarding-guidance)
to agree Xhuma's supplier role and the deploying organisation's responsibilities:

1. Register with the Developer and Integration Hub and National Service Desk,
   and submit the appropriate use-case application. Confirm the supplier/data
   processor and end-user organisation/data controller roles and the permitted
   direct-care use case.
2. Prepare the supplier's clinical safety evidence and DCB0129 sign-off. The
   deploying organisation needs its own DCB0160 assurance and an approved local
   DPIA. Both parties need an active ODS code and acceptable in-year DSPT status,
   alongside their information governance work. Confirm which agreements apply
   to each party using the
   [NIR governance guidance](https://digital.nhs.uk/services/national-imaging-registry/governance).
3. Complete product-version Digital Onboarding Service accreditation and
   technical conformance, then sign the NHS England Connection Agreement.
   Supplier conformance can progress before a deploying organisation commissions
   the product; the
   [supplier onboarding pack](https://digital.nhs.uk/binaries/content/assets/website-assets/services/national-imaging-registry/onboarding-pack-v4-suppliers.pdf)
   explains the supplier route.
4. Obtain formal commissioning and a Home Community ID from an end-user
   organisation that has completed its governance assurance before requesting
   INT access. DOS approval alone does not grant INT access. Arrange static
   source IP allow listing and public certificate trust, then exercise mTLS and
   signed XUA/WS-Security requests using synthetic patients. These access
   requirements are described in the
   [NIR INT testing guidance](https://digital.nhs.uk/developer/api-catalogue/national-imaging-registry-api/test-data).
5. If the scope expands to publishing imaging into NIR, complete the additional
   provider onboarding, responding endpoint registration and inbound network
   requirements. Acting as a consumer for Xhuma's requesting organisations does
   not itself make Xhuma an imaging provider. Agree that scope with NIR before
   adding provider functionality.

### 7. Prove the complete workflow in INT

Test ITI-55 through combined ITI-38 and subsequent retrieval with the actual
receiving system. Include report display, manifest interpretation, image
import/display, patient association and audit correlation. Sandbox placeholder
content cannot establish that clinical documents will display correctly.

Cover authentication and access failures, empty and partial results, multiple
communities, repeated UIDs, query filters, multiple requested documents and
malformed attachments. For workers, exercise process restarts, retries, slow
receivers, disconnected clients, expired assertions and storage limits. Confirm
that no outcome is recorded as complete when content or delivery is incomplete.

Keep application regressions in `app/tests/test_nir_*.py` so ordinary CI checks
cover changes to the integration. Keep evidence-helper tests and live scenarios opt-in in
`app/tests/nir/`. Continue the existing GP Connect regression checks throughout
integration, and agree the live acceptance checks needed before activation.

### 8. Prepare and approve production rollout

Complete the applicable supplier and organisation agreements, local assurance,
operating procedures, user training and support arrangements. Agree monitoring,
retention, incident handling, business continuity and rollback, including a way
to disable NIR independently while retaining the GP Connect service. Obtain the
end-user organisation's go/no-go sign-off and an agreed activation date before
production access and rollout; arrange the NIR hypercare period described in
the [onboarding guidance](https://digital.nhs.uk/services/national-imaging-registry/nir-onboarding-guidance).

Configure the production NIR endpoint, credentials and network access
independently of GP Connect. Verify delivery and audit in a limited rollout,
and monitor errors, partial results, latency, interrupted transfers, queue depth
and temporary storage use before widening access.

This line of work is complete when the agreed discovery and retrieval paths
work in INT with the receiving organisation, patient access and delivery are
auditable, report and image interpretation have been accepted, release checks
cover NIR, and the required NHS and local approvals permit production use.

## References

- [NIR API specification](https://digital.nhs.uk/developer/api-catalogue/national-imaging-registry-api)
- [NIR test data](https://digital.nhs.uk/developer/api-catalogue/national-imaging-registry-api/test-data)
- [dm+d mapping workflow](clinical-mapping/dm+d_mapping.md)
