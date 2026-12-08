import re
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from stockmesh.preprocessing.units import normalize_unit


MAX_AUDIO_BYTES = 25 * 1024 * 1024
ALLOWED_AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".mp4"}

_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
    "ninety": 90, "hundred": 100, "ek": 1, "do": 2, "teen": 3, "char": 4,
    "chaar": 4, "paanch": 5, "panch": 5, "chhe": 6, "che": 6,
    "saat": 7, "aath": 8, "nau": 9, "das": 10, "gyarah": 11,
    "barah": 12, "terah": 13, "chaudah": 14, "pandrah": 15,
    "solah": 16, "satrah": 17, "atharah": 18, "unnis": 19,
    "bees": 20, "bis": 20, "ikkees": 21, "bais": 22, "teis": 23,
    "chaubis": 24, "pachis": 25, "chhabbis": 26,
    "sattais": 27, "athais": 28, "untees": 29, "tees": 30,
    "chalis": 40, "pachas": 50, "sau": 100,
    "शून्य": 0, "एक": 1, "दो": 2, "तीन": 3, "चार": 4, "पांच": 5,
    "पाँच": 5, "छह": 6, "सात": 7, "आठ": 8, "नौ": 9, "दस": 10,
    "ग्यारह": 11, "बारह": 12, "तेरह": 13, "चौदह": 14, "पंद्रह": 15,
    "सोलह": 16, "सत्रह": 17, "अठारह": 18, "उन्नीस": 19, "बीस": 20,
    "इक्कीस": 21, "बाईस": 22, "तेईस": 23, "चौबीस": 24, "पच्चीस": 25,
    "छब्बीस": 26, "सत्ताईस": 27, "अट्ठाईस": 28, "उनतीस": 29,
    "तीस": 30, "चालीस": 40, "पचास": 50, "सौ": 100,
}
_NUMBER_PATTERN = "|".join(
    re.escape(word)
    for word in sorted(_NUMBER_WORDS, key=len, reverse=True)
)
_UNIT_PATTERN = (
    r"packets?|packs?|pkt|bottles?|btl|pieces?|pcs?|"
    r"kilograms?|kgs?|kg|grams?|g|litres?|liters?|ltr|l|"
    r"millilit(?:er|re)s?|ml|dozen|doz|"
    r"पैकेट|बोतल|टुकड़े|किलो|लीटर|पीस"
)
_QUANTITY_PATTERN = re.compile(
    rf"(?P<number>\d+(?:\.\d+)?|{_NUMBER_PATTERN})"
    rf"(?:[\s-]+(?P<number_tail>{_NUMBER_PATTERN}))?"
    rf"\s*(?P<unit>{_UNIT_PATTERN})(?!\w)",
    re.IGNORECASE,
)


class VoiceUnavailable(RuntimeError):
    pass


class VoiceProcessingError(ValueError):
    pass


def _number_value(number: str, tail: str | None) -> float:
    if re.fullmatch(r"\d+(?:\.\d+)?", number):
        return float(number)
    first = _NUMBER_WORDS[number.casefold()]
    if not tail:
        return float(first)
    second = _NUMBER_WORDS[tail.casefold()]
    if first >= 20 and first < 100 and second < 10:
        return float(first + second)
    return float(first * second if second == 100 else first + second)


def _remove_phrase(text: str, phrases: tuple[str, ...]) -> str:
    result = text
    for phrase in phrases:
        result = re.sub(
            rf"^\s*{re.escape(phrase)}(?=\s|$|[.,!?])[\s,:-]*",
            "",
            result,
            flags=re.I,
        )
    return result.strip(" \t,.-:;")


