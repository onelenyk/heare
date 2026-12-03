"""Messaging gateways for ``heare`` built as first-class parts."""

from heare.gateway.base import BrainBridge, GatewayAdapter, split_message
from heare.gateway.telegram import TelegramAdapter, TelegramClient, TelegramConfig

__all__ = [
    "BrainBridge",
    "GatewayAdapter",
    "TelegramAdapter",
    "TelegramClient",
    "TelegramConfig",
    "split_message",
]
