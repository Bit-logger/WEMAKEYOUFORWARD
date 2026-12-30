"""Reading JSON that a browser sent. PostgreSQL can't store the zero character or half an emoji, and thousands of
nested brackets stop Python's reader: without this each of them would end in a server error."""
import re

from flask.json.provider import DefaultJSONProvider

_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")


def clean(value):
    if isinstance(value, str):
        return _UNSTORABLE.sub("", value)
    if isinstance(value, list):
        return [clean(x) for x in value]
    if isinstance(value, dict):
        return {clean(k): clean(x) for k, x in value.items()}
    return value


class SafeJSON(DefaultJSONProvider):
    def loads(self, s, **kwargs):
        try:
            return clean(super().loads(s, **kwargs))
        except RecursionError as exc:
            raise ValueError("The JSON is nested too deeply.") from exc
