import re


DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
DEVANAGARI_RANGE_PATTERN = re.compile(r"[\u0900-\u097F]")

# Match complete Devanagari tokens cleanly without breaking combining marks (matras/anusvara)
_HI_BOUNDARY_L = r"(?:(?<=^)|(?<=[\s,।.!?\-()]))"
_HI_BOUNDARY_R = r"(?:(?=$)|(?=[\s,।.!?\-()]))"

DEVANAGARI_WORD_MAP = (
    (rf"{_HI_BOUNDARY_L}आधे\s*(?:घंट|घण्ट)(?:ों|े|ो)?{_HI_BOUNDARY_R}", "30 minutes"),
    (rf"{_HI_BOUNDARY_L}आधा\s*(?:घंट|घण्ट)ा{_HI_BOUNDARY_R}", "30 minutes"),
    (rf"{_HI_BOUNDARY_L}पहिले{_HI_BOUNDARY_R}", "pehle"),
    (rf"{_HI_BOUNDARY_L}पहले{_HI_BOUNDARY_R}", "pehle"),
    (rf"{_HI_BOUNDARY_L}बाद{_HI_BOUNDARY_R}", "baad"),
    (rf"{_HI_BOUNDARY_L}सुबह{_HI_BOUNDARY_R}", "subah"),
    (rf"{_HI_BOUNDARY_L}सवेरे{_HI_BOUNDARY_R}", "subah"),
    (rf"{_HI_BOUNDARY_L}दोपहर{_HI_BOUNDARY_R}", "dopahar"),
    (rf"{_HI_BOUNDARY_L}शाम{_HI_BOUNDARY_R}", "shaam"),
    (rf"{_HI_BOUNDARY_L}रात{_HI_BOUNDARY_R}", "raat"),
    (rf"{_HI_BOUNDARY_L}आज{_HI_BOUNDARY_R}", "aaj"),
    (rf"{_HI_BOUNDARY_L}कल{_HI_BOUNDARY_R}", "kal"),
    (rf"{_HI_BOUNDARY_L}परस(?:ों|ो){_HI_BOUNDARY_R}", "parso"),
    (rf"{_HI_BOUNDARY_L}बजे{_HI_BOUNDARY_R}", "baje"),
    (rf"{_HI_BOUNDARY_L}मिनट(?:ों|ो)?{_HI_BOUNDARY_R}", "minutes"),
    (rf"{_HI_BOUNDARY_L}(?:घंट|घण्ट)(?:ों|े|ो|ा)?{_HI_BOUNDARY_R}", "hours"),
    (rf"{_HI_BOUNDARY_L}एक{_HI_BOUNDARY_R}", "1"),
    (rf"{_HI_BOUNDARY_L}दो{_HI_BOUNDARY_R}", "2"),
    (rf"{_HI_BOUNDARY_L}तीन{_HI_BOUNDARY_R}", "3"),
    (rf"{_HI_BOUNDARY_L}चार{_HI_BOUNDARY_R}", "4"),
    (rf"{_HI_BOUNDARY_L}पा[ंँ]च{_HI_BOUNDARY_R}", "5"),
    (rf"{_HI_BOUNDARY_L}दस{_HI_BOUNDARY_R}", "10"),
    (rf"{_HI_BOUNDARY_L}पंद्रह{_HI_BOUNDARY_R}", "15"),
    (rf"{_HI_BOUNDARY_L}बीस{_HI_BOUNDARY_R}", "20"),
    (rf"{_HI_BOUNDARY_L}तीस{_HI_BOUNDARY_R}", "30"),
    (rf"{_HI_BOUNDARY_L}मीटिंग{_HI_BOUNDARY_R}", "meeting"),
    (rf"{_HI_BOUNDARY_L}इंटरव्यू{_HI_BOUNDARY_R}", "interview"),
    (rf"{_HI_BOUNDARY_L}डॉक्टर{_HI_BOUNDARY_R}", "doctor"),
    (rf"{_HI_BOUNDARY_L}अपॉइंटमेंट{_HI_BOUNDARY_R}", "appointment"),
    (rf"{_HI_BOUNDARY_L}क्लास{_HI_BOUNDARY_R}", "class"),
    (rf"{_HI_BOUNDARY_L}परीक्षा{_HI_BOUNDARY_R}", "exam"),
    (rf"{_HI_BOUNDARY_L}एग्जाम{_HI_BOUNDARY_R}", "exam"),
    (rf"{_HI_BOUNDARY_L}फ्लाइट{_HI_BOUNDARY_R}", "flight"),
    (rf"{_HI_BOUNDARY_L}ट्रेन{_HI_BOUNDARY_R}", "train"),
    (rf"{_HI_BOUNDARY_L}दवाई{_HI_BOUNDARY_R}", "medicine"),
    (rf"{_HI_BOUNDARY_L}कॉल{_HI_BOUNDARY_R}", "call"),
    (rf"{_HI_BOUNDARY_L}रिमाइंडर{_HI_BOUNDARY_R}", "reminder"),
    (rf"{_HI_BOUNDARY_L}रिमाइंड{_HI_BOUNDARY_R}", "remind"),
    (rf"{_HI_BOUNDARY_L}मेरी{_HI_BOUNDARY_R}", "meri"),
    (rf"{_HI_BOUNDARY_L}मेरा{_HI_BOUNDARY_R}", "mera"),
    (rf"{_HI_BOUNDARY_L}मेरे{_HI_BOUNDARY_R}", "mere"),
    (rf"{_HI_BOUNDARY_L}मुझे{_HI_BOUNDARY_R}", "mujhe"),
    (rf"{_HI_BOUNDARY_L}तुम{_HI_BOUNDARY_R}", "tum"),
    (rf"{_HI_BOUNDARY_L}आप{_HI_BOUNDARY_R}", "aap"),
    (rf"{_HI_BOUNDARY_L}करना{_HI_BOUNDARY_R}", "karna"),
    (rf"{_HI_BOUNDARY_L}करो{_HI_BOUNDARY_R}", "karo"),
    (rf"{_HI_BOUNDARY_L}है[ं]?{_HI_BOUNDARY_R}", "hai"),
    (rf"{_HI_BOUNDARY_L}तो{_HI_BOUNDARY_R}", "toh"),
    (rf"{_HI_BOUNDARY_L}याद{_HI_BOUNDARY_R}", "yaad"),
    (rf"{_HI_BOUNDARY_L}दिलाना{_HI_BOUNDARY_R}", "dilana"),
    (rf"{_HI_BOUNDARY_L}लगाना{_HI_BOUNDARY_R}", "lagana"),
    (rf"{_HI_BOUNDARY_L}लगा{_HI_BOUNDARY_R}", "laga"),
)

