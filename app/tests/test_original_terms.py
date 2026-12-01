"""Original wording is independent of canonical coding and narrative fallback."""

import base64
import json
from email import message_from_string
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from fhirclient.models.allergyintolerance import AllergyIntolerance
from fhirclient.models.codeableconcept import CodeableConcept

from app.ccda.convert_mime import base64_xml, convert_mime
from app.ccda.entries.allergy import allergy
from app.ccda.models.allergy import AllergyEntry
from app.ccda.original_terms import original_term
from app.tests.test_allergy_entry import get_observation, resource

URL = "https://fhir.nhs.uk/STU3/StructureDefinition/Extension-coding-sctdescid"


def coding(display="Display", selected=None, description=None, url=URL, **extra):
    result = {"system": "http://snomed.info/sct", "code": "123", **extra}
    if display is not None:
        result["display"] = display
    if selected is not None:
        result["userSelected"] = selected
    if description is not None:
        result["extension"] = [{"url": url, "extension": [{"url": "descriptionDisplay", "valueString": description}]}]
    return result


@pytest.mark.parametrize(
    "data,expected",
    [
        ({"text": "Top", "coding": [coding(selected=False, description="Description")]}, "Top"),
        ({"text": "Text only"}, "Text only"),
        ({}, None),
        ({"coding": [coding(description="Description")]}, "Description"),
        ({"coding": [coding(selected=True, description="Description")]}, "Description"),
        ({"coding": [coding(selected=False, description="Description")]}, None),
        ({"coding": [coding()]}, "Display"),
        ({"coding": [coding(selected=True)]}, "Display"),
        ({"coding": [coding(selected=False)]}, None),
        ({"coding": [coding(display=None)]}, None),
        ({"coding": [coding(), coding(description="Not selected")]}, None),
        ({"coding": [coding(selected=False, description="Not selected"), coding("Chosen", True)]}, "Chosen"),
        ({"coding": [coding(description="Not selected"), coding("Chosen", True)]}, "Chosen"),
        ({"coding": [coding("First", True), coding("Second", True, "Later description")]}, "Later description"),
        (
            {"coding": [coding(selected=True, description="First"), coding(selected=True, description="Second")]},
            "First",
        ),
        ({"coding": [coding("First", True), coding("Second", True)]}, "First"),
        ({"coding": [coding(description="", selected=True)]}, "Display"),
        ({"coding": [coding(description="UK", url=URL.replace("fhir.nhs.uk", "fhir.hl7.org.uk"))]}, "UK"),
        ({"coding": [coding(description="Spoof", url="https://evil.test/Extension-coding-sctdescid")]}, "Display"),
        ({"coding": [coding(description="Spoof", url=URL + "/extra")]}, "Display"),
        ({"coding": [coding(extension=[{"url": "originalText", "valueString": "Guessed"}])]}, "Display"),
        ({"coding": [coding(extension=[{"url": "descriptionDisplay", "valueString": "Unwrapped"}])]}, "Display"),
        (
            {
                "coding": [
                    coding(
                        extension=[
                            {
                                "url": URL,
                                "extension": [{"url": "https://evil.test/descriptionDisplay", "valueString": "Spoof"}],
                            }
                        ]
                    )
                ]
            },
            "Display",
        ),
        (
            {
                "coding": [
                    coding(
                        extension=[
                            {"url": URL, "extension": [{"url": "descriptionDisplay", "valueCode": "Wrong type"}]}
                        ]
                    )
                ]
            },
            "Display",
        ),
    ],
)
def test_priority_on_actual_fhir_models_without_mutation(data, expected):
    concept = CodeableConcept(data)
    before = concept.as_json()
    assert original_term(concept) == expected
    assert concept.as_json() == before
    assert original_term(CodeableConcept(before)) == expected


