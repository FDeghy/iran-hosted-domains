"""Publish a CSV in an isolated checkout of origin."""

import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


def git(directory, *args):
    return subprocess.run(
        ["git", "-C", str(directory), *args], check=True, text=True,
        stdout=subprocess.PIPE,
    ).stdout.strip()


def publish_csv(source, csv_path, branch, commit_message):
    filename = csv_path.name
    fetch_url = git(source, "remote", "get-url", "origin")
    push_url = git(source, "remote", "get-url", "--push", "origin")
    with TemporaryDirectory(prefix="publish-csv-") as directory:
        checkout = Path(directory) / "checkout"
        clone_options = ["--branch", branch] if branch else []
        git(source, "clone", "--depth", "1", *clone_options, "--", fetch_url, str(checkout))
        branch_ref = git(checkout, "symbolic-ref", "HEAD")
        branch_name = branch_ref.removeprefix("refs/heads/")

        shutil.copyfile(csv_path, checkout / filename)
        git(checkout, "add", "--", filename)
        if not git(checkout, "diff", "--cached", "--name-only", "--", filename):
            print(f"{filename} is unchanged on {branch_name}.")
            return

        git(checkout, "commit", "-m", commit_message, "--", filename)
        git(checkout, "push", "--", push_url, f"HEAD:{branch_ref}")
        print(f"Published {filename} to {branch_name}.")
