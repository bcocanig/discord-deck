"""Fake Discord data for the virtual screen, until the real bot is wired in.

snapshot() returns the same shape the real Discord source will produce:
  {"voice":   [{"channel", "since", "status"?,
                "members": [{"name", "muted", "deaf", "server_muted", "streaming", "game", "more",
                             "platform": "playstation|xbox|mobile"?, "invisible", "joined"}]}],
   "online":  [{"name", "status": "online|idle|dnd", "activity", "more", "owner"}],
   "offline": [names]}
"more" = how many extra activities Discord shows as "+1". "invisible" = in voice but
appearing offline. "joined" = when the bot saw them join (only known if it was running).
"""

import random
import time

NAMES = ["Ryker", "Nova", "Pixel", "Moss", "Juno", "Vex", "Kai", "Wren", "Ash", "Bolt", "Sable", "Orbit"]
GAMES = ["Helldivers 2", "Deep Rock Galactic", "Elden Ring", "Lethal Company", "Rocket League",
         "Valheim", "Baldur's Gate 3", "Counter-Strike 2"]
CHANNELS = ["General", "Squad Up", "Chill Zone", "AFK"]


class MockDiscord:
    def __init__(self):
        self.demo()

    def demo(self):
        """Shaped like the real server (2026-12-12 screenshot): 11 members, everyone online
        is already in voice, two people in voice are invisible, console users, '+1' activities."""
        t = time.time()
        self.voice = [
            {"channel": "General", "since": t - 13682, "members": [
                {"name": "Captain Nightowl", "game": "Rainbow Six Siege", "more": 1, "joined": t - 13682},
                {"name": "The Lumen Collective", "muted": True, "platform": "playstation", "joined": t - 9120},
                {"name": "you", "game": "Rainbow Six Siege", "more": 1, "joined": t - 5410},
                {"name": "The Golden Goose", "platform": "playstation", "invisible": True, "joined": t - 2730},
                {"name": "Viper", "invisible": True, "joined": t - 640},
            ]},
        ]
        self.online = [
            {"name": "Captain Nightowl", "status": "online", "activity": "Playing Rainbow Six Siege", "more": 1, "owner": True},
            {"name": "The Lumen Collective", "status": "online"},
            {"name": "you", "status": "online", "activity": "Playing Rainbow Six Siege", "more": 1},
        ]
        self.offline = ["CEO_Gamer", "FroggyPhoton", "Rex", "The Golden Goose", "The Mumbling Marmot",
                        "theonlykai.", "tortoise8k", "Viper"]

    def busy(self):
        """A fixed, busy scene with people online outside voice (exercises the split layout)."""
        t = time.time()
        self.voice = [
            {"channel": "General", "since": t - 3725, "members": [
                {"name": "Ryker", "streaming": True, "game": "Helldivers 2"},
                {"name": "Nova", "muted": True},
                {"name": "Pixel", "muted": True, "deaf": True},
                {"name": "Sable", "game": "Helldivers 2"},
            ]},
            {"channel": "Squad Up", "since": t - 540, "members": [
                {"name": "Moss", "game": "Deep Rock Galactic"},
                {"name": "Juno"},
            ]},
        ]
        self.online = [
            {"name": "Ryker", "status": "online", "activity": "Playing Helldivers 2"},
            {"name": "Sable", "status": "online", "activity": "Playing Helldivers 2"},
            {"name": "Nova", "status": "online"},
            {"name": "Pixel", "status": "idle"},
            {"name": "Moss", "status": "online", "activity": "Playing Deep Rock Galactic"},
            {"name": "Juno", "status": "dnd", "activity": "Listening to Spotify"},
            {"name": "Vex", "status": "online", "activity": "Playing Elden Ring"},
            {"name": "Kai", "status": "idle"},
            {"name": "Wren", "status": "online"},
            {"name": "Ash", "status": "online", "activity": "Playing Valheim"},
            {"name": "Bolt", "status": "dnd"},
            {"name": "Orbit", "status": "online", "activity": "Playing Rocket League"},
        ]
        self.offline = ["Moth", "Quill", "Rook"]

    def empty(self):
        self.voice = []
        self.online = [{"name": "Kai", "status": "idle"}]
        self.offline = ["Moth", "Quill", "Rook", "Sable"]

    def randomize(self):
        t = time.time()
        people = random.sample(NAMES, random.randint(2, len(NAMES)))
        self.offline = [n for n in NAMES if n not in people]
        self.online = []
        for n in people:
            status = random.choice(["online", "online", "idle", "dnd"])
            act = f"Playing {random.choice(GAMES)}" if random.random() < 0.5 else None
            self.online.append({"name": n, "status": status, "activity": act})
        in_voice = [p for p in people if random.random() < 0.6]
        self.voice = []
        for ch in random.sample(CHANNELS, random.randint(0, 3)):
            if not in_voice:
                break
            take = [in_voice.pop() for _ in range(min(len(in_voice), random.randint(1, 4)))]
            self.voice.append({"channel": ch, "since": t - random.randint(30, 3 * 3600), "members": [
                {"name": n, "muted": random.random() < 0.25, "deaf": random.random() < 0.1,
                 "joined": t - random.randint(30, 3 * 3600),
                 "platform": random.choice([None, None, None, "playstation", "xbox"]),
                 "streaming": random.random() < 0.15,
                 "game": random.choice(GAMES) if random.random() < 0.4 else None}
                for n in take]})

    def snapshot(self):
        return {"voice": self.voice, "online": self.online, "offline": self.offline}
