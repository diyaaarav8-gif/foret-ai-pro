import unittest
from datetime import datetime, timedelta, timezone

from trade_rules import (
    MAX_TRADE_DURATION_SECONDS,
    trade_exit_deadline,
    validate_trade_duration,
    seconds_until_exit,
)


class FiveMinuteTradeLimitTests(unittest.TestCase):
    def setUp(self):
        self.opened = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)

    def test_holding_deadline_is_at_most_five_minutes(self):
        expiry = self.opened + timedelta(hours=1)
        self.assertEqual(
            trade_exit_deadline(self.opened, expiry),
            self.opened + timedelta(seconds=300),
        )

    def test_earlier_contract_expiry_shortens_holding_time(self):
        expiry = self.opened + timedelta(seconds=90)
        self.assertEqual(trade_exit_deadline(self.opened, expiry), expiry)

    def test_expired_contract_cannot_be_opened(self):
        with self.assertRaises(ValueError):
            trade_exit_deadline(self.opened, self.opened)

    def test_duration_above_five_minutes_is_rejected(self):
        with self.assertRaises(ValueError):
            validate_trade_duration(301)

    def test_duration_of_five_minutes_is_allowed(self):
        self.assertEqual(validate_trade_duration(300), MAX_TRADE_DURATION_SECONDS)

    def test_countdown_reaches_zero_at_deadline(self):
        expiry = self.opened + timedelta(hours=1)
        now = self.opened + timedelta(seconds=300)
        self.assertEqual(seconds_until_exit(self.opened, expiry, now), 0)


if __name__ == "__main__":
    unittest.main()