def delivered(result, transport):
    assert AllergyEntry.model_validate(result.entry).model_dump(by_alias=True, exclude_none=True) == result.entry
    document = {
        "section": {
            "@xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
            "text": {"table": {"tbody": {"tr": {"td": result.row}}}},
            "entry": result.entry,
        }
    }
    if transport == "base64":
        xml = base64.b64decode(base64_xml(document))
    else:
        xml = message_from_string(convert_mime(document)).get_payload(0).get_payload(decode=True)
    return ET.fromstring(xml)


@pytest.mark.parametrize("transport", ["base64", "mime"])
def test_real_paracetamol_fixture_preserves_original_and_canonical_display(transport):
    bundle = json.loads((Path(__file__).parent / "fixtures/bundles/allergies/9738345251.json").read_text())
    data = next(
        e["resource"]
        for e in bundle["entry"]
        if e["resource"].get("code", {}).get("coding", [{}])[0].get("code") == "293584003"
    )
    source = AllergyIntolerance(data)
    before = source.as_json()
    root = delivered(allergy(source), transport)
    code = root.find(".//playingEntity/code")
    assert code.attrib["code"] == "293584003"
    assert code.attrib["codeSystem"] == "2.16.840.1.113883.6.96"
    assert code.attrib["displayName"] == "Paracetamol allergy"
    assert code.findtext("originalText") == "Allergy to paracetamol"

    assert root.findall("./text/table/tbody/tr/td")[1].findtext("content") == "Allergy to paracetamol"
    assert source.as_json() == before


@pytest.mark.parametrize("selected", [True, False, None])
def test_substance_and_reaction_share_rules_and_keep_translations(selected):
    concept = {
        "coding": [
            coding("Local", selected, "Original", system="https://fhir.nhs.uk/Id/read-codes", code="local"),
            coding("Canonical"),
        ]
    }
    source = resource(code=concept, reaction=[{"manifestation": [concept]}])
    before = source.as_json()
    result = allergy(source)
    root = delivered(result, "base64")
    substance = root.find(".//playingEntity/code")
    reaction = root.find(".//observation/entryRelationship/observation/value")
    for code in [substance, reaction]:
        assert code.get("code") == "123"
        assert code.get("displayName") == "Canonical"
        assert code.find("translation").get("code") == "local"
        assert code.find("translation").get("displayName") == "Local"
        assert code.findtext("originalText") == ("Original" if selected is True else None)
    label = "Original" if selected is True else "Canonical"
    assert result.row[1]["content"]["#text"] == result.row[3] == label
    assert source.as_json() == before


@pytest.mark.parametrize(
    "code,target", [("716186003", "419199007"), ("409137002", "416098002"), ("429625007", "414285001")]
)
def test_absence_original_belongs_to_negated_value_not_na_participant(code, target):
    result = allergy(resource(code={"text": "Source absence wording", "coding": [coding(code=code)]}))
    root = delivered(result, "base64")
    obs = root.find("./entry/act/entryRelationship/observation")
    assert obs.get("negationInd") == "true"
    assert obs.find("value").get("code") == target
    assert obs.findtext("value/originalText") == "Source absence wording"
    participant = obs.find(".//playingEntity/code")
    assert participant.get("nullFlavor") == "NA"
    assert participant.find("originalText") is None
    assert result.row[1]["content"]["#text"] == "Source absence wording"


def test_degraded_top_text_wins_and_explanatory_note_survives():
    wording = "Original allergy & details <unknown>"
    source = resource(
        code={
            "text": wording,
            "coding": [coding("Transfer-degraded drug allergy", True, "Lower priority", code="196461000000101")],
        }
    )
    result = allergy(source)
    root = delivered(result, "base64")
    assert root.findtext(".//playingEntity/code/originalText") == wording
    assert root.find(".//playingEntity/code").get("code") == "196461000000101"
    assert result.row[1]["content"]["#text"] == wording
    note = "Transfer degraded allergy text: " + wording
    assert get_observation(result)["entryRelationship"][0]["act"]["text"]["xmlText"] == note
    assert result.row[5] == {"content": [note + " <br />"]}
