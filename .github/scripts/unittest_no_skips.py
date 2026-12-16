"""``python3 -m unittest``, but skipped tests or no tests at all are a failure.

For CI jobs that install everything their tests need: there, a skip means the
setup broke, and plain unittest would still report OK.
"""
import os
import sys
import unittest

sys.path.insert(0, os.getcwd())
result = unittest.main(module=None, argv=sys.argv, exit=False).result
for test, reason in result.skipped:
    print(f"SKIPPED {test.id()}: {reason}", file=sys.stderr)
if result.testsRun == 0:
    print("No tests were found.", file=sys.stderr)
sys.exit(not result.wasSuccessful() or bool(result.skipped) or result.testsRun == 0)
