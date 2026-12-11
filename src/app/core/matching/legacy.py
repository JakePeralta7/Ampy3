"""Title and artist matching heuristics for track resolution.

These are generic string-comparison utilities used by the node-graph match
engine.  They have no dependency on any specific media server.
"""

import logging
import re
import unicodedata
from difflib import SequenceMatcher
from typing import Any

logger = logging.getLogger(__name__)

# A title-only match (artist unknown on either side) is weaker evidence than a
# title+artist match, so it is discounted. An exact title still clears the
# default 0.75 threshold (1.0 * 0.85); a loose title match no longer does.
ARTIST_UNKNOWN_TITLE_FACTOR = 0.85

# Durations that disagree by more than 10% (and at least 10s) identify a
# different recording — a live version, outro or intro with a reused title.
DURATION_TOLERANCE_RATIO = 0.10
DURATION_TOLERANCE_MS = 10_000
DURATION_MISMATCH_FACTOR = 0.5

# An exact title by an exact artist identifies the recording on its own.
# YouTube Music reports the music-video length while libraries hold the album
# master, so the same song routinely differs by 20-90 seconds; penalising that
# rejected every correct match. The gate still applies to weaker evidence.
DURATION_BYPASS_TITLE_SCORE = 0.95
DURATION_BYPASS_ARTIST_SCORE = 0.90

# Artist identity. An exact title alone must not admit a different act: the
# candidate score is 0.6 * title + 0.4 * artist, so any artist score of 0.25
# clears 0.70. A shared first name ("Robin S" / "Robin Schulz", character
# ratio 0.74) must stay below that, while real spelling variants ("Destiny's
# Child" / "Destinys Child", 0.97) and credit variants ("Gala" / "Phil Jay,
# Molella, Gala") must keep matching.
ARTIST_CHAR_RATIO_FLOOR = 0.78
ARTIST_SUBSET_SCORE = 0.9
ARTIST_PARTIAL_FACTOR = 0.4


# ─── Unified Text Normalizer ─────────────────────────────────────


def normalize(
    text: str,
    *,
    strip_brackets: bool = False,
    strip_quotes: bool = False,
    collapse_whitespace: bool = False,
) -> str:
    """Unified text normalizer for comparison purposes.

    Performs Unicode quote and dash normalization, lowercasing, and optional
    bracket/quote stripping and whitespace collapsing.

    Tier 1 (strict) comparison form: NFKC normalization, so composed and
    decomposed spellings of the same character (``é`` vs ``e`` + combining
    acute) and compatibility forms (ligatures, fullwidth) compare equal
    before any diacritic folding is considered.  Diacritic stripping is a
    separate, weaker second tier applied by :func:`_match_titles`.
    """
    if not text:
        return ""
    # Unicode normalization (NFKC tier: composed == decomposed)
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\u2018", "'").replace("\u2019", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    text = text.replace("\u2010", "-").replace("\u2011", "-").replace("\u2012", "-")
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    text = text.replace("\u2026", "...")
    if strip_brackets:
        text = re.sub(r"[()\[\]]", "", text)
    if strip_quotes:
        text = re.sub(r"['\"`'']", "", text)
    text = text.lower().strip()
    if collapse_whitespace:
        text = re.sub(r"\s+", " ", text).strip()
    return text


# ─── Legacy Wrappers ─────────────────────────────────────────────


def _normalize_title(title: str) -> str:
    """Normalize a track title for comparison (full Unicode normalization)."""
    return normalize(title)


def _normalize_album(album: str) -> str:
    """Normalize an album name for comparison."""
    return normalize(album)


def _extract_primary_artist(artist: str) -> str:
    if not artist:
        return ""
    return artist.strip()


def _fold_diacritics(text: str) -> str:
    """Second-tier title folding: drop diacritic marks, mirroring artists.

    ``Café`` and ``Cafe`` fold to the same string here even though they
    differ in the strict (NFKC) tier.  Punctuation and spacing are left as
    :func:`normalize` produced them; only combining marks are dropped.
    """
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


