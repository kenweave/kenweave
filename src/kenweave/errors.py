"""Errors that the service layer raises. The MCP layer turns them into tool errors."""


class StoreError(Exception):
    """A failure with a stable code that a client can read."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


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
