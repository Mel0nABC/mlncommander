# SPDX-FileCopyrightText: 2025 Mel0nABC
#
# SPDX-License-Identifier: MIT
"""
Regression test for the sudo password read (S18, S19, S20).

The pty rewrite keeps the pty open, so a wrong password makes sudo ask for
it again and wait for input that never arrives. The read must be bounded,
the re-prompt must be recognised under any user locale (sudo translates
its own messages, so the child is run with a fixed locale), command output
that merely contains a phrase sudo also uses must never look like a
rejection, the child must be terminated when the deadline expires, and
every path must close every descriptor and reap the child.

The fixed locale is for sudo itself: the command it runs must report its
own errors in the user's language again (S20), which the vector does with a
single `env` assignment that a hostile environment value can never turn
into more than one argument.

No real sudo is used: the child is a stub process that speaks the same
password/re-prompt protocol on the pty it inherits.
"""

import os
import subprocess
import sys
import time
import unittest
from unittest import mock

import gi

gi.require_version("Gtk", "4.0")

from utilities.file_manager import File_manager  # noqa: E402
from utilities.i18n import _ as tr  # noqa: E402


PASSWORD = "correct horse battery staple"

# Reads the password, answers with the re-prompt sudo prints on a bad
# password and then waits forever for a second one.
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

# Speaks the localised catalogue unless the child environment is the fixed
# locale this module is expected to enforce: under a Spanish locale sudo says
# "Lo siento, pruebe otra vez." and re-prompts, and that re-prompt is what a
# locale table would miss.
LOCALE_SENSITIVE_REPROMPT_STUB = """
import os
import sys
import time

prompt = "[sudo] password for tester: "
rejected = "Sorry, try again.\\n"
forced = (
    os.environ.get("LC_ALL") == "C"
    and os.environ.get("LANG") == "C"
    and os.environ.get("LANGUAGE") == "C"
)

if not forced:
    prompt = "[sudo] contrase\u00f1a para tester: "
    rejected = "Lo siento, pruebe otra vez.\\n"

sys.stdin.readline()
sys.stdout.write(prompt + rejected + prompt)
sys.stdout.flush()
time.sleep(120)
"""

# A real command that fails with a phrase the old markers matched.
MARKER_IN_OUTPUT_STUB = """
import sys

sys.stdin.readline()
sys.stderr.write(
    "chmod: cannot access 'try again.txt': No such file or directory\\n"
)
sys.stderr.flush()
sys.exit(1)
"""

# The same shape, but the command prints sudo's own prompt line as a name.
# It is still a finished command, never an interactive re-prompt, so the two
# prompt-shaped lines must not be mistaken for a rejection.
PROMPT_IN_OUTPUT_STUB = """
import sys

sys.stdout.write("[sudo] password for tester: ")
sys.stdout.flush()
sys.stdin.readline()
sys.stderr.write(
    "chmod: cannot access '[sudo] password for tester: ': "
    "No such file or directory\\n"
)
sys.stderr.flush()
sys.exit(1)
"""