def parse_inventory_transcript(transcript: str) -> dict:
    if not isinstance(transcript, str) or not transcript.strip():
        raise ValueError("Transcript must not be empty")
    text = transcript.strip()
    match = _QUANTITY_PATTERN.search(text)
    if match is None:
        return {
            "transcript": text,
            "status": "needs_clarification",
            "product_name": None,
            "quantity": None,
            "unit": None,
            "operation": None,
            "confidence": None,
            "confidence_calibrated": False,
            "requires_confirmation": True,
            "missing_fields": ["quantity and unit"],
        }

    quantity = _number_value(match.group("number"), match.group("number_tail"))
    unit = normalize_unit(match.group("unit"))
    left = text[:match.start()].strip()
    right = text[match.end():].strip()
    before_quantity = _remove_phrase(
        left,
        (
            "mere paas", "mere pass", "i have", "we have", "stock of",
            "please add", "add", "received", "i received", "we received",
            "bought", "i bought", "we bought", "purchase", "purchased",
            "i purchased", "sold", "i sold", "sale", "maine", "मैंने", "मैं ने",
            "I have", "hamare paas", "हमारे पास", "मेरे पास",
        ),
    )
    after_unit = _remove_phrase(
        right,
        (
            "of", "for", "के", "का", "की", "ہیں", "हैं", "है",
            "बचे हैं", "बचे", "bache hain", "bache",
        ),
    )
    after_unit = re.sub(
        r"\s+(?:bought|purchased|received|sold|खरीदा|खरीदी|बेचा|बिकी)$",
        "",
        after_unit,
        flags=re.I,
    )
    product_name = " ".join(
        part.strip(" \t,.-:;")
        for part in (before_quantity, after_unit)
        if part.strip(" \t,.-:;")
    )
    product_name = re.sub(
        r"\s+(?:ke|ka|ki|के|का|की)$", "", product_name, flags=re.I
    ).strip()
    product_name = re.sub(
        r"\s+in\s+(?:(?:my|our)\s+)?stock(?:\s+today)?$",
        "",
        product_name,
        flags=re.I,
    ).strip()
    lower = text.casefold()
    if any(token in lower for token in ("mere paas", "mere pass", "i have", "we have", "bache", "left", "मेरे पास", "बचे")):
        operation = "set_current_stock"
    elif any(token in lower for token in ("received", "bought", "purchase", "खरीद", "मिला", "आया")):
        operation = "purchase"
    elif any(token in lower for token in ("sold", "sale", "बेचा", "बिकी")):
        operation = "sale"
    elif any(token in lower for token in ("damaged", "waste", "खराब")):
        operation = "waste"
    elif any(token in lower for token in ("adjust", "correction", "समायोजन")):
        operation = "adjustment"
    else:
        operation = None

    missing = []
    if not product_name:
        missing.append("product_name")
    if operation is None:
        missing.append("operation")
    return {
        "transcript": text,
        "status": "ready_for_confirmation" if not missing else "needs_clarification",
        "product_name": product_name or None,
        "quantity": quantity,
        "unit": unit,
        "operation": operation,
        "confidence": None,
        "confidence_calibrated": False,
        "requires_confirmation": True,
        "missing_fields": missing,
    }


@lru_cache(maxsize=2)
def _load_whisper_model(model_size: str):
    try:
        import whisper
    except ImportError as error:
        raise VoiceUnavailable(
            "Audio transcription is optional; install the 'voice' extra and FFmpeg."
        ) from error
    return whisper.load_model(model_size)


def transcribe_audio(
    content: bytes,
    filename: str,
    *,
    language: str | None = None,
    task: str = "transcribe",
    model_size: str = "base",
) -> dict:
    extension = Path(filename).suffix.casefold()
    if extension not in ALLOWED_AUDIO_EXTENSIONS:
        raise VoiceProcessingError("Upload a WAV, MP3, M4A, FLAC, OGG, or MP4 audio file")
    if not content:
        raise VoiceProcessingError("Audio file is empty")
    if len(content) > MAX_AUDIO_BYTES:
        raise VoiceProcessingError("Audio file exceeds the 25 MB limit")
    if task not in {"transcribe", "translate"}:
        raise ValueError("task must be 'transcribe' or 'translate'")
    if model_size not in {"tiny", "base", "small", "medium", "large"}:
        raise ValueError("model_size must be a supported Whisper model")
    if shutil.which("ffmpeg") is None:
        raise VoiceUnavailable(
            "Whisper requires FFmpeg on PATH; install FFmpeg before transcribing."
        )
    model = _load_whisper_model(model_size)
    try:
        with tempfile.NamedTemporaryFile(suffix=extension) as audio_file:
            audio_file.write(content)
            audio_file.flush()
            result = model.transcribe(
                audio_file.name,
                language=language,
                task=task,
                fp16=False,
            )
    except FileNotFoundError as error:
        raise VoiceUnavailable(
            "Whisper requires FFmpeg on PATH; install FFmpeg before transcribing."
        ) from error
    except subprocess.CalledProcessError as error:
        raise VoiceProcessingError(f"Audio decoding failed: {error}") from error

    transcript = str(result.get("text", "")).strip()
    parsed = parse_inventory_transcript(transcript) if transcript else {
        "transcript": "",
        "status": "needs_clarification",
        "product_name": None,
        "quantity": None,
        "unit": None,
        "operation": None,
        "confidence": None,
        "confidence_calibrated": False,
        "requires_confirmation": True,
        "missing_fields": ["transcript"],
    }
    return {
        "language": result.get("language"),
        "task": task,
        "transcript": transcript,
        "command": parsed,
        "requires_confirmation": True,
    }
