import unittest
from datetime import datetime, timedelta, timezone

from options_core import FXOptionContract, FXOptionQuote, garman_kohlhagen, inspect_contract
from execution_control import emergency_disconnect, execution_permitted, status


class OptionsCoreTests(unittest.TestCase):
    def setUp(self):
        self.contract = FXOptionContract(
            contract_id="DEMO-EURUSD-C-110",
            provider="TEST_FIXTURE_NOT_LIVE",
            underlying="EUR/USD",
            option_type="CALL",
            strike=1.10,
            expiry=datetime.now(timezone.utc) + timedelta(days=30),
            notional=10000,
        )
        self.quote = FXOptionQuote(
            contract_id=self.contract.contract_id,
            bid=0.02,
            ask=0.021,
            observed_at=datetime.now(timezone.utc),
            source="TEST_FIXTURE_NOT_LIVE",
        )

    def test_garman_kohlhagen_returns_positive_call(self):
        result = garman_kohlhagen(1.10, 1.10, 30/365, 0.03, 0.02, 0.12, "CALL")
        self.assertGreater(result["theoretical_value"], 0)
        self.assertGreater(result["gamma"], 0)

    def test_fresh_quote_is_inspected(self):
        result = inspect_contract(self.contract, self.quote)
        self.assertEqual(result["quote_status"], "FRESH")
        self.assertEqual(result["signal_status"], "NOT_EVALUATED")

    def test_stale_quote_is_rejected(self):
        stale = FXOptionQuote(
            self.contract.contract_id, 0.02, 0.021,
            datetime.now(timezone.utc) - timedelta(minutes=2),
            "TEST_FIXTURE_NOT_LIVE",
        )
        with self.assertRaises(ValueError):
            inspect_contract(self.contract, stale, max_quote_age_seconds=30)

    def test_execution_is_off_and_fail_closed(self):
        state = emergency_disconnect("unit-test")
        self.assertFalse(state["automatic_execution_enabled"])
        self.assertFalse(execution_permitted(
            user_confirmed=True, broker_connected=True, risk_checks_passed=True
        ))


if __name__ == "__main__":
    unittest.main()
