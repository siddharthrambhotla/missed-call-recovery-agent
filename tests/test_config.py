"""Configuration comes from the environment and nothing else."""
from __future__ import annotations

import unittest

from missed_call_agent.config import Config
from missed_call_agent.store import SQLiteStore, make_store


class ConfigTests(unittest.TestCase):
    def test_defaults_need_no_environment(self) -> None:
        config = Config.from_env({})
        self.assertEqual(config.database_url, "sqlite:///agent.db")
        self.assertEqual(config.messaging, "console")
        self.assertEqual(config.calendar, "local")
        self.assertEqual(config.validate(), [])

    def test_values_are_read_from_the_environment(self) -> None:
        config = Config.from_env(
            {
                "BUSINESS_NAME": "Northside Physio",
                "MESSAGING_CHANNEL": "twilio",
                "TWILIO_ACCOUNT_SID": "AC1",
                "TWILIO_AUTH_TOKEN": "token",
                "TWILIO_FROM_NUMBER": "+15550000001",
                "REMINDER_LEAD_HOURS": "48",
                "PORT": "9000",
            }
        )
        self.assertEqual(config.business_name, "Northside Physio")
        self.assertEqual(config.reminder_lead_hours, 48)
        self.assertEqual(config.port, 9000)
        self.assertEqual(config.validate(), [])

    def test_missing_twilio_credentials_are_reported(self) -> None:
        config = Config.from_env({"MESSAGING_CHANNEL": "twilio"})
        problems = config.validate()
        self.assertEqual(len(problems), 3)
        self.assertTrue(any("TWILIO_ACCOUNT_SID" in problem for problem in problems))

    def test_missing_whatsapp_credentials_are_reported(self) -> None:
        config = Config.from_env({"MESSAGING_CHANNEL": "whatsapp"})
        self.assertTrue(any("WHATSAPP_TOKEN" in problem for problem in Config.validate(config)))

    def test_missing_google_credentials_are_reported(self) -> None:
        config = Config.from_env({"CALENDAR": "google"})
        problems = config.validate()
        self.assertTrue(any("GOOGLE_REFRESH_TOKEN" in problem for problem in problems))


class StoreFactoryTests(unittest.TestCase):
    def test_memory_url(self) -> None:
        store = make_store("sqlite:///:memory:")
        self.assertIsInstance(store, SQLiteStore)
        self.assertEqual(store.dialect, "sqlite")

    def test_file_url(self) -> None:
        import tempfile

        with tempfile.NamedTemporaryFile(suffix=".db") as handle:
            store = make_store(f"sqlite:///{handle.name}")
            self.assertIsInstance(store, SQLiteStore)
            store.close()


if __name__ == "__main__":
    unittest.main()
