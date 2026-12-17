"""Controlled v1 vocabularies from specification sections 7 and 8."""

from enum import StrEnum


class ObjectClass(StrEnum):
    PERSON = "person"
    CAR = "car"
    MOTORCYCLE = "motorcycle"
    BICYCLE = "bicycle"
    BACKPACK = "backpack"
    HANDBAG = "handbag"
    SUITCASE = "suitcase"


class Colour(StrEnum):
    BLACK = "black"
    WHITE = "white"
    GREY = "grey"
    RED = "red"
    GREEN = "green"
    BLUE = "blue"
    YELLOW = "yellow"
    ORANGE = "orange"
    BROWN = "brown"
    PINK = "pink"
    PURPLE = "purple"


class EventType(StrEnum):
    ENTRY = "ENTRY"
    EXIT = "EXIT"
    ZONE_ENTER = "ZONE_ENTER"
    ZONE_EXIT = "ZONE_EXIT"
    STOP = "STOP"
    DWELL = "DWELL"
    LOITERING = "LOITERING"


class EmbeddingType(StrEnum):
    VISUAL = "visual"
    CAPTION = "caption"
    SUMMARY = "summary"


class SummaryLevel(StrEnum):
    TEN_MINUTES = "TEN_MINUTES"
    HOUR = "HOUR"
    DAY = "DAY"
