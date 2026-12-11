import importlib.util
import sys
import types
import unittest
from unittest.mock import MagicMock, patch


def _install_missing_optional_stubs() -> None:
    if "aiohttp" not in sys.modules and importlib.util.find_spec("aiohttp") is None:
        aiohttp_mod = types.ModuleType("aiohttp")
        aiohttp_mod.ClientSession = MagicMock
        aiohttp_mod.ClientTimeout = MagicMock
        sys.modules["aiohttp"] = aiohttp_mod
    if "web3" not in sys.modules and importlib.util.find_spec("web3") is None:
        web3_mod = types.ModuleType("web3")

        class _StubWeb3:
            HTTPProvider = MagicMock()

            @staticmethod
            def to_checksum_address(addr):
                return addr

            @staticmethod
            def to_hex(val):
                if isinstance(val, (bytes, bytearray)):
                    return "0x" + bytes(val).hex()
                return str(val)

            def __init__(self, *a, **kw):
                self.middleware_onion = MagicMock()
                self.eth = MagicMock()

        web3_mod.Web3 = _StubWeb3
        mw_mod = types.ModuleType("web3.middleware")
        mw_mod.ExtraDataToPOAMiddleware = object()
        sys.modules["web3"] = web3_mod
        sys.modules["web3.middleware"] = mw_mod


_install_missing_optional_stubs()

import bot.redeemer as redeemer_mod


class TestRedeemerGasCapSkip(unittest.TestCase):
    def _configure_w3(self, mock_w3_cls, *, gas_price_wei: int):
        w3_instance = MagicMock()
        mock_w3_cls.return_value = w3_instance
        mock_w3_cls.to_checksum_address.side_effect = lambda addr: addr
        mock_w3_cls.to_hex.side_effect = (
            lambda val: "0x" + bytes(val).hex()
            if isinstance(val, (bytes, bytearray))
            else str(val)
        )
        w3_instance.eth.gas_price = gas_price_wei
        w3_instance.eth.get_transaction_count.return_value = 0

        mock_ctf = MagicMock()
        mock_ctf.functions.redeemPositions.return_value._encode_transaction_data.return_value = b"\x01"
        mock_safe = MagicMock()
        mock_safe.functions.nonce.return_value.call.return_value = 0
        mock_safe.functions.getTransactionHash.return_value.call.return_value = b"\xab" * 32
        mock_safe.functions.execTransaction.return_value.estimate_gas.return_value = 100_000
        mock_safe.functions.execTransaction.return_value.build_transaction.return_value = {}
        w3_instance.eth.contract.side_effect = [mock_ctf, mock_safe]

        success_log = MagicMock()
        success_log.topics = [redeemer_mod.EXEC_SUCCESS_TOPIC]
        receipt = MagicMock()
        receipt.status = 1
        receipt.logs = [success_log]
        receipt.gasUsed = 120_000
        w3_instance.eth.account.sign_transaction.return_value.raw_transaction = b"\x02"
        w3_instance.eth.send_raw_transaction.return_value = b"\x03" * 32
        w3_instance.eth.wait_for_transaction_receipt.return_value = receipt
        return w3_instance

    def test_redeem_all_does_not_mark_redeemed_when_gas_exceeds_cap_and_retries_later(self) -> None:
        redeemer = redeemer_mod.Redeemer(
            private_key="0x" + "ab" * 32,
            proxy_address="0x" + "cd" * 20,
            chain_id=137,
            rpc_url="https://polygon-rpc.com",
        )
        position = {
            "conditionId": "0x" + "aa" * 32,
            "slug": "will-it-rain",
            "size": 12.5,
            "redeemable": True,
        }

        with (
            patch.object(redeemer_mod, "Web3") as mock_w3_cls,
            patch.object(redeemer_mod, "MAX_GAS_GWEI", 150.0),
            patch.object(redeemer_mod, "record_order") as mock_record_order,
            patch.object(redeemer_mod.time, "sleep"),
        ):
            w3_high = self._configure_w3(mock_w3_cls, gas_price_wei=200_000_000_000)
            redeemer._redeem_all([position])

            w3_high.eth.send_raw_transaction.assert_not_called()
            self.assertNotIn(position["conditionId"], redeemer._redeemed)
            self.assertEqual(redeemer._failed_attempts.get(position["conditionId"], 0), 0)
            mock_record_order.assert_not_called()

            to_redeem = [
                p
                for p in [position]
                if p.get("conditionId")
                and p["conditionId"] not in redeemer._redeemed
                and redeemer._failed_attempts.get(p["conditionId"], 0) < redeemer_mod.MAX_RETRIES
            ]
            self.assertEqual(len(to_redeem), 1)

            w3_normal = self._configure_w3(mock_w3_cls, gas_price_wei=30_000_000_000)
            redeemer._redeem_all(to_redeem)

            w3_normal.eth.send_raw_transaction.assert_called_once()
            self.assertIn(position["conditionId"], redeemer._redeemed)
            mock_record_order.assert_called_once()
            self.assertEqual(mock_record_order.call_args.kwargs["action"], "redeem")


if __name__ == "__main__":
    unittest.main()
