"""Bounded JSON inputs shared by forwarded-key property tests."""

from hypothesis import strategies as st

# Scalar Unicode excludes lone surrogates. Malformed values are generated
# separately so valid-input properties never hide failures behind assume().
JSON_TEXT = st.text(alphabet=st.characters(exclude_categories=("Cs",)), max_size=64)
NONBLANK_TEXT = JSON_TEXT.map(lambda text: "input-" + text)
CALLER_RAW_KEYS = st.text(
    alphabet=st.characters(exclude_categories=("Cs", "Cc")), max_size=64
).map(lambda text: "caller-property-key-" + text)
JSON_VALUES = st.recursive(
    st.none()
    | st.booleans()
    | st.integers(min_value=-(2**53 - 1), max_value=2**53 - 1)
    | st.floats(allow_nan=False, allow_infinity=False)
    | JSON_TEXT,
    lambda children: (
        st.lists(children, max_size=5)
        | st.dictionaries(JSON_TEXT, children, max_size=5)
    ),
    max_leaves=24,
)
JSON_PAYLOADS = st.dictionaries(JSON_TEXT, JSON_VALUES, max_size=6)
