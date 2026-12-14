"""Voice join / leave / move detection for the alert popup.

Compares who is in which voice channel between snapshots. The baseline resets (no alerts)
whenever `key` changes: switching between live and fake data, the Discord app connecting
or dropping, or you changing channel. Without that, invisible people would "join" the
moment your call switches from widget data to the Discord app's data.
"""


class VoiceWatcher:
    def __init__(self):
        self.prev = None
        self.prev_live = set()
        self.key = None

    def update(self, snap, key):
        cur = {m["name"]: ch["channel"]
               for ch in snap.get("voice", []) for m in ch["members"] if not m.get("you")}
        live = {m["name"]: ch["channel"]
                for ch in snap.get("voice", []) for m in ch["members"] if m.get("streaming")}
        if self.prev is None or key != self.key:
            self.prev, self.key, self.prev_live = cur, key, set(live)
            return []
        groups = {}   # (kind, channel, from) -> names

        def add(kind, channel, name, src=None):
            groups.setdefault((kind, channel, src), []).append(name)

        for name, channel in cur.items():
            before = self.prev.get(name)
            if before is None:
                add("join", channel, name)
            elif before != channel:
                add("move", channel, name, before)
        for name, channel in self.prev.items():
            if name not in cur:
                add("leave", channel, name)
        for name, channel in live.items():
            if name not in self.prev_live:
                add("live", channel, name)
        self.prev, self.prev_live = cur, set(live)
        order = {"join": 0, "move": 1, "live": 2, "leave": 3}
        return [{"kind": k, "channel": c, "from": f, "names": sorted(n, key=str.lower)}
                for (k, c, f), n in sorted(groups.items(), key=lambda kv: order[kv[0][0]])]
