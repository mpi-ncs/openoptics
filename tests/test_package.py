# Copyright (c) Max-Planck-Gesellschaft zur Förderung der Wissenschaften e.V.
# Developed at the Max Planck Institute for Informatics, Network and Cloud Systems Group
#
# This software is licensed for non-commercial scientific research purposes only.
# License text: Creative Commons NC BY SA 4.0
#
# Tests for openoptics/__init__.py

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))



class TestPackageAll(unittest.TestCase):

    def test_star_import_resolves_every_name(self):
        import openoptics
        namespace = {}
        exec("from openoptics import *", namespace)
        for name in openoptics.__all__:
            self.assertIn(name, namespace)


if __name__ == "__main__":
    unittest.main()
