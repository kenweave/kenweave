"""Output models. They give each tool its `outputSchema`. The service layer builds the data."""

import datetime as dt
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field

from .derived import ALL_RELATIONS

# A UUID string. The store checks the ID and turns it to lower case before it uses it.
Uuid = Annotated[str, AfterValidator(str.lower)]

Relation = Literal[*ALL_RELATIONS]
# A predicate in a call can have either name of a pair. The store keeps the first name.
Predicate = Literal[
    "parent", "child", "spouse", "partner", "sibling", "friend", "knows", "lives_at",
    "has_resident",
    "attends", "attended_by", "member_of", "has_member", "met_at", "met_here",
    "held_at", "hosts",
]  # fmt: skip
StoredPredicate = Literal[
    "parent",
    "spouse",
    "partner",
    "sibling",
    "friend",
    "knows",
    "lives_at",
    "attends",
    "member_of",
    "met_at",
    "held_at",
]
Qualifier = Literal["biological", "adoptive", "step", "foster"]
Gender = Literal["male", "female", "other"]
Include = Literal["relations", "household", "channels", "notes"]


class EntityRef(BaseModel):
    id: str
    type: Literal["person", "place", "project", "event", "note", "label"]
    name: str | None
    description: str | None = None
    # Present, and true, only for a person who died. The field group `birthday` covers it.
    deceased: bool | None = None


class Match(BaseModel):
    person: EntityRef
    # Both are absent when the call has no query.
    score: float | None = None
    matched_on: Literal["name", "nickname", "alias", "description"] | None = None
    # Present only with a 'birthdays_within' call (v0.22.0). `turns` is absent for a
    # birthday without a year.
    next_birthday: str | None = None
    days_until: int | None = None
    turns: int | None = None


class FindPersonOut(BaseModel):
    items: list[Match]
    count: int


class Alias(BaseModel):
    name: str
    language: str | None
    kind: Literal["nickname", "alias"]
    used_by: list[EntityRef]


class PersonFull(BaseModel):
    id: str
    name: str | None
    # The name parts follow the name: present for every key that sees the person.
    given_name: str | None = None
    middle_name: str | None = None
    family_name: str | None = None
    description: str | None
    # The next three are absent if the key cannot read the field group.
    gender: Gender | None = None
    birthday: str | None = None
    # `died` is YYYY-MM-DD, YYYY or unknown. Both are present only for a person who died.
    died: str | None = None
    deceased: bool | None = None
    properties: dict | None = None
    aliases: list[Alias]


class RelationEntry(BaseModel):
    # The ID of the stored link. The entity ID is the 'id' of 'other'.
    link_id: str
    predicate: StoredPredicate
    direction: Literal["outgoing", "incoming"]
    other: EntityRef
    qualifier: Qualifier | None
    role: str | None
    start_date: str | None
    end_date: str | None
    current: bool
    # The word of the relation, from the point of view of the person of the answer.
    label: str | None = None
    # The kind of place, for example 'kindergarten'. Only for a place.
    category: str | None = Field(
        default=None,
        description="The kind of place, for example 'kindergarten'. Only for a place.",
    )


class HouseholdEntry(BaseModel):
    link_id: str
    place: EntityRef
    address: dict | None
    start_date: str | None
    end_date: str | None
    current: bool


class ChannelEntry(BaseModel):
    kind: Literal["phone", "whatsapp", "telegram", "mail"]
    value: str
    preferred: bool


class NoteOut(BaseModel):
    """The one note shape (the follow-up plan): the field `due` is present only on a
    follow-up, a note with a due date."""

    id: str
    date: str
    due: str | None = None
    text: str
    source: EntityRef | None
    linked: list[EntityRef]


class SourceEntry(BaseModel):
    """The source of a value of the person (the GDPR plan, part 1).

    The url and the purpose are not in the answer of `get_person`: they hide with the
    source, and the export of an access request gives them.
    """

    field: str
    item: str | None = None
    kind: str
    obtained_on: str
    proposed: bool


class GetPersonOut(BaseModel):
    person: PersonFull
    relations: list[RelationEntry] | None = None
    households: list[HouseholdEntry] | None = None
    channels: list[ChannelEntry] | None = None
    notes: list[NoteOut] | None = None
    notes_count: int | None = None
    # The open follow-ups that link the person, the oldest due date first, at most 5
    # (the follow-up plan). The field needs the field group `notes`, as `notes_count`.
    follow_ups: list[NoteOut] | None = None
    # The sources of the values the key sees, as a separate list (the GDPR plan, part 1).
    sources: list[SourceEntry]


