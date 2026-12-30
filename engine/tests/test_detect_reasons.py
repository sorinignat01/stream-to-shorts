"""detect.py: il motivo "chat xN" e' un multiplo vero della media della diretta, non un conteggio grezzo.
Uso: .venv/bin/python -m unittest discover -s engine/tests"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import detect  # noqa: E402


class ChatReason(unittest.TestCase):
    def test_ratio_against_stream_median(self):
        self.assertEqual(detect.chat_reason(40, [8, 10, 12, 10]), "chat x4.0")

    def test_quiet_chat_says_count_not_fake_multiple(self):
        self.assertEqual(detect.chat_reason(310, [0, 0, 0.4, 310]), "chat 310 msg in 5 s")
        self.assertEqual(detect.chat_reason(3, []), "chat 3 msg in 5 s")


if __name__ == "__main__":
    unittest.main()
