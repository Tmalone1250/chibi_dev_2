"""Solana JSON-RPC client, single-signer VersionedTransaction signing, and balance attribution."""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from typing import Any, Optional

import httpx
from solders.keypair import Keypair
from solders.signature import Signature
from solders.transaction import VersionedTransaction

from chibi.domain.pool_identity import SYSTEM_PROGRAM_ID, WSOL_MINT

logger = logging.getLogger("chibi.clients.solana_rpc")

ZERO_SIGNATURE = "1" * 64
SPL_TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
ASSOCIATED_TOKEN_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"


class UnsupportedSigningFlowError(Exception):
    """Raised when a Jupiter transaction violates single-signer invariants."""


class AttributionAmbiguousError(Exception):
    """Raised when on-chain transaction balance attribution is ambiguous or incomplete."""


@dataclass
class AttributedBalances:
    out_tokens: int
    swap_principal_sol: float
    network_fee_sol: float
    rent_sol: float
    decimals: int


def derive_and_validate_single_signer_tx(
    order_resp: dict[str, Any],
    *,
    keypair: Keypair,
) -> tuple[str, str]:
    """Validate single-signer invariants on Jupiter swap tx, sign it, and return (b64, sig)."""
    taker_pubkey = str(keypair.pubkey())
    if order_resp.get("gasless"):
        raise UnsupportedSigningFlowError("Gasless signing flow is not supported")
    fee_payer = order_resp.get("signatureFeePayer")
    if fee_payer and str(fee_payer) != taker_pubkey:
        raise UnsupportedSigningFlowError(f"Unexpected signatureFeePayer: {fee_payer}")

    raw_b64 = order_resp.get("transaction")
    if not isinstance(raw_b64, str) or not raw_b64.strip():
        raise UnsupportedSigningFlowError("Missing base64 transaction in order response")

    raw_bytes = base64.b64decode(raw_b64)
    tx = VersionedTransaction.from_bytes(raw_bytes)
    msg = tx.message

    if msg.header.num_required_signatures != 1:
        raise UnsupportedSigningFlowError(
            f"Expected 1 required signature, got {msg.header.num_required_signatures}"
        )
    if not msg.account_keys or str(msg.account_keys[0]) != taker_pubkey:
        raise UnsupportedSigningFlowError("Transaction fee payer does not match taker pubkey")

    signed = VersionedTransaction(msg, [keypair])
    sig = str(signed.signatures[0])
    if not sig or sig == ZERO_SIGNATURE:
        raise UnsupportedSigningFlowError("Derived signature is empty or zero")
    Signature.from_string(sig)  # validates canonical 64-byte base58
    signed_b64 = base64.b64encode(bytes(signed)).decode("ascii")
    return signed_b64, sig