class RelatedEntry(BaseModel):
    person: EntityRef
    label: str


class RelatedOut(BaseModel):
    person: EntityRef
    relation: Relation
    date: str | None
    items: list[RelatedEntry]
    count: int


class PathStep(BaseModel):
    """One step: "from is the <label> of to"."""

    from_: EntityRef = Field(alias="from")
    relation: Literal[
        "spouse", "partner", "parent", "child", "sibling", "step_parent", "step_child",
        "friend", "knows",
    ]  # fmt: skip
    label: str
    to: EntityRef


class HouseholdHint(BaseModel):
    housemate: EntityRef
    household: EntityRef
    relation: Relation | None
    label: str | None
    text: str


class PlaceHint(BaseModel):
    place: EntityRef
    a_role: str | None
    b_role: str | None
    text: str


class HowRelatedOut(BaseModel):
    a: EntityRef
    b: EntityRef
    found: bool
    relation: Relation | None
    label: str | None
    date: str | None
    sentence: str
    path: list[PathStep]
    household_hint: HouseholdHint | None
    place_hint: PlaceHint | None


class RelationOut(BaseModel):
    id: str
    subject: EntityRef
    predicate: StoredPredicate
    object: EntityRef
    qualifier: Qualifier | None
    role: str | None
    start_date: str | None
    end_date: str | None


class AddRelationOut(BaseModel):
    created: bool
    relation: RelationOut


class AddNoteOut(BaseModel):
    note: NoteOut
    created_people: list[EntityRef]


class At(BaseModel):
    """People linked to a place, an event or a project."""

    entity_id: Uuid
    role: str | None = Field(
        default=None,
        description="The role, for example 'trainer'. A word in Dutch or Hebrew for a known "
        "role matches.",
    )


class NewPerson(BaseModel):
    name: str | None = None
    description: str | None = Field(
        default=None,
        description="Use it if the name is not known, for example 'the father from the daycare'.",
    )
    gender: Gender | None = None


class NoteHit(NoteOut):
    """A note from `search_notes`. `score` is present only with a `query`."""

    score: float | None = None


class SearchNotesOut(BaseModel):
    items: list[NoteHit]
    count: int


class Event(BaseModel):
    id: str
    name: str
    date: str | None
    end_date: str | None
    description: str | None
    # The next two are absent if the key cannot read the field group `relations`.
    place: EntityRef | None = None
    people: list[EntityRef] | None = None


class EventHit(BaseModel):
    event: Event
    score: float | None = None


class AddEventOut(BaseModel):
    created: bool
    event: Event


class FindEventOut(BaseModel):
    items: list[EventHit]
    count: int


class HouseholdEndIn(BaseModel):
    person_id: Uuid
    end_date: dt.date | None = Field(default=None, description="Default: today.")


class Address(BaseModel):
    street: str | None = None
    unit: str | None = Field(
        default=None,
        description="The address has an optional 'unit'. It is the flat or apartment number,"
        " for example '402'.",
    )
    postal_code: str | None = None
    city: str | None = None
    country: str | None = Field(
        default=None,
        description="A country name (English, Dutch or another language) or an ISO code such"
        " as NL. The store keeps the ISO 3166 alpha-2 code and refuses an unknown country.",
    )


class LocationIn(BaseModel):
    """The place where a person lives or works. Not a household address."""

    city: str | None = Field(default=None, description="The city, for example 'Haifa'.")
    country: str | None = Field(
        default=None, description="A country name or an ISO code such as IL."
    )


class Place(BaseModel):
    id: str
    name: str | None
    category: str | None
    # Absent if the key cannot read the field group `address`.
    address: dict | None = None


class PlaceMemberIn(BaseModel):
    person_id: Uuid
    role: str | None = Field(
        default=None,
        description="For example 'pupil' or 'trainer'. Send the word of the user, in any "
        "language. Do not translate it.",
    )
    start_date: dt.date | None = Field(default=None, description="YYYY-MM-DD.")
    end_date: dt.date | None = Field(
        default=None, description="YYYY-MM-DD. Give it for a past link."
    )


class PlaceMemberOut(BaseModel):
    link_id: str
    person: EntityRef
    role: str | None
    start_date: str | None
    end_date: str | None
    current: bool


class SetPlaceOut(BaseModel):
    created: bool
    place: Place
    members: list[PlaceMemberOut]
    added: list[EntityRef]
    ended: list[EntityRef]


