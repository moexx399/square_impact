"""Pureplay mode: follows a Pureplay round over its Accessory API (a WebSocket) and
matches its shots to the captures."""

import collections
import json
import os
import re
import struct
import threading
import time
import traceback

from . import VERSION
from .common import data_dir, paint
from .shots import small_number, update_shot_meta


# Pureplay (a golf simulator) publishes the round it's playing over its
# Accessory API, a WebSocket on port 9770 (docs/protocol.md in
# https://github.com/PureplayGolf/Pureplay-Accessory). In Pureplay mode
# square_impact follows the round and tags each replay with Pureplay's player,
# hole, shot number and club, then the shot's result once the ball is at rest.
# It only reads: it never sends Pureplay a command, whatever it was granted.
PUREPLAY = False                 # set from settings: pureplay
PUREPLAY_HOST = "127.0.0.1"      # set from settings: pureplay_host (IPv4: Pureplay doesn't listen on ::1)
PUREPLAY_PORT = 9770             # set from settings: pureplay_port
PUREPLAY_MATCH_WINDOW = 8.0      # set from settings: pureplay_match_window
PUREPLAY_UNITS = "yards"         # set from settings: pureplay_units
PUREPLAY_TOKEN = os.path.join(data_dir(), "pureplay.json")   # the pairing token, kept off the settings page
PUREPLAY_LAUNCH_WAIT = 2.0       # s to wait for Pureplay's launch when a capture is ready before it
PUREPLAY_BACKOFF = (1, 2, 4, 8, 16, 30)   # s between reconnects, as the API asks
PUREPLAY_KEEPALIVE = 20          # s of silence before asking for a snapshot (proves the link is alive)
PUREPLAY_DEAD = 60               # s of silence after which the connection is treated as dropped
PUREPLAY_KEEP_SHOTS = 50         # Pureplay shots remembered for matching
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WS_MAX_FRAME = 16 << 20


class WSClosed(Exception):
    """The WebSocket closed: code is the close frame's code, 1006 for a drop."""

    def __init__(self, code=None, reason=""):
        super().__init__(f"closed {code}" + (f": {reason}" if reason else ""))
        self.code, self.reason = code, reason


class PureplayStop(Exception):
    """Pureplay refused us in a way retrying won't fix; the text says what to do."""


