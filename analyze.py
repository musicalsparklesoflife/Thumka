#!/usr/bin/env python3
"""
Thumka song analyser: turns catalogue.txt into library.json without any manual steps.

For each song it:
  1. finds an embeddable YouTube video (yt-dlp search),
  2. downloads the audio to a temp folder (deleted right after),
  3. detects tempo and a constant beat grid, then picks which beat is the "1",
  4. finds the hook: the loudest 8-bar phrase that repeats elsewhere in the song,
  5. writes {yt, bpm, grid, hook, confidence} into library.json, which the website loads.

Songs already in library.json are skipped unless --force. Corrections you add at the end of a
catalogue line (e.g. "| hook=62.5 bpm=101.2 yt=abcdefghijk") always win over detected values.

Usage:
  python analyze.py                 # analyse new songs
  python analyze.py --force         # re-analyse everything
  python analyze.py --only "Kala Chashma"
  python analyze.py --audio song.mp3   # just analyse a local file and print the result
"""
import argparse, json, os, sys, tempfile, time
import numpy as np
import librosa

SR = 22050
HERE = os.path.dirname(os.path.abspath(__file__))
SONGS = os.path.join(HERE, "catalogue.txt")
LANGS = {"hi", "pa", "bho", "har", "raj", "guj", "mar", "ben", "odi", "tam", "tel", "eng", "kan", "mal"}


def load_catalogue(path=SONGS):
    """Parse 'lang | title | artist | energy | era | tags [| key=value ...]' lines."""
    songs, seen = [], set()
    for n, line in enumerate(open(path, encoding="utf-8"), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        p = [x.strip() for x in line.split("|")]
        if len(p) < 6 or p[0] not in LANGS:
            print(f"catalogue.txt line {n}: skipped (expected 6 columns and a known language)", file=sys.stderr); continue
        if p[1].lower() in seen:
            continue
        seen.add(p[1].lower())
        s = {"lang": p[0], "title": p[1], "artist": p[2], "energy": int(p[3]) if p[3].isdigit() else 4,
             "era": p[4], "tags": p[5].split()}
        for kv in (p[6].split() if len(p) > 6 else []):
            k, _, v = kv.partition("=")
            if k in ("hook", "bpm", "grid"):
                try: s[k] = float(v)
                except ValueError: pass
            elif k == "yt":
                s[k] = v
            elif k == "audio":
                s["audio"] = v.lower()
        songs.append(s)
    return songs
LIBRARY = os.path.join(HERE, "library.json")


# ---------------------------------------------------------------- YouTube
BLOCKED = False          # set once YouTube says "confirm you're not a bot"; then only searching is attempted
COOKIES = os.environ.get("YT_COOKIES_FILE") or None


def _ydl_opts(extra):
    o = {"quiet": True, "no_warnings": True, **extra}
    if COOKIES and os.path.exists(COOKIES):
        o["cookiefile"] = COOKIES
    return o


def _blocked(e):
    global BLOCKED
    if "not a bot" in str(e) or "Sign in to confirm" in str(e):
        BLOCKED = True
    return BLOCKED


def find_video(song):
    """Return (video_id, title) of the first embeddable, song-length match.
    If YouTube blocks video pages (common on cloud servers), fall back to the best search hit."""
    import yt_dlp
    who = song["artist"] if song.get("artist") not in (None, "", "?", "-") else ""
    q = f"ytsearch8:{song['title']} {who} {'official video' if who else 'song official video'}"
    with yt_dlp.YoutubeDL(_ydl_opts({"extract_flat": True, "skip_download": True})) as ydl:
        hits = ydl.extract_info(q, download=False).get("entries", []) or []
    bad = ("lyric", "lyrical", "8d", "slowed", "reverb", "remix", "cover", "karaoke", "instrumental", "reaction", "dance cover", "status", "#shorts")
    hits = [h for h in hits if h and 100 <= (h.get("duration") or 0) <= 480
            and not any(b in (h.get("title") or "").lower() for b in bad)]
    if not hits:
        return None, None
    if BLOCKED:
        return hits[0]["id"], hits[0].get("title", "")
    with yt_dlp.YoutubeDL(_ydl_opts({"skip_download": True})) as ydl:
        for h in hits:
            try:
                info = ydl.extract_info(f"https://www.youtube.com/watch?v={h['id']}", download=False)
            except Exception as e:
                if _blocked(e):
                    return hits[0]["id"], hits[0].get("title", "")
                continue
            if info.get("playable_in_embed") is not False and info.get("availability") in (None, "public"):
                return info["id"], info.get("title", "")
    return None, None


def download_audio(video_id, folder):
    import yt_dlp
    opts = _ydl_opts({"format": "bestaudio/best", "outtmpl": os.path.join(folder, "a.%(ext)s"),
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "wav"}],
            "postprocessor_args": ["-ac", "1", "-ar", str(SR)]})
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([f"https://www.youtube.com/watch?v={video_id}"])
    return os.path.join(folder, "a.wav")


