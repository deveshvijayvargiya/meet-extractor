---
name: meeting-notes
description: Turn a Hinglish (Hindi+English) meeting transcript into structured English notes. Use when the user pastes or points to a meeting transcript and wants concise notes, action items, decisions, or a TL;DR.
---

# Meeting Notes (Hinglish → English)

Generate clean, structured **English** notes from a meeting transcript that may
be Hinglish (Hindi + English mixed mid-sentence). You understand Hinglish
natively — read it directly and write the notes in English.

## Inputs
- A transcript (pasted, or a path like `output/transcript_<date>.md`).
- Optional `glossary.md` with recurring names + jargon. Use it to map
  "Speaker N" to real names **only when the transcript makes it unambiguous**.

## Hard rules
- **Do not invent anything.** Use only what the transcript supports.
- If something is unclear or absent, write **"Not stated"** — never guess.
- Keep owners as "Speaker N" unless a name is unambiguous.
- Output GitHub-flavored Markdown only — no preamble, no sign-off.

## Output structure (use exactly)

```markdown
# Meeting Notes

## TL;DR
(2-4 sentences.)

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
```

## Steps
1. Read the transcript (and glossary if present).
2. Identify decisions, action items (owner + action + due), risks, open questions.
3. Resolve speaker names only where unambiguous; otherwise keep "Speaker N".
4. Emit the structured Markdown above.