def attribute_transaction_balances(
    tx_obj: dict[str, Any],
    *,
    taker_pubkey: str,
    target_mint: str,
    expected_decimals: Optional[int] = None,
) -> AttributedBalances:
    """Evidence-based attribution of SPL token delta, swap principal SOL, fee, and rent."""
    meta = tx_obj.get("meta")
    tx = tx_obj.get("transaction")
    if not isinstance(meta, dict) or not isinstance(tx, dict):
        raise AttributionAmbiguousError("Missing meta or transaction")
    if meta.get("err") is not None:
        raise AttributionAmbiguousError(f"Transaction failed on-chain: {meta['err']}")

    msg = tx.get("message") or {}
    raw_keys = msg.get("accountKeys") or []
    all_keys: list[str] = [
        str(k["pubkey"] if isinstance(k, dict) else k) for k in raw_keys
    ]
    if not all_keys:
        raise AttributionAmbiguousError("Empty accountKeys")

    # Collect proven newly created token accounts for taker
    proven_creations: set[str] = set()
    all_instructions: list[dict[str, Any]] = list(msg.get("instructions") or [])
    for inner in meta.get("innerInstructions") or []:
        if isinstance(inner, dict):
            all_instructions.extend(inner.get("instructions") or [])

    for ix in all_instructions:
        if not isinstance(ix, dict):
            continue
        parsed = ix.get("parsed")
        if not isinstance(parsed, dict):
            continue
        ix_type = str(parsed.get("type") or "")
        info = parsed.get("info") or {}
        prog_id = str(ix.get("programId") or "")
        if prog_id == ASSOCIATED_TOKEN_PROGRAM and ix_type in ("create", "createIdempotent"):
            if info.get("wallet") == taker_pubkey and info.get("account"):
                proven_creations.add(str(info["account"]))
        elif prog_id in (SPL_TOKEN_PROGRAM, TOKEN_2022_PROGRAM) and ix_type in (
            "initializeAccount",
            "initializeAccount2",
            "initializeAccount3",
        ):
            if info.get("owner") == taker_pubkey and info.get("account"):
                proven_creations.add(str(info["account"]))

    def _compute_mint_delta(mint_addr: str, req_decimals: Optional[int]) -> tuple[int, int]:
        pre_map: dict[int, dict[str, Any]] = {}
        post_map: dict[int, dict[str, Any]] = {}
        for entry in meta.get("preTokenBalances") or []:
            if isinstance(entry, dict) and entry.get("mint") == mint_addr:
                idx = entry.get("accountIndex")
                if not isinstance(idx, int) or idx < 0 or idx >= len(all_keys):
                    raise AttributionAmbiguousError(f"Invalid preTokenBalances accountIndex: {idx}")
                pre_map[idx] = entry
        for entry in meta.get("postTokenBalances") or []:
            if isinstance(entry, dict) and entry.get("mint") == mint_addr:
                idx = entry.get("accountIndex")
                if not isinstance(idx, int) or idx < 0 or idx >= len(all_keys):
                    raise AttributionAmbiguousError(f"Invalid postTokenBalances accountIndex: {idx}")
                post_map[idx] = entry

        total_delta = 0
        resolved_decimals: Optional[int] = req_decimals
        for idx in sorted(set(pre_map) | set(post_map)):
            pre_e = pre_map.get(idx)
            post_e = post_map.get(idx)
            acct_key = all_keys[idx]
            owner = (post_e or {}).get("owner") or (pre_e or {}).get("owner")
            if not owner:
                if acct_key in proven_creations:
                    owner = taker_pubkey
                else:
                    raise AttributionAmbiguousError(f"Missing token account owner at index {idx}")
            if owner != taker_pubkey:
                continue
            if pre_e is None and post_e is not None and acct_key not in proven_creations:
                raise AttributionAmbiguousError(f"Unproven new token account {acct_key}")

            for e in (pre_e, post_e):
                if e is not None:
                    dec = (e.get("uiTokenAmount") or {}).get("decimals")
                    if dec is not None:
                        dec_int = int(dec)
                        if resolved_decimals is not None and resolved_decimals != dec_int:
                            raise AttributionAmbiguousError("Inconsistent token decimals")
                        resolved_decimals = dec_int

            pre_amt = int(((pre_e or {}).get("uiTokenAmount") or {}).get("amount") or 0)
            post_amt = int(((post_e or {}).get("uiTokenAmount") or {}).get("amount") or 0)
            total_delta += post_amt - pre_amt

        return total_delta, (resolved_decimals if resolved_decimals is not None else 0)

    out_tokens, decimals = _compute_mint_delta(target_mint, expected_decimals)
    wsol_delta, _ = _compute_mint_delta(WSOL_MINT, 9)

    network_fee_sol = (float(meta.get("fee") or 0) / 1e9) if all_keys[0] == taker_pubkey else 0.0
    rent_lamports = 0
    wsol_transfer_lamports = 0
    for ix in all_instructions:
        if not isinstance(ix, dict):
            continue
        parsed = ix.get("parsed")
        if not isinstance(parsed, dict):
            continue
        ix_type = str(parsed.get("type") or "")
        info = parsed.get("info") or {}
        if str(ix.get("programId") or "") == SYSTEM_PROGRAM_ID:
            if ix_type == "createAccount" and info.get("source") == taker_pubkey:
                rent_lamports += int(info.get("lamports") or 0)
            elif ix_type == "transfer" and info.get("source") == taker_pubkey:
                if str(info.get("destination") or "") in proven_creations:
                    wsol_transfer_lamports += int(info.get("lamports") or 0)

    if wsol_delta < 0:
        swap_principal_sol = abs(wsol_delta) / 1e9
    else:
        swap_principal_sol = wsol_transfer_lamports / 1e9

    return AttributedBalances(
        out_tokens=out_tokens,
        swap_principal_sol=round(swap_principal_sol, 9),
        network_fee_sol=round(network_fee_sol, 9),
        rent_sol=round(rent_lamports / 1e9, 9),
        decimals=decimals,
    )


class SolanaRpcClient:
    """Minimal async JSON-RPC client for Solana mainnet/devnet."""

    def __init__(self, rpc_url: str) -> None:
        self.rpc_url = rpc_url

    async def _rpc(self, client: httpx.AsyncClient, method: str, params: list[Any]) -> Any:
        resp = await client.post(
            self.rpc_url,
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            timeout=15.0,
        )
        resp.raise_for_status()
        payload = resp.json()
        if "error" in payload and payload["error"] is not None:
            raise RuntimeError(f"RPC {method} error: {payload['error']}")
        return payload.get("result")

    async def get_balance_sol(self, client: httpx.AsyncClient, pubkey: str) -> float:
        res = await self._rpc(client, "getBalance", [pubkey, {"commitment": "confirmed"}])
        lamports = int((res or {}).get("value") or 0)
        return lamports / 1e9

    async def get_block_height(self, client: httpx.AsyncClient, commitment: str = "finalized") -> int:
        res = await self._rpc(client, "getBlockHeight", [{"commitment": commitment}])
        return int(res or 0)

    async def get_signature_status(self, client: httpx.AsyncClient, signature: str) -> Optional[dict[str, Any]]:
        res = await self._rpc(
            client,
            "getSignatureStatuses",
            [[signature], {"searchTransactionHistory": True}],
        )
        vals = (res or {}).get("value") or []
        return vals[0] if vals and isinstance(vals[0], dict) else None

    async def get_transaction(
        self,
        client: httpx.AsyncClient,
        signature: str,
        *,
        commitment: str = "confirmed",
    ) -> Optional[dict[str, Any]]:
        res = await self._rpc(
            client,
            "getTransaction",
            [
                signature,
                {
                    "encoding": "jsonParsed",
                    "maxSupportedTransactionVersion": 0,
                    "commitment": commitment,
                },
            ],
        )
        return res if isinstance(res, dict) else None
