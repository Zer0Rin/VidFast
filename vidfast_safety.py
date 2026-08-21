"""Small, dependency-free serializers for provider-controlled values.

Provider JSON is untrusted even when it arrives with an HTTP 2xx status.  This
module is deliberately shared by protocol adapters and task history so the
same value cannot become safe at one boundary and unsafe at the next one.
"""

import math
import re
from urllib.parse import urlsplit, urlunsplit


MAX_PROVIDER_TEXT = 512
MAX_PUBLIC_TEXT = 4096
_MAX_URL_LENGTH = 8192
_MAX_USAGE_DEPTH = 5
_MAX_USAGE_ITEMS = 64
_MAX_USAGE_NUMBER = 10 ** 18
_DROP = object()

_HTTP_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_QUOTED_AUTHORIZATION_RE = re.compile(
    r"(?P<prefix>(?<![\w-])(?:[\"']?authorization[\"']?)\s*[:=]\s*)"
    r"(?P<quote>[\"'])(?:bearer\s+)?"
    r"(?P<secret>(?:(?!(?P=quote))[\s\S])*)(?P=quote)",
    re.IGNORECASE)
_AUTHORIZATION_RE = re.compile(
    r"(?P<prefix>(?<![\w-])(?:[\"']?authorization[\"']?)\s*[:=]\s*)"
    r"(?![\"'])(?:[a-z][a-z0-9._~-]*\s+)?[^\s\"'`,;}\]]+",
    re.IGNORECASE)
_BARE_BEARER_RE = re.compile(
    r"(?<![\w-])bearer\s+[^\s\"'`,;}\]]+", re.IGNORECASE)
_QUOTED_API_CREDENTIAL_RE = re.compile(
    r"(?P<prefix>(?<![\w-])(?:[\"']?(?:x[_-]?api[_-]?key|api[_-]?key|"
    r"(?:access|refresh|id|session|auth)[_-]?token|client[_-]?secret|"
    r"(?:secret|private)[_-]?key|token|signature|credential)[\"']?)"
    r"\s*[:=]\s*)(?P<quote>[\"'])"
    r"(?P<secret>(?:(?!(?P=quote))[\s\S])*)(?P=quote)",
    re.IGNORECASE)
_API_CREDENTIAL_RE = re.compile(
    r"(?P<prefix>(?<![\w-])(?:[\"']?(?:x[_-]?api[_-]?key|api[_-]?key|"
    r"(?:access|refresh|id|session|auth)[_-]?token|client[_-]?secret|"
    r"(?:secret|private)[_-]?key|token|signature|credential)[\"']?)"
    r"\s*[:=]\s*)(?![\"'])"
    r"[^\s\"'`,;}\]]+",
    re.IGNORECASE)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_SURROGATE_RE = re.compile(r"[\ud800-\udfff]")


def validated_http_url(value):
    """Return an absolute credential-free HTTP(S) URL, otherwise ``None``."""
    if (not isinstance(value, str) or not value or
            len(value) > _MAX_URL_LENGTH or value != value.strip() or
            _CONTROL_RE.search(value) or _SURROGATE_RE.search(value) or
            "\\" in value or
            any(character.isspace() for character in value)):
        return None
    try:
        parts = urlsplit(value)
        # Accessing ``port`` also rejects malformed and out-of-range ports.
        parts.port
    except (TypeError, ValueError):
        return None
    if parts.scheme.lower() not in {"http", "https"}:
        return None
    if not parts.netloc or not parts.hostname or "%" in parts.netloc:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if any(character.isspace() for character in parts.netloc):
        return None
    return value


def public_http_url(value):
    """Return a safe display/persistence URL without query or fragment."""
    validated = validated_http_url(value)
    if validated is None:
        return None
    parts = urlsplit(validated)
    return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path, "", ""))


def _redact_url(match):
    raw = match.group(0)
    # Punctuation commonly terminates a URL in provider prose.  Keep it out of
    # parsing, then restore it after the safe representation.
    suffix = ""
    while raw and raw[-1] in ",;)]}":
        suffix = raw[-1] + suffix
        raw = raw[:-1]
    public = public_http_url(raw)
    if public is None:
        return "[\u5df2\u9690\u85cf\u5730\u5740]" + suffix
    parts = urlsplit(raw)
    marker = "?[\u5df2\u9690\u85cf]" if parts.query or parts.fragment else ""
    return public + marker + suffix