# A diacritic-folded equality is weaker evidence than a strict (NFKC)
# equality, so it scores just below it rather than claiming identity.
DIACRITIC_FOLD_TITLE_SCORE = 0.98
DIACRITIC_FOLD_CONTAINMENT_SCORE = 0.83


def _strip_token_punctuation(token: str) -> str:
    """Strip leading/trailing punctuation from a token for comparison.

    This ensures that '(stronger)' and 'stronger' are treated as the same token,
    which handles cases like 'Stronger (What Doesn't Kill You)' vs
    'What Doesn't Kill You (Stronger)' where parentheses attach to words.
    """
    return re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", token)


def _match_titles(search: str, candidate: str) -> float:
    """Return similarity score 0.0-1.0 between two song titles.

    Strategy, in order:
    1. Exact normalized (NFKC) match -> 1.0; containment -> 0.85
    2. Diacritic-folded match (same folding artists get) -> 0.98 / 0.83
    3. Token-level Jaccard similarity with subset boost and punctuation stripping
    """
    s = _normalize_title(search)
    c = _normalize_title(candidate)
    if not s and not c:
        return 1.0
    if not s or not c:
        return 0.0
    if s == c:
        return 1.0
    if s in c or c in s:
        # Containment is weaker than equality: "Intro" is contained in
        # "Intro (Live)", and vice versa. Combined with the title-only factor
        # this lands below the default threshold, so it needs artist support.
        return 0.85

    # Second tier: diacritic folding, applied symmetrically to titles the
    # way _normalize_artist_name already folds artist names.  The strict
    # tier above runs first, so purely-accent differences never outrank an
    # exact spelling match.
    s_folded = _fold_diacritics(s)
    c_folded = _fold_diacritics(c)
    if s_folded == c_folded:
        return DIACRITIC_FOLD_TITLE_SCORE
    if s_folded in c_folded or c_folded in s_folded:
        return DIACRITIC_FOLD_CONTAINMENT_SCORE

    # Strip punctuation from tokens so '(stronger)' == 'stronger'
    s_tokens = {_strip_token_punctuation(t) for t in s.split() if _strip_token_punctuation(t)}
    c_tokens = {_strip_token_punctuation(t) for t in c.split() if _strip_token_punctuation(t)}
    intersection = s_tokens & c_tokens
    union = s_tokens | c_tokens
    jaccard = len(intersection) / len(union) if union else 0.0

    if s_tokens <= c_tokens or c_tokens <= s_tokens:
        return jaccard * 0.9 + 0.1

    return jaccard


def _normalize_artist_name(artist: str) -> str:
    """Normalise an artist name for identity comparison.

    Lowercases, strips accents and apostrophes, and reduces other punctuation
    to single spaces, so "Destiny's Child" == "Destinys Child",
    "Guns N' Roses" == "Guns N Roses" and "Sinéad O'Connor" == "Sinead OConnor".
    """
    if not artist:
        return ""
    text = normalize(artist)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"['\u2018\u2019`]", "", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _artist_similarity(search_artist: str, candidate_artist: str) -> float:
    """Return similarity score 0.0-1.0 between two artist names.

    Strategy, in order:
    1. Identical after normalisation -> 1.0
    2. One name's tokens are a subset of the other's -> 0.9 (multi-artist
       credits like "Gala" / "Phil Jay, Molella, Gala", "The Cranberries" /
       "Cranberries", "P. Diddy" / "Diddy")
    3. Character similarity >= ARTIST_CHAR_RATIO_FLOOR -> that ratio (spelling
       variants such as "Alice DJ" / "Alice Deejay")
    4. Otherwise partial token overlap, capped by ARTIST_PARTIAL_FACTOR so a
       shared first name cannot carry an exact title past the threshold.

    A missing artist on either side scores 0.0: an absent artist is not
    evidence of a match.
    """
    a = _normalize_artist_name(search_artist)
    b = _normalize_artist_name(candidate_artist)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0

    a_tokens = set(a.split())
    b_tokens = set(b.split())
    if a_tokens <= b_tokens or b_tokens <= a_tokens:
        return ARTIST_SUBSET_SCORE

    ratio = SequenceMatcher(None, a, b).ratio()
    if ratio >= ARTIST_CHAR_RATIO_FLOOR:
        return ratio

    intersection = a_tokens & b_tokens
    if intersection:
        overlap = len(intersection) / max(len(a_tokens), len(b_tokens))
        return overlap * ARTIST_PARTIAL_FACTOR

    # Channel names routinely contain the artist name ("thekillersmusic") and
    # share no tokens, so fall back to a weak containment signal.
    for token in a_tokens:
        if len(token) >= 3 and token in b:
            return 0.3
    for token in b_tokens:
        if len(token) >= 3 and token in a:
            return 0.3

    return 0.0


