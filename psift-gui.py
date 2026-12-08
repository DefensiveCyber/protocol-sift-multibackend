#!/usr/bin/env python3
"""Convenience launcher for the protocol-sift multi-backend GUI."""

import sys
from psift_installer.__main__ import main

if __name__ == "__main__":
    sys.exit(main(["gui", *sys.argv[1:]]))
