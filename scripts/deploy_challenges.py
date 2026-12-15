#!/usr/bin/env python3
"""CLI for deploying challenge.yml folders. The logic lives in CTFd/bulk_upload/deploy.py
(shared with Admin -> Challenges -> Bulk Upload). Needs: python3-requests python3-yaml.

  python3 scripts/deploy_challenges.py "/path/to/Challenges" [--dry-run] [--check] [--state visible]
"""

import os
import runpy

runpy.run_path(
    os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "..",
        "CTFd",
        "bulk_upload",
        "deploy.py",
    ),
    run_name="__main__",
)
