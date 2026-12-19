"""Prepare a reply for Turkish text-to-speech (EMA Lightning).

EMA reads every word with Turkish spelling rules, so English terms come out
wrong ("voice" -> "vo-i-ce"). Before synthesis we:
  1. drop markdown symbols and URLs that make no sense when spoken,
  2. swap known English terms for a Turkish spelling of how they sound,
  3. split the text into sentences so the first one can be played while the
     rest is still being synthesized.
"""
import re

# English term -> how a Turkish reader should spell it. Multi-word terms are
# matched before single words. Keys are matched case-insensitively.
LEXICON = {
    "voice to code": "vois tu kod",
    "pull request": "pull rikuest",
    "steam deck": "steym dek",
    "claude code": "klod kod",
    "brain": "breyn",
    "github": "gitHab",
    "claude": "klod",
    "sonnet": "sonet",
    "haiku": "hayku",
    "docker": "dokır",
    "distrobox": "distrobaks",
    "tailscale": "teylskeyl",
    "syncthing": "sinkting",
    "python": "paytın",
    "worker": "vörkır",
    "server": "sörvır",
    "branch": "brenç",
    "commit": "komit",
    "push": "puş",
    "shortcut": "şortkat",
    "iphone": "ayfon",
    "laptop": "leptop",
    "linux": "linuks",
    "whisper": "visper",
    "linphone": "linfon",
    "readme": "ridmi",
    "json": "ceysın",
    "deck": "dek",
}

# Terms that take Turkish suffixes glued on without an apostrophe
# ("pushlandı", "commitledim", "branchte").
STEMS = {"push", "commit", "branch"}

_TR_UPPER = str.maketrans("iı", "İI")


def _capitalize(word):
    return word[:1].translate(_TR_UPPER).upper() + word[1:]


def _build_pattern():
    parts = []
    for term in sorted(LEXICON, key=len, reverse=True):
        body = r"\s+".join(re.escape(w) for w in term.split())
        tail = r"(?=[a-zçğıöşü]|\W|$)" if term in STEMS else r"(?=\W|$)"
        parts.append(rf"(?<!\w){body}{tail}")
    return re.compile("|".join(parts), re.IGNORECASE)


_PATTERN = _build_pattern()
_URL = re.compile(r"https?://\S+|www\.\S+")
_CODE_BLOCK = re.compile(r"```.*?```", re.DOTALL)
_MARKDOWN = re.compile(r"[*_#`>|~]+")
_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+|\n+")


def respell(text):
    """Replace known English terms with their Turkish spelling."""
    def swap(m):
        found = m.group(0)
        said = found.split()
        spoken = LEXICON[" ".join(w.lower() for w in said)].split()
        if len(spoken) != len(said):
            said = said[:1]
        return " ".join(_capitalize(w) if i < len(said) and said[i][:1].isupper() else w
                        for i, w in enumerate(spoken))
    return _PATTERN.sub(swap, text)


def clean(text):
    """Remove things that should not be read aloud."""
    text = _CODE_BLOCK.sub(" kod örneği ", text)
    text = _URL.sub("bağlantı", text)
    text = _MARKDOWN.sub("", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def sentences(text):
    """Split into non-empty sentences, in order."""
    return [s.strip() for s in _SENTENCE_END.split(text) if s and s.strip()]


def for_speech(text):
    """Full pipeline: cleaned, respelled sentences ready for TTS."""
    return [respell(s) for s in sentences(clean(text))]
