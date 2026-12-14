"""Domain date selection and shared newest-first ordering, never clinical dating."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fhirclient.models.fhirdate import FHIRDate

_CALENDAR_TIMEZONE = ZoneInfo("Europe/London")


def newest_first_date_key(value: FHIRDate | None) -> tuple[bool, datetime]:
    """Use with reverse=True: dated first, descending time, stable ties/unknowns.

    Preserve the existing investigation convention: partial dates use the start
    of their supplied precision in UK local time solely for comparison. Source
    and CDA precision remain unchanged; offset-bearing instants compare in UTC.
    """
    source = value.as_json() if value is not None else None
    if not source:
        return False, datetime.min.replace(tzinfo=timezone.utc)
    if "T" in source:
        instant = datetime.fromisoformat(source)
    else:
        parts = [int(part) for part in source.split("-")]
        instant = datetime(*parts, *([1] * (3 - len(parts))))
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=_CALENDAR_TIMEZONE)
    return True, instant.astimezone(timezone.utc)


def problem_sort_key(entry) -> tuple[int, tuple[bool, datetime]]:
    """Use with reverse=True: status group first, then existing clinical date.

    Observation fallbacks have no Condition status and remain in the other group.
    """
    status = (entry.clinicalStatus or "").casefold() if entry.resource_type == "Condition" else ""
    priority = {"active": 2, "inactive": 1}.get(status, 0)
    return priority, newest_first_date_key(clinical_item_date(entry))


def allergy_sort_key(entry) -> tuple[int, tuple[bool, datetime]]:
    """Use with reverse=True: active, uncertain, then inactive/resolved.

    Unknown statuses and Observation fallbacks are not assumed historical.
    Within each group retain allergy date selection and stable ties/unknowns.
    """
    status = (entry.clinicalStatus or "").casefold() if entry.resource_type == "AllergyIntolerance" else ""
    priority = {"active": 2, "inactive": 0, "resolved": 0}.get(status, 1)
    return priority, newest_first_date_key(clinical_item_date(entry))


def clinical_item_date(entry) -> FHIRDate | None:
    """Select each non-investigation item's existing clinical/display date.

    Assertion is an allergy sort fallback only, never a substitute onset in CDA.
    Observation fallback rows use their own displayed effective date, not a date
    borrowed from the clinical domain in which that Observation was listed.
    """
    kind = entry.resource_type
    if kind == "AllergyIntolerance":
        return entry.onsetDateTime or (entry.onsetPeriod.start if entry.onsetPeriod else None) or entry.assertedDate
    if kind == "MedicationStatement":
        return entry.effectivePeriod.start if entry.effectivePeriod else None
    if kind == "Condition":
        return entry.assertedDate
    if kind == "Immunization":
        return entry.date
    if kind == "Observation":
        return (
            entry.effectiveDateTime
            or (entry.effectivePeriod.start if entry.effectivePeriod else None)
            or getattr(entry, "effectiveInstant", None)
        )
    return None
