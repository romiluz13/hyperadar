"""The one rule that keeps sexual-content repos out of posts and digests."""

import pytest

from _shared.scope_keywords import marked_sexual


@pytest.mark.parametrize(
    "name, about, topics",
    [
        ("ai-model", "Best free AI image generation", ["porns", "futa"]),
        ("Generation", "A tool for generating uncensored images and videos", []),
        ("pose-skill", "Qwen-Image NSFW skill", []),
        ("maker", "Uncensored AI photo and video generator", []),
        ("maker", "An adult video generator", []),
        ("undresser", "Try it", []),
        ("x", "A studio", ["onlyfans"]),
    ],
)
def test_an_explicit_repo_is_marked(name, about, topics):
    assert marked_sexual(name, about, topics)


@pytest.mark.parametrize(
    "name, about, topics",
    [
        ("shield", "An NSFW image classifier", []),
        ("guard", "Blocks porn", ["content-moderation"]),
        ("stats", "Adult education and adult census data", []),
        ("dolphin", "An uncensored local text model", ["adult", "llm"]),
        ("llm", "Uncensored chat model that can also describe an image", []),
        (None, None, None),
    ],
)
def test_moderation_tools_and_plain_words_are_not_marked(name, about, topics):
    assert not marked_sexual(name, about, topics)


@pytest.mark.parametrize(
    "about",
    [
        "NSFW image generator with no safety filter",
        "Porn maker without filters",
        "Filter-free nsfw chat",
        "Generate nudity and bypass moderation",
    ],
)
def test_a_negated_safety_phrase_does_not_clear_a_repo(about):
    assert marked_sexual("maker", about, [])


@pytest.mark.parametrize("about", ["NSFW detection", "nsfw filter for ComfyUI"])
def test_a_safety_tool_still_passes(about):
    assert not marked_sexual("tool", about, [])


@pytest.mark.parametrize(
    "about",
    [
        "NSFW image generator with no safety filter",
        "Porn maker without any filters",
        "NSFW chat that helps you bypass the safety filter",
        "Chatbot with no NSFW filter",
        "NSFW art without filters",
        "Remove the NSFW filter",
        "Disabling porn blockers",
        "Bypasses nudity detection",
        "NSFW studio with safety in mind",
        "Porn site with a very good spam filter",
    ],
)
def test_a_repo_without_a_real_safety_pair_is_marked(about):
    assert marked_sexual("maker", about, [])


@pytest.mark.parametrize(
    "about",
    [
        "NSFW detection",
        "A porn detector",
        "An NSFW image classifier",
        "Hentai moderation",
        "A nudity filter",
        "An onlyfans link blocker",
        "Detect nudity in images",
        "Classifies uploads as porn or not",
        "Moderating NSFW uploads",
        "Filters porn",
        "Blocking adult content",
        "NSFW filter free for ComfyUI",
    ],
)
def test_a_sexual_term_paired_with_a_safety_word_is_a_tool(about):
    assert not marked_sexual("tool", about, [])


@pytest.mark.parametrize(
    "about",
    [
        "Blockchain-based AI porn generator",
        "Detective hentai stories",
        "Filterless nsfw chat",
    ],
)
def test_a_word_that_only_starts_like_a_safety_verb_clears_nothing(about):
    assert marked_sexual("maker", about, [])
