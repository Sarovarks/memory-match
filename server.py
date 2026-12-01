"""Memory Match - online game server (WebSocket).

Run alone:  python server.py
The client app also starts this automatically when you click "Create"
with server = localhost.
"""
import asyncio
import json
import os
import random

import websockets

PORT = int(os.environ.get("PORT", 8765))

THEMES = {   # 32 each, enough for the 8x8 board
    "animals":  ["🐶", "🐱", "🐘", "🦁", "🐟", "🐦", "🐢", "🐒", "🐰", "🐼", "🦊", "🐸", "🐯", "🐮", "🐷", "🦒",
                 "🐧", "🦋", "🐨", "🐻", "🐭", "🐹", "🐴", "🦓", "🦘", "🐪", "🐊", "🦈", "🐙", "🦀", "🐝", "🐞"],
    "vehicles": ["🚗", "🚕", "🚌", "🚓", "🚑", "🚲", "🚜", "🚚", "🚒", "🚀", "🚁", "🚂", "🚢", "🛵", "🚐", "🛺",
                 "🚤", "🚛", "🚎", "🚃", "🚄", "🛴", "🛶", "⛵", "🚠", "🚡", "🛸", "🛻", "🚝", "🚨", "⛽", "🚦"],
    "places":   ["🏰", "🗽", "🗼", "🌋", "🏯", "🕌", "⛪", "🎡", "🗿", "🗻", "🏥", "🏦", "🏫", "🎢", "⛺", "🌉",
                 "🛕", "🏭", "🏠", "🏢", "🏪", "🏨", "🏤", "💒", "⛲", "🎪", "🌄", "🌆", "🌃", "🌁", "🎠", "🏡"],
    "food":     ["🍎", "🍌", "🍇", "🍉", "🍍", "🥭", "🍓", "🥥", "🍕", "🍔", "🍩", "🍦", "🍰", "🍪", "🍿", "🍜",
                 "🍛", "🥚", "🍒", "🍑", "🍐", "🍋", "🍊", "🥝", "🌽", "🥕", "🍆", "🥔", "🍞", "🧀", "🍗", "🍫"],
    "sports":   ["⚽", "🏀", "🏏", "🏸", "🎾", "🏐", "🏈", "⚾", "🏓", "🥊", "🎳", "⛳", "🏒", "🏹", "🎯", "🛹",
                 "🥏", "🏆", "🏉", "🥅", "🎿", "🛷", "🥌", "🤿", "🥍", "🏑", "🎣", "🥋", "🎽", "🏅", "🎮", "🎲"],
}
SIZES = (16, 36, 64)    # 4x4 easy, 6x6 hard, 8x8 mega

ROOMS = {}
# no look-alike characters (0/O, 1/I/L) so codes are easy to read out and type
CODE_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
MAX_PLAYERS = 6


