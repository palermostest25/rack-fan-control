"""Quick commands: "keep CPU under 65 C for 30 minutes". A few fixed sentences turned into the same requests
the sliders make, for the person to confirm. Anything not fully said is refused with what is missing."""

import re

WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "eight": 8, "ten": 10, "twelve": 12, "fifteen": 15,
         "twenty": 20, "thirty": 30, "forty-five": 45, "sixty": 60, "half an": 0.5}
NUM = r"\d+(?:\.\d+)?"
UNITS = {"m": 1, "min": 1, "mins": 1, "minute": 1, "minutes": 1, "h": 60, "hr": 60, "hrs": 60, "hour": 60, "hours": 60, "day": 1440, "days": 1440}
FOR_EVER = r"until (?:i )?cancel(?:led|ed)?|until further notice"
LENGTH = re.compile(rf"\s*,?\s*(?:for\s+(?P<n>{NUM}|{'|'.join(sorted(WORDS, key=len, reverse=True))})\s*(?P<u>[a-z]+)|(?P<ever>{FOR_EVER}))\s*$")


def _length(text):
    m = LENGTH.search(text)
    if not m:
        raise ValueError("say for how long: for 30 minutes, for 2 hours, or until cancelled")
    if m.group("ever"):
        return text[:m.start()], None
    if m.group("u") not in UNITS:
        raise ValueError(f"{m.group('u')!r} is not a time: use minutes, hours or days")
    n = WORDS.get(m.group("n")) or float(m.group("n"))
    minutes = n * UNITS[m.group("u")]
    if minutes != int(minutes) or minutes < 1:
        raise ValueError("use whole minutes")
    return text[:m.start()], int(minutes)


def _scope(words, groups):
    words = words.strip()
    if words in ("fans", "the fans", "all fans", "all the fans", "every fan", "fan speed", "cooling on all fans"):
        return "all"
    m = re.fullmatch(r"fans? ((?:\d+)(?:(?:\s*,\s*|\s+and\s+)\d+)*)", words)
    if m:
        return sorted({int(n) for n in re.findall(r"\d+", m.group(1))})
    m = re.fullmatch(r"(?:the )?(?:group )?(.+?)(?: fans| group)?", words)
    name = next((g for g in groups if m and g.lower() == m.group(1)), None)
    if name:
        return f"group:{name}"
    raise ValueError(f"which fans is {words!r}? say all fans, fan 3, or the name of a group" if words else "say which fans: all fans, fan 3, or a group")


def parse(text, cfg):
    """{"action": "ask"|"cancel", "key", "body"}. Raises ValueError with what is wrong or missing."""
    said = " ".join(str(text or "").lower().replace("°", " ").replace("degrees", " ").split()).rstrip(".!")
    if not said or len(said) > 160 or not re.fullmatch(r"[a-z0-9 .,+%/'-]+", said):
        raise ValueError("try: keep CPU under 65 C for 30 minutes")
    said = re.sub(r"^(please|can you|could you) ", "", said)

    m = re.fullmatch(r"(?:cancel|stop|end)(?: the)? (boost|more cooling|target|full cooling|full speed|profile|minimum|everything|all)", said) \
        or re.fullmatch(r"(return to|back to)(?: the)? schedule", said)
    if m:
        what = m.group(1)
        keys = {"boost": ["boost"], "more cooling": ["boost"], "target": ["target"], "full cooling": ["full"], "full speed": ["full"],
                "profile": ["override"], "minimum": ["absolute"]}.get(what, ["boost", "target", "full", "override", "absolute"])
        return {"action": "cancel", "keys": keys}

    m = re.match(r"keep (?:the )?(?:cpus?|processors?)(?: package| temperature)? (?:under|below|at)\b", said)
    if m:
        rest, minutes = _length(said[m.end():])
        v = re.fullmatch(rf"\s*({NUM})\s*([a-z%]*)", rest)
        if not v:
            raise ValueError("say the temperature: keep CPU under 65 C for 30 minutes")
        if v.group(2) not in ("c", "celsius"):
            raise ValueError(f"{v.group(1)} what? Say it in Celsius, like {v.group(1)} C" if not v.group(2) else "temperatures are in Celsius here, like 65 C")
        return {"action": "ask", "key": "target", "body": {"celsius": float(v.group(1)), "minutes": minutes, "scope": "all"}}
    if re.match(rf"keep (?:it |everything )?(?:under|below) {NUM}", said):
        raise ValueError("keep what under that? Say: keep CPU under 65 C for 30 minutes")

    m = re.match(r"(?:increase|raise|boost|speed up) (.*?)\s*by\b", said) or re.match(r"(?:increase|raise|boost)\s*(by)\b", said)
    if m:
        rest, minutes = _length(said[m.end():])
        v = re.fullmatch(rf"\s*({NUM})\s*(points?|percentage points?|percent|%)?", rest)
        if not v:
            raise ValueError("say by how much: increase fans by 10 points for an hour")
        if v.group(2) in (None, "percent", "%"):
            raise ValueError(f"{v.group(1)} what? Say points: 10 points turns 35 % into 45 %")
        return {"action": "ask", "key": "boost", "body": {"points": float(v.group(1)), "minutes": minutes, "scope": _scope("" if m.group(1) == "by" else m.group(1), cfg["groups"])}}

    m = re.match(r"(?:full cooling|full speed|all fans (?:to )?(?:100 ?%|full(?: speed)?))\b(?: now)?", said)
    if m:
        _, minutes = _length(said[m.end():] or " ")
        return {"action": "ask", "key": "full", "body": {"minutes": minutes}}

    m = re.match(r"(?:use|switch to|run)(?: the)? (.+)", said)
    if m:
        rest, minutes = _length(m.group(1))
        name = re.sub(r" profile$", "", rest.strip())
        pid = next((i for i, p in cfg["profiles"].items() if name in (p["name"].lower(), i)), None)
        if not pid:
            raise ValueError(f"there is no profile called {name!r}")
        return {"action": "ask", "key": "override", "body": {"profile": pid, "minutes": minutes}}
    raise ValueError("try: keep CPU under 65 C for 30 minutes, increase fans by 10 points for an hour, or full cooling for 10 minutes")