def _redact_authorization(match):
    return match.group("prefix") + "[\u5df2\u9690\u85cf]"


def _redact_api_credential(match):
    return match.group("prefix") + "[\u5df2\u9690\u85cf]"


def _redact_quoted_credential(match):
    quote = match.group("quote")
    return match.group("prefix") + quote + "[\u5df2\u9690\u85cf]" + quote


def sanitize_text(value, max_length=MAX_PROVIDER_TEXT):
    """Redact credential-shaped text and cap its public representation."""
    if not isinstance(value, str):
        return ""
    if type(max_length) is not int or max_length <= 0:
        return ""
    text = _SURROGATE_RE.sub("\ufffd", value)
    text = _CONTROL_RE.sub(" ", text).strip()
    text = _HTTP_URL_IN_TEXT_RE.sub(_redact_url, text)
    text = _QUOTED_AUTHORIZATION_RE.sub(_redact_quoted_credential, text)
    text = _AUTHORIZATION_RE.sub(_redact_authorization, text)
    text = _BARE_BEARER_RE.sub("Bearer [\u5df2\u9690\u85cf]", text)
    text = _QUOTED_API_CREDENTIAL_RE.sub(_redact_quoted_credential, text)
    text = _API_CREDENTIAL_RE.sub(_redact_api_credential, text)
    if len(text) > max_length:
        if max_length == 1:
            return "\u2026"
        text = text[:max_length - 1] + "\u2026"
    return text


_USAGE_KEYS = {
    # Common container names.
    "usage", "detail", "details", "breakdown", "bytype", "input",
    "output", "total", "prompt", "completion", "cached", "reasoning",
    "audio", "video", "image", "text",
    # Token measurements used by OpenAI-style and provider-specific schemas.
    "token", "tokens", "tokencount", "inputtoken", "inputtokens",
    "outputtoken", "outputtokens", "totaltoken", "totaltokens",
    "prompttoken", "prompttokens", "completiontoken", "completiontokens",
    "cachedtoken", "cachedtokens", "reasoningtoken", "reasoningtokens",
    "audiotokens", "videotokens", "imagetokens", "texttokens",
    "inputtokensdetails", "outputtokensdetails",
    # Time, media-count, and billing measurements observed in video APIs.
    "second", "seconds", "inputsecond", "inputseconds", "outputsecond",
    "outputseconds", "duration", "count", "inputcount", "outputcount",
    "imagecount", "inputimagecount", "outputimagecount", "videocount",
    "inputvideocount", "outputvideocount", "audiocount",
    "inputaudiocount", "outputaudiocount", "credit", "credits", "cost",
    "amount", "units", "requests",
}

_PROVIDER_TEXT_KEYS = {
    "message", "msg", "errormessage", "providermessage", "detail",
    "statusmessage", "reason", "description",
}
_PROVIDER_ERROR_KEYS = {"error", "errors"}
_CREDENTIAL_KEYS = {
    "authorization", "apikey", "accesskey", "accesstoken", "secrettoken",
    "secretkey", "password", "credential", "credentials", "xapikey",
    "clientsecret", "token", "signature", "accesskeyid",
    "secretaccesskey",
}


def _canonical_usage_key(value):
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _is_credential_key(canonical):
    return (canonical in _CREDENTIAL_KEYS or
            canonical.endswith(("token", "secret", "password")) or
            canonical in {"privatekey", "refreshkey", "signingkey"})


def _sanitize_usage_value(value, depth):
    if depth > _MAX_USAGE_DEPTH:
        return _DROP
    if type(value) is int:
        if 0 <= value <= _MAX_USAGE_NUMBER:
            return value
        return _DROP
    if type(value) is float:
        if math.isfinite(value) and 0 <= value <= _MAX_USAGE_NUMBER:
            return value
        return _DROP
    if value is None:
        return None
    if isinstance(value, dict):
        result = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= _MAX_USAGE_ITEMS:
                break
            if (not isinstance(key, str) or len(key) > 128 or
                    _SURROGATE_RE.search(key) or
                    _canonical_usage_key(key) not in _USAGE_KEYS):
                continue
            safe = _sanitize_usage_value(item, depth + 1)
            if safe is not _DROP:
                result[key] = safe
        return result
    if isinstance(value, list):
        result = []
        for item in value[:_MAX_USAGE_ITEMS]:
            safe = _sanitize_usage_value(item, depth + 1)
            if safe is not _DROP:
                result.append(safe)
        return result
    return _DROP


