"""One Shot At A Time — daily best-frame picker + Instagram publisher.

Ranking is done by Claude Code itself (see RUBRIC.md), so there is no
Anthropic API key and no per-call billing here. This package is only the
deterministic plumbing: prep thumbnails, resize for Instagram, and publish.
"""

__version__ = "0.1.0"
