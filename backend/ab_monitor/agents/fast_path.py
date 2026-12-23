"""Small latency policy for turns the model has already classified as chat-only.

The model itself decides conversation-only/needs-clarification; this module
only avoids sending tool schemas when that decision needs no tools.
"""
from __future__ import annotations


def can_answer_conversation_directly(*, conversation_only: bool, has_images: bool) -> bool:
    """Conversation turns do not need tool schemas or an autonomous loop."""

    return bool(conversation_only and not has_images)
