from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, TYPE_CHECKING

from eth_account import Account
from eth_utils import to_checksum_address

from .http_rpc import HttpRpcClient, hex_quantity
from .metadata import FlapMetadataClient, ImagePreparer, MetadataError
from .noxa_launch import (
    NoxaLaunchError,
    NoxaMetadataClient,
    decode_launch_config,
    encode_launch_config,
    encode_launch_token,
    encode_preview_init_code_hash,
    find_vanity_salt as find_noxa_vanity_salt,
    normalize_launch_platform,
    noxa_token_params,
)
from .portal import (
    encode_new_token_v6,
    find_vanity_salt,
    reference_launch_params,
)
from .wallets import WalletPool, WalletPoolError
from .wss_rpc import WssRpcClient, WssRpcError

if TYPE_CHECKING:
    from .config import HotspotSettings


class PublisherError(RuntimeError):
    pass


class InsufficientWalletFunds(PublisherError):
    def __init__(
        self,
        slot: str,
        address: str,
        balance_wei: int,
        required_wei: int,
    ) -> None:
        self.slot = slot
        self.address = address
        self.balance_wei = int(balance_wei)
        self.required_wei = int(required_wei)
        super().__init__(
            f"{slot} balance is below launch value plus gas "
            f"({self.balance_wei} < {self.required_wei} wei)"
        )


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
            "launch_platform": "flap",
            "available_platforms": [],
        }

    def close(self) -> None:
        return None


