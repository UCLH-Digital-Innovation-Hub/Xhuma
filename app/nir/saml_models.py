"""Models for the SAML structure Xhuma generates, using our SOAP XML convention.

Caller NameID, authentication and attribute elements remain XML fragments so
namespaces and extension content survive outgoing issuance. Incoming context
uses the shared GP Connect SOAP parser and transport authentication.

``security.sign_outgoing`` supplies the issuer, NIR audience and bounded validity
window, and sets the patient from query/document routing. These
models describe the generated XML; constructing one does not verify a signature,
authorize a patient, validate timestamp strings or load signing credentials.
Use ``WSSecurity.to_element()`` to restore the excluded XML fragments, attach
the result to the destination SOAP envelope, then sign in that final context.
"""

from copy import deepcopy
from uuid import uuid4

import xmltodict
from lxml import etree as ET
from pydantic import Field

from app.soap.models import XmlModel

SAML = "urn:oasis:names:tc:SAML:2.0:assertion"
WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
DS = "http://www.w3.org/2000/09/xmldsig#"


class BearerConfirmationData(XmlModel):
    """Exclusive expiry of the reissued bearer token, supplied as an ISO timestamp."""

    not_on_or_after: str = Field(alias="@NotOnOrAfter")


class BearerConfirmation(XmlModel):
    """Bearer confirmation and its expiry; this does not prove possession of a key."""

    method: str = Field(default="urn:oasis:names:tc:SAML:2.0:cm:bearer", alias="@Method")
    data: BearerConfirmationData = Field(alias="saml:SubjectConfirmationData")


class SAMLSubject(XmlModel):
    """Caller NameID XML plus newly generated bearer confirmation.

    NameID is excluded from dictionary serialization so its namespace, Format
    and qualifier attributes survive insertion by ``WSSecurity.to_element``.
    """

    # The caller NameID may include Format and issuer qualifiers. Copy the
    # original element rather than reconstructing it from the audit user's ID.
    name_id: ET._Element = Field(exclude=True)
    confirmation: BearerConfirmation = Field(alias="saml:SubjectConfirmation")


class AudienceRestriction(XmlModel):
    """Destination NIR audience selected by the signing configuration."""

    audience: str = Field(alias="saml:Audience")


class SAMLConditions(XmlModel):
    """Generated validity window and audience; security.py computes their values.

    NotBefore is inclusive and NotOnOrAfter is exclusive. The outgoing expiry
    is limited to five minutes and the signing certificate validity.
    """

    not_before: str = Field(alias="@NotBefore")
    not_on_or_after: str = Field(alias="@NotOnOrAfter")
    restriction: AudienceRestriction = Field(alias="saml:AudienceRestriction")


class SignaturePlaceholder(XmlModel):
    """Unsigned marker that positions SignXML's signature immediately after Issuer."""

    # SignXML replaces this marker in the SAML schema's signature position.
    identifier: str = Field(default="placeholder", alias="@Id")


class SAMLAssertion(XmlModel):
    """New Xhuma assertion identity around caller context.

    ID and IssueInstant belong to this issuance. The authentication event is
    retained from the upstream assertion rather than inventing a new login.
    ``security.sign_outgoing`` filters the supplied attributes and normalizes
    the home-community claim before supplying them here. XML fragments bypass
    dictionary serialization; this model alone is not a signed assertion.
    """

    xmlns_saml: str = Field(default=SAML, alias="@xmlns:saml")
    xmlns_ds: str = Field(default=DS, alias="@xmlns:ds")
    identifier: str = Field(default_factory=lambda: "_" + uuid4().hex, alias="@ID")
    version: str = Field(default="2.0", alias="@Version")
    issue_instant: str = Field(alias="@IssueInstant")
    issuer: str = Field(alias="saml:Issuer")
    signature: SignaturePlaceholder = Field(default_factory=SignaturePlaceholder, alias="ds:Signature")
    subject: SAMLSubject = Field(alias="saml:Subject")
    conditions: SAMLConditions = Field(alias="saml:Conditions")
    # Issuance is not a new login. Keep the supplied authentication event and
    # structured claims verbatim, including unfamiliar namespace-qualified data.
    authentication: ET._Element = Field(exclude=True)
    attributes: ET._Element = Field(exclude=True)


class WSSecurity(XmlModel):
    """Assemble one outgoing WS-Security header before cryptographic signing.

    ``to_element`` deep-copies caller XML fragments into their SAML child
    positions. It neither signs the assertion nor creates a SOAP-body signature.
    """

    xmlns_wsse: str = Field(default=WSSE, alias="@xmlns:wsse")
    assertion: SAMLAssertion = Field(alias="saml:Assertion")

    def to_element(self) -> ET._Element:
        """Serialize generated fields, then insert caller XML before signing.

        This is the only model/XML assembly boundary. Explicit insertion keeps
        SAML child ordering and avoids dictionary round-trips of structured claims.
        The caller attaches this header to its final envelope before signing.
        """
        content = xmltodict.unparse({"wsse:Security": self.to_xml_dict()}, pretty=False).encode("utf-8")
        security = ET.fromstring(content, ET.XMLParser(resolve_entities=False, no_network=True))
        assertion = security.find(f"{{{SAML}}}Assertion")
        assertion.find(f"{{{SAML}}}Subject").insert(0, deepcopy(self.assertion.subject.name_id))
        assertion.append(deepcopy(self.assertion.authentication))
        assertion.append(deepcopy(self.assertion.attributes))
        return security
