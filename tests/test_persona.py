import tempfile
import unittest
from pathlib import Path

import jarvis


def load(text):
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as f:
        f.write(text)
        f.flush()
        return jarvis.load_config(Path(f.name))


class Persona(unittest.TestCase):
    """`persona:` replaces who is speaking; the rules for spoken text always stay."""

    def test_default_is_the_butler(self):
        text = jarvis.speech_instructions(load("assistant_name: Hearth\n")["llm"])
        self.assertIn("You are Hearth,", text)
        self.assertIn("butler", text)
        self.assertIn("no markdown", text)
        self.assertNotIn("{", text)

    def test_own_persona_replaces_the_butler(self):
        cfg = load("assistant_name: Hearth\nlistener_name: Alex\n"
                   "persona: |\n  You are {assistant}, a gentle friend talking to {listener}.\n")
        text = jarvis.speech_instructions(cfg["llm"])
        self.assertIn("You are Hearth, a gentle friend talking to Alex.", text)
        self.assertNotIn("butler", text)
        self.assertNotIn('"sir"', text)
        self.assertNotIn("British", text)
        self.assertIn("no markdown", text)
        self.assertNotIn("{", text)

    def test_blank_persona_means_the_default(self):
        self.assertIn("butler", jarvis.speech_instructions(load("persona: ''\n")["llm"]))


if __name__ == "__main__":
    unittest.main()
