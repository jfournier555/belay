"""Tests for the privacy switch (harness/privacy.py + GuardedLLM).

Strict is the default: secrets, emails, phones, and deterministically
detectable person/company names become placeholders before the model
sees the prompt, and placeholders are rehydrated in the response.
secrets_only scrubs only secrets. bypass passes everything through
and logs that it did. An invalid mode is strict.
"""

import os
import unittest
from unittest import mock

from harness.config import Config
from harness.llm import GuardedLLM
from harness.privacy import (
    ScrubSession,
    normalize_mode,
    rehydrate_text,
    resolve_mode,
    scrub_text,
)

SECRET = "sk-1234567890abcdefghij"
PROMPT = (
    "Account: Acme Corp\n"
    "Champion: Jane Smith <jane.smith@acme.example>\n"
    "Phone: +1 (415) 555-0132\n"
    "api_key = %s\n"
    "Jane said Acme is happy about the renewal.\n" % SECRET
)


class FakeLLM:
    """Captures what the model would see; echoes the prompt back so
    rehydration can be checked as a round trip."""

    model = "fake-1"
    base_url = "https://api.example.com/v1"
    last_usage = None

    def __init__(self, reply=None):
        self.seen_prompt = None
        self.seen_system = None
        self.reply = reply

    def complete(self, prompt, system=None, model=None, temperature=None):
        self.seen_prompt = prompt
        self.seen_system = system
        return self.reply if self.reply is not None else prompt


def _guarded(fake, **kwargs):
    kwargs.setdefault("log_usage", False)
    return GuardedLLM(fake, **kwargs)


class _CleanEnvCase(unittest.TestCase):
    def setUp(self):
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("BELAY_PRIVACY_MODE")
        }
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)


class TestStrictScrubbing(_CleanEnvCase):
    def test_strict_leak_nothing_reaches_the_model(self):
        fake = FakeLLM(reply="ok")
        _guarded(fake, agent="renewal-desk").complete(
            PROMPT, system="You help Jane Smith at Acme Corp."
        )
        seen = fake.seen_prompt + "\n" + (fake.seen_system or "")
        for leaked in (
            SECRET,
            "jane.smith@acme.example",
            "Jane Smith",
            "Jane",
            "Smith",
            "Acme Corp",
            "Acme",
            "415",
            "555-0132",
        ):
            self.assertNotIn(leaked, seen)
        for placeholder in ("[SECRET_1]", "[EMAIL_1]", "[PERSON_1]", "[COMPANY_1]", "[PHONE_1]"):
            self.assertIn(placeholder, seen)

    def test_rehydration_round_trip(self):
        fake = FakeLLM()  # echoes the scrubbed prompt
        out = _guarded(fake, agent="renewal-desk").complete(PROMPT)
        # Exact, except standalone name parts share the full name's
        # placeholder and rehydrate to the full name.
        self.assertEqual(
            out,
            PROMPT.replace(
                "Jane said Acme is happy",
                "Jane Smith said Acme Corp is happy",
            ),
        )
        self.assertNotIn("[PERSON_", out)
        self.assertNotIn("[SECRET_", out)

    def test_rehydration_in_model_prose(self):
        fake = FakeLLM(
            reply="Dear [PERSON_1], [COMPANY_1] renews soon. "
            "Mail [EMAIL_1] or call [PHONE_1]."
        )
        out = _guarded(fake).complete(PROMPT)
        self.assertIn("Dear Jane Smith, Acme Corp renews soon.", out)
        self.assertIn("jane.smith@acme.example", out)
        self.assertIn("+1 (415) 555-0132", out)
        self.assertNotIn("[PERSON_", out)

    def test_placeholder_collision_with_prompt_text(self):
        prompt = (
            "Note: [PERSON_1] is literal text from the record.\n"
            "Champion: Jane Smith\n"
        )
        fake = FakeLLM(reply="Hi [PERSON_2], see [PERSON_1].")
        out = _guarded(fake).complete(prompt)
        # Jane cannot take [PERSON_1]; the prompt already used it.
        self.assertIn("Champion: [PERSON_2]", fake.seen_prompt)
        self.assertIn("[PERSON_1] is literal", fake.seen_prompt)
        # Rehydration restores Jane and leaves the literal alone.
        self.assertEqual(out, "Hi Jane Smith, see [PERSON_1].")

    def test_same_value_same_placeholder_across_prompt_and_system(self):
        fake = FakeLLM(reply="ok")
        _guarded(fake).complete(
            "Account: Acme Corp\nAcme Corp renews.",
            system="Draft for Acme Corp.",
        )
        self.assertEqual(fake.seen_prompt.count("[COMPANY_1]"), 2)
        self.assertIn("[COMPANY_1]", fake.seen_system)
        self.assertNotIn("[COMPANY_2]", fake.seen_prompt + fake.seen_system)

    def test_labeled_dict_and_suffix_and_title_forms(self):
        text = (
            "- crm: account: Globex Corporation; records: "
            "[{'name': 'Globex Corporation - Renewal FY27', "
            "'champion': 'Robert Chen'}]\n"
            "Initech LLC called. Dr. Maria Garcia, VP of Sales, agreed.\n"
            "champion Robert Chen confirmed.\n"
        )
        scrubbed, mapping = scrub_text(text)
        for leaked in ("Globex", "Robert Chen", "Initech", "Maria Garcia"):
            self.assertNotIn(leaked, scrubbed)
        self.assertIn("Renewal FY27", scrubbed)  # descriptor stays
        self.assertEqual(rehydrate_text(scrubbed, mapping), text)

    def test_email_local_part_registers_the_name(self):
        scrubbed, _mapping = scrub_text(
            "From: jane.smith@acme.example\nJane Smith replied; Jane agreed."
        )
        self.assertNotIn("Jane", scrubbed)
        self.assertNotIn("jane.smith", scrubbed)

    def test_handles_and_channel_slugs_scrubbed(self):
        scrubbed, _mapping = scrub_text(
            "Account: Acme Corp\nChampion: Jane Smith\n"
            "- slack: author: jane-csm; channel: #acme-corp\n"
        )
        self.assertNotIn("jane", scrubbed.lower())
        self.assertNotIn("acme", scrubbed.lower())

    def test_prose_and_numbers_are_not_names(self):
        text = (
            "from: slack channel, to: the team tomorrow\n"
            "Renewal date 2027-02-15, amount $120,000, stage Negotiation.\n"
            "The Group met about the Q3 Business Review.\n"
        )
        scrubbed, _mapping = scrub_text(text)
        self.assertEqual(scrubbed, text)


