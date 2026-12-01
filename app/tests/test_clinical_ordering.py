"""Clinical ordering contracts through real full-bundle conversion and delivery XML."""

import copy
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest
from defusedxml import ElementTree as ET
from fhirclient.models.bundle import Bundle
from fhirclient.models.fhirdate import FHIRDate

from app.ccda.clinical_dates import clinical_item_date, newest_first_date_key
from app.ccda.entries.result_presentation import report_sort_key
from app.ccda.fhir2ccda import convert_bundle
from app.tests.test_ccda_names import create_bundle_dict
from app.tests.test_investigation_grouping import report_and_index
from app.tests.test_investigation_presentation_xml import NS, serialized_xml


def concept(name):
    # An unsupported translation first makes accidental in-place coding sorting visible.
    return {
        "coding": [
            {"system": "urn:test:local", "code": f"local-{name}", "display": name},
            {"system": "http://snomed.info/sct", "code": name, "display": name},
        ]
    }


def resource(kind, name, **fields):
    common = {"resourceType": kind, "id": name}
    if kind == "AllergyIntolerance":
        common.update(
            patient={"reference": "Patient/1"},
            code=concept(name),
            clinicalStatus="active",
            verificationStatus="confirmed",
        )
    elif kind == "Condition":
        common.update(subject={"reference": "Patient/1"}, code=concept(name), clinicalStatus="active")
    elif kind == "Immunization":
        common.update(
            patient={"reference": "Patient/1"},
            vaccineCode=concept(name),
            status="completed",
            notGiven=False,
            primarySource=True,
        )
    elif kind == "Observation":
        common.update(subject={"reference": "Patient/1"}, code=concept(name), status="final")
    return {**common, **fields}


def bundle_for(title, resources, extras=()):
    data = create_bundle_dict([{"family": "Ordering", "given": ["Test"]}])
    # Bundle order intentionally differs from List order: the List owns stable ties.
    data["entry"].extend({"resource": r} for r in reversed([*resources, *extras]))
    data["entry"].append(
        {
            "resource": {
                "resourceType": "List",
                "id": "clinical-list",
                "status": "current",
                "mode": "snapshot",
                "title": title,
                "entry": [{"item": {"reference": f"{r['resourceType']}/{r['id']}"}} for r in resources],
            }
        }
    )
    return Bundle(data)


async def delivered(bundle, transport):
    original = copy.deepcopy(bundle.as_json())
    # Retain actual containers and members, not just JSON equality.
    containers = [(bundle, "entry", bundle.entry, tuple(bundle.entry))]
    resources = [e.resource for e in bundle.entry]
    for item in resources:
        if item.resource_type == "List":
            containers.append((item, "entry", item.entry, tuple(item.entry)))
        for field in ("code", "vaccineCode"):
            code = getattr(item, field, None)
            if code and code.coding:
                containers.append((code, "coding", code.coding, tuple(code.coding)))
    index = {f"{r.resource_type}/{r.id}": r for r in resources}
    root = ET.fromstring(serialized_xml(await convert_bundle(bundle, index), transport))
    assert bundle.as_json() == original
    for owner, field, container, members in containers:
        assert getattr(owner, field) is container
        assert len(container) == len(members)
        assert all(a is b for a, b in zip(container, members, strict=True))
    assert all(e.resource is r for e, r in zip(bundle.entry, resources, strict=True))
    return {s.findtext("c:title", namespaces=NS): s for s in root.findall(".//c:section", NS)}


def cells(section):
    return [row.findall("c:td", NS) for row in section.findall("c:text/c:table/c:tbody/c:tr", NS)]


def text(node):
    return "".join(node.itertext()).strip()


