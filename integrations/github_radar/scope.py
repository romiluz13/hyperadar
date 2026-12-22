"""The scope filter: which trending repos are AI or developer tools (ADR 0007).

These word rules decide only when the value judge is off or down, finds nothing
worth sending or could not read the repo (ADR 0010); ``hard_drop_reason``
always applies. A repo stays when an AI/dev-tools keyword appears in its topics or About line,
or two distinct ones in its README excerpt. Lists, courses and guides go even when they are
about AI.
Keywords match whole words, so "Email" is not "ai".
"""

import re

from _shared.scope_keywords import (
    hn_on_topic,
    is_awesome_list,
    marked_sexual,
    scope_words,
)

OFF_SCOPE = "off-scope: no AI/dev-tools keyword in topics, description or README"

# An About line that opens with a versioned licence title, as in
# "... License (XYZ-1.0)": the repo is the licence text, not a licence tool.
_LICENCE_RE = re.compile(
    r"^[^.:,;]{0,60}\blicen[sc]e\s*(?:\([\w.-]*\d[\w.-]*\)|version \d)",
    re.IGNORECASE,
)
# "Of course" is English, not a course.
_COURSE_RE = re.compile(
    r"\b(tutorial|interview|course|roadmap|guide)s?\b(?<!\bof course)"
)


def hard_drop_reason(slug: str, description: str, topics: list[str]) -> str | None:
    """The rules no judgement overrides: sexual content and awesome-* lists."""
    name = slug.rsplit("/", 1)[-1].lower()
    if marked_sexual(name, description, topics):
        return "sexual content"
    if is_awesome_list(name):
        return "list: an awesome-* repo"
    return None


def drop_reason(
    slug: str, description: str, topics: list[str], readme: str = ""
) -> str | None:
    """Why a repo is out of scope, or None when it stays.

    Lists, courses and guides are judged on the repo name, description and topics.
    Returns ``OFF_SCOPE`` when no keyword matched, so a caller that has not
    read the README yet can read it and ask again.
    """
    hard = hard_drop_reason(slug, description, topics)
    if hard:
        return hard
    name = slug.rsplit("/", 1)[-1].lower()
    about = " ".join([scope_words(description), *map(scope_words, topics)])
    course = _COURSE_RE.search(f"{scope_words(name)} {about}")
    if course:
        return f"list or course: '{course.group(1)}' in its name, description or topics"
    if not topics and _LICENCE_RE.search(description):
        return "licence: a licence text, not a tool"
    if hn_on_topic(about, readme):
        return None
    return OFF_SCOPE
