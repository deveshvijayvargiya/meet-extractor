"""Load glossary.md.

Two kinds of content:
  * TERMS   — plain lines (one per line). Sent to Soniox as context.terms AND
              shown to Claude. Short names/jargon only.
  * CONTEXT — lines starting with '>'. Shown ONLY to Claude (roles/relationships
              that help speaker attribution + notes); never sent to Soniox.

'#' lines and blank lines are ignored.
"""

import os

import config


def _lines():
    path = config.GLOSSARY_FILE
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            out.append(line)
    return out


def load_terms():
    """Short names/jargon for Soniox context.terms (excludes '>' context lines)."""
    return [ln for ln in _lines() if not ln.startswith(">")]


def load_context():
    """Role/relationship context for Claude (the '>' lines), as prose."""
    notes = [ln[1:].strip() for ln in _lines() if ln.startswith(">")]
    return "\n".join(notes)


def raw_text():
    """Glossary text for Claude: the term list plus the context block, or '' if
    the glossary is empty."""
    terms = load_terms()
    context = load_context()
    parts = []
    if terms:
        parts.append("Recurring names & jargon:\n" + "\n".join(terms))
    if context:
        parts.append("Context (who's who / background):\n" + context)
    return "\n\n".join(parts)
