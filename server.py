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

THEMES = {   # 18 each, enough for the 6x6 board
    "animals":  ["🐶", "🐱", "🐘", "🦁", "🐟", "🐦", "🐢", "🐒", "🐰",
                 "🐼", "🦊", "🐸", "🐯", "🐮", "🐷", "🦒", "🐧", "🦋"],
    "vehicles": ["🚗", "🚕", "🚌", "🚓", "🚑", "🚲", "🚜", "🚚", "🚒",
                 "🚀", "🚁", "🚂", "🚢", "🛵", "🚐", "🛺", "🚤", "🚛"],
    "places":   ["🏰", "🗽", "🗼", "🌋", "🏯", "🕌", "⛪", "🎡", "🗿",
                 "🗻", "🏥", "🏦", "🏫", "🎢", "⛺", "🌉", "🛕", "🏭"],
    "food":     ["🍎", "🍌", "🍇", "🍉", "🍍", "🥭", "🍓", "🥥", "🍕",
                 "🍔", "🍩", "🍦", "🍰", "🍪", "🍿", "🍜", "🍛", "🥚"],
    "sports":   ["⚽", "🏀", "🏏", "🏸", "🎾", "🏐", "🏈", "⚾", "🏓",
                 "🥊", "🎳", "⛳", "🏒", "🏹", "🎯", "🛹", "🥏", "🏆"],
}
SIZES = (16, 36)    # 4x4 easy, 6x6 hard

ROOMS = {}
# no look-alike characters (0/O, 1/I/L) so codes are easy to read out and type
CODE_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class Room:
    def __init__(self, code, theme, size=16):
        self.code = code
        self.theme = theme
        self.size = size
        self.players = []          # [{"ws": ws, "name": str}]
        self.cards = []            # full board - server only
        self.matched = set()
        self.revealed = []         # cards open in the current turn
        self.scores = {}
        self.turn = 0
        self.busy = False
        self.over = False
        self.left = False          # someone disconnected
        self.rematch = set()       # names that pressed Play again
        self.starter = 0           # who opened this game

    def started(self):
        return len(self.players) == 2

    def start(self):
        picks = random.sample(THEMES[self.theme], self.size // 2)
        self.cards = picks * 2
        random.shuffle(self.cards)
        for p in self.players:
            self.scores[p["name"]] = 0

    def restart(self):
        self.matched = set()
        self.revealed = []
        self.busy = False
        self.over = False
        self.rematch = set()
        self.starter = 1 - self.starter      # take turns opening
        self.turn = self.starter
        self.start()


def new_code():
    while True:
        code = "".join(random.choices(CODE_CHARS, k=4))
        if code not in ROOMS:
            return code


def state_for(room, player_name):
    board = []
    for i, sym in enumerate(room.cards):
        visible = i in room.matched or i in room.revealed
        board.append(sym if visible else None)   # hidden values never leave the server
    return {
        "type": "state",
        "you": player_name,
        "theme": room.theme,
        "size": room.size,
        "board": board,
        "players": [p["name"] for p in room.players],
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
    for p in room.players:
        await send(p["ws"], data)


async def broadcast_state(room):
    for p in room.players:
        await send(p["ws"], state_for(room, p["name"]))


async def flip(room, ws, index):
    if not room.started() or room.busy or room.over:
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
            ROOMS.pop(room.code, None)
            top = max(room.scores.values())
            winners = [n for n, s in room.scores.items() if s == top]
            await broadcast(room, {
                "type": "game_over",
                "scores": room.scores,
                "winner": winners[0] if len(winners) == 1 else None,
            })
    else:
        room.busy = True
        await asyncio.sleep(1.2)             # let both players see the mismatch
        room.revealed = []
        room.turn = 1 - room.turn
        room.busy = False
        await broadcast_state(room)


async def leave(room, ws):
    ROOMS.pop(room.code, None)
    if room.left:
        return
    room.left = True
    room.over = True
    for p in room.players:
        if p["ws"] is not ws:
            await send(p["ws"], {"type": "opponent_left"})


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
                ROOMS[room.code] = room
                await send(ws, {"type": "room_created", "code": room.code})

            elif kind == "join_room" and room is None:
                target = ROOMS.get(str(msg.get("code", "")).strip().upper())
                if target is None:
                    await send(ws, {"type": "error", "message":
                                    "Ee code-il room illa. Code sheriyaano ennu nokkuka. "
                                    "Host Cancel cheythaalo server restart aayaalo room pokum, "
                                    "appol host pudhiya room create cheyyanam."})
                    continue
                if target.started():
                    await send(ws, {"type": "error", "message":
                                    "Ee room-il already randu per kalikkunnu."})
                    continue
                if name == target.players[0]["name"]:
                    name += " 2"
                room = target
                room.players.append({"ws": ws, "name": name})
                room.start()
                await broadcast_state(room)

            elif kind == "flip" and room is not None:
                await flip(room, ws, msg.get("index"))

            elif kind == "rematch" and room is not None and room.over and not room.left:
                me = next(p["name"] for p in room.players if p["ws"] is ws)
                room.rematch.add(me)
                if len(room.rematch) == len(room.players) == 2:
                    room.restart()
                    await broadcast_state(room)
                else:
                    await broadcast(room, {"type": "rematch_wait", "from": me})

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
