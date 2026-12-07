import os
import unittest

from frigate.log import LogPipe


class TestLogPipe(unittest.TestCase):
    def test_survives_non_utf8_output(self):
        pipe = LogPipe("test.logpipe")
        os.write(pipe.fileno(), b"cuInit(0) failed -> \x80\xd3\xf1?CX:\n")
        os.write(pipe.fileno(), b"next line\n")
        pipe.close()
        pipe.join(timeout=5)

        self.assertFalse(pipe.is_alive())
        self.assertEqual(
            list(pipe.deque),
            ["cuInit(0) failed -> ���?CX:", "next line"],
        )


if __name__ == "__main__":
    unittest.main()
