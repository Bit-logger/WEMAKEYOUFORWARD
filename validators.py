"""
Input validation for employer registration and company profile forms.
Pure functions — no Flask imports — so they are easy to unit test.
"""
import re
from urllib.parse import urlsplit

# ISO code, display name, international dial code - every country, with popular markets first.
_PINNED = ["AU", "IN", "US", "GB", "CA", "NZ", "SG", "AE", "DE", "FR", "IE", "ZA"]
_FALLBACK = [
    {"code": "AU", "name": "Australia", "dial": "61"}, {"code": "IN", "name": "India", "dial": "91"},
    {"code": "US", "name": "United States", "dial": "1"}, {"code": "GB", "name": "United Kingdom", "dial": "44"},
]


def _load_countries():
    import json, os
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "geo", "countries.json")
    try:
        with open(path, encoding="utf-8") as fh:
            rows = [{"code": c["c"], "name": c["n"], "dial": c["d"]} for c in json.load(fh) if c.get("d")]
    except (OSError, ValueError):
        return list(_FALLBACK)
    pinned = [next(r for r in rows if r["code"] == code) for code in _PINNED if any(r["code"] == code for r in rows)]
    return pinned + sorted((r for r in rows if r["code"] not in _PINNED), key=lambda r: r["name"])


COUNTRIES = _load_countries()
COUNTRY_BY_CODE = {c["code"]: c for c in COUNTRIES}

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$")


_HOST_RE = re.compile(r"^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$")


