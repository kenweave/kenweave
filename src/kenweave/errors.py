"""Errors that the service layer raises. The MCP layer turns them into tool errors."""


class StoreError(Exception):
    """A failure with a stable code that a client can read."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# The middle of each `not_found` text for a label name the key does not hold. The text
# already says what to do, so the call layer adds no ID hint to it. The text is the same
# for an unknown label and for a hidden label, so this check cannot leak.
NOT_A_LABEL_OF_THE_KEY = "is not a label of this key."


def not_found(message: str | None = None) -> StoreError:
    # The same answer for an unknown ID and for an ID outside the scope.
    # A different answer would tell the caller that the hidden entity exists.
    # A lookup that fails on the value the caller sent may give a message that names
    # only that value, for example a label name that is not a label of the key.
    if message is None:
        return StoreError("not_found", "No entity with this ID is visible to this key.")
    return StoreError("not_found", message)


def invalid(message: str) -> StoreError:
    return StoreError("invalid_input", message)
