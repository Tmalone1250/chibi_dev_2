"""Strict Solana pool identity validation and pinning helpers (pure Python, no signing libs)."""

from __future__ import annotations

from typing import Optional

SYSTEM_PROGRAM_ID = "11111111111111111111111111111111"
WSOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"

_BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_BASE58_INDEX = {ch: idx for idx, ch in enumerate(_BASE58_ALPHABET)}

_PLACEHOLDER_VALUES = frozenset(
    {"", "none", "null", "unknown", "n/a", "na", "undefined", "0"}
)


def _b58decode(value: str) -> bytes:
    """Decode a Base58 string into raw bytes, preserving leading zero bytes."""
    if not value:
        raise ValueError("empty base58 string")
    num = 0
    for ch in value:
        digit = _BASE58_INDEX.get(ch)
        if digit is None:
            raise ValueError(f"invalid base58 character: {ch!r}")
        num = num * 58 + digit

    leading_zeros = 0
    for ch in value:
        if ch == "1":
            leading_zeros += 1
        else:
            break

    raw = num.to_bytes((num.bit_length() + 7) // 8, "big") if num > 0 else b""
    return (b"\x00" * leading_zeros) + raw


def is_valid_pubkey(value: Optional[str]) -> bool:
    """Return True iff value is a valid 32-byte Base58 Solana public key."""
    if not isinstance(value, str):
        return False
    cleaned = value.strip()
    if cleaned.lower() in _PLACEHOLDER_VALUES:
        return False
    if not (32 <= len(cleaned) <= 44):
        return False
    try:
        decoded = _b58decode(cleaned)
        return len(decoded) == 32
    except Exception:
        return False


def is_valid_pool_address(pair_address: Optional[str], mint: Optional[str] = None) -> bool:
    """Validate a Solana DEX pool address: valid 32-byte Pubkey, non-System, != mint."""
    if not is_valid_pubkey(pair_address):
        return False
    assert pair_address is not None
    cleaned = pair_address.strip()
    if cleaned == SYSTEM_PROGRAM_ID:
        return False
    if mint and cleaned == mint.strip():
        return False
    return True


def resolve_pool_identity_status(
    pair_address: Optional[str], mint: Optional[str] = None
) -> str:
    """Return 'PINNED' if pair_address is a valid pinned pool, else 'UNKNOWN'."""
    return "PINNED" if is_valid_pool_address(pair_address, mint) else "UNKNOWN"