def sanitize_usage(value):
    """Recursively retain only known metric fields and JSON metric types."""
    if value is None:
        return None
    if not isinstance(value, dict):
        return None
    safe = _sanitize_usage_value(value, 0)
    return safe if isinstance(safe, dict) else None


def _sanitize_provider_text_tree(value, budget, depth=0):
    """Sanitize a message/error structure under one shared text budget."""
    if depth > 5 or budget[0] <= 0:
        return _DROP
    if isinstance(value, str):
        safe = sanitize_text(value, min(MAX_PROVIDER_TEXT, budget[0]))
        budget[0] -= len(safe)
        return safe
    if isinstance(value, dict):
        result = {}
        for key, item in list(value.items())[:16]:
            if (not isinstance(key, str) or len(key) > 128 or
                    _SURROGATE_RE.search(key)):
                continue
            canonical = _canonical_usage_key(key)
            if _is_credential_key(canonical):
                continue
            safe_key = sanitize_text(key, min(64, budget[0]))
            budget[0] -= len(safe_key)
            safe = _sanitize_provider_text_tree(item, budget, depth + 1)
            if safe is not _DROP:
                result[safe_key] = safe
            if budget[0] <= 0:
                break
        return result
    if isinstance(value, list):
        result = []
        for item in value[:16]:
            safe = _sanitize_provider_text_tree(item, budget, depth + 1)
            if safe is not _DROP:
                result.append(safe)
            if budget[0] <= 0:
                break
        return result
    if value is None or type(value) in {bool, int, float}:
        if type(value) is float and not math.isfinite(value):
            return None
        return value
    return _DROP


def _normalize_url_paths(paths):
    result = []
    for path in paths or ():
        if not isinstance(path, str) or not path or len(path) > 256:
            continue
        parts = tuple(path.split("."))
        if all(parts) and parts not in result:
            result.append(parts)
    return tuple(result)


def sanitize_provider_payload(value, depth=0, field_name=None,
                              _text_context=False, preserve_url_paths=(),
                              _path=(), _normalized_url_paths=None):
    """Copy provider JSON while sanitizing its public diagnostic fields.

    Only validated URLs at explicitly registered result paths retain their
    short-lived query signature for the immediate download lifecycle.
    Everything else is treated as public diagnostic text.
    """
    if depth > 8:
        return None
    if _normalized_url_paths is None:
        _normalized_url_paths = _normalize_url_paths(preserve_url_paths)
    canonical = (_canonical_usage_key(field_name)
                 if isinstance(field_name, str) else "")
    text_context = (_text_context or canonical in _PROVIDER_TEXT_KEYS or
                    canonical in _PROVIDER_ERROR_KEYS)
    if canonical == "usage":
        return sanitize_usage(value)
    if _is_credential_key(canonical):
        return None
    if canonical in _PROVIDER_TEXT_KEYS or canonical in _PROVIDER_ERROR_KEYS:
        return _sanitize_provider_text_tree(value, [MAX_PROVIDER_TEXT])
    if isinstance(value, str):
        if (_path in _normalized_url_paths and
                validated_http_url(value) is not None):
            return value
        if canonical == "status":
            return sanitize_text(value, 128)
        return sanitize_text(value, MAX_PROVIDER_TEXT)
    if isinstance(value, dict):
        result = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= 128:
                break
            if (not isinstance(key, str) or len(key) > 128 or
                    _SURROGATE_RE.search(key)):
                continue
            key_canonical = _canonical_usage_key(key)
            if _is_credential_key(key_canonical):
                continue
            result[key] = sanitize_provider_payload(
                item, depth + 1, field_name=key,
                _text_context=text_context,
                preserve_url_paths=preserve_url_paths,
                _path=_path + (key,),
                _normalized_url_paths=_normalized_url_paths)
        return result
    if isinstance(value, list):
        return [
            sanitize_provider_payload(
                item, depth + 1, field_name=field_name,
                _text_context=text_context,
                preserve_url_paths=preserve_url_paths,
                _path=_path,
                _normalized_url_paths=_normalized_url_paths)
            for item in value[:128]
        ]
    if value is None or type(value) in {bool, int, float}:
        if type(value) is float and not math.isfinite(value):
            return None
        return value
    return None