class PortalPublisher:
    enabled = True

    def __init__(self, settings: HotspotSettings) -> None:
        self.settings = settings
        self.wallets = WalletPool(
            settings.wallet_registry_path,
            group_size=settings.wallet_group_size,
            launch_limit=settings.wallet_launch_limit,
        )
        if settings.robinhood_wss_url:
            self.rpc = WssRpcClient(
                settings.robinhood_wss_url,
                timeout=settings.request_timeout_seconds,
            )
            self.rpc_transport = "wss"
        else:
            self.rpc = HttpRpcClient(
                settings.robinhood_http_url,
                timeout=settings.request_timeout_seconds,
            )
            self.rpc_transport = "http"
        self.images = ImagePreparer(timeout=settings.request_timeout_seconds)
        self.metadata = FlapMetadataClient(
            settings.flap_upload_api,
            timeout=max(20, settings.request_timeout_seconds * 2),
        )
        self.noxa_metadata = NoxaMetadataClient(
            settings.noxa_launch_api_base,
            timeout=max(20, settings.request_timeout_seconds * 2),
        )
        self.launch_platform = "flap"
        self._noxa_launch_fee_wei = int(settings.noxa_launch_fee_wei)
        self._preflight_complete = False
        self._preflight_platforms: set[str] = set()
        self._last_funding_refresh_at = 0

    def state(self) -> dict[str, Any]:
        platform = self._selected_platform()
        platform_name = "Flap Portal V6" if platform == "flap" else "NOXA Factory"
        return {
            "enabled": True,
            "mode": "portal",
            "detail": (
                f"{platform_name} over dRPC {self.rpc_transport.upper()}; "
                "runtime switch is required"
            ),
            "launch_platform": platform,
            "available_platforms": ["flap", "noxa"],
            "platforms": {
                "flap": {
                    "label": "Flap",
                    "contract": self.settings.flap_portal_address,
                    "initial_buy_wei": self.settings.initial_quote_wei,
                    "tax_rate_bps": self.settings.launch_tax_rate_bps,
                },
                "noxa": {
                    "label": "NOXA",
                    "contract": self.settings.noxa_launch_factory_address,
                    "launch_fee_wei": self._noxa_launch_fee_wei,
                    "initial_buy_wei": self.settings.noxa_initial_buy_wei,
                    "pool_fee_bps": 100,
                    "creator_pool_fee_share_bps": 5_000,
                },
            },
            "rpc_transport": self.rpc_transport,
            "portal": self.settings.flap_portal_address,
            "noxa_factory": self.settings.noxa_launch_factory_address,
            "chain_id": self.settings.robinhood_chain_id,
            "initial_quote_wei": self.settings.initial_quote_wei,
            "tax_rate_bps": self.settings.launch_tax_rate_bps,
            "transaction_fee_model": "eip1559",
            "funding_estimated_gas_units": int(
                getattr(
                    self.settings,
                    (
                        "noxa_funding_estimated_gas_units"
                        if platform == "noxa"
                        else "funding_estimated_gas_units"
                    ),
                    16_000_000 if platform == "noxa" else 500_000,
                )
            ),
            "last_funding_refresh_at": self._last_funding_refresh_at,
        }

    def _selected_platform(self) -> str:
        return normalize_launch_platform(getattr(self, "launch_platform", "flap"))

    def set_launch_platform(self, platform: str) -> str:
        self.launch_platform = normalize_launch_platform(platform)
        return self.launch_platform

    @staticmethod
    def _proposal_platform(proposal: dict[str, Any]) -> str:
        return normalize_launch_platform(proposal.get("launch_platform", "flap"))

    def close(self) -> None:
        self.rpc.close()

    def _preflight(self, platform: str | None = None) -> None:
        selected = normalize_launch_platform(platform or self._selected_platform())
        completed = getattr(self, "_preflight_platforms", set())
        if selected == "flap" and getattr(self, "_preflight_complete", False):
            completed.add("flap")
        if selected in completed:
            self._preflight_platforms = completed
            return
        contract = (
            self.settings.flap_portal_address
            if selected == "flap"
            else self.settings.noxa_launch_factory_address
        )
        calls = [
            ("eth_chainId", []),
            ("eth_getCode", [contract, "latest"]),
        ]
        if selected == "noxa":
            calls.append(
                (
                    "eth_call",
                    [
                        {
                            "to": contract,
                            "data": "0x"
                            + encode_launch_config(
                                self.settings.noxa_launch_config_id
                            ).hex(),
                        },
                        "latest",
                    ],
                )
            )
        values = self.rpc.batch_call(calls)
        chain_raw, code = values[:2]
        chain_id = int(chain_raw, 16)
        if chain_id != self.settings.robinhood_chain_id:
            raise PublisherError(
                f"wrong HTTP RPC chain id: expected {self.settings.robinhood_chain_id}, got {chain_id}"
            )
        if str(code) in {"", "0x", "0x0"}:
            raise PublisherError(
                f"{selected.upper()} launch contract has no code on the configured chain"
            )
        if selected == "noxa":
            try:
                launch_config = decode_launch_config(str(values[2]))
            except (ValueError, TypeError) as exc:
                raise PublisherError(f"cannot decode NOXA launch config: {exc}") from exc
            if not launch_config.exists:
                raise PublisherError("configured NOXA launch config does not exist")
            self._noxa_launch_fee_wei = launch_config.launch_fee_wei
        completed.add(selected)
        self._preflight_platforms = completed
        if selected == "flap":
            self._preflight_complete = True

    def validate_platform(self, platform: str) -> str:
        selected = normalize_launch_platform(platform)
        self._preflight(selected)
        return selected

    def preflight(self) -> dict[str, Any]:
        platform = self._selected_platform()
        self._preflight(platform)
        unlocked: list[tuple[str, str]] = []
        for item in self.wallets.active_wallets():
            if not bool(item.get("enabled", True)):
                continue
            slot = str(item.get("slot", ""))
            address = str(item.get("address", ""))
            if not slot or not address:
                raise PublisherError("enabled wallet entry is missing slot or address")
            account = self._account(slot, address)
            unlocked.append((slot, account.address))
        if not unlocked:
            raise PublisherError("wallet pool has no enabled wallets")
        funding = self.refresh_wallet_funding(platform=platform)
        if not int(funding["available"]):
            raise PublisherError("wallet pool has no wallet funded for one launch")
        return {
            "chain_id": self.settings.robinhood_chain_id,
            "portal": self.settings.flap_portal_address,
            "launch_platform": platform,
            "launch_contract": (
                self.settings.flap_portal_address
                if platform == "flap"
                else self.settings.noxa_launch_factory_address
            ),
            "wallets": int(funding["available"]),
            "enabled_wallets": len(unlocked),
            "funding_blocked": int(funding["blocked"]),
        }

    def _fee_quote(
        self,
        gas_price: int,
        pending_block: Any,
    ) -> dict[str, int]:
        adjusted_gas_price = (
            max(1, int(gas_price)) * self.settings.gas_price_multiplier_bps + 9_999
        ) // 10_000
        base_fee = 0
        if isinstance(pending_block, dict) and pending_block.get("baseFeePerGas"):
            base_fee = int(str(pending_block["baseFeePerGas"]), 16)
        if base_fee:
            return {
                "type": 2,
                "maxFeePerGas": max(adjusted_gas_price, base_fee * 2),
                "maxPriorityFeePerGas": 0,
            }
        return {"gasPrice": adjusted_gas_price}

    @staticmethod
    def _fee_cap_per_gas(fee_quote: dict[str, int]) -> int:
        return int(fee_quote.get("maxFeePerGas") or fee_quote["gasPrice"])

    def _funding_requirement(
        self,
        fee_cap_per_gas: int,
        platform: str | None = None,
    ) -> int:
        selected = normalize_launch_platform(platform or self._selected_platform())
        if selected == "noxa":
            estimated_gas = max(
                21_000,
                int(
                    getattr(
                        self.settings,
                        "noxa_funding_estimated_gas_units",
                        16_000_000,
                    )
                ),
            )
            transaction_value = int(
                getattr(
                    self,
                    "_noxa_launch_fee_wei",
                    getattr(self.settings, "noxa_launch_fee_wei", 0),
                )
            ) + int(getattr(self.settings, "noxa_initial_buy_wei", 0))
        else:
            estimated_gas = max(
                21_000,
                int(
                    getattr(
                        self.settings,
                        "funding_estimated_gas_units",
                        500_000,
                    )
                ),
            )
            transaction_value = int(self.settings.initial_quote_wei)
        gas_limit = (
            estimated_gas * self.settings.gas_limit_multiplier_bps + 9_999
        ) // 10_000
        return transaction_value + gas_limit * int(fee_cap_per_gas)

    def refresh_wallet_funding(
        self,
        *,
        only_blocked: bool = False,
        platform: str | None = None,
    ) -> dict[str, int]:
        selected = normalize_launch_platform(platform or self._selected_platform())
        self._preflight(selected)
        enabled_wallets = [
            item
            for item in self.wallets.active_wallets()
            if bool(item.get("enabled", True))
            and item.get("slot")
            and item.get("address")
        ]
        if not enabled_wallets:
            raise PublisherError("wallet pool has no enabled wallets")
        wallets = (
            [item for item in enabled_wallets if item.get("funding_blocked", False)]
            if only_blocked
            else enabled_wallets
        )
        if not wallets:
            return {
                "blocked": 0,
                "recovered": 0,
                "available": len(enabled_wallets),
                "required_wei": 0,
            }
        values = self.rpc.batch_call(
            [
                ("eth_gasPrice", []),
                ("eth_getBlockByNumber", ["pending", False]),
                *(
                    ("eth_getBalance", [str(item["address"]), "pending"])
                    for item in wallets
                ),
            ]
        )
        fee_quote = self._fee_quote(int(values[0], 16), values[1])
        required = self._funding_requirement(
            self._fee_cap_per_gas(fee_quote),
            selected,
        )
        balances = {
            str(item["slot"]): int(raw, 16)
            for item, raw in zip(wallets, values[2:])
        }
        result = self.wallets.update_funding(
            balances,
            required_wei=required,
            now=int(time.time()),
            preserve_blocked_requirement=only_blocked,
        )
        self._last_funding_refresh_at = int(time.time())
        return {
            **result,
            "available": (
                len(enabled_wallets) - int(result["blocked"])
                if not only_blocked
                else int(self.wallets.state()["available"])
            ),
            "required_wei": required,
        }

    def ensure_wallet_funded(
        self,
        slot: str,
        address: str,
        *,
        platform: str | None = None,
    ) -> int:
        selected = normalize_launch_platform(platform or self._selected_platform())
        gas_price_raw, pending_block, balance_raw = self.rpc.batch_call(
            [
                ("eth_gasPrice", []),
                ("eth_getBlockByNumber", ["pending", False]),
                ("eth_getBalance", [address, "pending"]),
            ]
        )
        fee_quote = self._fee_quote(int(gas_price_raw, 16), pending_block)
        required = self._funding_requirement(
            self._fee_cap_per_gas(fee_quote),
            selected,
        )
        balance = int(balance_raw, 16)
        self.wallets.update_funding(
            {slot: balance},
            required_wei=required,
            now=int(time.time()),
        )
        if balance < required:
            raise InsufficientWalletFunds(slot, address, balance, required)
        return balance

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
        platform = self._proposal_platform(proposal)
        self._preflight(platform)
        wallet_slot = str(proposal.get("wallet_slot", ""))
        wallet_address = str(proposal.get("wallet_address", ""))
        if not wallet_slot or not wallet_address:
            raise PublisherError("launch proposal has no wallet assignment")
        self.ensure_wallet_funded(
            wallet_slot,
            wallet_address,
            platform=platform,
        )
        account = self._account(wallet_slot, wallet_address)
        if platform == "noxa":
            return self._prepare_noxa(proposal, account)
        return self._prepare_flap(proposal, wallet_address)

    def _prepare_flap(
        self,
        proposal: dict[str, Any],
        wallet_address: str,
    ) -> dict[str, Any]:

        if proposal.get("metadata_cid") and proposal.get("calldata"):
            return dict(proposal)

        source_metadata_cid = str(
            proposal.get("source_metadata_cid", "")
        ).strip()
        metadata_cid = str(proposal.get("metadata_cid", "")).strip()
        if source_metadata_cid:
            metadata_cid = source_metadata_cid
        elif not metadata_cid:
            try:
                prepared_image = self.images.prepare(proposal)
            except MetadataError as exc:
                raise PublisherError(str(exc)) from exc
            if prepared_image.resolved_source_url:
                proposal = {
                    **proposal,
                    "resolved_image_url": prepared_image.resolved_source_url,
                }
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
        params = reference_launch_params(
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
                "metadata_reused": bool(source_metadata_cid),
                "salt": "0x" + salt.hex(),
                "salt_attempts": salt_attempts,
                "token_address": token_address,
                "calldata": "0x" + encode_new_token_v6(params).hex(),
                "portal_address": self.settings.flap_portal_address,
                "contract_address": self.settings.flap_portal_address,
                "quote_amount_wei": self.settings.initial_quote_wei,
                "transaction_value_wei": self.settings.initial_quote_wei,
                "tax_rate_bps": self.settings.launch_tax_rate_bps,
                "launch_platform": "flap",
                "prepared_at": int(time.time()),
            }
        )
        return result

    def _prepare_noxa(
        self,
        proposal: dict[str, Any],
        account: Any,
    ) -> dict[str, Any]:
        if proposal.get("noxa_metadata_uri") and proposal.get("calldata"):
            return dict(proposal)
        try:
            prepared_image = self.images.prepare(proposal)
            if prepared_image.resolved_source_url:
                proposal = {
                    **proposal,
                    "resolved_image_url": prepared_image.resolved_source_url,
                }
            pinned = self.noxa_metadata.pin(proposal, prepared_image, account)
        except (MetadataError, NoxaLaunchError) as exc:
            raise PublisherError(str(exc)) from exc
        params = noxa_token_params(proposal, pinned.image_uri)
        preview_data = encode_preview_init_code_hash(
            params,
            self.settings.noxa_launch_config_id,
            self.settings.noxa_launch_dex_id,
        )
        init_hash_raw = str(
            self.rpc.call(
                "eth_call",
                [
                    {
                        "from": account.address,
                        "to": self.settings.noxa_launch_factory_address,
                        "data": "0x" + preview_data.hex(),
                    },
                    "latest",
                ],
            )
        )
        try:
            init_code_hash = bytes.fromhex(init_hash_raw.removeprefix("0x"))
            salt, token_address, salt_attempts = find_noxa_vanity_salt(
                self.settings.noxa_launch_factory_address,
                init_code_hash,
                max_iterations=self.settings.noxa_vanity_max_iterations,
            )
        except (ValueError, NoxaLaunchError) as exc:
            raise PublisherError(f"NOXA vanity address preparation failed: {exc}") from exc
        if self.rpc.code(token_address) not in {"", "0x", "0x0"}:
            raise PublisherError("predicted NOXA token address is already deployed")
        launch_fee_wei = int(self._noxa_launch_fee_wei)
        initial_buy_wei = int(self.settings.noxa_initial_buy_wei)
        transaction_value_wei = launch_fee_wei + initial_buy_wei
        result = dict(proposal)
        result.update(
            {
                "name": params[0],
                "symbol": params[1],
                "description": params[3],
                "noxa_metadata_uri": pinned.metadata_uri,
                "noxa_logo_uri": pinned.image_uri,
                "salt": "0x" + salt.hex(),
                "salt_attempts": salt_attempts,
                "init_code_hash": "0x" + init_code_hash.hex(),
                "token_address": token_address,
                "calldata": "0x"
                + encode_launch_token(
                    params,
                    salt,
                    self.settings.noxa_launch_config_id,
                    self.settings.noxa_launch_dex_id,
                ).hex(),
                "contract_address": self.settings.noxa_launch_factory_address,
                "quote_amount_wei": initial_buy_wei,
                "launch_fee_wei": launch_fee_wei,
                "transaction_value_wei": transaction_value_wei,
                "tax_rate_bps": 0,
                "pool_fee_bps": 100,
                "creator_pool_fee_share_bps": 5_000,
                "noxa_launch_config_id": self.settings.noxa_launch_config_id,
                "noxa_launch_dex_id": self.settings.noxa_launch_dex_id,
                "launch_platform": "noxa",
                "prepared_at": int(time.time()),
            }
        )
        return result

    def build_transaction(self, proposal: dict[str, Any]) -> dict[str, Any]:
        platform = self._proposal_platform(proposal)
        self._preflight(platform)
        wallet_slot = str(proposal["wallet_slot"])
        wallet_address = str(proposal["wallet_address"])
        account = self._account(wallet_slot, wallet_address)
        contract_address = str(
            proposal.get("contract_address") or proposal.get("portal_address") or ""
        )
        if not contract_address:
            raise PublisherError("launch proposal has no target contract")
        to = to_checksum_address(contract_address)
        value = int(
            proposal.get(
                "transaction_value_wei",
                proposal.get("quote_amount_wei", 0),
            )
        )
        data = str(proposal["calldata"])
        estimate_request = {
            "from": account.address,
            "to": to,
            "value": hex_quantity(value),
            "data": data,
        }
        # dRPC may route eth_estimateGas differently inside a JSON-RPC batch.
        # Keep the simulation standalone while batching the cheap state reads.
        estimated_gas = self.rpc.estimate_gas(estimate_request)
        nonce_raw, gas_price_raw, pending_block, balance_raw = self.rpc.batch_call(
            [
                ("eth_getTransactionCount", [account.address, "pending"]),
                ("eth_gasPrice", []),
                ("eth_getBlockByNumber", ["pending", False]),
                ("eth_getBalance", [account.address, "pending"]),
            ]
        )
        nonce = int(nonce_raw, 16)
        fee_quote = self._fee_quote(int(gas_price_raw, 16), pending_block)
        fee_cap_per_gas = self._fee_cap_per_gas(fee_quote)
        gas = (
            estimated_gas * self.settings.gas_limit_multiplier_bps + 9_999
        ) // 10_000
        required = value + gas * fee_cap_per_gas
        balance = int(balance_raw, 16)
        if balance < required:
            self.wallets.mark_underfunded(
                wallet_slot,
                now=int(time.time()),
                balance_wei=balance,
                required_wei=required,
            )
            raise InsufficientWalletFunds(
                wallet_slot,
                wallet_address,
                balance,
                required,
            )
        transaction = {
            "chainId": self.settings.robinhood_chain_id,
            "nonce": nonce,
            "gas": gas,
            "to": to,
            "value": value,
            "data": data,
            **fee_quote,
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
            raise PublisherError("stored transaction hash does not match signed transaction")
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
            platform = self._proposal_platform(proposal)
            raise PublisherError(f"{platform.upper()} launch transaction reverted")
        token_address = str(proposal["token_address"])
        if self.rpc.code(token_address) in {"", "0x", "0x0"}:
            raise PublisherError("transaction confirmed but predicted token code is missing")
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
            return "confirmed" if int(str(receipt.get("status", "0x0")), 16) == 1 else "reverted"
        return "pending" if self.rpc.transaction(tx_hash) is not None else "missing"


def publisher_from_settings(settings: HotspotSettings) -> DisabledPublisher | PortalPublisher:
    if settings.publish_mode != "portal":
        return DisabledPublisher("dry-run mode; no metadata upload or transaction broadcast")
    if not settings.live_publish_confirmed:
        return DisabledPublisher("portal mode requested but irreversible-live confirmation is absent")
    if not (settings.robinhood_wss_url or settings.robinhood_http_url):
        return DisabledPublisher("portal mode requested but transaction RPC is absent")
    if not settings.wallet_keystore_password:
        return DisabledPublisher("portal mode requested but wallet vault password is absent")
    if not Path(settings.wallet_registry_path).is_file():
        return DisabledPublisher("portal mode requested but encrypted wallet registry is absent")
    return PortalPublisher(settings)