def assert_order(section, expected, column, structured_path, attribute):
    rows = cells(section)
    assert [text(row[column]) for row in rows] == expected
    entries = section.findall("c:entry", NS)
    assert len(entries) == len(expected)
    assert [entry.find(structured_path, NS).get(attribute) for entry in entries] == expected
    assert "CLINICAL WARNING" not in text(section)
    return dict(zip(expected, rows, strict=True)), dict(zip(expected, entries, strict=True))


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["base64", "mime"])
async def test_allergy_onset_assertion_fallback_stable_order_and_unknown_onset(transport):
    specs = [
        ("a-unknown-first", {}),
        ("a-oldest", {"onsetDateTime": "2020-01-01", "assertedDate": "2030-01-01"}),
        ("a-tie-first", {"onsetDateTime": "2024-01-01"}),
        ("a-text", {"onsetString": "Since 2035"}),
        ("a-asserted", {"assertedDate": "2023-01-01"}),
        ("a-newest", {"onsetDateTime": "2026-01-01", "assertedDate": "2010-01-01"}),
        ("a-period", {"onsetPeriod": {"start": "2024-01-01", "end": "2029-01-01"}}),
        ("a-age", {"onsetAge": {"value": 5, "unit": "years"}}),
        ("a-end-only", {"onsetPeriod": {"end": "2040-01-01"}}),
        ("a-unknown-last", {"lastOccurrence": "2041-01-01"}),
    ]
    bundle = bundle_for("Allergies and adverse reactions", [resource("AllergyIntolerance", n, **f) for n, f in specs])
    section = (await delivered(bundle, transport))["Allergies, adverse reactions, alerts"]
    expected = [
        "a-newest",
        "a-tie-first",
        "a-period",
        "a-asserted",
        "a-oldest",
        "a-unknown-first",
        "a-text",
        "a-age",
        "a-end-only",
        "a-unknown-last",
    ]
    rows, entries = assert_order(section, expected, 1, "c:act/c:id", "root")
    assert section.findtext("c:text/c:table/c:thead/c:tr/c:th", namespaces=NS) == "Dates"
    # MIME currently retains escaped break text; base64 expands it to XML elements.
    suffix = " <br />" if transport == "mime" else ""
    assert [text(n) for n in rows["a-newest"][0].findall("c:content", NS)] == [
        "Onset: 01/01/2026" + suffix,
        "Asserted: 01/01/2010" + suffix,
    ]
    assert [text(n) for n in rows["a-period"][0].findall("c:content", NS)] == [
        "Onset from: 01/01/2024" + suffix,
        "Onset to: 01/01/2029" + suffix,
    ]
    assert text(rows["a-asserted"][0]) == "Asserted: 01/01/2023" + suffix
    assert text(rows["a-text"][0]) == "Onset: Since 2035" + suffix
    assert text(rows["a-age"][0]) == "Onset age: 5 years" + suffix
    onset_path = "c:act/c:entryRelationship/c:observation/c:effectiveTime/c:low"
    for name in expected[5:] + ["a-asserted"]:
        low = entries[name].find(onset_path, NS)
        assert low.get("nullFlavor") == "UNK"
        assert "value" not in low.attrib
    assert entries["a-period"].find(onset_path, NS).get("value") == "20240101"
    assert entries["a-asserted"].find("c:act/c:effectiveTime/c:low", NS).get("value") == "20230101"


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["base64", "mime"])
@pytest.mark.parametrize(
    "kind,title,output,column,path,attribute",
    [
        ("Condition", "Problems", "Problems List", 2, "c:act/c:entryRelationship/c:observation/c:value", "displayName"),
        ("Immunization", "Immunisations", "Immunisations", 1, "c:id", "root"),
    ],
)
async def test_problem_asserted_and_immunization_date_order(transport, kind, title, output, column, path, attribute):
    specs = [
        ("unknown-first", None),
        ("oldest", "2020-01-01"),
        ("tie-first", "2024-01-01"),
        ("newest", "2026-01-01"),
        ("tie-second", "2024-01-01"),
        ("unknown-last", None),
    ]
    items = []
    for name, date in specs:
        fields = {("assertedDate" if kind == "Condition" else "date"): date} if date else {}
        if kind == "Condition":
            fields["onsetDateTime"] = "2010-01-01" if name == "newest" else "2040-01-01"
        items.append(resource(kind, name, **fields))
    section = (await delivered(bundle_for(title, items), transport))[output]
    expected = ["newest", "tie-first", "tie-second", "oldest", "unknown-first", "unknown-last"]
    rows, _ = assert_order(section, expected, column, path, attribute)
    assert [text(rows[n][0]) for n in expected] == ["01/01/2026", "01/01/2024", "01/01/2024", "01/01/2020", "", ""]


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["base64", "mime"])
@pytest.mark.parametrize("edge_cases", [False, True], ids=["requested-fixture", "stable-ties-and-other-statuses"])
async def test_problems_group_status_before_date_with_unchanged_statuses(transport, edge_cases):
    specs = [
        ("inactive-new", "inactive", "2026-07-30"),
        ("active-new", "active", "2025-06-09"),
        ("inactive-old", "inactive", "2025-02-18"),
        ("active-old", "active", "2024-10-08"),
        ("active-blank", "active", None),
        ("inactive-blank", "inactive", None),
    ]
    expected = ["active-new", "active-old", "active-blank", "inactive-new", "inactive-old", "inactive-blank"]
    dates = ["09/06/2025", "08/10/2024", "", "30/07/2026", "18/02/2025", ""]
    if edge_cases:
        specs.extend(
            [
                ("resolved-new", "resolved", "2030-01-01"),
                ("active-tie", "ACTIVE", "2025-06-09"),
                ("inactive-tie", "Inactive", "2026-07-30"),
                ("active-blank-last", "active", None),
                ("inactive-blank-last", "inactive", None),
                ("remission-tie", "remission", "2030-01-01"),
                ("recurrence-old", "recurrence", "2020-01-01"),
                ("unknown-blank", "unknown", None),
                ("missing-blank", None, None),
            ]
        )
        expected = [
            "active-new",
            "active-tie",
            "active-old",
            "active-blank",
            "active-blank-last",
            "inactive-new",
            "inactive-tie",
            "inactive-old",
            "inactive-blank",
            "inactive-blank-last",
            "resolved-new",
            "remission-tie",
            "recurrence-old",
            "unknown-blank",
            "missing-blank",
        ]
        dates = [
            "09/06/2025",
            "09/06/2025",
            "08/10/2024",
            "",
            "",
            "30/07/2026",
            "30/07/2026",
            "18/02/2025",
            "",
            "",
            "01/01/2030",
            "01/01/2030",
            "01/01/2020",
            "",
            "",
        ]
    items = [resource("Condition", name, clinicalStatus=status, assertedDate=date) for name, status, date in specs]
    sections = await delivered(bundle_for("Problems", items), transport)
    assert not {"Active Problems", "Inactive Problems"} & sections.keys()
    section = sections["Problems List"]
    assert len(section.findall("c:text/c:table", NS)) == 1
    rows, entries = assert_order(section, expected, 2, "c:act/c:entryRelationship/c:observation/c:value", "displayName")
    assert [text(rows[name][0]) for name in expected] == dates
    for name, status, _ in specs:
        assert text(rows[name][1]) == (status or "")
        # The existing serializer represents a missing status as an empty attribute.
        assert entries[name].find("c:act/c:statusCode", NS).get("code") == (status or "")


