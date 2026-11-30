"""Outgoing NIR request models in the existing XmlModel/xmltodict convention.

These describe generated requests only. Incoming signed XML is verified before
any model extraction, and externally supplied registry metadata stays as XML.
Namespace declarations live on the payload that uses them so the shared SOAP
envelope can remain the same for GP and NIR messages.

``nir_queries`` maps application-facing models from ``nir_models`` into these
wire structures, wraps the chosen body in ``SoapEnvelope``, then serializes
``to_xml_dict()`` with xmltodict. Aliases beginning with ``@`` are attributes;
prefixed aliases are XML element names. WS-Security signing and HTTP/MTOM framing
happen afterwards and are not performed by these models. Use the builders for
NHS-number validation, transaction actions and transfer-syntax defaults.
"""

from uuid import uuid4

from pydantic import Field

from .models import TextElement, XmlModel


class OutgoingReplyTo(XmlModel):
    """WS-Addressing reply destination; generated NIR calls use the same connection."""

    address: str = Field(default="http://www.w3.org/2005/08/addressing/anonymous", alias="a:Address")


class OutgoingHeader(XmlModel):
    """Transaction action, fresh message ID, reply address and destination.

    Action and To use TextElement so the builder can set SOAP mustUnderstand.
    This is addressing only; the verified/reissued security header is added later.
    """

    action: TextElement = Field(alias="a:Action")
    message_id: str = Field(default_factory=lambda: f"urn:uuid:{uuid4()}", alias="a:MessageID")
    reply_to: OutgoingReplyTo = Field(default_factory=OutgoingReplyTo, alias="a:ReplyTo")
    destination: TextElement = Field(alias="a:To")


class ResponseOption(XmlModel):
    """ITI-38 defaults requesting full LeafClass metadata and composed objects."""

    return_type: str = Field(default="LeafClass", alias="@returnType")
    return_composed_objects: str = Field(default="true", alias="@returnComposedObjects")


class QueryValues(XmlModel):
    """Repeated rim:Value elements; callers supply stored-query value syntax."""

    values: list[str] = Field(alias="rim:Value")


class QuerySlot(XmlModel):
    """Named query parameter and its values, such as patient ID or approval status."""

    name: str = Field(alias="@name")
    values: QueryValues = Field(alias="rim:ValueList")


class FindDocumentsQuery(XmlModel):
    """FindDocuments stored-query identifier and its parameter slots.

    The builder supplies one NHS patient and Approved status. This structural
    model does not enforce the integrated route's supported query/filter policy.
    """

    # Fixed IHE stored-query ID, unrelated to the per-request MessageID.
    identifier: str = Field(default="urn:uuid:14d4debf-8f97-4251-9a74-a90016b0af0d", alias="@id")
    slots: list[QuerySlot] = Field(alias="rim:Slot")


class AdhocQueryRequest(XmlModel):
    """ITI-38 query payload declaring the query and registry-information namespaces."""

    xmlns_query: str = Field(default="urn:oasis:names:tc:ebxml-regrep:xsd:query:3.0", alias="@xmlns:query")
    xmlns_rim: str = Field(default="urn:oasis:names:tc:ebxml-regrep:xsd:rim:3.0", alias="@xmlns:rim")
    response_option: ResponseOption = Field(default_factory=ResponseOption, alias="query:ResponseOption")
    query: FindDocumentsQuery = Field(alias="rim:AdhocQuery")


class QueryBody(XmlModel):
    """SOAP Body content for ITI-38, wrapped by the shared SoapEnvelope model."""

    request: AdhocQueryRequest = Field(alias="query:AdhocQueryRequest")


class DocumentRequest(XmlModel):
    """Wire address used by ITI-39 and nested RAD-75 object requests.

    Builders copy only the three address fields from NIRDocumentReference;
    MIME type and retrieved content must not be included in a retrieval request.
    """

    home_community_id: str = Field(alias="xds:HomeCommunityId")
    repository_unique_id: str = Field(alias="xds:RepositoryUniqueId")
    document_unique_id: str = Field(alias="xds:DocumentUniqueId")


class RetrieveDocumentSetRequest(XmlModel):
    """ITI-39 payload containing at least one document address.

    This model does not group communities or enforce the inbound 100-address
    limit; those policies belong to the client and integrated route respectively.
    """

    xmlns_xds: str = Field(default="urn:ihe:iti:xds-b:2007", alias="@xmlns:xds")
    documents: list[DocumentRequest] = Field(alias="xds:DocumentRequest", min_length=1)


class RetrievalBody(XmlModel):
    """SOAP Body content for ITI-39; attachments are returned by the response."""

    request: RetrieveDocumentSetRequest = Field(alias="xds:RetrieveDocumentSetRequest")


class SeriesRequest(XmlModel):
    """RAD-75 series UID attribute and one or more addressed SOP Instances."""

    series_instance_uid: str = Field(alias="@seriesInstanceUID")
    documents: list[DocumentRequest] = Field(alias="xds:DocumentRequest", min_length=1)


class StudyRequest(XmlModel):
    """RAD-75 study UID attribute containing one or more SeriesRequest elements."""

    study_instance_uid: str = Field(alias="@studyInstanceUID")
    series: list[SeriesRequest] = Field(alias="xdsi:SeriesRequest", min_length=1)


class TransferSyntaxUIDList(XmlModel):
    """Nonempty list of acceptable DICOM encodings supplied by the request builder."""

    uids: list[str] = Field(alias="xdsi:TransferSyntaxUID", min_length=1)


class RetrieveImagingDocumentSetRequest(XmlModel):
    """RAD-75 study/series/object tree and acceptable transfer syntaxes.

    The request combines XDS-I study/series elements with XDS document addresses.
    It describes known image references; it does not expand KOS manifests.
    """

    xmlns_xdsi: str = Field(default="urn:ihe:rad:xdsi-b:2009", alias="@xmlns:xdsi")
    xmlns_xds: str = Field(default="urn:ihe:iti:xds-b:2007", alias="@xmlns:xds")
    studies: list[StudyRequest] = Field(alias="xdsi:StudyRequest", min_length=1)
    transfer_syntaxes: TransferSyntaxUIDList = Field(alias="xdsi:TransferSyntaxUIDList")


class ImagingBody(XmlModel):
    """SOAP Body content for outbound RAD-75, before signing and MTOM wrapping."""

    request: RetrieveImagingDocumentSetRequest = Field(alias="xdsi:RetrieveImagingDocumentSetRequest")
