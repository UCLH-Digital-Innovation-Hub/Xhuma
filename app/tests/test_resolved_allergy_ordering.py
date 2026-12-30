"""Resolved allergy contracts using synthetic STU3 data and full delivery XML."""

import copy
import json
from pathlib import Path

import pytest

from app.gp_connect_config import build_gp_connect_parameters
from app.tests.test_clinical_ordering import bundle_for, cells, delivered, text
from app.tests.test_investigation_presentation_xml import NS

TITLE = "Allergies and adverse reactions"
OUTPUT = "Allergies, adverse reactions, alerts"
OBSERVATION = "c:act/c:entryRelationship/c:observation"
ACTIVE = [
    "active-asserted-only",
    "active-tie-first",
    "active-tie-second",
    "active-old",
    "active-undated-first",
    "active-undated-last",
]
NEUTRAL = ["missing-status", "allergy-observation"]
HISTORICAL = [
    "inactive-newest",
    "resolved-period",
    "resolved-tie-second",
    "resolved-old",
    "resolved-undated-first",
    "resolved-undated-last",
]


@pytest.fixture
def synthetic_data():
    return json.loads((Path(__file__).parent / "fixtures/resolved_allergy_ordering.json").read_text())


async def convert(resources, extras, transport):
    section = (await delivered(bundle_for(TITLE, resources, extras), transport))[OUTPUT]
    assert "Some allergies may be recorded as problems." in text(section.find("c:text/c:paragraph", NS))
    return section


def assert_order_and_retention(section, resources, expected):
    rows = cells(section)
    entries = section.findall("c:entry", NS)
    assert len(rows) == len(entries) == len(resources)
    assert all(len(row) == 6 for row in rows)
    ids = []
    for entry in entries:
        identifier = entry.find("c:act/c:id", NS)
        if identifier is None:
            identifier = entry.find("c:observation/c:id", NS)
        assert identifier is not None
        ids.append(identifier.get("root"))
    assert ids == expected
    by_id = {r["id"]: r for r in resources}
    assert [text(row[1]) for row in rows] == [by_id[i]["code"]["coding"][0]["display"] for i in expected]
    assert "CLINICAL WARNING" not in text(section)
    return dict(zip(ids, rows, strict=True)), dict(zip(ids, entries, strict=True))


@pytest.mark.parametrize("inclusions", [{}, {"include_allergies": True}])
def test_request_temporarily_excludes_resolved_allergies(inclusions):
    parameters = build_gp_connect_parameters(inclusions)
    allergies = [p for p in parameters if p["name"] == "includeAllergies"]
    assert allergies == [
        {"name": "includeAllergies", "part": [{"name": "includeResolvedAllergies", "valueBoolean": False}]}
    ]


def test_request_respects_disabled_allergies():
    assert all(p["name"] != "includeAllergies" for p in build_gp_connect_parameters({"include_allergies": False}))


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["base64", "mime"])
async def test_status_priority_precedes_date_and_retains_every_resource(synthetic_data, transport):
    resources = synthetic_data["resources"]
    section = await convert(resources, synthetic_data["extras"], transport)
    rows, _ = assert_order_and_retention(section, resources, ACTIVE + NEUTRAL + HISTORICAL)
    assert "Clinical status: Active" in text(rows["active-old"][2])
    assert "Clinical status: Resolved" in text(rows["resolved-period"][2])
    assert "Clinical status: Inactive" in text(rows["inactive-newest"][2])
    assert "Clinical status:" not in text(rows["missing-status"][2])
    assert text(rows["allergy-observation"][2]) == "Observation status: final"


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["base64", "mime"])
@pytest.mark.parametrize("expected", [ACTIVE, NEUTRAL, HISTORICAL], ids=["active", "neutral", "historical"])
async def test_newest_first_and_stable_ties_and_undated_within_groups(synthetic_data, transport, expected):
    # Keep fixture/List order, not expected order. bundle_for reverses Bundle order,
    # so stable ties must come from the List, not the bundle's resource sequence.
    resources = [r for r in synthetic_data["resources"] if r["id"] in expected]
    section = await convert(resources, synthetic_data["extras"], transport)
    assert_order_and_retention(section, resources, expected)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["base64", "mime"])
