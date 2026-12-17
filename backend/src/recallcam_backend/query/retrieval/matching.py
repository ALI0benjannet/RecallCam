"""Attribute matching semantics shared by every event-store adapter.

The PostgreSQL adapter must reproduce these rules in SQL so fixture and live
results agree. Unknown colours never match a requested colour: P08 leaves
uncertain colours unset, and a guess would create false evidence.
"""

from recallcam_shared.contracts.perception import Track
from recallcam_shared.contracts.query import SubjectFilter


def subject_matches(subject: SubjectFilter, track: Track) -> bool:
    if subject.object_class != track.object_class:
        return False
    attributes = track.attributes
    for name in ("upper_colour", "lower_colour", "colour"):
        wanted = getattr(subject, name)
        if wanted is not None and getattr(attributes, name) != wanted:
            return False
    for wanted in subject.carried:
        if not any(
            item.object_class == wanted.object_class
            and (wanted.colour is None or item.colour == wanted.colour)
            for item in attributes.carried
        ):
            return False
    return True