def sanitize_html(value):
    """Strip or neutralize executable scripts, event handlers, and javascript: protocols."""
    if not value:
        return ""
    text = str(value)
    text = re.sub(r"<\s*script[^>]*>.*?<\s*/\s*script\s*>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<\s*script[^>]*>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<\s*iframe[^>]*>.*?<\s*/\s*iframe\s*>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<\s*iframe[^>]*>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\bon\w+\s*=\s*['\"][^'\"]*['\"]", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\bon\w+\s*=\s*[^\s>]+", "", text, flags=re.IGNORECASE)
    text = re.sub(r"javascript\s*:", "blocked-js:", text, flags=re.IGNORECASE)
    return text



def normalise_email(value):
    return value.strip().lower() if isinstance(value, str) else ""


def validate_email(email):
    """Return an error message, or None if the address looks valid."""
    if not email:
        return "Enter your email address."
    if len(email) > 254 or not _EMAIL_RE.match(email):
        return "Enter a valid email address, like you@company.com."
    return None


# Employers sign up and post jobs with their company's own address. These belong to anybody.
_FREE_MAIL_NAMES = {"gmail", "googlemail", "outlook", "hotmail", "yahoo", "ymail", "rocketmail", "rediffmail", "yandex", "gmx"}
_FREE_MAIL_DOMAINS = {
    "live.com", "live.com.au", "live.co.uk", "live.in", "msn.com", "icloud.com", "me.com", "mac.com", "aol.com",
    "proton.me", "protonmail.com", "pm.me", "zohomail.com", "zohomail.in", "mail.com", "tutanota.com", "tuta.io",
    "fastmail.com", "hey.com", "inbox.com", "web.de", "mail.ru", "qq.com", "163.com", "126.com",
    "bigpond.com", "bigpond.net.au", "optusnet.com.au", "tpg.com.au", "iinet.net.au",
}
# Well-known services that give anybody a mailbox for a few minutes. New ones appear all the time, so this list stops the
# common ones; an account still works only after its email address has been confirmed.
_THROWAWAY_DOMAINS = {
    "10minutemail.com", "10minutemail.net", "10minutemail.org", "20minutemail.com", "33mail.com", "anonbox.net",
    "burnermail.io", "byom.de", "deadaddress.com", "discard.email", "discardmail.com", "dispostable.com", "dropmail.me",
    "emailondeck.com", "fakeinbox.com", "fakemail.net", "fakemailgenerator.com", "getairmail.com", "getnada.com",
    "grr.la", "guerrillamail.biz", "guerrillamail.com", "guerrillamail.de", "guerrillamail.info", "guerrillamail.net",
    "guerrillamail.org", "guerrillamailblock.com", "harakirimail.com", "inboxbear.com", "inboxkitten.com", "incognitomail.org",
    "jetable.org", "mail-temp.com", "mail.tm", "mailcatch.com", "maildrop.cc", "mailexpire.com", "mailinator.com",
    "mailinator.net", "mailnesia.com", "mailnull.com", "mailsac.com", "mailtemp.net", "minuteinbox.com", "mintemail.com",
    "mohmal.com", "moakt.cc", "moakt.com", "mytemp.email", "nada.email", "one-time.email", "pokemail.net", "sharklasers.com",
    "spam4.me", "spambog.com", "spambox.us", "spamex.com", "spamgourmet.com", "temp-mail.io", "temp-mail.org", "tempail.com",
    "tempemail.com", "tempinbox.com", "tempmail.com", "tempmail.dev", "tempmail.net", "tempmail.plus", "tempmailo.com",
    "tempr.email", "throwawaymail.com", "trash-mail.com", "trashmail.com", "trashmail.de", "trashmail.net", "trbvm.com",
    "wegwerfmail.de", "yopmail.com", "yopmail.fr", "yopmail.net",
    "1secmail.com", "1secmail.net", "1secmail.org", "luxusmail.org",
}
THROWAWAY_ERROR = "Temporary email addresses can't be used. Enter an address you will keep, so that employers can reach you."
COMPANY_EMAIL_ERROR = ("Use your company email address, like you@yourcompany.com. Personal addresses such as Gmail, "
                       "Outlook or Yahoo can't be used for an employer account.")


def is_company_email(email):
    domain = normalise_email(email).rpartition("@")[2]
    return (bool(domain) and domain not in _FREE_MAIL_DOMAINS and domain.split(".")[0] not in _FREE_MAIL_NAMES
            and not is_throwaway_email(email))


def is_throwaway_email(email):
    parts = normalise_email(email).rpartition("@")[2].split(".")            # eu.mailinator.com is mailinator.com too
    return any(".".join(parts[i:]) in _THROWAWAY_DOMAINS for i in range(len(parts) - 1))


def validate_new_email(email):
    """For a new job seeker account. Accounts that exist already can always log in."""
    return validate_email(email) or (THROWAWAY_ERROR if is_throwaway_email(email) else None)


def validate_company_email(email):
    return validate_email(email) or (None if is_company_email(email) else COMPANY_EMAIL_ERROR)


# What people choose most. Compared without the numbers and signs around the word and with "0" read as "o" and so on, so
# "Password1", "p@ssw0rd!" and "123qwerty" are all found.
_EASY_WORDS = {
    "abc", "abcd", "abcde", "abcdef", "abcdefg", "abcdefgh", "admin", "administrator", "asdf", "asdfgh", "asdfghjkl",
    "australia", "baseball", "changeme", "computer", "cricket", "dragon", "employer", "football", "hello", "iloveyou",
    "india", "jobflex", "jobseeker", "jordan", "letmein", "login", "master", "melbourne", "michael", "monkey", "mypassword",
    "pass", "password", "passwords", "princess", "qazwsx", "qwer", "qwert", "qwerty", "qwertyui", "qwertyuiop", "samsung",
    "secret", "shadow", "summer", "sunshine", "superman", "sydney", "test", "testing", "welcome", "winter", "zxcvbnm",
}
_EASY_MIXES = {"1q2w3e4r", "1q2w3e4r5t", "q1w2e3r4", "q1w2e3r4t5", "1qaz2wsx", "a1b2c3d4", "abc123abc", "qwe123qwe", "123abc123"}
_LOOKALIKES = str.maketrans("@$013457", "asoieast")


def _easy_password(password):
    text = password.lower()
    word = re.sub(r"^[\W\d_]+|[\W\d_]+$", "", text)                        # the word without what is around it
    swapped = re.sub(r"[\d\W_]+$", "", text).translate(_LOOKALIKES)         # p@ssw0rd1 -> password
    return (len(word) < 3 or word in _EASY_WORDS or swapped in _EASY_WORDS or text in _EASY_MIXES
            or len(set(text)) < 4)                                           # aaaaaaa1


def validate_new_password(password):
    if not password:
        return "Create a password."
    if len(password) < 8:
        return "Use at least 8 characters."
    if len(password) > 128:
        return "Use 128 characters or fewer."
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        return "Include at least one letter and one number."
    if _easy_password(password):
        return "That password is too easy to guess. Choose a less common one, for example three words and a number."
    return None


def check_same_password(errors, password, again):
    """Adds the error of the "Confirm password" field. Only when the password itself is fine: one message at a time.
    again is None when the password was not asked for twice."""
    if again is not None and "password" not in errors and password != again:
        errors["password_confirm"] = "The two passwords are not the same." if again else "Enter the password again."
    return errors


KEYBOARD_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")


def validate_job_role(value):
    """Refuses what can't be a job title: nothing, only signs, or a run along the keyboard. "HR" and "CNC" are real."""
    letters = "".join(c for c in value if c.isalpha()).lower()
    if not value:
        return "Job role is required."
    if len(letters) < 2 or len(set(letters)) < 2 or len(letters) >= 4 and any(letters in row for row in KEYBOARD_ROWS):
        return "Enter a real job title, like Nurse or Data Engineer."
    return None


def clean_text(value, max_len):
    """Trim and collapse internal whitespace."""
    return re.sub(r"\s+", " ", (value if isinstance(value, str) else "").strip())[:max_len]


def clean_block(value, max_len):
    """Text of several lines: spaces at the ends and more than one empty line are removed."""
    lines = [" ".join(x.split()) for x in (value if isinstance(value, str) else "").strip().splitlines()]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines))[:max_len]


