from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, TYPE_CHECKING

from eth_account import Account
from eth_utils import to_checksum_address

from .metadata import FlapMetadataClient, ImagePreparer
from .portal import (
    encode_new_token_v6,
    find_vanity_salt,
    build_launch_params,
)
from .wallets import WalletPool, WalletPoolError
from .wss_rpc import WssRpcClient, WssRpcError, hex_quantity

if TYPE_CHECKING:
    from .config import HotspotSettings


class PublisherError(RuntimeError):
    pass


def _hex_value(value: bytes) -> str:
    encoded = value.hex()
    return encoded if encoded.startswith("0x") else "0x" + encoded


class DisabledPublisher:
    enabled = False

    def __init__(self, detail: str = "live Flap publishing is not armed") -> None:
        self.detail = detail

    def state(self) -> dict[str, Any]:
        return {
            "enabled": False,
            "mode": "dry_run",
            "detail": self.detail,
        }

    def close(self) -> None:
        return None


class PortalPublisher:
    enabled = True

    def __init__(self, settings: HotspotSettings) -> None:
        self.settings = settings
        self.wallets = WalletPool(settings.wallet_registry_path)
        self.rpc = WssRpcClient(
            settings.robinhood_wss_url,
            timeout=settings.request_timeout_seconds,
        )
        self.images = ImagePreparer(timeout=settings.request_timeout_seconds)
        self.metadata = FlapMetadataClient(
            settings.flap_upload_api,
            timeout=max(20, settings.request_timeout_seconds * 2),
        )
        self._preflight_complete = False

    def state(self) -> dict[str, Any]:
        return {
            "enabled": True,
            "mode": "portal",
            "detail": "Flap Portal V6 over WSS; runtime switch is required",
            "portal": self.settings.flap_portal_address,
            "chain_id": self.settings.robinhood_chain_id,
            "initial_quote_wei": self.settings.initial_quote_wei,
            "tax_rate_bps": self.settings.launch_tax_rate_bps,
        }

    def close(self) -> None:
        self.rpc.close()

    def _preflight(self) -> None:
        if self._preflight_complete:
            return
        chain_id = self.rpc.chain_id()
        if chain_id != self.settings.robinhood_chain_id:
            raise PublisherError(
                f"wrong WSS chain id: expected {self.settings.robinhood_chain_id}, got {chain_id}"
            )
        code = self.rpc.code(self.settings.flap_portal_address)
        if code in {"", "0x", "0x0"}:
            raise PublisherError("Flap Portal has no code on the configured chain")
        self._preflight_complete = True

    def preflight(self) -> dict[str, Any]:
        self._preflight()
        unlocked = 0
        underfunded: list[str] = []
        for item in self.wallets.wallets():
            if not bool(item.get("enabled", True)):
                continue
            slot = str(item.get("slot", ""))
            address = str(item.get("address", ""))
            if not slot or not address:
                raise PublisherError("enabled wallet entry is missing slot or address")
            account = self._account(slot, address)
            unlocked += 1
            if (
                self.rpc.balance(account.address, "pending")
                <= self.settings.initial_quote_wei
            ):
                underfunded.append(slot)
        if not unlocked:
            raise PublisherError("wallet pool has no enabled wallets")
        if underfunded:
            raise PublisherError(
                "wallet balance is below one initial buy: " + ", ".join(underfunded)
            )
        return {
            "chain_id": self.settings.robinhood_chain_id,
            "portal": self.settings.flap_portal_address,
            "wallets": unlocked,
        }

    def _account(self, slot: str, expected_address: str):
        try:
            keyfile = self.wallets.keyfile_path(slot)
            encrypted = json.loads(keyfile.read_text(encoding="utf-8"))
            private_key = Account.decrypt(
                encrypted,
                self.settings.wallet_keystore_password,
            )
            account = Account.from_key(private_key)
        except (WalletPoolError, ValueError, KeyError, json.JSONDecodeError) as exc:
            raise PublisherError(f"cannot unlock {slot}: {exc}") from exc
        if account.address.lower() != expected_address.lower():
            raise PublisherError(f"wallet registry address mismatch for {slot}")
        return account

    def prepare(self, proposal: dict[str, Any]) -> dict[str, Any]:
        self._preflight()
        wallet_slot = str(proposal.get("wallet_slot", ""))
        wallet_address = str(proposal.get("wallet_address", ""))
        if not wallet_slot or not wallet_address:
            raise PublisherError("launch proposal has no wallet assignment")
        self._account(wallet_slot, wallet_address)

        if proposal.get("metadata_cid") and proposal.get("calldata"):
            return dict(proposal)

        prepared_image = self.images.prepare(proposal)
        metadata_cid = self.metadata.upload(
            proposal,
            prepared_image,
            wallet_address,
        )
        seed = ":".join(
            (
                str(proposal.get("variant_id") or proposal.get("candidate_id")),
                wallet_address.lower(),
                metadata_cid,
            )
        )
        salt, token_address, salt_attempts = find_vanity_salt(
            seed,
            portal_address=self.settings.flap_portal_address,
            implementation=self.settings.flap_tax_token_v3_impl,
        )
        if self.rpc.code(token_address) not in {"", "0x", "0x0"}:
            raise PublisherError("predicted token address is already deployed")
        params = build_launch_params(
            name=str(proposal.get("name", "")),
            symbol=str(proposal.get("symbol", "")),
            metadata_cid=metadata_cid,
            beneficiary=wallet_address,
            salt=salt,
            quote_amount_wei=self.settings.initial_quote_wei,
            tax_rate_bps=self.settings.launch_tax_rate_bps,
        )
        result = dict(proposal)
        result.update(
            {
                "metadata_cid": metadata_cid,
                "salt": "0x" + salt.hex(),
                "salt_attempts": salt_attempts,
                "token_address": token_address,
                "calldata": "0x" + encode_new_token_v6(params).hex(),
                "portal_address": self.settings.flap_portal_address,
                "quote_amount_wei": self.settings.initial_quote_wei,
                "tax_rate_bps": self.settings.launch_tax_rate_bps,
                "prepared_at": int(time.time()),
            }
        )
        return result

    def build_transaction(self, proposal: dict[str, Any]) -> dict[str, Any]:
        self._preflight()
        wallet_slot = str(proposal["wallet_slot"])
        wallet_address = str(proposal["wallet_address"])
        account = self._account(wallet_slot, wallet_address)
        to = to_checksum_address(str(proposal["portal_address"]))
        value = int(proposal["quote_amount_wei"])
        data = str(proposal["calldata"])
        nonce = self.rpc.transaction_count(account.address, "pending")
        gas_price = max(1, self.rpc.gas_price())
        gas_price = (
            gas_price * self.settings.gas_price_multiplier_bps + 9_999
        ) // 10_000
        estimate_request = {
            "from": account.address,
            "to": to,
            "value": hex_quantity(value),
            "data": data,
        }
        estimated_gas = self.rpc.estimate_gas(estimate_request)
        gas = (estimated_gas * self.settings.gas_limit_multiplier_bps + 9_999) // 10_000
        required = value + gas * gas_price
        balance = self.rpc.balance(account.address, "pending")
        if balance < required:
            raise PublisherError(
                f"{wallet_slot} balance is below launch value plus estimated gas"
            )
        transaction = {
            "chainId": self.settings.robinhood_chain_id,
            "nonce": nonce,
            "gasPrice": gas_price,
            "gas": gas,
            "to": to,
            "value": value,
            "data": data,
        }
        signed = account.sign_transaction(transaction)
        result = dict(proposal)
        result["transaction"] = transaction
        result["tx_hash"] = _hex_value(signed.hash)
        result["transaction_built_at"] = int(time.time())
        return result

    def broadcast(self, proposal: dict[str, Any]) -> dict[str, Any]:
        transaction = dict(proposal["transaction"])
        account = self._account(
            str(proposal["wallet_slot"]),
            str(proposal["wallet_address"]),
        )
        signed = account.sign_transaction(transaction)
        expected_hash = _hex_value(signed.hash)
        if expected_hash.lower() != str(proposal["tx_hash"]).lower():
            raise PublisherError(
                "stored transaction hash does not match signed transaction"
            )
        try:
            raw_transaction = getattr(
                signed,
                "raw_transaction",
                getattr(signed, "rawTransaction", None),
            )
            if raw_transaction is None:
                raise PublisherError("eth-account returned no signed transaction bytes")
            returned_hash = self.rpc.send_raw_transaction(raw_transaction)
        except WssRpcError as exc:
            if "already known" not in str(exc).lower():
                raise PublisherError(str(exc)) from exc
            returned_hash = expected_hash
        if returned_hash.lower() != expected_hash.lower():
            raise PublisherError("RPC returned a different transaction hash")
        receipt = self.rpc.wait_for_receipt(
            expected_hash,
            timeout=self.settings.receipt_timeout_seconds,
        )
        result = dict(proposal)
        result["broadcast_at"] = int(time.time())
        if receipt is None:
            result["receipt_status"] = "pending"
            return result
        status = int(str(receipt.get("status", "0x0")), 16)
        if status != 1:
            raise PublisherError("Flap Portal transaction reverted")
        token_address = str(proposal["token_address"])
        if self.rpc.code(token_address) in {"", "0x", "0x0"}:
            raise PublisherError(
                "transaction confirmed but predicted token code is missing"
            )
        result.update(
            {
                "receipt_status": "confirmed",
                "confirmed_at": int(time.time()),
                "block_number": int(str(receipt.get("blockNumber", "0x0")), 16),
                "gas_used": int(str(receipt.get("gasUsed", "0x0")), 16),
            }
        )
        return result

    def reconcile(self, proposal: dict[str, Any]) -> str:
        tx_hash = str(proposal.get("tx_hash", ""))
        if not tx_hash:
            return "missing"
        receipt = self.rpc.receipt(tx_hash)
        if receipt is not None:
            return (
                "confirmed"
                if int(str(receipt.get("status", "0x0")), 16) == 1
                else "reverted"
            )
        return "pending" if self.rpc.transaction(tx_hash) is not None else "missing"


def publisher_from_settings(
    settings: HotspotSettings,
) -> DisabledPublisher | PortalPublisher:
    if settings.publish_mode != "portal":
        return DisabledPublisher(
            "dry-run mode; no metadata upload or transaction broadcast"
        )
    if not settings.live_publish_confirmed:
        return DisabledPublisher(
            "portal mode requested but irreversible-live confirmation is absent"
        )
    if not settings.robinhood_wss_url:
        return DisabledPublisher(
            "portal mode requested but ROBINHOOD_WSS_URL is absent"
        )
    if not settings.wallet_keystore_password:
        return DisabledPublisher(
            "portal mode requested but wallet vault password is absent"
        )
    if not Path(settings.wallet_registry_path).is_file():
        return DisabledPublisher(
            "portal mode requested but encrypted wallet registry is absent"
        )
    return PortalPublisher(settings)