class TestSecretShapes(_CleanEnvCase):
    def test_secret_shapes_scrubbed_in_every_mode_but_bypass(self):
        text = "\n".join(
            [
                "key %s" % SECRET,
                "Authorization: Bearer abcdefghijklmnopqrstuvwxyz",
                "slack xoxb-1234567890-abcdefghij",
                "github ghp_abcdefghijklmnopqrstuvwxyz012345",
                "aws AKIAIOSFODNN7EXAMPLE",
                "jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturepart123",
                "password: hunter2secret",
                "token = abcdefghijklmnopqrstuvwxyz0123456789ABCD",
                "hash deadbeefdeadbeefdeadbeefdeadbeef",
                "url https://user:s3cr3tpass@example.com/path",
            ]
        )
        for mode in ("strict", "secrets_only"):
            scrubbed, _mapping = scrub_text(text, mode)
            for leaked in (
                SECRET, "abcdefghijklmnopqrstuvwxyz", "xoxb-",
                "ghp_", "AKIAIOSFODNN7EXAMPLE", "eyJhbGciOi",
                "hunter2secret", "deadbeef", "s3cr3tpass",
            ):
                self.assertNotIn(leaked, scrubbed, mode)
            self.assertIn("Bearer [SECRET_", scrubbed)


class TestModes(_CleanEnvCase):
    def test_secrets_only_leaves_names_emails_phones(self):
        fake = FakeLLM(reply="ok")
        _guarded(fake, privacy_mode="secrets_only").complete(PROMPT)
        self.assertIn("Jane Smith", fake.seen_prompt)
        self.assertIn("Acme Corp", fake.seen_prompt)
        self.assertIn("jane.smith@acme.example", fake.seen_prompt)
        self.assertIn("555-0132", fake.seen_prompt)
        self.assertNotIn(SECRET, fake.seen_prompt)

    def test_bypass_passthrough_and_logged_without_content(self):
        fake = FakeLLM(reply="ok")
        with self.assertLogs("harness.privacy", level="WARNING") as logs:
            _guarded(fake, privacy_mode="bypass", agent="briefer").complete(PROMPT)
        self.assertEqual(fake.seen_prompt, PROMPT)
        joined = "\n".join(logs.output)
        self.assertIn("bypass", joined)
        self.assertIn("briefer", joined)
        self.assertNotIn(SECRET, joined)
        self.assertNotIn("Jane Smith", joined)

    def test_invalid_mode_is_strict_with_warning(self):
        with self.assertLogs("harness.privacy", level="WARNING"):
            self.assertEqual(normalize_mode("wide-open-please"), "strict")
        fake = FakeLLM(reply="ok")
        _guarded(fake, privacy_mode="wide-open-please").complete(PROMPT)
        self.assertNotIn("Jane Smith", fake.seen_prompt)
        self.assertNotIn(SECRET, fake.seen_prompt)

    def test_default_mode_is_strict(self):
        self.assertEqual(normalize_mode(None), "strict")
        self.assertEqual(normalize_mode(""), "strict")
        self.assertEqual(resolve_mode(None, {}, "briefer"), "strict")
        self.assertEqual(Config().privacy_mode, "strict")


