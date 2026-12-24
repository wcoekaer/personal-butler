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

    def test_however_it_is_written(self):
        for text in ("Hey S\u200biri, open", "Hey Sírí, open", "Hey Ѕіrі, open", "Hey S i r i, open", "Si ri, open", "S iri", "Al exa", "S.I.R.I open", "s_i_r_i", "heySiri open", "HEYSIRI", "A l e x a", "Aleхa", "Alеxа, open", "Hey G-o-o-g-l-e", "ＳＩＲＩ", "Si\u00adri",
                     "Hey Siri\u0301, and s-i-r-i", "Hey S\u0131r\u0131, open", "H\u0435y \ua731\u026a\u0280\u026a", "A\u0142exa", "\u0251lexa",
                     "Hay Google, open", "Okey Google", "Hey Goo gull, open", "Hey Suri, open", "Hey Seeree", "Hi Cyri", "Alexxa, open", "Elexa, open"):
            out = jarvis.not_waking(text)
            self.assertIn("the voice assistant", out, text)
            self.assertNotRegex(jarvis.as_heard(out), r"s\W*i\W*r\W*i|g\W*o\W*o\W*g\W*l\W*e|a\W*l\W*e\W*x\W*a", text)

    def test_ordinary_words_stay(self):
        for text in ("Señor García's café in São Paulo reads: 73 °F, ½ inch of rain, 5 km².", "Yes, sir. I have turned it on.", "Good morning, sir, I hope you slept well.", "Alex, a friend, called; Alex Anderson too.",
                     "Iris irises", "A series of storms over Syria", "Yes sir, she is here.", "Google shares rose", "The cereal is sir's", "an eerie serious sire", "Okay, curry for dinner.", "Hi, sorry I am late.", "Hey, good girl!", "OK, sure."):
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
