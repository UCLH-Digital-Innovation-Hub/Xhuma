"""Issue signed NIR assertions from the existing GP Connect caller context.

Incoming issuer/attribute validation is shared with the GP-only SOAP routes.
Caller authentication remains the existing mTLS and access middleware boundary.
"""

from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from cryptography.hazmat.primitives import serialization
from fastapi import HTTPException
from lxml import etree as ET
from signxml import XMLSigner

from app.audit.models import SAMLAttributes
from app.ccda.helpers import clean_soap
from app.soap.faults import SoapFault
from app.soap.nir_queries import NHS_NUMBER_ROOT, QUERY_NS, RIM_NS, SOAP_NS, WSA_NS
from app.soap.saml_helper import extract_saml_attributes

from .config import NIRDiscoveryConfig
from .saml_models import (
    AudienceRestriction,
    BearerConfirmation,
    BearerConfirmationData,
    SAMLAssertion,
    SAMLConditions,
    SAMLSubject,
    WSSecurity,
)

SAML = "urn:oasis:names:tc:SAML:2.0:assertion"
WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
DS = "http://www.w3.org/2000/09/xmldsig#"
C14N = "http://www.w3.org/2001/10/xml-exc-c14n#"
HOME = "urn:ihe:iti:xca:2010:homeCommunityId"
LEGACY_HOME = "urn:nhin:names:saml:homeCommunityId"
SUBJECT = "urn:oasis:names:tc:xspa:1.0:subject:subject-id"
RESOURCE = "urn:oasis:names:tc:xacml:2.0:resource:resource-id"
ROLE = "urn:oasis:names:tc:xacml:2.0:subject:role"
PURPOSE = "urn:oasis:names:tc:xspa:1.0:subject:purposeofuse"
NS = {"s": SOAP_NS, "a": WSA_NS, "saml": SAML, "wsse": WSSE, "ds": DS, "query": QUERY_NS, "rim": RIM_NS}


def parse_xml(content: bytes) -> ET._Element:
    """Keep namespaces/signatures intact and refuse DTDs or entity expansion."""
    root = ET.fromstring(content, ET.XMLParser(resolve_entities=False, load_dtd=False, no_network=True))
    if root.getroottree().docinfo.doctype:
        raise ValueError("DOCTYPE is not allowed")
    return root


@dataclass(frozen=True)
class DiscoveryContext:
    """Caller attributes from the shared SOAP parser, plus request routing data.

    Inbound authentication belongs to the existing mTLS/access middleware.
    The assertion is retained only to construct outgoing NIR SAML; its signature
    is not verified here. Patient identity comes from the query or cached document.
    """

    message_id: str | None
    saml: SAMLAttributes
    assertion: ET._Element
    envelope: ET._Element
    nhs_number: str | None = None


def read_context(content: bytes) -> DiscoveryContext:
    """Use the same issuer and required-attribute checks as GP Connect."""
    try:
        root = parse_xml(content)
        envelope = clean_soap(content)
    except (ValueError, ET.XMLSyntaxError, HTTPException):
        raise SoapFault("Malformed XML in request body or missing SOAP envelope") from None
    saml = extract_saml_attributes(envelope)
    assertion = root.find("s:Header/wsse:Security/saml:Assertion", NS)
    if assertion is None or root.find("s:Body", NS) is None:
        raise SoapFault("Missing SOAP assertion or body")
    message_id = root.findtext("s:Header/a:MessageID", namespaces=NS)
    return DiscoveryContext(message_id, saml, assertion, root)


def sign_outgoing(envelope: bytes, context: DiscoveryContext, config: NIRDiscoveryConfig) -> bytes:
    """Issue outgoing claims, keeping the supplied authentication event.

    Only the assertion is signed, as in Q23. The SOAP body is protected by the
    authenticated transport; a detached message signature is a separate option.
    Sign in the final envelope so namespace changes cannot break the signature.
    """
    now = datetime.now(UTC)
    expiry = min(now + timedelta(minutes=5), config.signing_certificate.not_valid_after_utc)
    if not config.signing_certificate.not_valid_before_utc <= now < expiry:
        raise SoapFault(
            "NIR signing context has expired", subcode="wsse:FailedAuthentication", message_id=context.message_id
        )
    # Preserve supplied coded claims and namespaces; normalize the community
    # alias and replace the resource claim with the route's resolved patient.
    attrs = deepcopy(context.assertion.find("saml:AttributeStatement", NS))
    allowed = {
        SUBJECT,
        ROLE,
        PURPOSE,
        HOME,
        LEGACY_HOME,
        "urn:oasis:names:tc:xspa:1.0:subject:organization",
        "urn:oasis:names:tc:xspa:1.0:subject:organization-id",
    }
    for attr in list(attrs):
        if attr.get("Name") not in allowed:
            attrs.remove(attr)
            continue
        if attr.get("Name") == LEGACY_HOME:
            attr.set("Name", HOME)
        attr.set("NameFormat", "urn:oasis:names:tc:SAML:2.0:attrname-format:uri")

    # The patient is resolved by the route, not taken from an inbound assertion.
    if not context.nhs_number:
        raise ValueError("NIR issuance requires a resolved patient")
    resource = ET.SubElement(
        attrs, f"{{{SAML}}}Attribute", Name=RESOURCE, NameFormat="urn:oasis:names:tc:SAML:2.0:attrname-format:uri"
    )
    ET.SubElement(resource, f"{{{SAML}}}AttributeValue").text = f"{context.nhs_number}^^^&{NHS_NUMBER_ROOT}&ISO"
    name_id = deepcopy(context.assertion.find("saml:Subject/saml:NameID", NS))
    if name_id is None:
        name_id = ET.Element(f"{{{SAML}}}NameID")
    name_id.text = context.saml.subject_id
    authentication = context.assertion.find("saml:AuthnStatement", NS)
    if authentication is None:
        # NIR requires an authentication event; do not invent a user's login.
        # The source wrapper reports NIR unavailable while GP can still succeed.
        raise ValueError("NIR issuance requires a supplied authentication statement")

    assertion_model = SAMLAssertion(
        issuer=config.issuer,
        issue_instant=now.isoformat(),
        subject=SAMLSubject(
            name_id=name_id,
            confirmation=BearerConfirmation(data=BearerConfirmationData(not_on_or_after=expiry.isoformat())),
        ),
        conditions=SAMLConditions(
            not_before=now.isoformat(),
            not_on_or_after=expiry.isoformat(),
            restriction=AudienceRestriction(audience=config.client.base_url.rstrip("/")),
        ),
        authentication=authentication,
        attributes=attrs,
    )
    root = parse_xml(envelope)
    security = WSSecurity(assertion=assertion_model).to_element()
    root.find("s:Header", NS).append(security)
    assertion = security.find("saml:Assertion", NS)
    # Sign only after assembly in the destination envelope. Never send the
    # signed element through Pydantic/xmltodict or pretty-print it afterwards.
    signed = XMLSigner(signature_algorithm="rsa-sha256", digest_algorithm="sha256", c14n_algorithm=C14N).sign(
        assertion,
        key=config.signing_key,
        cert=config.signing_certificate.public_bytes(serialization.Encoding.PEM),
        reference_uri="#" + assertion.get("ID"),
    )
    security.replace(assertion, signed)
    return ET.tostring(root, xml_declaration=True, encoding="UTF-8")
