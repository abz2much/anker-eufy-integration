"""A doorbell press that names the visitor.

A HomeBase 3 names a recognised visitor on a separate identity push (3111) when it
recognises the face before the press. When it recognises the face only by the press,
the name travels on the press (3103) itself, over the local session within half a
second of the press and again on its cloud copy (live wire capture of an E340, 1 Dec
2026). The doorbell's ring ignores the name, so without this the visit is never
identified.

:func:`identification` turns a named press into the identified-person detection it
stands for, keyed like the visit's detection (both share the payload's ``unique_id``),
so the router's per-occurrence record fires it once per visit: not again when a 3111
already named the visitor, and not again for the press's cloud copy.
"""

from __future__ import annotations

from dataclasses import replace

from anker_eufy_security import DetectionType, SecurityEvent


def identification(event: SecurityEvent) -> SecurityEvent | None:
    """The identified-person detection a named doorbell press stands for, else None.

    Same device, time, ``unique_id`` and name as the press; never an enrichment, as it
    is the first identification of the visit when the router delivers it.
    """
    if event.detection is not DetectionType.DOORBELL_PRESS or not event.person_name:
        return None
    return replace(event, event_type=int(DetectionType.IDENTITY_PERSON), enriches=False)
