"""What the hidden console may show (tap.py)."""
import unittest

from tap import Tap, shown


class Shown(unittest.TestCase):
    def test_secrets_are_not_shown(self):
        self.assertEqual(shown('{"state": "on", "auth_token": "abc", "wifi": {"password": "hunter2"}}'),
                         '{"state": "on", "auth_token": "(not shown)", "wifi": {"password": "(not shown)"}}')
        self.assertEqual(shown("token=abc"), "(not shown)")
        self.assertEqual(shown({"text": "my password is x"}), '{"text": "(not shown)"}')
        self.assertNotIn("1234", shown('{"doorPin": "1234"}'))

    def test_long_ones_are_cut(self):
        self.assertEqual(len(shown("x" * 5000)), 220)


class Listening(unittest.TestCase):
    def test_messages_are_only_collected_while_somebody_looks(self):
        tap, got = Tap(lambda: 5), []
        tap.add("hear", "a/b", "1")
        stop = tap.listen(got.append)
        tap.add("hear", "a/b", "2")
        tap.add("hold", "gate", "a car", "said 2 minutes ago")
        stop()
        tap.add("hear", "a/b", "3")
        self.assertEqual([x["b"] for x in got], ["2", "a car"])
        self.assertEqual(tap.heard, 3)
        self.assertEqual(tap.recent(), [{"at": 5, "k": "hold", "a": "gate", "b": "a car", "why": "said 2 minutes ago"}])

    def test_it_never_raises(self):
        tap = Tap()
        tap.listen(lambda line: 1 / 0)
        tap.add("say", "x", "y")

    def test_a_secret_topic_hides_its_payload(self):
        tap, got = Tap(), []
        tap.listen(got.append)
        tap.add("hear", "home/router/password", "hunter2")
        self.assertEqual(got[0]["b"], "(not shown)")


if __name__ == "__main__":
    unittest.main()
