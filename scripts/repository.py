"""GitHub identity for current operations and signed-off historical run receipts."""

OWNER = "CY-999"
REPO = "CY-999/PatchLedger"
REPO_ID = 1478942632
ARCHIVE_NAMES = frozenset({REPO, "CY-999/CodingHarness"})


def archive_identity_matches(identity, expected):
    return identity.get("repo") in ARCHIVE_NAMES and {**identity, "repo": REPO} == expected


def original_repository(record):
    return record.get("id") == REPO_ID and record.get("full_name") in ARCHIVE_NAMES


def run_url(run_id):
    return f"https://github.com/{REPO}/actions/runs/{run_id}"
