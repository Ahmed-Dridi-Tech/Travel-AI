"""Domain errors of the services. The API layer maps them to HTTP statuses; the services never import FastAPI."""


class NotFoundError(LookupError):
    """The object does not exist, or belongs to another organization (the two are deliberately indistinguishable)."""


class InvalidInputError(ValueError):
    """The caller sent something the service refuses (an unsupported or empty file, a bad configuration)."""


class ConflictError(RuntimeError):
    """The action does not fit the object's current state (publishing a version that is already published)."""
