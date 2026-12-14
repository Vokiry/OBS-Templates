import json

KIND_TITLES = {
    "sub": "NEW SUB",
    "resub": "RESUB",
    "gift": "GIFT SUB",
    "raid": "RAID",
    "cheer": "CHEER",
    "donate": "DONATION",
    "follow": "NEW FOLLOWER",
}


def normalize(payload: dict) -> dict:
    msg_type = payload.get("type")
    # Pass through any already-typed message that is not an alert
    if msg_type is not None and msg_type != "alert":
        return payload
    kind = str(payload.get("kind", "donate")).lower()
    title = payload.get("title") or KIND_TITLES.get(kind, kind.upper())
    body = payload.get("body") or payload.get("user") or ""
    res = {
        "type": "alert",
        "kind": kind,
        "title": str(title).upper(),
        "body": str(body),
    }
    if "user" in payload:
        res["user"] = str(payload["user"])
    if "amount" in payload:
        res["amount"] = str(payload["amount"])
    if "message" in payload:
        res["message"] = str(payload["message"])
    if "voiceUrl" in payload:
        res["voiceUrl"] = str(payload["voiceUrl"])
    if "aiVoiceUrl" in payload:
        res["aiVoiceUrl"] = str(payload["aiVoiceUrl"])
    if "aiResponse" in payload:
        res["aiResponse"] = str(payload["aiResponse"])
    if "youtubeId" in payload:
        res["youtubeId"] = str(payload["youtubeId"])
    if "is_replay" in payload:
        res["is_replay"] = bool(payload["is_replay"])
    if "dnd" in payload:
        res["dnd"] = bool(payload["dnd"])
    if "isTest" in payload:
        res["isTest"] = bool(payload["isTest"])
    if "isRerun" in payload:
        res["isRerun"] = bool(payload["isRerun"])
    return res


def encode(payload: dict) -> str:
    return json.dumps(normalize(payload), ensure_ascii=False)
