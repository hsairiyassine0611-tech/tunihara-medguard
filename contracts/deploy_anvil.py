"""Deploy MedGuardTransferLedger.sol to Foundry Anvil (or configured EVM RPC) via Web3.py.

Usage:
    python -m contracts.deploy_anvil --write-env
"""
import argparse
import json
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from web3 import Web3

ROOT_DIR = Path(__file__).resolve().parent.parent
ARTIFACT_PATH = Path(__file__).resolve().parent / "abi" / "MedGuardTransferLedger.json"


def load_contract_artifact() -> dict:
    if not ARTIFACT_PATH.exists():
        raise FileNotFoundError(f"Compiled contract artifact missing: {ARTIFACT_PATH}")
    return json.loads(ARTIFACT_PATH.read_text(encoding="utf-8"))


def deploy_medguard_ledger(rpc_url: str | None = None, private_key: str | None = None) -> dict:
    load_dotenv(ROOT_DIR / ".env")
    rpc_url = rpc_url or os.environ.get("WEB3_RPC_URL", "http://localhost:8545")
    private_key = private_key or os.environ.get("AGENT_PRIVATE_KEY", "")
    if not private_key:
        raise RuntimeError("AGENT_PRIVATE_KEY is required in environment or .env to sign deployment.")

    w3 = Web3(Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": 10}))
    if not w3.is_connected():
        raise ConnectionError(f"Cannot connect to EVM RPC at {rpc_url}")

    artifact = load_contract_artifact()
    account = w3.eth.account.from_key(private_key)
    contract_factory = w3.eth.contract(abi=artifact["abi"], bytecode=artifact["bytecode"])

    tx = contract_factory.constructor().build_transaction(
        {
            "from": account.address,
            "nonce": w3.eth.get_transaction_count(account.address),
            "chainId": w3.eth.chain_id,
            "gasPrice": w3.eth.gas_price,
        }
    )
    signed_tx = w3.eth.account.sign_transaction(tx, private_key=private_key)
    tx_hash = w3.eth.send_raw_transaction(signed_tx.raw_transaction)
    receipt = w3.eth.wait_for_transaction_receipt(tx_hash, timeout=30)

    if receipt["status"] != 1 or not receipt.get("contractAddress"):
        raise RuntimeError(f"Contract deployment failed: status={receipt['status']}")

    contract_address = Web3.to_checksum_address(receipt["contractAddress"])
    if len(w3.eth.get_code(contract_address)) == 0:
        raise RuntimeError(f"No bytecode found at deployed address {contract_address}")

    return {
        "contract_address": contract_address,
        "deployer": account.address,
        "tx_hash": "0x" + receipt["transactionHash"].hex().lstrip("0x"),
        "block_number": receipt["blockNumber"],
        "chain_id": w3.eth.chain_id,
        "gas_used": receipt["gasUsed"],
    }


def update_env_contract_address(contract_address: str, env_path: Path | None = None) -> None:
    env_file = env_path or (ROOT_DIR / ".env")
    if not env_file.exists():
        return
    content = env_file.read_text(encoding="utf-8")
    if re.search(r"^CONTRACT_ADDRESS=", content, flags=re.MULTILINE):
        updated = re.sub(
            r"^CONTRACT_ADDRESS=.*$",
            f"CONTRACT_ADDRESS={contract_address}",
            content,
            flags=re.MULTILINE,
        )
    else:
        updated = content.rstrip() + f"\nCONTRACT_ADDRESS={contract_address}\n"
    env_file.write_text(updated, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Deploy MedGuardTransferLedger to Anvil")
    parser.add_argument("--rpc-url", default=None)
    parser.add_argument("--write-env", action="store_true", help="Write deployed CONTRACT_ADDRESS into .env")
    args = parser.parse_args()

    info = deploy_medguard_ledger(rpc_url=args.rpc_url)
    if args.write_env:
        update_env_contract_address(info["contract_address"])
    print(json.dumps(info, indent=2))


if __name__ == "__main__":
    main()