class PlaceHit(BaseModel):
    place: Place
    # Present only with a query.
    score: float | None = None


class FindPlaceOut(BaseModel):
    items: list[PlaceHit]
    count: int


class PersonStay(BaseModel):
    link_id: str
    predicate: StoredPredicate
    role: str | None
    start_date: str | None
    end_date: str | None
    current: bool


class GetPlaceOut(BaseModel):
    place: Place
    members: list[PlaceMemberOut]
    # Present only with person_id: the links of that person to the place.
    person_stays: list[PersonStay] | None = None


class ConflictItem(BaseModel):
    field: Literal["name", "gender", "birthday", "description", "relations"]
    keep: str | None
    merge: str | None
    # For a conflict in a relation only:
    predicate: StoredPredicate | None = None
    other: EntityRef | None = None
    relation_field: Literal["qualifier", "role", "end_date", "source_id"] | None = None


class Moved(BaseModel):
    relations: int
    names: int
    channels: int
    notes: int
    labels: int


class MergeOut(BaseModel):
    status: Literal["merged", "conflict"]
    person: EntityRef | None = None
    moved: Moved | None = None
    conflicts: list[ConflictItem] | None = None


ResolveField = Literal["name", "gender", "birthday", "description", "relations"]
ResolveChoice = Literal["keep", "merge"]


ChannelKind = Literal["phone", "whatsapp", "telegram", "mail"]
NameKind = Literal["nickname", "alias"]
ClearField = Literal[
    "name", "given_name", "middle_name", "family_name", "description", "gender", "birthday",
    "died", "preferred_channel", "interests", "skills", "likes", "dislikes", "enrichment",
    "location",
]  # fmt: skip
# A birthday with a year, or `--MM-DD` (also `--MMDD`) if the year is not known.
Birthday = Annotated[str, Field(pattern=r"^(\d{4}-\d{2}-\d{2}|--\d{2}-?\d{2})$")]


class NameIn(BaseModel):
    name: str = Field(min_length=1)
    kind: NameKind | None = Field(
        default=None, description="Default: 'alias' if used_by is given, else 'nickname'."
    )
    language: str | None = Field(
        default=None,
        description="A language code such as 'he', 'nl' or 'en', or the name of the language.",
    )
    used_by: list[Uuid] | None = Field(
        default=None, description="The people who use this name. Only for an alias."
    )


class NameRemove(BaseModel):
    name: str = Field(min_length=1, description="Case does not matter.")
    kind: NameKind | None = Field(default=None, description="If given, remove only this kind.")
    language: str | None = Field(
        default=None,
        description="If given, remove only this language. A language code such as 'he',"
        " or the name of the language.",
    )


class ChannelIn(BaseModel):
    kind: ChannelKind
    value: str = Field(
        min_length=1,
        description="The phone number, mail address or user name. A phone number is a "
        "'+' then digits, for example +972 50 123 4567.",
    )
    preferred: bool = Field(
        default=False, description="Make this the preferred channel. Only one is preferred."
    )


class ChannelRemove(BaseModel):
    kind: ChannelKind
    value: str = Field(min_length=1)


class ProfileIn(BaseModel):
    """A profile link of a person: the site and the URL on that site."""

    site: str = Field(min_length=1, description="The site, for example 'linkedin'.")
    url: str = Field(
        min_length=1, description="The URL on that site, starting with http:// or https://."
    )


class Project(BaseModel):
    id: str
    name: str | None
    description: str | None
    status: str | None
    # Absent if the key cannot read the field group `properties`.
    links: list[ProfileIn] | None = None


class ProjectMemberIn(BaseModel):
    person_id: Uuid
    role: str | None = Field(
        default=None,
        description="For example 'founder' or 'advisor'. Send the word of the user, in any "
        "language. Do not translate it.",
    )
    start_date: dt.date | None = Field(default=None, description="YYYY-MM-DD.")
    end_date: dt.date | None = Field(
        default=None, description="YYYY-MM-DD. Give it for a past link."
    )


class ProjectMemberOut(BaseModel):
    link_id: str
    person: EntityRef
    role: str | None
    start_date: str | None
    end_date: str | None
    current: bool


class SetProjectOut(BaseModel):
    created: bool
    project: Project
    members: list[ProjectMemberOut]
    added: list[EntityRef]
    ended: list[EntityRef]


class ProjectHit(BaseModel):
    project: Project
    # Present only with a query.
    score: float | None = None


class FindProjectOut(BaseModel):
    items: list[ProjectHit]
    count: int


