"""Gender words for relations. The store uses a gendered word only for male and female."""

# relation: (male, female, neutral)
WORDS = {
    "parent": ("father", "mother", "parent"),
    "child": ("son", "daughter", "child"),
    "spouse": ("husband", "wife", "spouse"),
    "partner": ("partner", "partner", "partner"),
    "sibling": ("brother", "sister", "sibling"),
    "friend": ("friend", "friend", "friend"),
    "knows": ("acquaintance", "acquaintance", "acquaintance"),
    "grandparent": ("grandfather", "grandmother", "grandparent"),
    "grandchild": ("grandson", "granddaughter", "grandchild"),
    "parents_sibling": ("uncle", "aunt", "parent's sibling"),
    "siblings_child": ("nephew", "niece", "sibling's child"),
    "cousin": ("cousin", "cousin", "cousin"),
    "half_sibling": ("half-brother", "half-sister", "half-sibling"),
    "step_parent": ("stepfather", "stepmother", "step-parent"),
    "step_sibling": ("stepbrother", "stepsister", "step-sibling"),
    "parent_in_law": ("father-in-law", "mother-in-law", "parent-in-law"),
    "grandparent_in_law": ("grandfather-in-law", "grandmother-in-law", "grandparent-in-law"),
    "child_in_law": ("son-in-law", "daughter-in-law", "child-in-law"),
    "grandchild_in_law": ("grandson-in-law", "granddaughter-in-law", "grandchild-in-law"),
    "sibling_in_law": ("brother-in-law", "sister-in-law", "sibling-in-law"),
    "step_child": ("stepson", "stepdaughter", "stepchild"),
    "step_grandparent": ("step-grandfather", "step-grandmother", "step-grandparent"),
    "step_grandchild": ("step-grandson", "step-granddaughter", "step-grandchild"),
}


def label(relation: str, gender: str | None) -> str:
    male, female, neutral = WORDS[relation]
    if gender == "male":
        return male
    if gender == "female":
        return female
    return neutral