def clean_website(value):
    """(address, error message). "www.company.com" becomes https://www.company.com."""
    url = (value if isinstance(value, str) else "").strip()
    if not url:
        return "", None
    if "://" not in url:
        url = "https://" + url
    wrong = "Enter a website address, like www.company.com."
    try:
        parts = urlsplit(url)
        host, _port = parts.hostname or "", parts.port
    except ValueError:
        return url, wrong
    if parts.scheme not in ("http", "https") or parts.username is not None or len(url) > 200 \
            or any(c.isspace() or c in "\"'<>\\" for c in url) or not _HOST_RE.match(host):
        return url, wrong
    return url, None


def text(body, key):
    """The text sent under `key`. Anything that is not text (a number, a list, nothing) counts as empty."""
    return body[key] if isinstance(body.get(key), str) else ""


def digits_only(value):
    return re.sub(r"\D", "", value or "")


def format_abn(digits):
    return f"{digits[:2]} {digits[2:5]} {digits[5:8]} {digits[8:11]}" if len(digits) == 11 else digits


def is_valid_abn(value):
    """Official ABN checksum: subtract 1 from the first digit, apply weights, sum % 89 == 0."""
    d = digits_only(value)
    if len(d) != 11:
        return False
    nums = [int(c) for c in d]
    nums[0] -= 1
    weights = [10, 1, 3, 5, 7, 9, 11, 13, 15, 17, 19]
    return sum(n * w for n, w in zip(nums, weights)) % 89 == 0


def normalise_phone(country_code, value):
    """
    Return (national_digits, error). Leading trunk zeros are dropped, so
    '0412 345 678' and '412 345 678' are stored identically.
    """
    digits = digits_only(value).lstrip("0")
    if not digits:
        return "", "Enter a contact number."
    if country_code == "AU":
        if len(digits) != 9 or digits[0] not in "23478":
            return "", "Enter a valid Australian number, like 412 345 678."
    elif not 6 <= len(digits) <= 14:
        return "", "Enter a valid phone number."
    return digits, None


def format_phone(country_code, digits):
    country = COUNTRY_BY_CODE.get(country_code)
    if not country or not digits:
        return digits
    if len(digits) == 9:
        return f"+{country['dial']} {digits[:3]} {digits[3:6]} {digits[6:]}"
    return f"+{country['dial']} {digits}"