def medications():
    statements, extras = [], []
    for prefix, status in [("active", "active"), ("past", "completed")]:
        for suffix, start in [
            ("unknown-first", None),
            ("oldest", "2020-01-01"),
            ("old", "2024-01-01"),
            ("newest", "2026-01-01"),
            ("tie", "2024-01-01"),
            ("unknown-last", None),
        ]:
            name = f"{prefix}-{suffix}"
            period = {"start": start} if start else {}
            if suffix == "unknown-last":
                period["end"] = "2025-01-01"
            statement = {
                "resourceType": "MedicationStatement",
                "id": name,
                "status": status,
                "taken": "unk",
                "subject": {"reference": "Patient/1"},
                "identifier": [{"system": "urn:test:med", "value": name}],
                "medicationReference": {"reference": f"Medication/{name}"},
                "basedOn": [{"reference": f"MedicationRequest/{name}"}],
                "dosage": [{"text": "Take one daily"}],
                "dateAsserted": "2040-01-01",
                "extension": [
                    {
                        "url": "https://fhir.nhs.uk/STU3/StructureDefinition/Extension-CareConnect-GPC-MedicationStatementLastIssueDate-1",
                        "valueDateTime": "2043-01-01",
                    }
                ],
            }
            if period:
                statement["effectivePeriod"] = period
            else:
                statement["effectiveDateTime"] = "2041-01-01"
            statements.append(statement)
            extras.extend(
                [
                    {"resourceType": "Medication", "id": name, "code": concept(name)},
                    {
                        "resourceType": "MedicationRequest",
                        "id": name,
                        "status": status,
                        "intent": "order",
                        "subject": {"reference": "Patient/1"},
                        "medicationReference": {"reference": f"Medication/{name}"},
                        "authoredOn": "2042-01-01",
                    },
                ]
            )
    # A future end retains the existing completed-but-active classification.
    future = copy.deepcopy(statements[-1])
    future.update(
        id="future-completed",
        effectivePeriod={"start": "2025-01-01", "end": "9999-01-01"},
        identifier=[{"system": "urn:test:med", "value": "future-completed"}],
    )
    future["medicationReference"] = {"reference": "Medication/future-completed"}
    extras.append({"resourceType": "Medication", "id": "future-completed", "code": concept("future-completed")})
    statements.insert(0, future)
    return statements, extras


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["base64", "mime"])
async def test_medication_split_order_aligns_names_codes_and_dates_without_fallback(transport):
    statements, extras = medications()
    with patch("app.ccda.entries.medication.dmd_lookup", new_callable=AsyncMock, return_value=None):
        sections = await delivered(bundle_for("Medications and medical devices", statements, extras), transport)
    for prefix, title in [("active", "Active Medications"), ("past", "Past Medications")]:
        expected = [
            f"{prefix}-{suffix}" for suffix in ["newest", "old", "tie", "oldest", "unknown-first", "unknown-last"]
        ]
        if prefix == "active":
            expected.insert(1, "future-completed")
        section = sections[title]
        rows, entries = assert_order(section, expected, 4, "c:substanceAdministration/c:id", "extension")
        for name in expected:
            code = entries[name].find(
                "c:substanceAdministration/c:consumable/c:manufacturedProduct/c:manufacturedMaterial/c:code", NS
            )
            assert code.get("code") == name
            assert code.get("displayName") == name
        for suffix in ["unknown-first", "unknown-last"]:
            name = f"{prefix}-{suffix}"
            assert text(rows[name][0]) == ""
            assert not entries[name].findall("c:substanceAdministration/c:effectiveTime/c:low[@value]", NS)
        assert [text(rows[f"{prefix}-{suffix}"][0]) for suffix in ["newest", "old", "tie", "oldest"]] == [
            "01/01/2026",
            "01/01/2024",
            "01/01/2024",
            "01/01/2020",
        ]
        if prefix == "active":
            assert text(rows["future-completed"][2]) == "completed"
            assert rows["future-completed"][1].find("c:content", NS).get("styleCode") == "Bold"
            assert "1 medications marked as complete" in text(section)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["base64", "mime"])
