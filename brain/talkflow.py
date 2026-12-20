"""Fast, local handling of short spoken replies, so they need no Claude call.

After each answer the phone asks "Başka bir şey var mı?". A short "hayır" / "tamam" / "teşekkürler" style reply
ends the conversation; a bare "evet" just asks the user to go on.
"""
import re

# Words that may appear in a closing phrase.
_END_WORDS = {
    "hayır", "hayir", "yok", "tamam", "tamamdır", "kapat", "kapatabilirsin", "bitti", "bitir", "yeter",
    "yeterli", "görüşürüz", "teşekkürler", "teşekkür", "ederim", "sağ", "sağol", "saol", "ol", "sağolasın",
    "şimdilik", "bu", "kadar", "gerek", "yok", "hoşça", "kal", "kalsın", "iyi", "günler", "geceler",
    "akşamlar", "istemiyorum", "başka", "bir", "şey", "hiçbir", "ya", "değil", "o", "zaman", "çok", "peki",
    "okey", "ok", "eyvallah", "eyw",
}
# A closing phrase must contain at least one of these (so "bu kadar mı" style fragments alone do not count).
_END_ANCHORS = {
    "hayır", "hayir", "yok", "tamam", "tamamdır", "kapat", "kapatabilirsin", "bitti", "bitir", "yeter",
    "yeterli", "görüşürüz", "teşekkürler", "teşekkür", "sağol", "saol", "sağolasın", "kalsın", "kal",
    "istemiyorum", "gerek", "kadar", "geceler", "günler", "akşamlar", "eyvallah", "eyw",
}
_YES = {"evet", "var", "evet var", "olur", "evet olur", "bir şey daha var", "bir şey daha"}

END_REPLY = "Görüşürüz."
GO_ON_REPLY = "Dinliyorum."
MAX_WORDS = 6


def normalize(text):
    t = text.replace("İ", "i").replace("I", "ı").lower()
    t = re.sub(r"[^\w\s]", " ", t)
    return " ".join(t.split())


_USAGE_NOUNS = ("limit", "kota")
_USAGE_ASKS = ("kaldı", "kalan", "ne kadar", "durum", "doldu", "dolu", "kullan", "yüzde", "nedir", "ne alemde")


_APPROVE_WORDS = {"onayla", "onaylıyorum", "onayladım", "onaylı", "onay", "gönder", "gönderebilirsin", "evet",
                  "tamam", "son", "işi", "iş", "bunu", "onu", "veriyorum", "ver"}
_JOB_WORDS = {"iş", "işi", "işler", "işim", "işin", "kod"}
_JOB_ASKS = ("durum", "ne oldu", "bitti mi", "nerede", "ne alemde", "hazır mı", "ne durumda")


_CONFIRM_YES = {"evet", "onayla", "onaylıyorum", "onaylı", "onay", "olur", "tamam", "yap", "yapabilirsin",
                "başla", "başlayabilirsin", "devam", "et", "tabii", "tabi", "lütfen", "kesinlikle", "ediyorum"}
_CONFIRM_NO = {"hayır", "hayir", "yapma", "vazgeç", "vazgeçtim", "iptal", "dur", "olmaz", "istemiyorum"}


def confirm(text):
    """Answer to "Onaylıyor musun?": True (yes), False (no) or None (something else)."""
    words = normalize(text).split()
    if not words or len(words) > 5:
        return None
    if any(w in _CONFIRM_NO for w in words):
        return False
    if all(w in _CONFIRM_YES for w in words):
        return True
    return None


def classify(text):
    """Returns "end", "yes", "usage", "approve", "jobs" or None (None = a real request for Claude)."""
    t = normalize(text)
    if not t:
        return None
    words = t.split()
    if any(w.startswith("onay") for w in words) and all(w in _APPROVE_WORDS for w in words):
        return "approve"
    if len(words) <= 8 and any(w in _JOB_WORDS for w in words) and any(a in t for a in _JOB_ASKS):
        return "jobs"
    if any(n in t for n in _USAGE_NOUNS) and any(a in t for a in _USAGE_ASKS) and len(t.split()) <= 8:
        return "usage"
    if t in _YES:
        return "yes"
    words = t.split()
    if len(words) <= MAX_WORDS and all(w in _END_WORDS for w in words) and any(w in _END_ANCHORS for w in words):
        return "end"
    if t in ("sağ ol", "sag ol"):
        return "end"
    return None


# After the user cut the Deck off mid-sentence: short "stop talking" phrases just mean "be quiet and listen".
_HUSH_WORDS = {"dur", "sus", "yeter", "tamam", "tamamdır", "bekle", "bir", "dakika", "saniye", "anladım", "tamam",
               "ok", "okey", "peki", "geç", "boşver", "boş", "ver", "kes", "hop", "lütfen", "bi"}
_HUSH_ANCHORS = {"dur", "sus", "yeter", "bekle", "anladım", "tamam", "tamamdır", "geç", "boşver", "kes", "hop",
                 "dakika", "saniye", "peki"}
HUSH_REPLY = "Tamam, dinliyorum."


def is_cut_off(text, speech_s):
    """Said over the Deck: a hush phrase, or a single short word (a "dur" that whisper heard as "duz")."""
    if is_hush(text):
        return True
    return speech_s <= 1.2 and len(normalize(text).split()) == 1


def is_hush(text):
    """True for a short "dur / sus / tamam anladım" style phrase said while the Deck was talking."""
    words = normalize(text).split()
    if not words or len(words) > 4:
        return False
    return all(w in _HUSH_WORDS for w in words) and any(w in _HUSH_ANCHORS for w in words)


# A sentence that trails off ("... ve", "yani", "şey...") is not finished: the call waits a little for the rest
# before asking the brain (cheap stand-in for a semantic end-of-turn model).
_UNFINISHED_LAST = {"ve", "veya", "yahut", "yani", "şey", "çünkü", "ama", "fakat", "ancak", "ile", "mesela",
                    "örneğin", "hani", "diye", "bir", "ki", "eee", "ee", "ıı", "ııı", "hmm", "mmm"}


def is_unfinished(text):
    t = (text or "").strip()
    if t.endswith(("...", "…", ",")):
        return True
    words = normalize(t).split()
    if not words:
        return False
    if words[-2:] == ["ya", "da"]:
        return True
    return words[-1] in _UNFINISHED_LAST
