# RB X Launcher

RB X Launcher monitors user-defined X filtered-stream rules, prepares token metadata from matching posts, assigns manually imported wallets, and can submit launches through the Flap Portal on Robinhood Chain.

The dashboard provides one switch for the X stream and launch worker. The default mode is `dry_run`; live transactions require an explicit environment confirmation.

## Requirements

- Python 3.11+
- An X API bearer token with filtered-stream access
- A Robinhood Chain WSS RPC endpoint
- One or more funded EVM wallets

## Install

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

On Linux, activate the environment with `source .venv/bin/activate`.

## Configure Sources

Edit `hotspot_config.json` and provide your own values for:

- `priority_accounts`
- `monitored_accounts`
- `discovery_accounts`
- `discovery_queries`

Account values are X usernames without the leading `@`. Query values use X filtered-stream syntax. The repository starts with all source lists empty.

`rules.variants_per_post` controls how many distinct imported wallets are assigned to one post. `rules.variant_interval_seconds` controls the spacing between those launches.

## Configure Environment

Create `.secrets/hotspot.env` from `.env.example`, then set:

```dotenv
X_BEARER_TOKEN=your_x_bearer_token
ROBINHOOD_WSS_URL=wss://your-provider.example/ws
LAUNCH_KEYSTORE_PASSWORD=choose_a_strong_password
HOTSPOT_PUBLISH_MODE=dry_run
HOTSPOT_LIVE_CONFIRMATION=
```

Files under `.secrets/` are ignored by Git.

## Import Wallets

Prepare a local CSV with these columns:

```csv
slot,private_key,enabled
wallet-01,0x...,true
wallet-02,0x...,true
```

Import and encrypt the keys:

```powershell
python manage_wallets.py import-csv wallets.csv
python manage_wallets.py list
```

Use `--replace` only when intentionally replacing the existing registry. The importer stores encrypted JSON keyfiles under `.secrets/wallets/` and never prints private keys.

## Run

```powershell
python run_hotspot.py serve
```

Open `http://127.0.0.1:8788`. The dashboard starts in the stopped state; use the main button to start or stop both collection and execution.

To listen on another interface:

```powershell
python run_hotspot.py serve --host 0.0.0.0 --port 8788 --no-open
```

Put authentication and TLS in front of the service before exposing it to a network.

## Live Mode

Review `initial_quote_wei`, `launch_tax_rate_bps`, the Portal address, and the chain ID in `hotspot_config.json`. Then set:

```dotenv
HOTSPOT_PUBLISH_MODE=portal
HOTSPOT_LIVE_CONFIRMATION=I_UNDERSTAND_TOKEN_LAUNCH_IS_IRREVERSIBLE
```

Starting the dashboard runs a preflight that verifies the chain, Portal contract, encrypted wallet files, wallet addresses, and wallet balances. Token creation and initial buys are irreversible on-chain actions.

## Wallet Funding

`fund_wallets.py` can calculate an equalization plan for imported wallets. It performs no transfer unless both `--execute` and the confirmation string are supplied.

```powershell
python fund_wallets.py
python fund_wallets.py --execute --confirmation EQUALIZE_IMPORTED_WALLETS_ON_CHAIN_4663
```

## Tests

```powershell
pip install -r requirements-dev.txt
pytest
```

Use this software at your own risk. Verify every configuration value and test with `dry_run` before enabling live publishing.