# ---------------------------------------------------------------- hook from lyrics
# Uses time-synced lyrics from LRCLIB (free public API). Only the chorus start time is kept;
# no lyrics are stored or published.
import re, urllib.parse, urllib.request

LYRICS_VER = 3          # bump to make every song's lyrics hook be worked out again
UA = {"User-Agent": "Thumka party player (https://github.com/musicalsparklesoflife/thumka)"}


def _get_json(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def parse_lrc(txt):
    out = []
    for line in (txt or "").splitlines():
        stamps = re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", line)
        text = re.sub(r"\[[^\]]*\]", "", line).strip()
        for m, sec in stamps:
            out.append((int(m) * 60 + float(sec), text))
    return sorted(out)


def _norm(t):
    t = re.sub(r"[^\w\s]", " ", t.lower())
    t = re.sub(r"(.)\1+", r"\1", t)                     # "naaachde" ~ "nachde"
    return " ".join(t.split())


def chorus_start(lines):
    """Start time of the first chorus: the earliest run of lines that repeats most across the song."""
    words = [(_t, _norm(x)) for _t, x in lines if _norm(x)]
    if len(words) < 8:
        return None
    from collections import Counter
    cnt = Counter(n for _, n in words if len(n.split()) >= 3)   # skip "oh", "hey ya"
    rep = [cnt.get(n, 0) >= 2 for _, n in words]
    best, best_score = None, 0
    i = 0
    while i < len(words):
        if not rep[i]:
            i += 1; continue
        j = i
        while j < len(words) and rep[j]:
            j += 1
        block = [words[k][1] for k in range(i, j)]
        score = sum(cnt[b] for b in block) * min(len(block), 6)
        if score > best_score * 1.15:                      # later blocks must clearly beat earlier ones
            best, best_score = i, score
        i = j
    if best is None:
        return None
    # The strongest block is often the LAST chorus (repeated twice at the end). Its lines define the
    # chorus; the hook is the FIRST place two chorus lines appear back to back.
    j = best
    while j < len(words) and rep[j]:
        j += 1
    chorus = {words[k][1] for k in range(best, j)}
    for k in range(len(words) - 1):
        if words[k][1] in chorus and words[k + 1][1] in chorus:
            return words[k][0]
    return words[best][0]


def yt_duration(song, vid):
    """Video length from YouTube search results (works even where video pages are blocked)."""
    import yt_dlp
    who = song["artist"] if song.get("artist") not in (None, "", "?", "-") else ""
    for q in (f"ytsearch10:{song['title']} {who}", f"ytsearch10:{vid}"):
        try:
            with yt_dlp.YoutubeDL(_ydl_opts({"extract_flat": True, "skip_download": True})) as ydl:
                for h in ydl.extract_info(q, download=False).get("entries", []) or []:
                    if h and h.get("id") == vid and h.get("duration"):
                        return float(h["duration"])
        except Exception:
            pass
    return None


def lyrics_hook(song, vid):
    """Return (hook_seconds_in_video, note) or (None, reason)."""
    title = re.sub(r"\s*\(.*?\)", "", song["title"]).strip()
    q = {"track_name": title}
    first_artist = (song.get("artist") or "").split(",")[0].strip()
    if first_artist and first_artist not in ("?", "-") and "folk" not in first_artist.lower():
        q["artist_name"] = first_artist
    try:
        res = _get_json("https://lrclib.net/api/search?" + urllib.parse.urlencode(q))
        if not res and "artist_name" in q:
            res = _get_json("https://lrclib.net/api/search?" + urllib.parse.urlencode({"track_name": title}))
    except Exception as e:
        return None, f"lyrics lookup failed: {e}"
    res = [r for r in res or [] if r.get("syncedLyrics")]
    if not res:
        return None, "no synced lyrics found"
    vdur = yt_duration(song, vid) if vid else None
    if vdur:
        res.sort(key=lambda r: abs((r.get("duration") or 0) - vdur))
    r = res[0]
    t = chorus_start(parse_lrc(r["syncedLyrics"]))
    if t is None:
        return None, "no repeating chorus in lyrics"
    off, note = 0.0, "lyrics"
    if vdur and t > vdur - 40:
        return None, "chorus found too close to the end of the video"
    if vdur and r.get("duration"):
        diff = vdur - float(r["duration"])
        if diff > 4:                       # music videos usually add an intro before the song starts
            off, note = (diff if diff < 90 else 0.0), "lyrics, shifted for video intro" if diff < 90 else "lyrics, video length differs a lot"
        elif diff < -4:
            note = "lyrics, video is shorter than the track"
    return round(t + off, 1), note


def song_start(song, vid):
    """Seconds to skip at the start of the video: a dialogue/scene intro before the song.
    Estimated as (video length - official audio track length) when the video is a bit longer."""
    title = re.sub(r"\s*\(.*?\)", "", song["title"]).strip()
    q = {"track_name": title}
    first_artist = (song.get("artist") or "").split(",")[0].strip()
    if first_artist and first_artist not in ("?", "-") and "folk" not in first_artist.lower():
        q["artist_name"] = first_artist
    try:
        res = _get_json("https://lrclib.net/api/search?" + urllib.parse.urlencode(q))
        if not res and "artist_name" in q:
            res = _get_json("https://lrclib.net/api/search?" + urllib.parse.urlencode({"track_name": title}))
    except Exception as e:
        return None, f"lookup failed: {e}"
    durs = [float(r["duration"]) for r in res or [] if r.get("duration")]
    vdur = yt_duration(song, vid)
    if not durs or not vdur:
        return 0.0, "from the beginning (no track length to compare)"
    track = min(durs, key=lambda d: abs(d - vdur))
    extra = vdur - track
    if 4 < extra < 75:
        return round(extra, 1), f"skips {round(extra)}s intro (video {round(vdur)}s vs song {round(track)}s)"
    return 0.0, "from the beginning"


AUDIO_VER = 3      # bump to look for official audio uploads again
BAD = ("8d", "slowed", "reverb", "remix", "lofi", "lo-fi", "cover", "karaoke", "instrumental", "reaction", "mashup", "dj ", "status", "#shorts", "live", "sped up",
       "3d", "8d", "16d", "female", "male version", "version", "jukebox", "reprise", "unplugged", "bass boosted", "nonstop", "non stop")


LABELS = ("t-series", "tseries", "speed records", "saregama", "sony music", "zee music", "tips", "white hill", "desi melodies",
          "geet mp3", "humble music", "brown boys", "rehaan", "times music", "venus", "yrf", "eros", "saga", "jass records",
          "panj-aab", "panjaab", "vip records", "sky digital", "gem tunes", "coin digital", "famous studios", "amar audio",
          "lokdhun", "sonotek", "wave music", "moviebox", "malwa", "5abi", "ishtar", "nupur", "universal music", "warner music",
          "believe", "aditya music", "lahari", "think music", "sony music south", "shemaroo", "ultra", "rhythm boyz", "t-series apna punjab")


def _words(t):
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", t.lower())
    t = re.sub(r"[^a-z0-9 ]", " ", re.sub(r"(.)\1+", r"\1", t))
    return [w for w in t.split() if len(w) > 1]


def find_audio(song, vid):
    """Official audio version of a song: an 'Official Audio' upload or a label's '- Topic' track.
    Returns (video_id, note) or (None, reason)."""
    import yt_dlp
    who = song["artist"] if song.get("artist") not in (None, "", "?", "-") else ""
    want = _words(song["title"])
    if not want:
        return None, "no title words"
    vdur = yt_duration(song, vid) if vid else None
    seen = []
    for q in (f"ytsearch10:{song['title']} {who} official audio", f"ytsearch10:{song['title']} {who} topic"):
        try:
            with yt_dlp.YoutubeDL(_ydl_opts({"extract_flat": True, "skip_download": True})) as ydl:
                hits = ydl.extract_info(q, download=False).get("entries", []) or []
        except Exception as e:
            return None, f"search failed: {e}"
        for h in hits:
            if not h or h.get("id") in seen:
                continue
            seen.append(h.get("id"))
            title, chan, dur = (h.get("title") or ""), (h.get("channel") or h.get("uploader") or ""), h.get("duration") or 0
            low = title.lower()
            is_topic = chan.endswith(" - Topic")
            is_audio = "audio" in low and "video" not in low
            if not (is_topic or is_audio) or any(b in low for b in BAD) or not (90 <= dur <= 480):
                continue
            if not all(w in _words(title) for w in want):       # every word of the song title must be there
                continue
            extra_nums = set(re.findall(r"\b\d+\b", title)) - set(re.findall(r"\b\d+\b", song["title"]))
            if extra_nums:                                       # "Kali Activa 2" is a different song
                continue
            c = chan.lower()
            first = (who.split(",")[0].strip().lower() if who else "")
            if not (is_topic or any(l in c for l in LABELS) or (first and first in c)):
                continue                                         # only the label's or the artist's own upload
            artist_words = [w for w in _words(who.split(",")[0]) if len(w) > 2] if who else []
            if artist_words and not any(w in _words(title + " " + chan) for w in artist_words):
                continue
            if vdur and not (vdur - 95 <= dur <= vdur + 8):     # music videos are often longer, rarely shorter
                continue
            return h["id"], ("Topic track" if is_topic else "official audio") + f": {title[:50]} [{chan}]"
    return None, "no official audio found"


# ---------------------------------------------------------------- analysis
def _z(x):
    x = np.asarray(x, float)
    sd = x.std()
    return np.zeros_like(x) if sd < 1e-3 * (abs(x.mean()) + 1e-9) else (x - x.mean()) / sd


def analyse(path):
    y, sr = librosa.load(path, sr=SR, mono=True)
    dur = len(y) / sr
    hop = 512
    onset = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    tempo, beats = librosa.beat.beat_track(onset_envelope=onset, sr=sr, hop_length=hop, units="time", tightness=120)
    beats = np.asarray(beats)
    if len(beats) < 32:
        return {"confidence": 0.0}

    # Fit one constant grid t = phase + k*period over the body of the song (least squares).
    # Beat numbers come from counting gaps (a skipped beat counts as 2), so frame-rounding errors average out.
    body = beats[(beats > dur * 0.08) & (beats < dur * 0.92)]
    period = float(np.median(np.diff(body)))
    for _ in range(2):
        k = np.r_[0, np.cumsum(np.maximum(1, np.round(np.diff(body) / period)))]
        A = np.vstack([k, np.ones_like(k)]).T
        period, phase = np.linalg.lstsq(A, body, rcond=None)[0]
    # Keep the tempo in a danceable range (fixes half/double-time guesses).
    while 60 / period < 78: period /= 2
    while 60 / period > 175: period *= 2
    phase = phase % period
    # Fine-tune the phase on a high-resolution onset curve (beat tracker times are ~23 ms frames).
    hi = librosa.onset.onset_strength(y=y, sr=sr, hop_length=128)
    g = phase + period * np.arange(int((dur - phase) / period))
    lags = np.arange(-0.06, 0.0601, 0.0025)
    fit = [hi[np.clip(librosa.time_to_frames(g + d, sr=sr, hop_length=128), 0, len(hi) - 1)].mean() for d in lags]
    phase = (phase + lags[int(np.argmax(fit))] - 0.012) % period   # onset peaks trail the attack by ~12 ms
    resid = np.abs(((beats - phase + period / 2) % period) - period / 2)
    confidence = float(np.mean(resid < 0.045))        # share of detected beats sitting on the grid

    grid_beats = phase + period * np.arange(int((dur - phase) / period))
    grid_beats = grid_beats[grid_beats < dur - 0.1]

    # Which beat is the "1"? Kick drum energy + harmony changes both cluster on downbeats.
    kick = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop, fmax=200, n_mels=8)
    fr = librosa.time_to_frames(grid_beats, sr=sr, hop_length=hop)
    fr = fr[fr < len(kick)]
    kick_at = np.array([kick[max(0, f - 2):f + 3].max() for f in fr])
    chroma = librosa.feature.chroma_cqt(y=y, sr=sr, hop_length=hop)
    bs = librosa.util.sync(chroma, fr, aggregate=np.median, pad=False)  # column i = beat i
    bs = bs / (np.linalg.norm(bs, axis=0, keepdims=True) + 1e-9)
    change = np.r_[0, 1 - np.sum(bs[:, 1:] * bs[:, :-1], axis=0)]
    n = min(len(kick_at), len(change))
    score = _z(kick_at[:n]) + _z(change[:n])
    m = int(np.argmax([score[i::4].mean() for i in range(4)]))
    grid = float(phase + m * period)
    bpm = 60.0 / period
    bar = 4 * period

    # Hook: the 8-bar phrase that is loud and repeats elsewhere (chorus), checked at 4-bar steps.
    rms = librosa.feature.rms(y=y, hop_length=hop)[0]
    beat_rms = librosa.util.sync(rms[None, :], fr, aggregate=np.mean, pad=False)[0]
    nbeats = bs.shape[1]
    starts = [i for i in range(m, nbeats - 32, 4)]    # every bar line is a possible phrase start
    cands = []
    for i in starts:
        t = phase + i * period             # beat i of the grid
        if t < 15 or t > dur * 0.7:
            continue
        seg = bs[:, i:i + 32].ravel()
        rep = 0.0
        for j in starts:
            if abs(j - i) >= 32:
                other = bs[:, j:j + 32].ravel()
                rep = max(rep, float(seg @ other / (np.linalg.norm(seg) * np.linalg.norm(other) + 1e-9)))
        before, after = bs[:, max(0, i - 16):i].mean(1), bs[:, i:i + 16].mean(1)
        nov = 1 - float(before @ after / (np.linalg.norm(before) * np.linalg.norm(after) + 1e-9))
        lift = float(beat_rms[i:i + 16].mean() / (beat_rms[max(0, i - 16):i].mean() + 1e-9))
        cands.append((t, float(beat_rms[i:i + 32].mean()), rep, nov + 0.5 * lift))
    if cands:
        T, R, P, N = map(np.array, zip(*cands))
        s = _z(R) + 1.3 * _z(P) + 0.8 * _z(N) - 0.004 * T   # loud, repeated, a section change, slightly early
        hook = float(T[int(np.argmax(s))])
        if os.environ.get("THUMKA_DEBUG"):
            for row in sorted(zip(s, T, R, P, N), reverse=True)[:5]: print("  score %.2f  %.1fs rms %.3f rep %.3f nov %.2f" % row)
    else:
        hook = grid + 8 * bar

    return {"bpm": round(bpm, 3), "grid": round(grid, 3), "hook": round(hook, 2),
            "confidence": round(confidence, 2), "duration": round(dur, 1)}


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--only")
    ap.add_argument("--audio", help="analyse a local audio file and print the result")
    ap.add_argument("--max-minutes", type=float, default=0, help="stop cleanly after this long (the next run continues)")
    ap.add_argument("--no-lyrics", action="store_true", help="skip finding hooks from lyrics")
    a = ap.parse_args()

    if a.audio:
        print(json.dumps(analyse(a.audio), indent=1)); return

    songs = load_catalogue()
    lib = {s["title"]: s for s in json.load(open(LIBRARY, encoding="utf-8"))} if os.path.exists(LIBRARY) else {}
    failures, t0, stopped = 0, time.time(), False
    for song in songs:
        if a.max_minutes and time.time() - t0 > a.max_minutes * 60 and not lib.get(song["title"], {}).get("analysedAt"):
            stopped = True
            lib.setdefault(song["title"], {**song}); continue
        t = song["title"]
        if a.only and t.lower() != a.only.lower():
            continue
        old = lib.get(t, {})
        if old.get("analysedAt") and not a.force:
            lib[t] = {**old, **song}; continue
        if BLOCKED and old.get("yt"):
            lib[t] = {**old, **song}; continue
        print(f"→ {t}", flush=True)
        entry = {**song}
        try:
            vid = song.get("yt") or old.get("yt")
            if not vid:
                vid, vtitle = find_video(song)
                if not vid:
                    raise RuntimeError("no embeddable video found")
                entry["ytTitle"] = vtitle
            entry["yt"] = vid
            if BLOCKED:
                raise RuntimeError("link saved; YouTube blocked the audio download here, beats pending")
            with tempfile.TemporaryDirectory() as tmp:
                try:
                    path = download_audio(vid, tmp)
                except Exception as e:
                    if _blocked(e):
                        raise RuntimeError("link saved; YouTube blocked the audio download here, beats pending")
                    raise
                res = analyse(path)
            res.pop("hook", None)                          # songs play from the start; the start pass sets it
            entry.update(res)
            if res.get("confidence", 0) < 0.6:          # tempo wanders: play it, but fade instead of beat-mix
                entry["bpm"] = entry["grid"] = None
            for f in ("yt", "bpm", "grid", "hook"):       # hand-set values in catalogue.txt win
                if song.get(f) is not None:  # corrections from catalogue.txt
                    entry[f] = song[f]
            entry["analysedAt"] = time.strftime("%Y-%m-%d")
            print(f"   {vid}  {entry.get('bpm')} bpm  beat1 {entry.get('grid')}s  hook {entry.get('hook')}s  conf {res.get('confidence')}")
        except Exception as e:
            failures += 1
            entry = {**old, **song, **({"yt": entry["yt"]} if entry.get("yt") else {}), "error": str(e)[:200]}
            print(f"   {'linked only' if entry.get('yt') else 'failed'}: {e}", file=sys.stderr)
        lib[t] = entry
        json.dump([lib[s["title"]] for s in songs if s["title"] in lib], open(LIBRARY, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
    # Second pass: hooks from time-synced lyrics (needs only the video link, so it works on GitHub too)
    if not a.no_lyrics:
        found = 0
        for song in songs:
            t = song["title"]
            e = lib.get(t)
            if not e or not e.get("yt") or (e.get("lyricsVer") == LYRICS_VER and not a.force):
                continue
            if a.max_minutes and time.time() - t0 > a.max_minutes * 60:
                break
            h, note = song_start(song, e["yt"])
            if h is None:                                     # network hiccup: try again next run
                print(f"♪ {t}: {note}", flush=True); continue
            e["lyricsCheckedAt"], e["lyricsVer"] = time.strftime("%Y-%m-%d"), LYRICS_VER
            e.pop("hookNote", None)
            if song.get("hook") is None:                      # a start time you set in catalogue.txt always wins
                e["hook"], e["hookSource"] = h, "start: " + note; found += h > 0
            print(f"♪ {t}: {note}", flush=True)
        print(f"start points: {found} songs skip an intro this run")
    # Third pass: switch to official audio uploads (better sound than music videos). Songs with a start time
    # you set in catalogue.txt keep their video, because that time belongs to the video.
    if not a.no_lyrics:
        switched = 0
        for song in songs:
            e = lib.get(song["title"])
            if e and (song.get("hook") is not None or song.get("audio") == "no"):
                e.pop("ytAudio", None); e.pop("hookAudio", None); e["audioNote"] = "kept the video (set in catalogue.txt)"; continue
            if not e or not e.get("yt") or e.get("audioVer") == AUDIO_VER:
                continue
            if a.max_minutes and time.time() - t0 > a.max_minutes * 60:
                break
            vid = song.get("yt") or e["yt"]
            aid, note = find_audio(song, vid)
            if aid is None and note.startswith("search failed"):
                print(f"♫ {song['title']}: {note}", flush=True); continue
            e["audioVer"] = AUDIO_VER
            if aid and aid != vid:
                h, n2 = song_start(song, aid)
                e["ytAudio"], e["hookAudio"], e["audioNote"] = aid, (h or 0.0), note
                switched += 1
            else:
                e.pop("ytAudio", None); e.pop("hookAudio", None); e["audioNote"] = note
            print(f"♫ {song['title']}: {note}", flush=True)
        print(f"audio: {switched} songs switched to official audio this run")
    json.dump([lib[s["title"]] for s in songs if s["title"] in lib], open(LIBRARY, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    left = sum(1 for s in songs if not lib.get(s["title"], {}).get("analysedAt"))
    print(f"done · {len(songs) - left} analysed · {left} still to do{' (time limit reached, next run continues)' if stopped else ''} · {failures} failed this run")


if __name__ == "__main__":
    main()
