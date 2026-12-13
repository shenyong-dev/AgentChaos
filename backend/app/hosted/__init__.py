"""Platform-hosted Agents using personal model credentials."""

import re

PREFIX = "hosted_dialogue:"
MODE = "hosted_byok"
FIXTURE = "hosted-dialogue-v1"
BUSINESS_SNAPSHOT_REASON = "hosted_text_dialogue"
KIND = re.compile(PREFIX + r"[0-9a-f]{32}")
CASE_PREFIX = "hosted_private:" + PREFIX


def is_hosted(kind):
    return isinstance(kind, str) and bool(KIND.fullmatch(kind))


def case_source(kind, owner):
    return f"hosted_private:{kind}:owner:{owner}"


def personal_case(row, owner):
    kind = row.fixture_json.get("adapter_type")
    return (
        row.review_status in ("draft", "approved")
        and row.dataset_split == "dev"
        and row.fixture_json.get("fixture") == FIXTURE
        and is_hosted(kind)
        and row.source == case_source(kind, owner)
    )


def personal_case_query(row, owner):
    pattern = CASE_PREFIX.replace("_", "!_") + "_" * 32 + f":owner:{owner}"
    return (
        row.source.like(pattern, escape="!")
        & row.review_status.in_(("draft", "approved"))
        & (row.dataset_split == "dev")
    )