def _durations_conflict(search_duration_ms: int | None, candidate_duration_ms: int | None) -> bool:
    """Whether two known durations identify different recordings."""
    if not search_duration_ms or not candidate_duration_ms:
        return False
    tolerance = max(DURATION_TOLERANCE_MS, int(search_duration_ms * DURATION_TOLERANCE_RATIO))
    return abs(search_duration_ms - candidate_duration_ms) > tolerance


def _best_match(
    search_title: str,
    candidates: list[dict[str, Any]],
    threshold: float = 0.75,
    search_artist: str | None = None,
    title_weight: float = 0.6,
    artist_weight: float = 0.4,
    search_duration_ms: int | None = None,
) -> dict[str, Any] | None:
    """Find the best matching track from a list of candidates.

    When search_artist is provided, uses a combined title + artist
    similarity score to avoid matching the right song by the wrong artist.
    Title-only matches (artist unknown on either side) are discounted, and a
    conflicting duration halves the score unless the title and artist are both
    an exact match (video length vs album length is normal).

    Args:
        search_title: Title to search for
        candidates: List of track dicts with 'title' field
        threshold: Minimum similarity score to consider a match
        search_artist: Optional source artist name for artist-aware matching
        title_weight: Weight for title score when combining (default 0.6)
        artist_weight: Weight for artist score when combining (default 0.4)
        search_duration_ms: Optional source duration used as a sanity gate

    Returns:
        Best matching track dict (with the computed ``score``) if it clears the
        threshold, None otherwise.
    """
    if not search_title or not candidates:
        return None

    best_match = None
    best_score = 0.0

    for candidate in candidates:
        candidate_title = candidate.get("title", "")
        if not candidate_title:
            continue
        title_score = _match_titles(search_title, candidate_title)
        candidate_artist = candidate.get("artist_name", "")
        artist_score = 0.0
        if search_artist and candidate_artist:
            artist_score = _artist_similarity(search_artist, candidate_artist)
            score = title_weight * title_score + artist_weight * artist_score
        else:
            score = title_score * ARTIST_UNKNOWN_TITLE_FACTOR

        if _durations_conflict(search_duration_ms, candidate.get("duration_ms")):
            exact_identity = (
                bool(search_artist)
                and title_score >= DURATION_BYPASS_TITLE_SCORE
                and artist_score >= DURATION_BYPASS_ARTIST_SCORE
            )
            if not exact_identity:
                score *= DURATION_MISMATCH_FACTOR

        if score > best_score:
            best_score = score
            best_match = candidate

    if best_score >= threshold and best_match:
        logger.debug(
            "Matched '%s' -> '%s' score=%.2f",
            search_title,
            best_match.get("title"),
            best_score,
        )
        return {**best_match, "score": round(best_score, 4)}

    return None