@pytest.mark.parametrize(
    "title,output,column",
    [
        ("Allergies and adverse reactions", "Allergies, adverse reactions, alerts", 1),
        ("Problems", "Problems List", 2),
        ("Immunisations", "Immunisations", 1),
    ],
)
async def test_observation_fallback_uses_own_displayed_effective_date(transport, title, output, column):
    specs = [
        ("obs-unknown", {"issued": "2040-01-01T00:00:00Z"}),
        ("obs-old", {"effectiveDateTime": "2020-01-01"}),
        ("obs-period", {"effectivePeriod": {"start": "2024-01-01", "end": "2040-01-01"}}),
        ("obs-newest", {"effectiveDateTime": "2026-01-01"}),
        ("obs-instant", {}),
        ("obs-end-only", {"effectivePeriod": {"end": "2041-01-01"}}),
    ]
    bundle = bundle_for(title, [resource("Observation", n, **f) for n, f in specs])
    # STU3 omits this property, but the shared selector and real converter support it.
    instant = next(e.resource for e in bundle.entry if e.resource.id == "obs-instant")
    instant.effectiveInstant = FHIRDate("2025-01-01T00:00:00Z")
    section = (await delivered(bundle, transport))[output]
    assert instant.effectiveInstant.as_json() == "2025-01-01T00:00:00Z"
    expected = ["obs-newest", "obs-instant", "obs-period", "obs-old", "obs-unknown", "obs-end-only"]
    rows, entries = assert_order(section, expected, column, "c:observation/c:id", "root")
    assert entries["obs-instant"].find("c:observation/c:effectiveTime", NS).get("value") == "20250101000000+0000"
    dates = ["01/01/2026", "01/01/2025", "01/01/2024", "01/01/2020", "N/A", "N/A"]
    if title.startswith("Allergies"):
        dates = [f"Effective: {d}" if d != "N/A" else "" for d in dates]
    assert [text(rows[n][0]) for n in expected] == dates


