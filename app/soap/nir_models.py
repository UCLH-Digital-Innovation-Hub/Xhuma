"""Typed IHE identifiers and results used by NIR discovery and retrieval.

These models keep the subset the MVP needs after parsing the SOAP XML. They
remain independent of GP Connect settings and its inbound SOAP models.

These are application-facing Pydantic models, not XML serializers or a complete
registry schema. ``nir_responses`` creates them from SOAP/MTOM, and
``nir_queries`` maps their identifiers into ``nir_request_models`` for outgoing
requests. Full registry metadata stays as XML in the integrated discovery route.
Validation here checks required fields and nonempty collections; caller/patient
authorization and matching responses to requested addresses belong to that route.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

# These are statuses inside the registry's SOAP response. An HTTP 200 only
# confirms that the SOAP message arrived; it does not establish registry success.
XDS_SUCCESS_STATUS = "urn:oasis:names:tc:ebxml-regrep:ResponseStatusType:Success"
XDS_FAILURE_STATUS = "urn:oasis:names:tc:ebxml-regrep:ResponseStatusType:Failure"


class NIRDocumentReference(BaseModel):
    """Complete retrieval address copied from discovery metadata.

    Keep home community, repository and document unique ID together: the same
    document ID can occur in multiple communities. ``mime_type`` is optional
    metadata and is not part of the address. The document unique ID is not the
    registry entry's XML ID. These fields are required nonempty strings; the
    model does not establish that a repository exists or that access is allowed.
    """

    # The community identifies the responding gateway, and the repository locates
    # the document store within it. Keep both alongside the document's unique ID:
    # the same document ID can appear in different sandbox communities.
    home_community_id: str = Field(min_length=1)
    repository_unique_id: str = Field(min_length=1)
    # XDSDocumentEntry.uniqueId is the retrieval ID, distinct from the registry
    # entry's UUID. For a RAD-75 image request, this is the DICOM SOP Instance UID.
    document_unique_id: str = Field(min_length=1)
    # Discovery may provide a MIME type, but the retrieval identifiers do not
    # require it. Retrieval responses can supply the actual document MIME type.
    mime_type: str | None = None


class NIRImagingSeriesRequest(BaseModel):
    """RAD-75 objects within one series, with at least one complete address.

    Each document unique ID identifies an image SOP Instance, not the KOS
    manifest. Callers supply the series UID and image retrieval addresses;
    constructing this model does not decode a manifest or retrieve any images.
    """

    series_instance_uid: str = Field(min_length=1)
    documents: list[NIRDocumentReference] = Field(min_length=1)


class NIRImagingStudyRequest(BaseModel):
    """RAD-75 study containing one or more series and their object references.

    Study and series hierarchy is preserved by ``build_rad75_request``. Transfer
    syntax preferences are a separate builder argument, not study metadata.
    """

    study_instance_uid: str = Field(min_length=1)
    series: list[NIRImagingSeriesRequest] = Field(min_length=1)


class NIRRetrievedDocument(NIRDocumentReference):
    """Retrieval address, MIME type and decoded report, manifest or image bytes.

    ``content`` contains the payload after MIME/base64 decoding, not the SOAP
    envelope or base64 text. It is currently buffered bytes, not a file handle
    or stream. Empty content is representable; callers needing nonempty or
    format-valid documents must check that separately. Exclude content when
    producing metadata summaries rather than serializing patient document bytes.
    """

    # Binary DICOM and PDF payloads must stay as bytes throughout MIME parsing;
    # decoding them as text can replace bytes and corrupt the retrieved document.
    content: bytes


class NIRQueryResponse(BaseModel):
    """Reduced ITI-38 references with registry status and parser diagnostics.

    ``status`` preserves the upstream URI; ``errors`` also includes warnings
    and missing routing metadata. ``success`` requires Success and no recorded
    errors. An empty document list can be a successful query with no matches.
    This model does not retain the full registry classifications or associations.
    """

    status: str
    documents: list[NIRDocumentReference] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)

    @property
    def success(self) -> bool:
        """Require protocol success and no reported gaps in this MVP's results."""

        # A gateway can return Success with warnings about a failed community.
        # Keep the original status, but do not present that result as fully checked.
        return self.status == XDS_SUCCESS_STATUS and not self.errors


class NIRRetrieveResponse(BaseModel):
    """ITI-39/RAD-75 payloads alongside registry and parsing failures.

    Available documents may coexist with errors, so ``success=False`` does not
    imply an empty list. Conversely, ``success=True`` alone does not prove that
    every requested address was returned or that each payload is nonempty;
    the integrated route checks requested/returned addresses separately.
    """

    status: str
    documents: list[NIRRetrievedDocument] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)

    @property
    def success(self) -> bool:
        """Include parsing and missing-attachment errors in the success decision."""

        return self.status == XDS_SUCCESS_STATUS and not self.errors
