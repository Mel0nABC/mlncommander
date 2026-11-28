# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
Regression test for the sudo password read (S18).

The pty rewrite keeps the pty open, so a wrong password makes sudo print
"Sorry, try again", re-prompt and wait for input that never arrives. The
read must be bounded, the child must be terminated when the deadline
expires, and every path must close the pty and reap the child.

No real sudo is used: the child is a stub process that speaks the same
password/re-prompt protocol on the pty it inherits.
"""

import os
import subprocess
import sys
import time
import unittest

import gi

gi.require_version("Gtk", "4.0")

from utilities.file_manager import File_manager  # noqa: E402
from utilities.i18n import _ as tr  # noqa: E402


PASSWORD = "correct horse battery staple"

# Reads the password, answers with the marker sudo prints on a bad password
# and then waits forever for a second one.
REPROMPT_STUB = """
import sys
import time

sys.stdin.readline()
sys.stdout.write("[sudo] password for tester: Sorry, try again.\\n")
sys.stdout.write("[sudo] password for tester: ")
sys.stdout.flush()
time.sleep(120)
"""

# Reads the password and then never says anything and never exits.
SILENT_STUB = """
import sys
import time

sys.stdin.readline()
time.sleep(120)
"""

SUCCESS_STUB = """
import sys

line = sys.stdin.readline()
if not line.strip():
    sys.exit(2)
sys.stdout.write("changed\\n")
sys.stdout.flush()
sys.exit(0)
"""

FAILURE_STUB = """
import sys

sys.stdin.readline()
sys.stderr.write("sudo: no tty present and no askpass program specified\\n")
sys.stderr.flush()
sys.exit(1)
"""


class StubSpawn:
    """Stand in for `subprocess.Popen`, keeping the pty the caller opened."""

    def __init__(self, script):
        self.script = script
        self.commands = []
        self.process = None

    def __call__(self, cmd, **kwargs):
        self.commands.append(list(cmd))
        self.process = subprocess.Popen([sys.executable, "-c", self.script], **kwargs)
        return self.process


class BoundedSudoPasswordReadTest(unittest.TestCase):
    def setUp(self):
        self.manager = File_manager()
        self.manager.SUDO_TIMEOUT = 2.0

    def run_sudo(self, stub, argv=("true",)):
        started = time.monotonic()
        result = self.manager.run_with_sudo(
            list(argv), PASSWORD, spawn=stub
        )
        return result, time.monotonic() - started

    def open_fds(self):
        if not os.path.isdir("/proc/self/fd"):
            return None
        return sorted(os.listdir("/proc/self/fd"))

    def assert_child_reaped(self, stub):
        self.assertIsNotNone(stub.process, "no stub child was started")
        self.assertIsNotNone(
            stub.process.poll(),
            "the stub child is still alive after run_with_sudo returned",
        )
        # A reaped process has an exit status, a zombie does not.
        self.assertIsNotNone(stub.process.returncode)

    def test_a_reprompt_ends_as_an_incorrect_password(self):
        stub = StubSpawn(REPROMPT_STUB)

        result, elapsed = self.run_sudo(stub, ("chmod", "u=rwx", "/tmp/x"))

        self.assertEqual(result, {"status": False, "msg": tr("Password incorrecto")})
        self.assertLess(
            elapsed,
            self.manager.SUDO_TIMEOUT + 5.0,
            "the read blocked instead of ending in bounded time",
        )
        self.assert_child_reaped(stub)

    def test_a_reprompt_leaves_no_open_pty_in_the_caller(self):
        stub = StubSpawn(REPROMPT_STUB)
        before = self.open_fds()

        self.run_sudo(stub)

        after = self.open_fds()
        if before is None:
            self.skipTest("/proc/self/fd is not available")
        self.assertEqual(before, after, "the pty descriptors were leaked")

    def test_a_silent_child_is_terminated_when_the_deadline_expires(self):
        stub = StubSpawn(SILENT_STUB)

        result, elapsed = self.run_sudo(stub)

        self.assertFalse(result["status"])
        self.assertLess(
            elapsed,
            self.manager.SUDO_TIMEOUT + 5.0,
            "the deadline did not bound the read",
        )
        self.assertEqual(result["msg"], tr("La operación falló"))
        self.assert_child_reaped(stub)

    def test_a_legitimate_command_still_succeeds(self):
        stub = StubSpawn(SUCCESS_STUB)

        result, elapsed = self.run_sudo(stub)

        self.assertEqual(result, {"status": True, "msg": True})
        self.assertLess(elapsed, self.manager.SUDO_TIMEOUT + 5.0)
        self.assert_child_reaped(stub)

    def test_the_password_never_reaches_the_argument_vector(self):
        stub = StubSpawn(SUCCESS_STUB)

        self.run_sudo(stub, ("chmod", "u=rwx", "/tmp/a b; rm -rf /"))

        self.assertEqual(len(stub.commands), 1)
        command = stub.commands[0]
        self.assertIsInstance(command, list)
        self.assertEqual(command[:4], ["sudo", "-S", "-k", "--"])
        self.assertEqual(
            command[4:], ["chmod", "u=rwx", "/tmp/a b; rm -rf /"]
        )
        for part in command:
            self.assertNotIn(PASSWORD, part)

    def test_a_failure_keeps_its_message_and_never_echoes_the_password(self):
        stub = StubSpawn(FAILURE_STUB)

        result, _ = self.run_sudo(stub, ("chmod", "u=rwx", "/tmp/x"))

        self.assertFalse(result["status"])
        self.assertIn("sudo: no tty present", result["msg"])
        self.assertNotIn(PASSWORD, result["msg"])
        self.assert_child_reaped(stub)


if __name__ == "__main__":
    unittest.main()
