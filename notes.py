"""
Generate structured English meeting notes by piping the transcript into the
Claude Code CLI (`claude -p`). Claude understands Hinglish natively.
"""

import os
import shutil
import subprocess

import config

INSTRUCTION = """\
You are turning a raw meeting transcript into clean, structured English notes.

The transcript is Hinglish (Hindi + English mixed). Read and understand it
natively, then WRITE THE NOTES IN ENGLISH.

Hard rules:
- Do NOT invent anything. Only use what is supported by the transcript.
- If something is unclear or missing, write "Not stated" rather than guessing.
- A GLOSSARY of recurring names/jargon may be provided. Use it to map
  "Speaker N" to a real name ONLY when the mapping is unambiguous from the
  transcript; otherwise keep "Speaker N".
- Output GitHub-flavored Markdown only. No preamble, no closing remarks.

Use exactly this structure:

# Meeting Notes

## TL;DR
(2-4 sentence summary.)

## Key Discussion Points
- ...

## Decisions Made
- ...

## Action Items
| Owner | Action | Due |
| --- | --- | --- |
| ... | ... | ... |

## Risks / Blockers
- ...

## Open Questions / Follow-ups
- ...
"""


def _resolve_cmd():
    """Return the executable path for the claude CLI.

    Prefer the absolute path in config (so cron's minimal PATH still works); fall
    back to a PATH lookup if that file is missing or only a bare name was given.
    """
    cmd = config.CLAUDE_CMD
    if os.path.isabs(cmd) and os.path.exists(cmd):
        return cmd
    resolved = shutil.which(cmd)
    if not resolved:
        raise RuntimeError(
            f"claude CLI not found (config.CLAUDE_CMD={cmd!r}). "
            "Run `which claude` and set config.CLAUDE_CMD to its absolute path."
        )
    return resolved


def build_stdin(transcript_text, glossary_text):
    parts = []
    if glossary_text:
        parts.append("GLOSSARY (recurring names + jargon):\n" + glossary_text)
    parts.append("TRANSCRIPT:\n" + transcript_text)
    return "\n\n".join(parts)


def run_claude(instruction, stdin_text, timeout=None):
    """Run `claude -p <instruction>` feeding stdin_text on stdin; return stdout.

    Shared by note generation and the reconciliation merge pass. Uses the
    absolute claude path so cron's minimal PATH still finds it.
    """
    cmd = [_resolve_cmd(), "-p", instruction]
    if config.CLAUDE_MODEL:
        cmd += ["--model", config.CLAUDE_MODEL]

    proc = subprocess.run(
        cmd,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout or config.CLAUDE_TIMEOUT_SECONDS,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"claude exited {proc.returncode}.\nstderr:\n{proc.stderr[:1000]}"
        )
    out = (proc.stdout or "").strip()
    if not out:
        raise RuntimeError("claude produced empty output.")
    return out + "\n"


def generate(transcript_text, glossary_text=""):
    """Run `claude -p` and return its stdout (the notes)."""
    return run_claude(INSTRUCTION, build_stdin(transcript_text, glossary_text))