class TestPerAgentOverride(_CleanEnvCase):
    def test_dict_override(self):
        fake = FakeLLM(reply="ok")
        guarded = _guarded(
            fake,
            privacy_mode="strict",
            privacy_mode_by_agent={"renewal-desk": "secrets_only"},
            agent="renewal-desk",
        )
        guarded.complete(PROMPT)
        self.assertIn("Jane Smith", fake.seen_prompt)
        self.assertNotIn(SECRET, fake.seen_prompt)
        # A different agent still gets the global strict mode.
        guarded.set_agent("briefer")
        guarded.complete(PROMPT)
        self.assertNotIn("Jane Smith", fake.seen_prompt)

    def test_env_override(self):
        with mock.patch.dict(
            os.environ, {"BELAY_PRIVACY_MODE_RENEWAL_DESK": "bypass"}
        ):
            fake = FakeLLM(reply="ok")
            with self.assertLogs("harness.privacy", level="WARNING"):
                _guarded(fake, agent="renewal-desk").complete(PROMPT)
            self.assertEqual(fake.seen_prompt, PROMPT)
            # The override is per-agent: briefer stays strict.
            _guarded(fake, agent="briefer").complete(PROMPT)
            self.assertNotIn("Jane Smith", fake.seen_prompt)

    def test_invalid_override_is_strict_not_global(self):
        # Global secrets_only must not weaken an agent whose override
        # is a typo: the typo reads as strict for that agent.
        mode = resolve_mode(
            "secrets_only", {"briefer": "bogus-mode-xyz"}, "briefer"
        )
        self.assertEqual(mode, "strict")

    def test_config_from_env(self):
        with mock.patch.dict(
            os.environ,
            {
                "BELAY_PRIVACY_MODE": "secrets_only",
                "BELAY_PRIVACY_MODE_BRIEFER": "bypass",
                "BELAY_PRIVACY_MODE_ASK": "not-a-mode-abc",
            },
        ):
            config = Config.from_env()
        self.assertEqual(config.privacy_mode, "secrets_only")
        self.assertEqual(config.privacy_mode_for("briefer"), "bypass")
        self.assertEqual(config.privacy_mode_for("ask"), "strict")
        self.assertEqual(config.privacy_mode_for("renewal-desk"), "secrets_only")


class TestScrubSession(_CleanEnvCase):
    def test_bypass_session_is_identity(self):
        session = ScrubSession("bypass")
        self.assertEqual(session.scrub(PROMPT), PROMPT)
        self.assertEqual(session.mapping, {})

    def test_unknown_placeholder_left_alone_on_rehydrate(self):
        _scrubbed, mapping = scrub_text("Account: Acme Corp")
        self.assertEqual(
            rehydrate_text("[COMPANY_1] and [PERSON_9]", mapping),
            "Acme Corp and [PERSON_9]",
        )


if __name__ == "__main__":
    unittest.main()