async def test_unknown_missing_other_and_observation_share_neutral_priority(synthetic_data, transport):
    base = next(r for r in synthetic_data["resources"] if r["id"] == "missing-status")
    neutral = []
    # Unknown/other are defensive inputs, not claimed valid STU3 clinicalStatus codes.
    for identifier, status in [("unknown", "unknown"), ("missing", None), ("other", "unexpected-status")]:
        item = copy.deepcopy(base)
        item["id"] = identifier
        item["onsetDateTime"] = "2025-06-01"
        if status is not None:
            item["clinicalStatus"] = status
        neutral.append(item)
    observation = next(r for r in synthetic_data["resources"] if r["id"] == "allergy-observation")
    neutral.insert(1, observation)
    active = next(r for r in synthetic_data["resources"] if r["id"] == "active-old")
    inactive = next(r for r in synthetic_data["resources"] if r["id"] == "inactive-newest")
    resources = [inactive, *neutral, active]
    section = await convert(resources, (), transport)
    rows, _ = assert_order_and_retention(
        section, resources, ["active-old", "unknown", "allergy-observation", "missing", "other", "inactive-newest"]
    )
    assert "Clinical status: Unknown" in text(rows["unknown"][2])
    assert "Clinical status:" not in text(rows["missing"][2])
    assert "Clinical status: Unexpected status" in text(rows["other"][2])


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["base64", "mime"])
async def test_resolved_structured_entry_and_onset_period_end_is_not_resolution(synthetic_data, transport):
    resources = [r for r in synthetic_data["resources"] if r["id"] == "resolved-period"]
    section = await convert(resources, synthetic_data["extras"], transport)
    rows, entries = assert_order_and_retention(section, resources, ["resolved-period"])
    row = rows["resolved-period"]
    assert "Clinical status: Resolved" in text(row[2])
    assert "Verification status: Confirmed" in text(row[2])
    assert "Criticality: Low" in text(row[2])
    assert "Onset from: 01/01/2025" in text(row[0])
    assert "Onset to: 01/02/2025" in text(row[0])
    assert "Resolution" not in text(row[0])
    assert text(row[3]) == "Rash"
    assert text(row[4]) == "Mild"
    assert "Synthetic Recorder" in text(row[5])
    assert resources[0]["note"][0]["text"] in text(row[5])
    observation = entries["resolved-period"].find(OBSERVATION, NS)
    assert observation.find("c:id", NS).get("root") == "resolved-period"
    assert observation.get("negationInd") != "true"
    assert observation.find("c:effectiveTime/c:low", NS).get("value") == "20250101"
    high = observation.find("c:effectiveTime/c:high", NS)
    assert high.get("nullFlavor") == "UNK"
    assert "value" not in high.attrib
    substance = observation.find("c:participant/c:participantRole/c:playingEntity/c:code", NS)
    assert substance.get("code") == "387207008"
    assert observation.find("c:author", NS) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["base64", "mime"])
async def test_assertion_is_sort_fallback_not_invented_onset(synthetic_data, transport):
    resources = [r for r in synthetic_data["resources"] if r["id"] in ACTIVE]
    section = await convert(resources, (), transport)
    rows, entries = assert_order_and_retention(section, resources, ACTIVE)
    suffix = " <br />" if transport == "mime" else ""
    assert text(rows["active-asserted-only"][0]) == "Asserted: 01/01/2021" + suffix
    low = entries["active-asserted-only"].find(OBSERVATION + "/c:effectiveTime/c:low", NS)
    assert low.get("nullFlavor") == "UNK"
    assert "value" not in low.attrib
    assert entries["active-asserted-only"].find("c:act/c:effectiveTime/c:low", NS).get("value") == "20210101"
    assert entries["active-old"].find(OBSERVATION + "/c:effectiveTime/c:low", NS).get("value") == "20100101"
    assert entries["active-tie-second"].find(OBSERVATION + "/c:effectiveTime/c:high", NS) is None
    for identifier in ["active-undated-first", "active-undated-last"]:
        low = entries[identifier].find(OBSERVATION + "/c:effectiveTime/c:low", NS)
        assert low.get("nullFlavor") == "UNK"
        assert "value" not in low.attrib


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["base64", "mime"])
@pytest.mark.parametrize("kind", ["AllergyIntolerance", "Observation"])
@pytest.mark.parametrize("coexisting", [False, True], ids=["alone", "with-positive-and-resolved"])
async def test_no_known_allergy_full_conversion(synthetic_data, transport, kind, coexisting):
    absence = next(r for r in synthetic_data["no_known_allergy"] if r["resourceType"] == kind)
    resources = [absence]
    expected = [absence["id"]]
    if coexisting:
        positive = next(r for r in synthetic_data["resources"] if r["id"] == "active-old")
        resolved = next(r for r in synthetic_data["resources"] if r["id"] == "resolved-period")
        resources = [resolved, absence, positive]
        expected = (
            [absence["id"], "active-old", "resolved-period"]
            if kind == "AllergyIntolerance"
            else ["active-old", absence["id"], "resolved-period"]
        )
    section = await convert(resources, synthetic_data["extras"], transport)
    rows, entries = assert_order_and_retention(section, resources, expected)
    assert text(rows[absence["id"]][1]) == "No known allergy"
    if kind == "AllergyIntolerance":
        observation = entries[absence["id"]].find(OBSERVATION, NS)
        assert observation.get("negationInd") == "true"
        assert observation.find("c:value", NS).get("code") == "419199007"
        assert observation.find("c:participant/c:participantRole/c:playingEntity/c:code", NS).get("nullFlavor") == "NA"
    else:
        assert text(rows[absence["id"]][2]) == "Observation status: final"
        assert entries[absence["id"]].find("c:observation/c:code", NS).get("code") == "716186003"
    if coexisting:
        for identifier in ["active-old", "resolved-period"]:
            assert entries[identifier].find(OBSERVATION, NS).get("negationInd") != "true"
        assert "Clinical status: Resolved" in text(rows["resolved-period"][2])


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["base64", "mime"])
async def test_empty_list_is_no_information_not_no_known_allergy(transport):
    section = await convert([], (), transport)
    rows = cells(section)
    assert len(rows) == 1 and len(rows[0]) == 1
    assert rows[0][0].get("colspan") == "6"
    assert text(rows[0][0]) == "No information received"
    observation = section.find("c:entry/" + OBSERVATION, NS)
    assert observation.get("negationInd") != "true"
    assert observation.find("c:value", NS).get("nullFlavor") == "NI"
