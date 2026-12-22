"""The AI and dev-tools scope keywords, shared by every gate.

github_radar keeps a trending repo only when one of these appears in its text.
The daily digest keeps a Show HN post when one is in its title or two distinct
ones are in its story, and github_radar reads a README the same way. Keywords match whole words after ``scope_words``
lowercases the text and splits ``-_./``, so "Email" is not "ai" and
"AI-powered" is.
"""

import re

_KEYWORDS = (
    r"ai|ml|llms?|gpt|chatgpt|openai|anthropic|claude|gemini|copilot|codex|deepseek|mcp|rag"
    r"|agents?|agentic|chatbots?|prompts?|inference|embeddings?|vectors?|neural"
    r"|transformers?|diffusion|multimodal|generative|fine[ -]tun(?:e|ed|ing)"
    r"|(?:large )?language models?|machine learning|deep learning"
    r"|developers?|devtools?|dev tools?|cli|sdk|ide|coding|codebase|code review"
    r"|code editor|compilers?|debuggers?|terminal|programming"
    r"|visual studio code|vscode|vs code"
)
_KEYWORD_RE = re.compile(rf"\b(?:{_KEYWORDS})\b")
HN_STORY_MIN_KEYWORDS = 2


# Explicit terms only: plain "adult" hits census and education repos, plain
# "uncensored" hits local models developers want.
_SEXUAL_RE = re.compile(
    r"\b(?:nsfw|porn\w*|hentai|futanari|nudity|nudify|undress\w*|onlyfans"
    r"|adult (?:api|content|chat|image|video)s?"
    r"|uncensored(?:\W+\w+){0,2}?\W+(?:image|photo|video)s?)\b"
)
# A safety tool names what it keeps out: the term, then what it is ("NSFW
# detection"), or what it does, then the term ("detects nudity"). A safety word
# anywhere else in the text says nothing.
_SAFETY_NOUN_RE = re.compile(r"detection|detectors?|classifiers?|moderation|filters?|blockers?")
# Spelled out, so "blockchain" and "detective" are no safety verb.
_SAFETY_VERB_RE = re.compile(
    r"detect(?:s|ing|ed|ions?|ors?)?"
    r"|classif(?:y|ies|ying|ied|ications?|iers?)"
    r"|moderat(?:e|es|ing|ed|ion|ors?)"
    r"|filter(?:s|ing|ed)?"
    r"|block(?:s|ing|ed|ers?)?"
)
_NEGATION_RE = re.compile(r"no|without|(?:bypass|remov|disabl)\w*")


def _names_a_safety_tool(words: list[str], start: int, end: int) -> bool:
    """Whether the sexual term at ``words[start:end + 1]`` has a safety pair."""
    pairs = [
        (start, i)
        for i in range(end + 1, min(end + 3, len(words)))
        if _SAFETY_NOUN_RE.fullmatch(words[i])
    ] + [
        (i, end)
        for i in range(max(0, start - 3), start)
        # "filter-free" is the absence of one.
        if _SAFETY_VERB_RE.fullmatch(words[i]) and words[i + 1] != "free"
    ]
    return any(
        not any(map(_NEGATION_RE.fullmatch, words[max(0, first - 2) : last]))
        for first, last in pairs
    )


def marked_sexual(
    name: str | None, about: str | None, topics: list[str] | None
) -> bool:
    """Whether GitHub's name, About line or topics mark a repo as sexual content."""
    marked = False
    for text in (name, about, *(topics or [])):
        words = re.findall(r"\w+", scope_words(text or ""))
        joined = " ".join(words)
        for term in _SEXUAL_RE.finditer(joined):
            start = joined.count(" ", 0, term.start())
            if _names_a_safety_tool(words, start, start + term.group().count(" ")):
                return False
            marked = True
    return marked


def is_awesome_list(name: str) -> bool:
    """Whether a repo's name, without its owner, says it is an awesome-* list."""
    return name.lower() == "awesome" or name.lower().startswith("awesome-")


def scope_words(text: str) -> str:
    return re.sub(r"[-_./]+", " ", text.lower())


def in_scope(text: str) -> bool:
    """Whether an AI or dev-tools keyword appears in ``text``."""
    return bool(_KEYWORD_RE.search(scope_words(text)))


def hn_on_topic(title: str, story_text: str) -> bool:
    """A Show HN post's title names a keyword, or its story names two distinct ones.

    One mention in a story ("with the help of our friend Claude") says how a
    project was built, not what it is. Spellings of one keyword count once.
    """
    found = set(map(_keyword_root, _KEYWORD_RE.findall(scope_words(story_text))))
    return in_scope(title) or len(found) >= HN_STORY_MIN_KEYWORDS


def _keyword_root(match: str) -> str:
    """One root for "dev tools" and "devtools", or "VS Code" and "Visual Studio Code"."""
    joined = match.replace(" ", "").removeprefix("large").removesuffix("s")
    joined = joined.replace("visualstudio", "vs")
    return re.sub(r"tun(?:ed|ing)$", "tune", joined)
