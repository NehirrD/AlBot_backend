# Defines framework-independent error classes such as NotFoundError and ForbiddenError
# that the HTTP layer maps to status codes.
# The mapping to HTTP status codes lives in main.py.


class UnauthorizedError(Exception):
    """Token missing or invalid -> 401"""


class ForbiddenError(Exception):
    """Token is valid, but the role is insufficient -> 403"""


class NotFoundError(Exception):
    """The requested resource does not exist -> 404"""


class ConflictError(Exception):
    """The request conflicts with the current state of the resource -> 409"""


class ValidationError(Exception):
    """The request is well-formed but its content is not accepted -> 422.

    Not the same class as pydantic.ValidationError.
    """