@pytest.mark.parametrize(
    "source,expected",
    [
        ("2024", "2024-01-01T00:00:00+00:00"),
        ("2024-02", "2024-02-01T00:00:00+00:00"),
        ("2024-07", "2024-06-30T23:00:00+00:00"),
        ("2024-07-01", "2024-06-30T23:00:00+00:00"),
        ("2024-07-01T12:00:00+01:00", "2024-07-01T11:00:00+00:00"),
        ("2024-07-01T11:00:00Z", "2024-07-01T11:00:00+00:00"),
    ],
)
def test_shared_comparator_partial_dates_utc_and_report_delegation(source, expected):
    date = FHIRDate(source)
    key = newest_first_date_key(date)
    assert key == (True, datetime.fromisoformat(expected))
    assert date.as_json() == source
    report, index = report_and_index([], [])
    report.issued = date
    assert report_sort_key(report, index) == key


def test_shared_comparator_stable_equal_offsets_and_unknown_flags():
    items = [
        ("unknown-first", None),
        ("tie-first", FHIRDate("2024-07-01T12:00:00+01:00")),
        ("unknown-last", FHIRDate()),
        ("tie-second", FHIRDate("2024-07-01T11:00:00Z")),
    ]
    assert [name for name, _ in sorted(items, key=lambda item: newest_first_date_key(item[1]), reverse=True)] == [
        "tie-first",
        "tie-second",
        "unknown-first",
        "unknown-last",
    ]
    assert (
        newest_first_date_key(None)
        == newest_first_date_key(FHIRDate())
        == (False, datetime.min.replace(tzinfo=timezone.utc))
    )


