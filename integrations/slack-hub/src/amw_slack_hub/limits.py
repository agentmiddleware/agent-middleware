"""Slack Block Kit size limits used by fixture-only validation."""

BLOCKS_MAX = 50
HEADER_TEXT_MAX = 150
SECTION_TEXT_MAX = 3000
SECTION_FIELDS_MAX = 10
# A section field text object is capped lower than section `text`, and the
# label (for example "*Receipt ID*\n") counts toward that cap.
FIELD_TEXT_MAX = 2000
BUTTON_TEXT_MAX = 75
CONTEXT_TEXT_MAX = 2000
ACTION_ID_MAX = 255
BLOCK_ID_MAX = 255
BUTTON_VALUE_MAX = 2000
FALLBACK_TEXT_MAX = 3000
