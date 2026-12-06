"""Shared stop signal across the engine entry point and native runners."""

class TaskStop(BaseException):
    """Bypass legacy network retries on cancellation or budget exhaustion."""