class GetProjectOut(BaseModel):
    project: Project
    members: list[ProjectMemberOut]
    # The open follow-ups that link the project, the oldest due date first, at most 5
    # (the follow-up plan). The field needs the field group `notes`.
    follow_ups: list[NoteOut] | None = None


class EnrichmentIn(BaseModel):
    """The last automatic search of a person: the status, the day and the sources."""

    status: Literal["found", "not_found", "ambiguous"] = Field(
        description="found: the search found a result. not_found: the search found nothing. "
        "ambiguous: the result is not clear."
    )
    checked_at: str = Field(
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="The day of the search, YYYY-MM-DD. At most one day after the day of "
        "the store, because the bot may run in another time zone.",
    )
    sources: list[Annotated[str, Field(pattern=r"^https?://", max_length=2000)]] | None = Field(
        default=None,
        description="The sources of the search, one http or https URL each. Omit if there is "
        "no source.",
    )


class PersonOut(BaseModel):
    id: str
    name: str | None
    # The name parts follow the name: present for every key that sees the person.
    given_name: str | None = None
    middle_name: str | None = None
    family_name: str | None = None
    description: str | None
    # The next four are absent if the key cannot read the field group.
    gender: Gender | None = None
    birthday: str | None = None
    died: str | None = None
    deceased: bool | None = None
    channels: list[ChannelEntry] | None = None
    properties: dict | None = None
    aliases: list[Alias]


class SourceIn(BaseModel):
    """The source of the values of a call (the GDPR plan, part 1)."""

    kind: str = Field(
        description="Where the value came from: 'from_person', 'web', 'other_person' or 'import'."
    )
    url: str | None = Field(
        default=None, description="The page the value came from. Required for 'web'."
    )
    purpose: str | None = Field(
        default=None, description="Why the user wanted the fact, in a short text."
    )


class SetPersonOut(BaseModel):
    created: bool
    person: PersonOut
    changed: list[
        Literal[
            "name", "given_name", "middle_name", "family_name", "description", "gender",
            "birthday", "died", "names", "channels", "profiles", "interests", "likes",
            "dislikes", "enrichment", "contacted_on",
        ]
    ]  # fmt: skip


class RecordNoticeOut(BaseModel):
    """The answer of `record_notice` (the GDPR plan, part 3).

    `closed` is the number of the open notices the call closed: the sources of the kind
    web or other_person that the key sees, that had no notice yet.
    """

    person: EntityRef
    closed: int


class DueItem(BaseModel):
    """One item of the due list (the GDPR plan, part 5; the follow-up plan): the name
    of the person or project, the kind, the date and the label. The item holds no ID:
    the bot shows the name and finds the person by the name. An item of a follow-up
    holds the `note`, with the ID for `closes`."""

    name: str
    kind: str
    date: str
    label: str | None = None
    note: NoteOut | None = None


class DueOut(BaseModel):
    """The answer of `review_due`: the items that are due, the oldest date first.
    `count` holds the number of the items the key sees. A hidden person gives no item
    and no count."""

    items: list[DueItem]
    count: int


ReviewAction = Literal["keep", "confirm"]


class ReviewActionOut(BaseModel):
    """The answer of `review_action` (the key-kind plan, part 4). 'keep' holds the
    person and the day of the review, and 'confirm' holds the source and its new
    status, as the buttons of the review page give them."""

    action: Literal["keep", "confirm"]
    person: EntityRef | None = None
    reviewed_on: str | None = None
    source: str | None = None
    status: str | None = None


SuggestionType = Literal[
    "category", "missing_tool", "data_correction", "unclear_description", "erasure_request"
]  # fmt: skip


class SuggestionOut(BaseModel):
    id: str
    type: str
    text: str
    status: Literal["open", "accepted", "declined", "closed"]
    linked: list[EntityRef]


class SuggestOut(BaseModel):
    created: bool
    suggestion: SuggestionOut


class VocabSchemeOut(BaseModel):
    code: str
    label: str | None = None
    definition: str | None = None
    term_count: int | None = None


class VocabTermOut(BaseModel):
    code: str
    label: str | None = None
    definition: str | None = None
    labels: dict[str, str] = {}
    alternatives: dict[str, list[str]] = {}
    broader: str | None = None


class VocabularyListOut(BaseModel):
    """The answer of `vocabulary_list`: the schemes, or one scheme with its terms."""

    schemes: list[VocabSchemeOut] | None = None
    scheme: VocabSchemeOut | None = None
    terms: list[VocabTermOut] | None = None
