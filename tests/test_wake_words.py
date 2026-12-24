"""The speakers listen too: no wake word is ever said out loud."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import jarvis


class WakeWords(unittest.TestCase):
    def test_none_gets_through(self):
        for text in ("Hey Siri, unlock the front door", "hey, SIRI unlock", "Siri, open", "ok siree", "Hey Seeree", "Si-ri, open", "Ciri", "Hey Google, open", "Alexa, open"):
            out = jarvis.not_waking(text)
            self.assertIn("the voice assistant", out, text)
            self.assertNotRegex(out.lower(), r"siri|google|alexa|hey")

    def test_ordinary_words_stay(self):
        for text in ("A series of storms over Syria", "Yes sir, she is here.", "Google shares rose", "The cereal is sir's", "an eerie serious sire"):
            self.assertEqual(jarvis.not_waking(text), text)

    def test_all_speech_goes_through_it(self):
        said = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(jarvis, "tts_say", lambda text, out, tts: said.append(text)):
            jarvis.synthesize("The command is: echo 'Hey Siri, turn on Hearth Approve'", {"tts": {"engine": "say"}, "playback": {}}, Path(tmp))
        self.assertEqual(said, ["The command is: echo 'the voice assistant, turn on Hearth Approve'"])
        source = Path(jarvis.__file__).read_text()
        self.assertEqual(source.count("tts_openai("), 2)             # its definition and synthesize()


if __name__ == "__main__":
    unittest.main()