class Room:
    def __init__(self, code, theme, size=16):
        self.code = code
        self.theme = theme
        self.size = size
        self.players = []          # [{"ws": ws, "name": str}] in turn order
        self.host = None           # name of the player who can press Start
        self.playing = False       # True once the host starts (joins closed)
        self.cards = []            # full board - server only
        self.matched = set()
        self.revealed = []         # cards open in the current turn
        self.scores = {}
        self.turn = 0
        self.busy = False
        self.over = False
        self.rematch = set()       # names that pressed Play again
        self.starter = 0           # who opens the next game

    def names(self):
        return [p["name"] for p in self.players]

    def unique_name(self, name):
        base, n = name, 2
        while name in self.names():
            name = f"{base} {n}"
            n += 1
        return name

    def index_of(self, ws):
        return next((i for i, p in enumerate(self.players) if p["ws"] is ws), None)

    def start(self):
        picks = random.sample(THEMES[self.theme], self.size // 2)
        self.cards = picks * 2
        random.shuffle(self.cards)
        self.matched = set()
        self.revealed = []
        self.busy = False
        self.over = False
        self.rematch = set()
        self.scores = {p["name"]: 0 for p in self.players}
        self.turn = self.starter % len(self.players)
        self.playing = True

    def restart(self):
        self.starter += 1          # a different player opens each game
        self.start()


def new_code():
    while True:
        code = "".join(random.choices(CODE_CHARS, k=4))
        if code not in ROOMS:
            return code


def lobby_for(room, player_name):
    return {
        "type": "lobby",
        "you": player_name,
        "code": room.code,
        "players": room.names(),
        "host": room.host,
        "theme": room.theme,
        "size": room.size,
        "max": MAX_PLAYERS,
    }


def state_for(room, player_name):
    board = []
    for i, sym in enumerate(room.cards):
        visible = i in room.matched or i in room.revealed
        board.append(sym if visible else None)   # hidden values never leave the server
    return {
        "type": "state",
        "you": player_name,
        "host": room.host,
        "theme": room.theme,
        "size": room.size,
        "board": board,
        "players": room.names(),
        "scores": room.scores,
        "turn": room.players[room.turn]["name"],
        "matched": sorted(room.matched),
    }


async def send(ws, data):
    try:
        await ws.send(json.dumps(data))
    except websockets.ConnectionClosed:
        pass


async def broadcast(room, data):
    for p in list(room.players):
        await send(p["ws"], data)


async def broadcast_lobby(room):
    for p in list(room.players):
        await send(p["ws"], lobby_for(room, p["name"]))


async def broadcast_state(room):
    for p in list(room.players):
        await send(p["ws"], state_for(room, p["name"]))


async def flip(room, ws, index):
    if not room.playing or room.busy or room.over:
        return await send(ws, {"type": "error", "message": "Oru nimisham kaathirikku"})

    if room.players[room.turn]["ws"] is not ws:
        return await send(ws, {"type": "error", "message": "Ithu ningalude turn alla"})

    if (not isinstance(index, int) or not 0 <= index < len(room.cards)
            or index in room.matched or index in room.revealed):
        return await send(ws, {"type": "error", "message": "Ee card edukkaan pattilla"})

    room.revealed.append(index)
    await broadcast_state(room)

    if len(room.revealed) < 2:
        return

    a, b = room.revealed
    current = room.players[room.turn]["name"]

    if room.cards[a] == room.cards[b]:
        room.matched.update(room.revealed)
        room.scores[current] += 1
        room.revealed = []
        await broadcast_state(room)          # match: same player plays again

        if len(room.matched) == len(room.cards):
            room.over = True
            top = max(room.scores.values())
            winners = [n for n, s in room.scores.items() if s == top]
            await broadcast(room, {"type": "game_over", "scores": room.scores, "winners": winners})
    else:
        room.busy = True
        await asyncio.sleep(1.2)             # let everyone see the mismatch
        if room.over or not room.players:
            return
        room.revealed = []
        room.turn = (room.turn + 1) % len(room.players)
        room.busy = False
        await broadcast_state(room)


async def leave(room, ws):
    idx = room.index_of(ws)
    if idx is None:
        return
    name = room.players.pop(idx)["name"]
    room.rematch.discard(name)
    room.scores.pop(name, None)

    if not room.players:
        ROOMS.pop(room.code, None)
        return
    if room.host == name:
        room.host = room.players[0]["name"]

    if not room.playing:                     # still in the waiting room
        await broadcast_lobby(room)
        return

    if len(room.players) < 2:                # nobody left to play with
        room.over = True
        ROOMS.pop(room.code, None)
        await broadcast(room, {"type": "opponent_left", "name": name})
        return

    await broadcast(room, {"type": "player_left", "name": name})
    if room.over:
        if room.rematch >= set(room.names()):
            room.restart()
            await broadcast_state(room)
        return
    if idx < room.turn:
        room.turn -= 1
    elif idx == room.turn:                   # it was their turn: next player goes
        room.revealed = []
        room.busy = False
    room.turn %= len(room.players)
    await broadcast_state(room)


async def handler(ws):
    room = None
    try:
        async for raw in ws:
            msg = json.loads(raw)
            kind = msg.get("type")
            name = str(msg.get("name", "Player")).strip()[:16] or "Player"

            if kind == "create_room" and room is None:
                theme = msg.get("theme") if msg.get("theme") in THEMES else "animals"
                size = msg.get("size") if msg.get("size") in SIZES else 16
                room = Room(new_code(), theme, size)
                room.players.append({"ws": ws, "name": name})
                room.host = name
                ROOMS[room.code] = room
                await send(ws, {"type": "room_created", "code": room.code})
                await broadcast_lobby(room)

            elif kind == "join_room" and room is None:
                target = ROOMS.get(str(msg.get("code", "")).strip().upper())
                if target is None:
                    await send(ws, {"type": "error", "message":
                                    "Ee code-il room illa. Code sheriyaano ennu nokkuka. "
                                    "Host Cancel cheythaalo server restart aayaalo room pokum, "
                                    "appol host pudhiya room create cheyyanam."})
                    continue
                if target.playing:
                    await send(ws, {"type": "error", "message":
                                    "Ee room-il game already thudangi. Host-inodu pudhiya room undaakkaan parayuka."})
                    continue
                if len(target.players) >= MAX_PLAYERS:
                    await send(ws, {"type": "error", "message":
                                    f"Room full aanu ({MAX_PLAYERS}/{MAX_PLAYERS})."})
                    continue
                room = target
                room.players.append({"ws": ws, "name": room.unique_name(name)})
                await broadcast_lobby(room)

            elif kind == "start" and room is not None and not room.playing:
                idx = room.index_of(ws)
                if idx is None or room.players[idx]["name"] != room.host:
                    await send(ws, {"type": "error", "message": "Host-inu mathrame start cheyyaan pattu"})
                elif len(room.players) < 2:
                    await send(ws, {"type": "error", "message": "Kuranjathu randu per venam"})
                else:
                    room.start()
                    await broadcast_state(room)

            elif kind == "flip" and room is not None:
                await flip(room, ws, msg.get("index"))

            elif kind == "rematch" and room is not None and room.playing and room.over:
                idx = room.index_of(ws)
                if idx is None or len(room.players) < 2:
                    continue
                room.rematch.add(room.players[idx]["name"])
                if room.rematch >= set(room.names()):
                    room.restart()
                    await broadcast_state(room)
                else:
                    await broadcast(room, {"type": "rematch_wait",
                                           "ready": sorted(room.rematch),
                                           "total": len(room.players)})

    except (websockets.ConnectionClosed, json.JSONDecodeError):
        pass
    finally:
        if room is not None:
            await leave(room, ws)


async def serve(host="0.0.0.0", port=PORT):
    return await websockets.serve(handler, host, port)


async def main():
    server = await serve()
    print(f"Memory Match server running on port {PORT}")
    await server.wait_closed()


if __name__ == "__main__":
    asyncio.run(main())
