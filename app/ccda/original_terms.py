"""Resolve GP Connect original wording independently of canonical code selection."""

from fhirclient.models.codeableconcept import CodeableConcept

# Both exact URIs occur in the saved GP Connect supplier bundles.
_SCT_DESCRIPTIONS = {
    "https://fhir.hl7.org.uk/STU3/StructureDefinition/Extension-coding-sctdescid",
    "https://fhir.nhs.uk/STU3/StructureDefinition/Extension-coding-sctdescid",
}


def original_term(concept: CodeableConcept | None) -> str | None:
    """Prefer concept text, then eligible descriptions, then eligible displays.

    Only explicitly selected codings (or a sole coding with selection unspecified)
    supply original wording. Search all descriptions before any display, retaining
    source order for ties. A narrative fallback must not be inferred as originalText.
    """
    if concept is None:
        return None
    if concept.text:
        return concept.text
    codings = concept.coding or []
    eligible = [
        coding
        for coding in codings
        if coding.userSelected is True or (coding.userSelected is None and len(codings) == 1)
    ]
    for coding in eligible:
        for extension in coding.extension or []:
            if extension.url in _SCT_DESCRIPTIONS:
                for child in extension.extension or []:
                    if child.url == "descriptionDisplay" and child.valueString:
                        return child.valueString
    return next((coding.display for coding in eligible if coding.display), None)
