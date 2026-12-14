"""Combines the server widget (whole server, every ~20 s) with the local Discord app
connection (your own call, instant, includes invisible people) into one snapshot in the
same shape as mock.MockDiscord.snapshot().

Rules:
  - Your current call comes from the Discord app: its member list wins. Anyone in it who
    isn't in the widget's online list is invisible ("invisible": True).
  - Games come from the widget (the Discord app doesn't report other people's games).
  - Join times: the Discord app's exact time if it saw the join, else the widget's.
  - Other channels, the online list and the offline list come from the widget.
  - Without the Discord app (closed, not in a call), it's just the widget.
"""


class LiveDiscord:
    def __init__(self, widget, local=None):
        self.widget = widget
        self.local = local

    @property
    def updated(self):
        return self.widget.updated

    def snapshot(self):
        base = self.widget.snapshot()
        loc = self.local.snapshot() if self.local else None
        if not loc:
            return base
        online = {p["name"]: p for p in base["online"]}
        widget_members = {m["name"]: m for ch in base["voice"] for m in ch["members"]}

        me = (self.local.user or {}).get("id")
        members = []
        for m in loc["members"]:
            w = widget_members.get(m["name"], {})
            joined = m["joined"] or w.get("joined")
            members.append({
                "name": m["name"],
                "muted": m["muted"], "deaf": m["deaf"], "server_muted": m["server_muted"],
                "speaking": m["speaking"],
                "streaming": m.get("streaming", False),
                "video": m.get("video", False),
                "status": (online.get(m["name"]) or {}).get("status", "online"),
                "game": w.get("game") or (online.get(m["name"]) or {}).get("activity"),
                "joined": joined,
                "invisible": m["name"] not in online,
                "you": m.get("id") == me,
            })
        members.sort(key=lambda x: (x["joined"] is not None, x["joined"] or 0))
        since = None if any(x["joined"] is None for x in members) else min(x["joined"] for x in members)

        name = loc["channel"]["name"]
        voice = []
        mine = {"channel": name, "since": since, "members": members, "yours": True}
        replaced = False
        for ch in base["voice"]:
            if ch["channel"] == name:
                voice.append(mine)
                replaced = True
            else:
                voice.append(ch)
        if not replaced:
            voice.insert(0, mine)   # e.g. a channel the widget can't see
        return {"voice": voice, "online": base["online"], "offline": base["offline"]}
