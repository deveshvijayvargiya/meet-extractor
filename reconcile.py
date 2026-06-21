"""
Reconcile Soniox (best Hinglish words, guessed speaker numbers) with Google Meet
(authoritative speakers + turn boundaries).

Step 1 — deterministic speaker mapping (only when timestamps exist):
  Estimate one time offset between Soniox token start_ms and the Google segments
  (searching +/- RECONCILE_OFFSET_SEARCH_S) that maximises total token/segment
  overlap. With that offset, tally per-Soniox-speaker overlap against each Google
  name and assign the majority name. Relabel Soniox turns, keeping Soniox words.

Step 2 — Claude merge pass (config.RECONCILE_WITH_CLAUDE):
  Pipe BOTH transcripts to `claude -p` to produce one clean speaker-attributed
  transcript: trust Google for who/turns, Soniox for exact wording.
"""

import bisect

import config
import notes
import transcript as transcript_mod


# --------------------------------------------------------------------------- #
# Deterministic timestamp-based speaker mapping
# --------------------------------------------------------------------------- #
def _merge_intervals(intervals):
    if not intervals:
        return []
    ivs = sorted(intervals)
    merged = [list(ivs[0])]
    for s, e in ivs[1:]:
        if s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return [(s, e) for s, e in merged]


def _overlap_sum(a_sorted, b_sorted):
    """Total overlap between two sorted lists of (start, end) intervals."""
    i = j = total = 0
    while i < len(a_sorted) and j < len(b_sorted):
        a0, a1 = a_sorted[i]
        b0, b1 = b_sorted[j]
        hi, lo = min(a1, b1), max(a0, b0)
        if hi > lo:
            total += hi - lo
        if a1 <= b1:
            i += 1
        else:
            j += 1
    return total


def deterministic_speaker_map(tokens, segments, search_s=None):
    """Return (mapping {speaker_id: name}, used_timestamps, best_offset_ms).

    Empty mapping + used_timestamps=False means there were no usable timestamps
    (e.g. the Doc fallback) — caller should skip straight to the Claude pass.
    """
    if search_s is None:
        search_s = config.RECONCILE_OFFSET_SEARCH_S

    tok = []
    for t in tokens:
        if not (t.get("text") or "").strip():
            continue
        s = t.get("start_ms")
        if s is None:
            continue
        e = t.get("end_ms")
        tok.append((int(s), int(e) if e is not None else int(s) + 1, t.get("speaker")))

    segs = [(int(g["start_ms"]),
             int(g["end_ms"]) if g.get("end_ms") is not None else int(g["start_ms"]) + 1,
             g["name"])
            for g in segments if g.get("start_ms") is not None]

    if not tok or not segs:
        return {}, False, 0

    tok.sort()
    union = _merge_intervals([(s, e) for s, e, _ in segs])
    tok_iv = [(s, e) for s, e, _ in tok]
    search_ms = int(search_s * 1000)

    def score(off):
        return _overlap_sum([(s + off, e + off) for s, e in tok_iv], union)

    # Coarse (3s) then fine (0.5s) offset search.
    best_off, best_score = 0, -1
    for off in range(-search_ms, search_ms + 1, 3000):
        sc = score(off)
        if sc > best_score:
            best_score, best_off = sc, off
    for off in range(best_off - 3000, best_off + 3001, 500):
        sc = score(off)
        if sc > best_score:
            best_score, best_off = sc, off

    # Tally per speaker against named segments at the best offset.
    seg_sorted = sorted(segs)
    seg_starts = [s for s, _, _ in seg_sorted]
    tally = {}
    for s, e, spk in tok:
        a, b = s + best_off, e + best_off
        k = bisect.bisect_right(seg_starts, b) - 1
        best_name, best_ov = None, 0
        for idx in (k - 1, k, k + 1):
            if 0 <= idx < len(seg_sorted):
                gs, ge, gn = seg_sorted[idx]
                ov = min(b, ge) - max(a, gs)
                if ov > best_ov:
                    best_ov, best_name = ov, gn
        if best_name is not None and best_ov > 0:
            tally.setdefault(spk, {})
            tally[spk][best_name] = tally[spk].get(best_name, 0) + best_ov

    mapping = {spk: max(names.items(), key=lambda kv: kv[1])[0]
               for spk, names in tally.items() if names}
    return mapping, True, best_off


def render_relabeled(tokens, mapping):
    """Soniox transcript with speaker ids replaced by mapped real names."""
    return transcript_mod.render(tokens, speaker_names=mapping)


# --------------------------------------------------------------------------- #
# Google segment rendering
# --------------------------------------------------------------------------- #
def _fmt_ts(ms):
    if ms is None:
        return None
    total = int(ms) // 1000
    return f"{total // 60:02d}:{total % 60:02d}"


def render_google(segments):
    """Render Google segments as grouped 'Name: text' turns (timestamped when
    available)."""
    turns = []
    for g in segments:
        if turns and turns[-1][0] == g["name"]:
            turns[-1][2].append(g["text"])
        else:
            turns.append([g["name"], g.get("start_ms"), [g["text"]]])
    lines = []
    for name, start, parts in turns:
        body = " ".join(" ".join(parts).split())
        if not body:
            continue
        ts = _fmt_ts(start)
        prefix = f"[{ts}] " if ts is not None else ""
        lines.append(f"{prefix}{name}: {body}")
    return "\n\n".join(lines) + ("\n" if lines else "")


# --------------------------------------------------------------------------- #
# Claude merge pass
# --------------------------------------------------------------------------- #
MERGE_INSTRUCTION = """\
You are reconciling TWO transcripts of the same meeting into ONE clean,
speaker-attributed transcript.

- SONIOX has the best wording. The meeting is Hinglish (Hindi + English mixed);
  keep the wording EXACTLY as spoken — do not translate or force one language.
  Its speaker labels may already be name-mapped, or may be "Speaker N".
- GOOGLE MEET is authoritative for WHO said each thing and for turn boundaries,
  but its wording is often weaker.

Produce one merged transcript:
- Use Google's speaker names and turn boundaries to attribute each turn.
- Use Soniox's exact Hinglish wording for the content of each turn.
- Where the two disagree at the word level, use context to choose the correct
  wording (fix Soniox errors where Google is clearly right, and vice versa).
- Mark genuinely unclear spots as [unclear]. Do NOT invent content.
- Keep the "[mm:ss] Name:" line format when timestamps are available; otherwise
  use "Name:".

Output ONLY the merged transcript. No preamble, no commentary, no code fences.
"""


def claude_merge(soniox_text, google_text):
    """Run the Claude reconciliation pass; return the merged transcript text."""
    stdin_text = (
        "SONIOX TRANSCRIPT (best Hinglish wording; speaker labels may be "
        "name-mapped or 'Speaker N'):\n\n"
        + soniox_text
        + "\n\n========================================\n\n"
        "GOOGLE MEET TRANSCRIPT (authoritative speakers + turn boundaries; "
        "wording may be weaker):\n\n"
        + google_text
    )
    return notes.run_claude(MERGE_INSTRUCTION, stdin_text)