def ws_mask(data, key):
    """data XOR the 4-byte key, repeated (RFC 6455 masking; also unmasks)."""
    if not data:
        return b""
    rep = (key * (len(data) // 4 + 1))[:len(data)]
    return (int.from_bytes(data, "big") ^ int.from_bytes(rep, "big")).to_bytes(len(data), "big")


def ws_frame(opcode, payload, mask=True):
    """One complete WebSocket frame. Clients must mask what they send; servers don't."""
    n = len(payload)
    bit = 0x80 if mask else 0
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([bit | n])
    elif n < 65536:
        head += bytes([bit | 126]) + struct.pack(">H", n)
    else:
        head += bytes([bit | 127]) + struct.pack(">Q", n)
    if not mask:
        return head + payload
    key = os.urandom(4)
    return head + key + ws_mask(payload, key)


def ws_parse(buf):
    """(fin, opcode, payload, bytes used) for the first whole frame in buf, or
    None if it hasn't all arrived yet."""
    if len(buf) < 2:
        return None
    fin, opcode = bool(buf[0] & 0x80), buf[0] & 0x0F
    masked, n, pos = buf[1] & 0x80, buf[1] & 0x7F, 2
    if n == 126:
        if len(buf) < 4:
            return None
        n, pos = struct.unpack(">H", bytes(buf[2:4]))[0], 4
    elif n == 127:
        if len(buf) < 10:
            return None
        n, pos = struct.unpack(">Q", bytes(buf[2:10]))[0], 10
    if n > WS_MAX_FRAME:
        raise WSClosed(1009, "frame too big")
    key = b""
    if masked:
        if len(buf) < pos + 4:
            return None
        key, pos = bytes(buf[pos:pos + 4]), pos + 4
    if len(buf) < pos + n:
        return None
    payload = bytes(buf[pos:pos + n])
    return fin, opcode, ws_mask(payload, key) if masked else payload, pos + n


class WebSocket:
    """Minimal WebSocket client (RFC 6455), standard library only: no TLS,
    no extensions. Enough for Pureplay's ws:// API on the same PC or LAN."""

    def __init__(self, host, port, path="/", protocol="binary", timeout=5):
        import base64
        import hashlib
        import socket
        self.sock = socket.create_connection((host, port), timeout=timeout)
        try:
            key = base64.b64encode(os.urandom(16)).decode()
            self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                               "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                               f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                               f"Sec-WebSocket-Protocol: {protocol}\r\n\r\n").encode())
            buf = b""
            while b"\r\n\r\n" not in buf:
                chunk = self.sock.recv(4096)
                if not chunk:
                    raise WSClosed(1006, "closed during the handshake")
                buf += chunk
                if len(buf) > 65536:
                    raise OSError("bad WebSocket handshake")
            head, _, rest = buf.partition(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            if not re.match(r"HTTP/1\.[01] 101\b", lines[0]):
                raise OSError(f"not a WebSocket server ({lines[0]})")
            hdr = {k.strip().lower(): v.strip() for k, _, v in (ln.partition(":") for ln in lines[1:])}
            want = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
            if hdr.get("sec-websocket-accept") != want:
                raise OSError("bad WebSocket handshake (Sec-WebSocket-Accept)")
        except BaseException:
            self.sock.close()
            raise
        self.buf = bytearray(rest)
        self.parts, self.heard = [], time.time()
        self.send_lock = threading.Lock()

    def _send(self, opcode, payload):
        with self.send_lock:
            self.sock.sendall(ws_frame(opcode, payload))

    def send(self, text):
        self._send(0x1, text.encode("utf-8"))

    def recv(self, timeout=None):
        """The next message's bytes (text or binary). TimeoutError if none
        arrives in time (nothing is lost: partial frames stay buffered),
        WSClosed when the connection closes. Answers pings by itself."""
        self.sock.settimeout(timeout)
        while True:
            f = ws_parse(self.buf)
            if f is None:
                chunk = self.sock.recv(65536)
                if not chunk:
                    raise WSClosed(1006, "connection dropped")
                self.buf += chunk
                continue
            fin, op, payload, used = f
            del self.buf[:used]
            self.heard = time.time()
            if op == 0x8:   # close: echo the code back, then report it
                code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else 1005
                try:
                    self._send(0x8, payload[:2])
                except OSError:
                    pass
                raise WSClosed(code, payload[2:].decode("utf-8", "replace"))
            if op == 0x9:
                self._send(0xA, payload)
                continue
            if op == 0xA:
                continue
            self.parts.append(payload)   # 1 text, 2 binary, 0 continuation
            if fin:
                data, self.parts = b"".join(self.parts), []
                return data

    def close(self, code=1000):
        try:
            self._send(0x8, struct.pack(">H", code))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


CLUB_TYPE = re.compile(r"(Wood|Hybrid|Iron)(\d)")
OUTCOME_TEXT = {"InPlay": "In play", "OB": "Out of bounds", "PenaltyOnly": "Penalty",
                "AutoPutt": "Auto putt", "Holed": "Holed"}


def club_label(club, name=None):
    """A club as a player reads it: the bag's own name, else "7 Iron" from Iron7."""
    if name:
        return name
    if not club:
        return ""
    m = CLUB_TYPE.fullmatch(club)
    if m:
        return f"{m[2]} {m[1]}"
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", club)   # PitchingWedge -> Pitching Wedge


def pp_distance(m, units=None):
    """Metres as yards (feet when short) or metres, per the pureplay_units setting."""
    if m is None:
        return ""
    if (units or PUREPLAY_UNITS) == "metres":
        return f"{m:.1f} m" if m < 10 else f"{m:.0f} m"
    yd = m * 1.0936133
    return f"{m * 3.2808399:.0f} ft" if yd < 20 else f"{yd:.0f} yd"


def pureplay_card(pp, units=None):
    """{"title", "result"} lines for a Pureplay shot record (see PureplayClient):
    who hit it and with what, then where it finished ("" until it's at rest)."""
    if not pp:
        return None
    title = " · ".join(x for x in (
        pp.get("player"),
        f"Hole {pp['hole']}" if pp.get("hole") else "",
        f"Shot {pp['stroke']}" if pp.get("stroke") else "",
        club_label(pp.get("club"), pp.get("clubName"))) if x)
    r = pp.get("result") or {}
    parts = []
    if r:
        outcome = r.get("outcome") or ""
        label = (r.get("lie") or "In play") if outcome == "InPlay" else OUTCOME_TEXT.get(outcome, outcome)
        parts.append(label)
        if not r.get("isPutt") and r.get("carryM"):
            parts.append("carry " + pp_distance(r["carryM"], units))
        if r.get("totalM"):
            parts.append(("rolled " if r.get("isPutt") else "total ") + pp_distance(r["totalM"], units))
        if outcome == "Holed" and r.get("holeStrokes"):
            parts.append(f"in {r['holeStrokes']}")
        elif r.get("endDistToHoleM") is not None and outcome not in ("OB", "Water", "Lost"):
            parts.append(pp_distance(r["endDistToHoleM"], units) + " to the pin")
        if r.get("penaltyStrokes"):
            parts.append(f"+{r['penaltyStrokes']} penalty")
    if pp.get("replacedBy"):
        parts.append("(mulligan)" if pp.get("replacedReason") == "mulligan" else "(replayed)")
    elif pp.get("cancelled") == "discarded":
        parts.append("(not used)")
    return {"title": title, "result": " · ".join(parts)}


def sqocam_ball_speed(info):
    """The Omni's ball speed (m/s) from sqocam_text, or None."""
    m = re.search(r"ball speed (-?[\d.]+) m/s", info or "")
    return float(m[1]) if m else None


def clean_snapshot(d):
    """A state snapshot with only well-formed parts kept: it's remembered and
    read again for every shot, so one bad field would break each of them."""
    def dicts(v):
        return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []
    out = {k: v for k, v in d.items() if k not in ("shot", "hole") or isinstance(v, dict)}
    out["players"] = [{**p, "bag": dicts(p.get("bag"))} for p in dicts(d.get("players"))]
    return out


class PureplayClient:
    """Follows a Pureplay round over its Accessory API, in a background thread.

    Pairs once (the player approves square_impact in the game; the token is
    saved to PUREPLAY_TOKEN so later runs connect silently), subscribes to
    every event, and keeps a record of each recent shot:
        {shotId, playerId, player, hole, stroke, club, clubName,
         launch: {ballSpeedMs, launchAngleDeg, directionDeg, backSpinRpm, sideSpinRpm},
         launchedAt (this PC's clock), result: {outcome, carryM, totalM, ...},
         replacedBy / replacedReason (mulligan, re-hit), cancelled}
    match() pairs a capture with the shot Pureplay launched closest in time;
    bind() then keeps that shot folder's meta.json up to date, and each change
    to a bound shot (its result, a mulligan) is passed to the listeners as
    listener(shot_dir, record). Reconnects with backoff for as long as it runs."""

    def __init__(self, host=None, port=None, token_path=None, log=print, on_event=None,
                 backoff=PUREPLAY_BACKOFF):
        self.host, self.port = host or PUREPLAY_HOST, port or PUREPLAY_PORT
        self.token_path = token_path or PUREPLAY_TOKEN
        self.log, self.on_event, self.backoff = log, on_event, backoff
        self.cond = threading.Condition()
        self.shots = collections.OrderedDict()
        self.listeners = []
        self.state = None              # latest snapshot
        self.status = ""
        self.connected = False         # paired and subscribed
        self.scopes = []
        self.server_id = None
        self.stop_ev = threading.Event()
        self.ws, self.thread = None, None
        self.attempt, self.retry_after, self.seq = 0, None, 0

    # ---- lifecycle

    def start(self):
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return self

    def close(self):
        self.stop_ev.set()
        ws = self.ws
        if ws:
            ws.close()
        if self.thread:
            self.thread.join(timeout=3)

    def set_status(self, text):
        if text != self.status:
            self.status = text
            self.log(text)

    def load_token(self):
        try:
            with open(self.token_path, encoding="utf-8") as fh:
                tok = json.load(fh).get("token")
            return tok if isinstance(tok, str) else None
        except (OSError, ValueError, AttributeError):
            return None

    def save_token(self, token, client_id):
        try:
            os.makedirs(os.path.dirname(self.token_path) or ".", exist_ok=True)
            tmp = self.token_path + ".tmp"
            private = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # only for this user
            with open(private, "w", encoding="utf-8") as fh:
                json.dump({"token": token, "clientId": client_id}, fh)
            os.replace(tmp, self.token_path)
        except OSError as e:
            self.log(f"Pureplay: couldn't save the pairing token to {self.token_path} ({e}); "
                     f"the game will ask to approve square_impact again next time")

    def forget_token(self):
        try:
            os.remove(self.token_path)
        except OSError:
            pass

    def _run(self):
        where = f"{self.host}:{self.port}"
        while not self.stop_ev.is_set():
            wait = None
            try:
                self.ws = WebSocket(self.host, self.port)
                self._session(self.ws)
            except PureplayStop as e:
                self.set_status(f"Pureplay: {e}")
                break
            except WSClosed as e:
                wait = self._closed(e)
                if wait is False:
                    break
            except (ConnectionRefusedError, TimeoutError):
                self.set_status(f"Pureplay: not reachable at {where}. Is it running, with Settings > "
                                f"Accessories > Allow apps from set to This PC (or Your network)?")
            except (OSError, ValueError, TypeError, AttributeError, KeyError) as e:   # or it makes no sense
                if not self.stop_ev.is_set():
                    self.set_status(f"Pureplay: connection to {where} failed ({e}); retrying")
            finally:
                self.connected = False
                if self.ws:
                    self.ws.close()
                    self.ws = None
                with self.cond:
                    self.cond.notify_all()   # anyone waiting in match() stops waiting
            if self.stop_ev.is_set():
                break
            delay = wait or self.backoff[min(self.attempt, len(self.backoff) - 1)]
            self.attempt += 1
            self.stop_ev.wait(delay)

    def _closed(self, e):
        """What a close code means for us: seconds to wait before retrying,
        None for the usual backoff, False to give up."""
        if self.stop_ev.is_set():
            return False
        retry = self.retry_after
        self.retry_after = None
        if e.code == 4401:
            self.forget_token()
            self.set_status("Pureplay: square_impact was removed in Pureplay (or its token is no longer "
                            "valid); asking to pair again")
            return None
        if e.code == 4403:
            self.set_status("Pureplay: refused. Approve square_impact when Pureplay asks, and keep "
                            "Settings > Accessories > Ask about new apps on; then restart square_impact")
            return False
        if e.code == 4408:
            self.set_status("Pureplay: the approval request timed out; asking again shortly")
            return retry or 120
        if e.code == 4429:
            self.set_status("Pureplay: too many connection attempts; waiting before trying again")
            return retry or 30
        self.set_status("Pureplay: connection lost; reconnecting")
        return None

    # ---- one connection

    def _send(self, ws, type_, data=None, id_=None, **extra):
        msg = {"type": type_, **extra}
        if id_:
            msg["id"] = id_
        if data is not None:
            msg["data"] = data
        ws.send(json.dumps(msg))

    @staticmethod
    def _read(ws, timeout):
        raw = ws.recv(timeout)
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return {}
        return msg if isinstance(msg, dict) else {}

    def _session(self, ws):
        hello = self._read(ws, 10)
        if hello.get("type") != "hello":
            raise OSError("no hello from the server: is that Pureplay?")
        data = hello.get("data") or {}
        if data.get("version") != 1:
            raise PureplayStop(f"this Pureplay speaks Accessory API version {data.get('version')}; "
                               f"square_impact {VERSION} supports version 1. Check for an update")
        sid = data.get("serverInstanceId")
        if sid != self.server_id:   # Pureplay restarted: nothing remembered applies any more
            with self.cond:
                self.shots.clear()
                self.state = None
            self.server_id = sid
        self.seq = 0
        self._send(ws, "pair", {"client": "square_impact", "version": VERSION, "token": self.load_token()},
                   "pair")
        asked = 0.0
        while not self.stop_ev.is_set():
            try:
                msg = self._read(ws, 1)
            except TimeoutError:
                quiet = time.time() - ws.heard
                if quiet > PUREPLAY_DEAD and self.connected:
                    raise WSClosed(1006, "no answer") from None
                if (quiet > PUREPLAY_KEEPALIVE and self.connected
                        and time.time() - asked > PUREPLAY_KEEPALIVE):
                    asked = time.time()
                    self._send(ws, "state.get", id_="keepalive")
                continue
            self.handle(ws, msg)

    def handle(self, ws, msg):
        """One message from Pureplay. One that isn't shaped as the API says is
        skipped: it mustn't end the thread that follows the round."""
        try:
            self._message(ws, msg)
        except (AttributeError, TypeError, KeyError, ValueError) as e:
            self.log(f"Pureplay: skipped a message square_impact doesn't understand ({e})")

    def _message(self, ws, msg):
        kind, data = msg.get("type"), msg.get("data") or {}
        if kind == "pairing.pending":
            self.set_status("Pureplay: approve square_impact in the game (a prompt is showing in Pureplay)")
        elif kind == "paired":
            if data.get("token"):
                self.save_token(data["token"], data.get("clientId"))
            self.scopes = data.get("scopes") or []
            self._send(ws, "subscribe", {"snapshot": True}, "sub")
            self.connected, self.attempt = True, 0
            self.set_status("Pureplay: connected; tagging replays with Pureplay's shots")
        elif kind == "response" and not msg.get("ok", True):
            err = msg.get("error") or {}
            if err.get("retryAfterMs"):
                self.retry_after = err["retryAfterMs"] / 1000
            if msg.get("id") not in ("keepalive",):
                self.log(f"Pureplay: {msg.get('id') or 'request'} refused: "
                         f"{err.get('code')} {err.get('message', '')}".rstrip())
        elif kind == "event":
            seq = msg.get("seq")
            if isinstance(seq, int):
                if self.seq and seq != self.seq + 1:   # missed something: start again from the state
                    self._send(ws, "state.get", id_="resync")
                self.seq = seq
            name = (msg.get("event") or "").lower()
            self._event(ws, name, data)
            if self.on_event:
                self.on_event(name, data)

    # ---- state

    def _player(self, pid):
        for p in (self.state or {}).get("players") or []:
            if p.get("playerId") == pid:
                return p
        return {}

    def _club_name(self, pid, club_id):
        for c in self._player(pid).get("bag") or []:
            if club_id and c.get("clubId") == club_id:
                return c.get("name")
        return None

    def _record(self, shot_id):
        rec = self.shots.get(shot_id)
        if rec is None:
            rec = self.shots[shot_id] = {"shotId": shot_id}
            while len(self.shots) > PUREPLAY_KEEP_SHOTS:
                self.shots.popitem(last=False)
        return rec

    def _fill(self, rec):
        """Fill in who and what from the snapshot, where the shot's own events didn't say."""
        st = self.state or {}
        cur = st.get("shot") or {}
        if cur.get("shotId") == rec["shotId"]:
            rec.setdefault("playerId", cur.get("playerId"))
            rec.setdefault("hole", small_number(cur.get("holeNumber")))
            rec.setdefault("stroke", small_number(cur.get("strokeNumber")))
        pid = rec.get("playerId")
        p = self._player(pid)
        if p.get("name") and isinstance(p["name"], str) and not rec.get("player"):
            rec["player"] = p["name"]
        if not rec.get("club") and p.get("club"):
            rec["club"], rec["clubId"] = p["club"], p.get("clubId")
        if not rec.get("hole") and st.get("hole"):
            rec["hole"] = small_number(st["hole"].get("number"))
        if rec.get("clubId") and not rec.get("clubName"):
            rec["clubName"] = self._club_name(pid, rec["clubId"])

    def _event(self, ws, name, d):
        changed = None
        with self.cond:
            if name == "state.snapshot":
                self.state = d = clean_snapshot(d)
                cur = d.get("shot") or {}
                if cur.get("shotId"):
                    self._fill(self._record(cur["shotId"]))
            elif name == "shot.initialized" and d.get("shotId"):
                rec = self._record(d["shotId"])
                rec.update({"playerId": d.get("playerId"), "hole": small_number(d.get("holeNumber")),
                            "stroke": small_number(d.get("strokeNumber")), "club": d.get("club"),
                            "clubId": d.get("clubId"), "matchId": d.get("matchId")})
                if d.get("replacesShotId"):
                    rec["replaces"] = d["replacesShotId"]
                self._fill(rec)
            elif name == "shot.launched" and d.get("shotId"):
                rec = self._record(d["shotId"])
                rec.setdefault("playerId", d.get("playerId"))
                rec["launch"] = {k: d.get(k) for k in ("ballSpeedMs", "launchAngleDeg", "directionDeg",
                                                       "backSpinRpm", "sideSpinRpm")}
                rec["launchedAt"] = time.time()
                self._fill(rec)
            elif name == "shot.completed" and d.get("shotId"):
                rec = self._record(d["shotId"])
                rec["result"] = {k: d.get(k) for k in (
                    "outcome", "penaltyStrokes", "isPutt", "carryM", "totalM", "apexM",
                    "startDistToHoleM", "endDistToHoleM", "lie", "holeStrokes")}
                changed = rec
            elif name == "shot.replayed" and d.get("replacesShotId"):
                old = self.shots.get(d["replacesShotId"])
                if old is not None:
                    old["replacedBy"], old["replacedReason"] = d.get("shotId"), d.get("reason")
                    changed = old
            elif name == "shot.cancelled" and d.get("shotId") in self.shots:
                rec = self.shots[d["shotId"]]
                rec["cancelled"] = d.get("reason")
                changed = rec
            elif name == "player.club_changed" and d.get("shotId") in self.shots:
                rec = self.shots[d["shotId"]]
                if "launchedAt" not in rec:   # the club in hand when it's hit is what counts
                    rec["club"], rec["clubId"] = d.get("current"), d.get("currentClubId")
                    rec.pop("clubName", None)
                    self._fill(rec)
            self.cond.notify_all()
            out = (changed.get("dir"), self.public(changed)) if changed and changed.get("dir") else None
        if ((name.startswith("player.") and name != "player.club_changed")
                or name in ("hole.started", "context.invalidated", "match.started")):
            self._send(ws, "state.get", id_="refresh")   # names, bags, hole: take them from the state
        if out:
            self._changed(*out)

    def _changed(self, shot_dir, rec):
        update_shot_meta(shot_dir, rec)
        for fn in list(self.listeners):
            try:
                fn(shot_dir, rec)
            except Exception:  # noqa: BLE001 - a listener's bug mustn't stop following the round
                traceback.print_exc()

    @staticmethod
    def public(rec):
        """A record as stored in meta.json: a copy, without bookkeeping."""
        return {k: (dict(v) if isinstance(v, dict) else v) for k, v in rec.items()
                if k not in ("dir", "claimed")}

    # ---- matching captures

    def _best(self, t_shot, speed):
        best, score = None, None
        for rec in self.shots.values():
            t = rec.get("launchedAt")
            if t is None or rec.get("claimed") or abs(t - t_shot) > PUREPLAY_MATCH_WINDOW:
                continue
            s = abs(t - t_shot)
            pp_speed = (rec.get("launch") or {}).get("ballSpeedMs")
            if speed is not None and pp_speed is not None:
                s += abs(speed - pp_speed) / 5   # a tie-breaker only: Pureplay's speed has the lie applied
            if score is None or s < score:
                best, score = rec, s
        return best

    def match(self, t_shot, speed=None, wait=None):
        """The Pureplay shot launched closest to t_shot (this PC's clock, when the
        Omni logged the shot) within PUREPLAY_MATCH_WINDOW, claimed so no other
        capture gets it; None if there's none. Waits up to `wait` seconds for
        Pureplay's launch when the capture was ready first."""
        deadline = time.time() + (PUREPLAY_LAUNCH_WAIT if wait is None else wait)
        with self.cond:
            while True:
                best = self._best(t_shot, speed)
                left = deadline - time.time()
                if best or left <= 0 or not self.connected:
                    break
                self.cond.wait(timeout=left)
            if not best:
                return None
            best["claimed"] = True
            self._fill(best)
            return self.public(best)

    def bind(self, shot_id, shot_dir, saved):
        """The shot was saved to shot_dir with record `saved`: keep its meta.json
        current from now on, and catch up on anything that changed meanwhile."""
        with self.cond:
            rec = self.shots.get(shot_id)
            if rec is None:
                return
            rec["dir"] = shot_dir
            now = self.public(rec)
        if now != saved:
            self._changed(shot_dir, now)


def start_pureplay():
    """Pureplay mode: follow the round in the background (obs, live, shot)."""
    print(paint("2", f"  Pureplay mode: following the round at ws://{PUREPLAY_HOST}:{PUREPLAY_PORT}/"),
          flush=True)
    return PureplayClient(log=lambda t: print(t, flush=True)).start()


def pureplay_monitor():
    """`square_impact pureplay`: pair with Pureplay and print its events as they
    happen, to check the link before a session."""
    def on_event(name, data):
        text = json.dumps(data, separators=(",", ":"))
        print(f"{time.strftime('%H:%M:%S')}  {name}  {text[:300] + '…' if len(text) > 300 else text}",
              flush=True)

    print(f"Connecting to Pureplay at ws://{PUREPLAY_HOST}:{PUREPLAY_PORT}/ (pairing token: "
          f"{PUREPLAY_TOKEN})\nCtrl+C to stop.", flush=True)
    client = PureplayClient(log=lambda t: print(t, flush=True), on_event=on_event).start()
    try:
        while client.thread and client.thread.is_alive():
            client.thread.join(timeout=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        client.close()