@pytest.mark.asyncio
async def test_mixed_problem_and_observation_dates_keep_entries_and_rows_aligned():
    items = [
        resource("Condition", "native-old", assertedDate="2020-01-01", onsetDateTime="2040-01-01"),
        resource("Observation", "fallback-newest", effectivePeriod={"start": "2026-01-01"}),
        resource("Condition", "native-middle", assertedDate="2024-01-01", onsetDateTime="2010-01-01"),
        resource("Observation", "fallback-oldest", effectiveDateTime="2019-01-01", issued="2041-01-01T00:00:00Z"),
    ]
    section = (await delivered(bundle_for("Problems", items), "base64"))["Problems List"]
    expected = ["native-middle", "native-old", "fallback-newest", "fallback-oldest"]
    rows = cells(section)
    assert [text(row[2]) for row in rows] == expected
    assert [text(row[0]) for row in rows] == ["01/01/2024", "01/01/2020", "01/01/2026", "01/01/2019"]
    entries = section.findall("c:entry", NS)
    assert len(entries) == len(expected)
    for entry, name, timestamp in zip(entries, expected, ["20240101", "20200101", "20260101", "20190101"], strict=True):
        if name.startswith("native"):
            observation = entry.find("c:act/c:entryRelationship/c:observation", NS)
            assert observation.find("c:value", NS).get("displayName") == name
            time = observation.find("c:effectiveTime/c:low", NS)
        else:
            observation = entry.find("c:observation", NS)
            assert observation.find("c:id", NS).get("root") == name
            time = observation.find("c:effectiveTime/c:low" if name == "fallback-newest" else "c:effectiveTime", NS)
        assert time.get("value") == timestamp


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["MedicationStatement", "Condition", "Immunization"])
async def test_serialized_clinical_dates_preserve_source_precision(kind):
    # All four precisions in one deliberately unordered section, not a Cartesian product.
    specs = [
        ("year", "2024", "2024", "2024"),
        ("time", "2024-07-02T00:30:45+01:00", "20240702003045+0100", "02/07/2024"),
        ("month", "2024-07", "202407", "2024-07"),
        ("day", "2024-07-01", "20240701", "01/07/2024"),
    ]
    extras = []
    if kind == "MedicationStatement":
        statements, extras = medications()
        items = [s for s in statements if s["status"] == "active"][:4]
        for item, (_, source, _, _) in zip(items, specs, strict=True):
            item.pop("effectiveDateTime", None)
            item["effectivePeriod"] = {"start": source}
        title, output, column = "Medications and medical devices", "Active Medications", 4
        identity_path, attribute = "c:substanceAdministration/c:id", "extension"
        time_path = "c:substanceAdministration/c:effectiveTime/c:low"
    else:
        field = "assertedDate" if kind == "Condition" else "date"
        items = [resource(kind, name, **{field: source}) for name, source, _, _ in specs]
        if kind == "Condition":
            title, output, column = "Problems", "Problems List", 2
            identity_path, attribute = "c:act/c:entryRelationship/c:observation/c:value", "displayName"
            time_path = "c:act/c:entryRelationship/c:observation/c:effectiveTime/c:low"
        else:
            title, output, column = "Immunisations", "Immunisations", 1
            identity_path, attribute = "c:id", "root"
            time_path = "c:effectiveTime"
    with patch("app.ccda.entries.medication.dmd_lookup", new_callable=AsyncMock, return_value=None):
        section = (await delivered(bundle_for(title, items, extras), "base64"))[output]
    # July's month and day compare equally at UK midnight, retaining List order.
    order = [1, 2, 3, 0]
    expected = [items[i]["id"] for i in order]
    rows, entries = assert_order(section, expected, column, identity_path, attribute)
    for i in order:
        name = items[i]["id"]
        assert text(rows[name][0]) == specs[i][3]
        assert entries[name].find(time_path, NS).get("value") == specs[i][2]
        if kind == "Condition":
            assert entries[name].find("c:act/c:effectiveTime/c:low", NS).get("value") == specs[i][2]


def test_observation_effective_instant_selection_without_invented_dates():
    # STU3's Observation model lacks effectiveInstant; the converter explicitly supports it.
    bundle = bundle_for("Problems", [resource("Observation", "instant")])
    obs = next(e.resource for e in bundle.entry if e.resource.resource_type == "Observation")
    obs.effectiveInstant = FHIRDate("2025-01-01T00:00:00Z")
    assert clinical_item_date(obs) is obs.effectiveInstant
