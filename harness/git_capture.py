"""Trusted helper sent on stdin to the existing Linux task container.

This file also runs against a disposable Git fixture in offline tests. It never
interprets an agent command or modifies the task's index, refs or object store.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


MAX_PATCH_BYTES = 4 * 1024 * 1024


def capture(repository, base):
    if not re.fullmatch(r"[a-f0-9]{40}", base):
        raise ValueError("Expected a frozen base commit")
    repository = Path(repository).resolve()
    original = repository / ".git"
    if original.is_symlink() or not original.is_dir():
        raise ValueError("Expected a standalone worktree")
    with tempfile.TemporaryDirectory(prefix="checkpoint-") as scratch:
        temporary = Path(scratch)
        shadow = temporary / "index-repository"
        env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "SystemRoot", "WINDIR") if k in os.environ}
        env.update(HOME=scratch, XDG_CONFIG_HOME=scratch, GIT_CONFIG_NOSYSTEM="1",
                   GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1",
                   LC_ALL="C", GIT_LITERAL_PATHSPECS="1")

        def git(*args, **kwargs):
            return subprocess.check_output(["git", "-c", "core.fsmonitor=false",
                                            "-c", "core.hooksPath=" + str(temporary / "no-hooks"),
                                            *args], cwd=repository, env=env,
                                           stderr=subprocess.DEVNULL, **kwargs)

        head = git("rev-parse", "--verify", "HEAD").decode("ascii").strip()
        original_index = original / "index"
        if not original_index.is_file() or original_index.is_symlink():
            raise ValueError("Task index unavailable")
        git("init", "--quiet", "--bare", str(shadow))
        env.update(GIT_DIR=str(shadow), GIT_WORK_TREE=str(repository),
                   GIT_ALTERNATE_OBJECT_DIRECTORIES=str(original / "objects"))
        # Copy the index so staged additions, deletions, and ordinary untracked
        # files are reflected while the real staging area stays untouched.
        shutil.copyfile(str(original_index), str(shadow / "index"))
        exclude = original / "info" / "exclude"
        if exclude.is_file() and not exclude.is_symlink():
            shutil.copyfile(str(exclude), str(shadow / "info" / "exclude"))
        index = git("ls-files", "--stage", "-v", "-z")
        # Git deliberately does not inspect the worktree for these entries.
        # A checkpoint with such a stamp cannot attest the live file contents.
        if any(entry[:1] != b"H" or entry.split(b"\t", 1)[0].split()[-1] != b"0"
               for entry in index.split(b"\x00") if entry):
            raise ValueError("Unsupported index flags or unmerged paths")
        git("add", "-A", "--", ".")
        with tempfile.TemporaryFile() as diff:
            subprocess.run(["git", "diff", "--cached", "--no-renames", "--no-ext-diff",
                            "--no-textconv", "--binary", "--full-index", base, "--"],
                           cwd=repository, env=env, stdout=diff, stderr=subprocess.DEVNULL, check=True)
            if diff.tell() > MAX_PATCH_BYTES:
                raise ValueError("Candidate exceeds artifact size limit")
            diff.seek(0)
            patch = diff.read().decode("utf-8")
    return {"head": head, "index_sha256": hashlib.sha256(index).hexdigest(), "patch": patch}


if __name__ == "__main__":
    sys.stdout.buffer.write(json.dumps(capture(".", sys.argv[1]), ensure_ascii=True).encode("ascii"))