# Strong Hindi / Hinglish markers (avoid English collisions like 'do', 'to', 'h', 'me', 'in')
HINGLISH_SIGNAL_PATTERN = re.compile(
    r"\b(?:"
    r"meri|mera|mere|mujhe|mjhe|hume|humko|tumhe|aapko|tum|aap|"
    r"hai|hain|nhi|nahi|haan|hanji|ji|"
    r"baje|bje|baji|"
    r"kal|parso|aaj|abhi|subah|savere|shaam|sham|dopahar|dopaher|raat|rat|"
    r"pehle|pahle|phle|pehe|phele|baad|bad|"
    r"aadha|adha|aadhe|adhe|ghanta|ghante|ghantey|ghanto|"
    r"karna|krna|karo|kro|dilana|dila|yaad|yad|lagana|laga|lga|chahiye|"
    r"dena|bata|btao|dubara|dobara|phir|shukriya|dhanyawad|namaste"
    r")\b",
    re.IGNORECASE,
)


def normalize_hindi_script(text):
    """Convert Devanagari digits and common Hindi schedule words into normalized Hinglish/ASCII tokens."""
    out = (text or "").translate(DEVANAGARI_DIGITS)
    for pattern, repl in DEVANAGARI_WORD_MAP:
        out = re.sub(pattern, f" {repl} ", out)
    return re.sub(r"\s+", " ", out).strip()


def detect_command_language(text, preferred_lang=None):
    """
    Detect whether a command is in Hindi/Hinglish ('hi') or English ('en').
    Devanagari script or clear Hinglish keywords always select 'hi'; otherwise
    respect an explicit 'hi'/'hi-IN' preference when provided, defaulting to 'en'.
    """
    raw = (text or "").strip()
    if raw and (DEVANAGARI_RANGE_PATTERN.search(raw) or HINGLISH_SIGNAL_PATTERN.search(raw)):
        return "hi"
    pref = (preferred_lang or "").strip().lower()
    if pref in {"hi", "hi-in", "hindi"}:
        return "hi"
    return "en"


def get_language_label(language):
    return "Hindi Call" if language == "hi" else "English Call"