# Ignores the polite termination, so it has to be killed.
STUBBORN_STUB = """
import signal
import sys
import time

signal.signal(signal.SIGTERM, signal.SIG_IGN)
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
        self.kwargs = []
        self.process = None

    def __call__(self, cmd, **kwargs):
        self.commands.append(list(cmd))
        self.kwargs.append(kwargs)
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

    def test_a_reprompt_in_another_locale_is_still_an_incorrect_password(self):
        stub = StubSpawn(LOCALE_SENSITIVE_REPROMPT_STUB)
        # The user runs the application in Spanish; sudo would answer in
        # Spanish too unless the child locale is forced.
        spanish = {
            "LC_ALL": "es_ES.UTF-8",
            "LANG": "es_ES.UTF-8",
            "LANGUAGE": "es",
        }
        self.manager.SUDO_TIMEOUT = 5.0

        with mock.patch.dict(os.environ, spanish):
            # Resolve the expected wording under the same locale the call
            # runs in, so the assertion is not about the harness locale.
            expected = tr("Password incorrecto")
            result, elapsed = self.run_sudo(
                stub, ("chmod", "u=rwx", "/tmp/x")
            )

        self.assertEqual(result, {"status": False, "msg": expected})
        self.assertLess(
            elapsed,
            self.manager.SUDO_TIMEOUT,
            "the localised re-prompt was not recognised, so the read"
            " waited out the deadline",
        )
        self.assert_child_reaped(stub)

    def test_a_marker_like_phrase_in_the_output_is_not_an_incorrect_password(
        self,
    ):
        stub = StubSpawn(MARKER_IN_OUTPUT_STUB)

        result, elapsed = self.run_sudo(
            stub, ("chmod", "u=rwx", "try again.txt")
        )

        self.assertFalse(result["status"])
        self.assertIn("cannot access", result["msg"])
        self.assertNotEqual(result["msg"], tr("Password incorrecto"))
        self.assertLess(elapsed, self.manager.SUDO_TIMEOUT + 5.0)
        self.assert_child_reaped(stub)

    def test_the_prompt_line_printed_by_a_command_is_not_a_rejection(self):
        stub = StubSpawn(PROMPT_IN_OUTPUT_STUB)

        result, _ = self.run_sudo(
            stub, ("chmod", "u=rwx", "[sudo] password for tester: ")
        )

        self.assertFalse(result["status"])
        self.assertIn("cannot access", result["msg"])
        self.assertNotEqual(result["msg"], tr("Password incorrecto"))
        self.assert_child_reaped(stub)

    def test_a_child_that_ignores_sigterm_is_still_stopped(self):
        stub = StubSpawn(STUBBORN_STUB)
        self.manager.SUDO_TIMEOUT = 1.0
        self.manager.SUDO_KILL_GRACE = 0.5

        result, elapsed = self.run_sudo(stub)

        self.assertFalse(result["status"])
        self.assertLess(
            elapsed,
            self.manager.SUDO_TIMEOUT
            + self.manager.SUDO_KILL_GRACE
            + 5.0,
            "a child that ignores SIGTERM outlived the kill grace",
        )
        self.assert_child_reaped(stub)

    def test_a_spawn_raising_oserror_closes_every_descriptor(self):
        before = self.open_fds()
        if before is None:
            self.skipTest("/proc/self/fd is not available")

        def spawn(cmd, **kwargs):
            raise OSError(13, "Permission denied")

        result = self.manager.run_with_sudo(
            ["true"], PASSWORD, spawn=spawn
        )

        self.assertEqual(result["status"], False)
        self.assertIn("Permission denied", result["msg"])
        self.assertEqual(
            self.open_fds(), before, "the pty descriptors were leaked"
        )

    def test_a_spawn_raising_another_error_closes_every_descriptor(self):
        before = self.open_fds()
        if before is None:
            self.skipTest("/proc/self/fd is not available")

        def spawn(cmd, **kwargs):
            raise Exception("spawn exploded")

        result = self.manager.run_with_sudo(
            ["true"], PASSWORD, spawn=spawn
        )

        self.assertEqual(result["status"], False)
        self.assertIn("spawn exploded", result["msg"])
        self.assertEqual(
            self.open_fds(), before, "the pty descriptors were leaked"
        )

    def test_the_password_never_reaches_the_argument_vector(self):
        stub = StubSpawn(SUCCESS_STUB)

        with mock.patch.dict(os.environ, {"LC_ALL": "es_ES.UTF-8"}):
            self.run_sudo(stub, ("chmod", "u=rwx", "/tmp/a b; rm -rf /"))

        self.assertEqual(len(stub.commands), 1)
        command = stub.commands[0]
        self.assertIsInstance(command, list)
        # S6 stays intact: one argument vector, no shell. S20 only adds the
        # user locale for the command, as a single `env` assignment.
        self.assertEqual(
            command[:6],
            ["sudo", "-S", "-k", "--", "env", "LC_ALL=es_ES.UTF-8"],
        )
        self.assertEqual(
            command[6:], ["chmod", "u=rwx", "/tmp/a b; rm -rf /"]
        )
        for part in command:
            self.assertNotIn(PASSWORD, part)

    def test_the_command_vector_carries_the_user_locale_once(self):
        stub = StubSpawn(SUCCESS_STUB)
        spanish = {
            "LC_ALL": "es_ES.UTF-8",
            "LC_MESSAGES": "es_ES.UTF-8",
            "LANG": "es_ES.UTF-8",
        }

        with mock.patch.dict(os.environ, spanish):
            result, _ = self.run_sudo(
                stub, ("chmod", "u=rwx", "/tmp/x")
            )

        self.assertEqual(result, {"status": True, "msg": True})
        command = stub.commands[0]
        self.assertEqual(
            command[:6],
            ["sudo", "-S", "-k", "--", "env", "LC_ALL=es_ES.UTF-8"],
        )
        self.assertEqual(command[6:], ["chmod", "u=rwx", "/tmp/x"])
        assignments = [
            part for part in command if part.startswith("LC_ALL=")
        ]
        self.assertEqual(
            len(assignments),
            1,
            "the locale assignment must appear exactly once",
        )
        self.assert_child_reaped(stub)

    def test_sudo_itself_keeps_the_untranslated_locale(self):
        stub = StubSpawn(SUCCESS_STUB)
        spanish = {
            "LC_ALL": "es_ES.UTF-8",
            "LC_MESSAGES": "es_ES.UTF-8",
            "LANG": "es_ES.UTF-8",
        }

        with mock.patch.dict(os.environ, spanish):
            self.run_sudo(stub, ("chmod", "u=rwx", "/tmp/x"))

        self.assertEqual(len(stub.kwargs), 1)
        child_env = stub.kwargs[0]["env"]
        for name in ("LC_ALL", "LANG", "LANGUAGE"):
            self.assertEqual(
                child_env.get(name),
                "C",
                "sudo itself must keep answering untranslated",
            )

    def test_a_hostile_locale_value_cannot_become_extra_arguments(self):
        hostile = [
            "es_ES.UTF-8; rm -rf /",
            "es_ES.UTF-8 rm -rf /",
            "es_ES.UTF-8\nrm -rf /",
            "$(id)",
            "`id`",
            "LC_ALL=C es_ES.UTF-8",
            "-i",
            "x" * 200,
        ]

        for value in hostile:
            with self.subTest(value=value):
                stub = StubSpawn(SUCCESS_STUB)

                with mock.patch.dict(os.environ, {"LC_ALL": value}):
                    result, _ = self.run_sudo(
                        stub, ("chmod", "u=rwx", "/tmp/x")
                    )

                self.assertEqual(result, {"status": True, "msg": True})
                command = stub.commands[0]
                # A value that is not one safe token falls back to a fixed
                # locale, so the vector keeps exactly one assignment and
                # one argument per part.
                self.assertEqual(
                    command[:6],
                    ["sudo", "-S", "-k", "--", "env", "LC_ALL=C.UTF-8"],
                )
                self.assertEqual(
                    command[6:], ["chmod", "u=rwx", "/tmp/x"]
                )
                self.assertEqual(
                    len(command),
                    6 + 3,
                    "an environment value split into extra arguments",
                )
                self.assertNotIn("rm", command)
                self.assert_child_reaped(stub)

    def test_a_C_or_unset_locale_adds_no_assignment(self):
        cases = {
            "locale already C": {
                "LC_ALL": "C",
                "LC_MESSAGES": "C",
                "LANG": "C",
            },
            "locale already POSIX": {"LC_ALL": "POSIX"},
            "locale unset": {"LC_ALL": "", "LC_MESSAGES": "", "LANG": ""},
        }

        for label, environment in cases.items():
            with self.subTest(label):
                stub = StubSpawn(SUCCESS_STUB)

                with mock.patch.dict(os.environ, environment):
                    result, _ = self.run_sudo(
                        stub, ("chmod", "u=rwx", "/tmp/x")
                    )

                self.assertEqual(result, {"status": True, "msg": True})
                # No assignment, because sudo's own untranslated locale is
                # already the caller's locale: nothing to restore.
                self.assertEqual(
                    stub.commands[0][4:],
                    ["chmod", "u=rwx", "/tmp/x"],
                )

    def test_a_failure_keeps_its_message_and_never_echoes_the_password(self):
        stub = StubSpawn(FAILURE_STUB)

        result, _ = self.run_sudo(stub, ("chmod", "u=rwx", "/tmp/x"))

        self.assertFalse(result["status"])
        self.assertIn("sudo: no tty present", result["msg"])
        self.assertNotIn(PASSWORD, result["msg"])
        self.assert_child_reaped(stub)


if __name__ == "__main__":
    unittest.main()
