"""
Render Soniox tokens into a clean, speaker-grouped transcript.

Each turn:  [mm:ss] Speaker N: <text exactly as transcribed>

The Hinglish text is kept EXACTLY as Soniox returns it (no language forcing).
"""


def _fmt_ts(ms):
    if ms is None:
        ms = 0
    total = int(ms) // 1000
    return f"{total // 60:02d}:{total % 60:02d}"


def _speaker_label(spk, speaker_names=None):
    if speaker_names and spk in speaker_names and speaker_names[spk]:
        return speaker_names[spk]
    if spk is None or spk == "":
        return "Speaker ?"
    return f"Speaker {spk}"


def render(tokens, speaker_names=None):
    """
    Group consecutive tokens by speaker into turns.

    `tokens` is the list from GET /v1/transcriptions/{id}/transcript.
    `speaker_names` is an optional {speaker_id: real_name} map; when a speaker is
    present in it, the real name is used instead of "Speaker N".
    Returns a transcript string.
    """
    turns = []          # list of [speaker, start_ms, text_parts]
    for tok in tokens:
        text = tok.get("text", "")
        if text == "":
            continue
        spk = tok.get("speaker")
        start_ms = tok.get("start_ms")

        if turns and turns[-1][0] == spk:
            turns[-1][2].append(text)
        else:
            turns.append([spk, start_ms, [text]])

    lines = []
    for spk, start_ms, parts in turns:
        # Soniox token text already carries spacing; join then tidy.
        body = "".join(parts).strip()
        body = " ".join(body.split())
        if not body:
            continue
        lines.append(f"[{_fmt_ts(start_ms)}] {_speaker_label(spk, speaker_names)}: {body}")

    return "\n\n".join(lines) + ("\n" if lines else "")
