class SimurgError(Exception):
    """Base exception for all Simurg domain errors."""


class DuplicateError(SimurgError):
    """Raised when an opportunity is detected as a duplicate."""


class ProcessingError(SimurgError):
    """Raised when the AI processing pipeline fails."""


class LLMQuotaExhaustedError(ProcessingError):
    """Every configured LLM provider is out of quota for this run.

    Not a problem with the message being processed: the caller should stop and
    leave it, and everything after it, for the next run.
    """


class PublishError(SimurgError):
    """Raised when publishing to the destination channel fails."""


class CollectorError(SimurgError):
    """Raised when the Telethon collector encounters an error."""
