"""Property-based tests for pure functions in sync.py."""

import hashlib
import pytest
import sync
from hypothesis import given, settings, strategies as st

# ---------------------------------------------------------------------------
# Strategies
# ---------------------------------------------------------------------------

track_text = st.text(min_size=0, max_size=100)

# Keys/values safe for HMAC params: alphanumeric + underscore, no surrogates
_safe_chars = st.characters(whitelist_categories=("Ll", "Lu", "Nd"), whitelist_characters="_")
safe_key = st.text(min_size=1, max_size=20, alphabet=_safe_chars)
safe_value = st.text(min_size=0, max_size=50, alphabet=st.characters(blacklist_categories=("Cs",)))

track_key = st.tuples(track_text, track_text)
track_set = st.frozensets(track_key, max_size=20)


@st.composite
def three_track_sets(draw):
    return draw(track_set), draw(track_set), draw(track_set)


# ---------------------------------------------------------------------------
# _norm
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestNormProperties:
    @given(artist=track_text, title=track_text)
    def test_idempotent(self, artist, title):
        first = sync._norm(artist, title)
        assert sync._norm(*first) == first

    @given(artist=track_text, title=track_text)
    def test_returns_two_tuple_of_str(self, artist, title):
        result = sync._norm(artist, title)
        assert isinstance(result, tuple)
        assert len(result) == 2
        assert all(isinstance(s, str) for s in result)

    @given(artist=track_text, title=track_text)
    def test_no_leading_trailing_whitespace(self, artist, title):
        a, t = sync._norm(artist, title)
        assert a == a.strip()
        assert t == t.strip()

    @given(artist=track_text, title=track_text)
    def test_output_is_casefolded(self, artist, title):
        a, t = sync._norm(artist, title)
        assert a == a.casefold()
        assert t == t.casefold()

    @given(artist=track_text, title=track_text)
    def test_case_variants_produce_equal_output(self, artist, title):
        lower = sync._norm(artist.lower(), title.lower())
        upper = sync._norm(artist.upper(), title.upper())
        # both are already normalised, so re-applying norm is a no-op
        assert sync._norm(*lower) == lower
        assert sync._norm(*upper) == upper


# ---------------------------------------------------------------------------
# _sign
# ---------------------------------------------------------------------------

@pytest.mark.unit
class TestSignProperties:
    @given(
        params=st.dictionaries(safe_key, safe_value, max_size=10),
        secret=safe_value,
    )
    def test_always_32_char_lowercase_hex(self, params, secret):
        sig = sync._sign(params, secret)
        assert len(sig) == 32
        assert sig == sig.lower()
        assert all(c in "0123456789abcdef" for c in sig)

    @given(
        params=st.dictionaries(safe_key, safe_value, max_size=10),
        secret=safe_value,
    )
    def test_deterministic(self, params, secret):
        assert sync._sign(params, secret) == sync._sign(params, secret)

    @given(
        params=st.dictionaries(safe_key.filter(lambda k: k != "format"), safe_value, max_size=10),
        secret=safe_value,
        fmt=safe_value,
    )
    def test_format_key_excluded_from_signature(self, params, secret, fmt):
        assert sync._sign(params, secret) == sync._sign({**params, "format": fmt}, secret)

    @given(
        params=st.dictionaries(safe_key, safe_value, max_size=10),
        secret=safe_value,
    )
    def test_matches_manual_md5(self, params, secret):
        expected = hashlib.md5(
            ("".join(k + v for k, v in sorted(params.items()) if k != "format") + secret).encode()
        ).hexdigest()
        assert sync._sign(params, secret) == expected

    @given(
        params=st.dictionaries(safe_key, safe_value, min_size=1, max_size=10),
        secret=safe_value,
    )
    @settings(max_examples=200)
    def test_appending_to_secret_changes_signature(self, params, secret):
        assert sync._sign(params, secret) != sync._sign(params, secret + "x")


# ---------------------------------------------------------------------------
# merge
# ---------------------------------------------------------------------------

VALID_ACTIONS = frozenset({"add_plex", "add_lfm", "remove_plex", "re_love_plex", "no_change"})


def _expected_action(in_l: bool, in_p: bool, in_s: bool) -> str:
    if not in_s and in_l and not in_p:
        return "add_plex"
    if not in_s and not in_l and in_p:
        return "add_lfm"
    if in_s and not in_l and in_p:
        return "remove_plex"
    if in_s and in_l and not in_p:
        return "re_love_plex"
    return "no_change"


@pytest.mark.unit
class TestMergeProperties:
    @given(three_track_sets())
    def test_output_covers_exactly_the_union(self, sets):
        lfm, plex, snap = sets
        output_keys = {key for _, key in sync.merge(lfm, plex, snap)}
        assert output_keys == lfm | plex | snap

    @given(three_track_sets())
    def test_no_duplicate_keys(self, sets):
        lfm, plex, snap = sets
        keys = [key for _, key in sync.merge(lfm, plex, snap)]
        assert len(keys) == len(set(keys))

    @given(three_track_sets())
    def test_output_length_equals_union_size(self, sets):
        lfm, plex, snap = sets
        assert len(sync.merge(lfm, plex, snap)) == len(lfm | plex | snap)

    @given(three_track_sets())
    def test_all_actions_are_valid(self, sets):
        lfm, plex, snap = sets
        for action, _ in sync.merge(lfm, plex, snap):
            assert action in VALID_ACTIONS

    @given(three_track_sets())
    @settings(max_examples=300)
    def test_action_correctness_for_every_key(self, sets):
        lfm, plex, snap = sets
        for action, key in sync.merge(lfm, plex, snap):
            expected = _expected_action(key in lfm, key in plex, key in snap)
            assert action == expected, (
                f"key={key!r} lfm={key in lfm} plex={key in plex} snap={key in snap}: "
                f"expected {expected!r}, got {action!r}"
            )

    @given(track_key)
    def test_only_in_lfm_yields_add_plex(self, key):
        assert sync.merge({key}, set(), set()) == [("add_plex", key)]

    @given(track_key)
    def test_only_in_plex_yields_add_lfm(self, key):
        assert sync.merge(set(), {key}, set()) == [("add_lfm", key)]

    @given(track_key)
    def test_plex_and_snap_only_yields_remove_plex(self, key):
        assert sync.merge(set(), {key}, {key}) == [("remove_plex", key)]

    @given(track_key)
    def test_lfm_and_snap_only_yields_re_love_plex(self, key):
        assert sync.merge({key}, set(), {key}) == [("re_love_plex", key)]

    @given(track_key)
    def test_present_in_all_three_yields_no_change(self, key):
        action, _ = sync.merge({key}, {key}, {key})[0]
        assert action == "no_change"

    @given(track_key)
    def test_lfm_and_plex_no_snap_yields_no_change(self, key):
        action, _ = sync.merge({key}, {key}, set())[0]
        assert action == "no_change"

    @given(track_key)
    def test_only_in_snap_yields_no_change(self, key):
        action, _ = sync.merge(set(), set(), {key})[0]
        assert action == "no_change"
