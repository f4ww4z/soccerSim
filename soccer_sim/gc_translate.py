"""RoboCup GameController packet translator: v20 <-> Humanoid League v12.

Standalone, standard-library only (Python 3.10+), little-endian wire formats.
Zoomlion's Z01 brain only accepts the old ``HlRoboCupGameControlData`` version 12
(688 bytes); our brain and the modern GameController use ``RoboCupGameControlData``
version 20 (158 bytes).  This module provides the packet codecs, a translator, a
UDP relay, a sniffer and a fake GC sender.

Typical deployments (see docs/gc_translator.md):
  1. v20 GC (official / soccerSim) -> Zoomlion brain:  relay --mode auto-to-v12
  2. Zoomlion referee_ui (v12) -> our v20 brain:        relay --mode auto-to-v20
  3. At the venue: ``sniff`` to learn which version the real GC sends, then pick a mode.

Safety invariant: the Zoomlion brain indexes a 3-element array with
secondaryStateInfo[1], so every v12 packet emitted by this module has
info[1] in {0, 1, 2} (enforced in GcV12.pack).
"""
from __future__ import annotations

import argparse
import logging
import select
import socket
import struct
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

log = logging.getLogger("gc_translate")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
HEADER = b"RGme"
RETURN_HEADER = b"RGrt"

STATE_NAMES = ["INITIAL", "READY", "SET", "PLAYING", "FINISHED"]
SETPLAY_NAMES = ["NONE", "DIRECT_FREE_KICK", "INDIRECT_FREE_KICK", "PENALTY_KICK",
                 "THROW_IN", "GOAL_KICK", "CORNER_KICK"]
SECONDARY_NAMES = ["NORMAL", "PENALTYSHOOT", "OVERTIME", "TIMEOUT", "DIRECT_FREEKICK",
                   "INDIRECT_FREEKICK", "PENALTYKICK", "CORNER_KICK", "GOAL_KICK", "THROW_IN"]
SUBPHASE_NAMES = ["STOP", "GET_READY", "SET"]
PHASE_NAMES = ["NORMAL", "PENALTY_SHOOT_OUT", "EXTRA_TIME", "TIMEOUT"]

# v20 gamePhase
PHASE_NORMAL, PHASE_PSO, PHASE_EXTRA, PHASE_TIMEOUT = 0, 1, 2, 3
# v12 secondary states
SEC_NORMAL, SEC_PENALTYSHOOT, SEC_OVERTIME, SEC_TIMEOUT = 0, 1, 2, 3
STATE_PLAYING = 3
NO_TEAM = 255

SETPLAY_V20_TO_V12 = {1: 4, 2: 5, 3: 6, 4: 9, 5: 8, 6: 7}
SETPLAY_V12_TO_V20 = {4: 1, 5: 2, 6: 3, 9: 4, 8: 5, 7: 6}

V20_TO_V12_PENALTY = {0: 0, 1: 15, 2: 15, 3: 15, 4: 15, 5: 34, 6: 34, 7: 30, 8: 34,
                      9: 30, 10: 31, 11: 15, 12: 15, 13: 14}
V12_TO_V20_PENALTY = {0: 0, 14: 13, 15: 6, 30: 7, 31: 10, 32: 1, 33: 1, 34: 6, 35: 5}
V20_SENT_OFF = 12
V20_SUBSTITUTE = 13

_ROBOT20 = struct.Struct("<BBB")
_TEAM20_HEAD = struct.Struct("<6BHH")
_GC20_HEAD = struct.Struct("<4s10Bhh")
_ROBOT12 = struct.Struct("<6B")
_TEAM12_HEAD = struct.Struct("<4BHB253s")
_GC12_HEAD = struct.Struct("<4sH7B4sBHHH")
_RET4 = struct.Struct("<4sBBBB3ff2f")
_RET2 = struct.Struct("<4sBBBB")

V20_TEAM_SIZE = _TEAM20_HEAD.size + 20 * _ROBOT20.size
V12_TEAM_SIZE = _TEAM12_HEAD.size + 6 + 11 * _ROBOT12.size
V20_SIZE = _GC20_HEAD.size + 2 * V20_TEAM_SIZE
V12_SIZE = _GC12_HEAD.size + 2 * V12_TEAM_SIZE
RET4_SIZE = _RET4.size
RET2_SIZE = _RET2.size

assert V20_TEAM_SIZE == 70 and V20_SIZE == 158, (V20_TEAM_SIZE, V20_SIZE)
assert V12_TEAM_SIZE == 332 and V12_SIZE == 688, (V12_TEAM_SIZE, V12_SIZE)
assert RET4_SIZE == 32 and RET2_SIZE == 8, (RET4_SIZE, RET2_SIZE)
assert _GC12_HEAD.size == 24 and _GC20_HEAD.size == 18


def _u8(v: int) -> int:
    return int(v) & 0xFF


def _check(data: bytes, size: int, header: bytes, version: int, vfmt: str, name: str) -> None:
    if len(data) != size:
        raise ValueError(f"{name}: expected {size} bytes, got {len(data)}")
    if data[:4] != header:
        raise ValueError(f"{name}: bad header {bytes(data[:4])!r}")
    ver = struct.unpack_from(vfmt, data, 4)[0]
    if ver != version:
        raise ValueError(f"{name}: expected version {version}, got {ver}")


# ---------------------------------------------------------------------------
# v20
# ---------------------------------------------------------------------------
@dataclass
class RobotV20:
    penalty: int = 0
    secsTillUnpenalised: int = 0
    cautions: int = 0


def _default_players20() -> list:
    return [RobotV20() for _ in range(20)]


@dataclass
class TeamV20:
    teamNumber: int = 0
    fieldPlayerColour: int = 0
    goalkeeperColour: int = 0
    goalkeeper: int = 1
    score: int = 0
    penaltyShot: int = 0
    singleShots: int = 0
    messageBudget: int = 0
    players: list = field(default_factory=_default_players20)

    def pack(self) -> bytes:
        out = [_TEAM20_HEAD.pack(_u8(self.teamNumber), _u8(self.fieldPlayerColour),
                                 _u8(self.goalkeeperColour), _u8(self.goalkeeper), _u8(self.score),
                                 _u8(self.penaltyShot), self.singleShots & 0xFFFF,
                                 self.messageBudget & 0xFFFF)]
        players = list(self.players)[:20]
        players += [RobotV20() for _ in range(20 - len(players))]
        for p in players:
            out.append(_ROBOT20.pack(_u8(p.penalty), _u8(p.secsTillUnpenalised), _u8(p.cautions)))
        return b"".join(out)

    @classmethod
    def unpack(cls, data: bytes) -> "TeamV20":
        if len(data) != V20_TEAM_SIZE:
            raise ValueError(f"TeamV20: expected {V20_TEAM_SIZE} bytes, got {len(data)}")
        tn, fc, gc, gk, sc, ps, ss, mb = _TEAM20_HEAD.unpack_from(data, 0)
        players = [RobotV20(*_ROBOT20.unpack_from(data, _TEAM20_HEAD.size + i * 3)) for i in range(20)]
        return cls(tn, fc, gc, gk, sc, ps, ss, mb, players)


def _default_teams20() -> list:
    return [TeamV20(), TeamV20()]


@dataclass
class GcV20:
    packetNumber: int = 0
    playersPerTeam: int = 0
    competitionType: int = 0
    stopped: int = 0
    gamePhase: int = 0
    state: int = 0
    setPlay: int = 0
    firstHalf: int = 1
    kickingTeam: int = NO_TEAM
    secsRemaining: int = 0
    secondaryTime: int = 0
    teams: list = field(default_factory=_default_teams20)

    def pack(self) -> bytes:
        head = _GC20_HEAD.pack(
            HEADER, 20, _u8(self.packetNumber), _u8(self.playersPerTeam), _u8(self.competitionType),
            _u8(self.stopped), _u8(self.gamePhase), _u8(self.state), _u8(self.setPlay),
            _u8(self.firstHalf), _u8(self.kickingTeam),
            max(-32768, min(32767, int(self.secsRemaining))),
            max(-32768, min(32767, int(self.secondaryTime))))
        teams = list(self.teams)[:2]
        teams += [TeamV20() for _ in range(2 - len(teams))]
        return head + b"".join(t.pack() for t in teams)

    @classmethod
    def unpack(cls, data: bytes) -> "GcV20":
        data = bytes(data)
        _check(data, V20_SIZE, HEADER, 20, "<B", "GcV20")
        (_, _ver, pn, ppt, ct, stopped, phase, state, sp, fh, kt, secs, sect) = _GC20_HEAD.unpack_from(data, 0)
        teams = [TeamV20.unpack(data[18 + i * V20_TEAM_SIZE: 18 + (i + 1) * V20_TEAM_SIZE]) for i in range(2)]
        return cls(pn, ppt, ct, stopped, phase, state, sp, fh, kt, secs, sect, teams)


# ---------------------------------------------------------------------------
# v12
# ---------------------------------------------------------------------------
@dataclass
class RobotV12:
    penalty: int = 0
    secsTillUnpenalised: int = 0
    numberOfWarnings: int = 0
    yellowCardCount: int = 0
    redCardCount: int = 0
    goalKeeper: int = 0

    def pack(self) -> bytes:
        return _ROBOT12.pack(*(_u8(v) for v in (self.penalty, self.secsTillUnpenalised,
                                                self.numberOfWarnings, self.yellowCardCount,
                                                self.redCardCount, self.goalKeeper)))


def _default_players12() -> list:
    return [RobotV12() for _ in range(11)]


@dataclass
class TeamV12:
    teamNumber: int = 0
    fieldPlayerColour: int = 0
    score: int = 0
    penaltyShot: int = 0
    singleShots: int = 0
    coachSequence: int = 0
    coachMessage: bytes = bytes(253)
    coach: RobotV12 = field(default_factory=RobotV12)
    players: list = field(default_factory=_default_players12)

    def pack(self) -> bytes:
        msg = bytes(self.coachMessage)[:253].ljust(253, b"\0")
        out = [_TEAM12_HEAD.pack(_u8(self.teamNumber), _u8(self.fieldPlayerColour), _u8(self.score),
                                 _u8(self.penaltyShot), self.singleShots & 0xFFFF,
                                 _u8(self.coachSequence), msg), self.coach.pack()]
        players = list(self.players)[:11]
        players += [RobotV12() for _ in range(11 - len(players))]
        out.extend(p.pack() for p in players)
        return b"".join(out)

    @classmethod
    def unpack(cls, data: bytes) -> "TeamV12":
        if len(data) != V12_TEAM_SIZE:
            raise ValueError(f"TeamV12: expected {V12_TEAM_SIZE} bytes, got {len(data)}")
        tn, fc, sc, ps, ss, cs, msg = _TEAM12_HEAD.unpack_from(data, 0)
        off = _TEAM12_HEAD.size
        coach = RobotV12(*_ROBOT12.unpack_from(data, off))
        players = [RobotV12(*_ROBOT12.unpack_from(data, off + 6 + i * 6)) for i in range(11)]
        return cls(tn, fc, sc, ps, ss, cs, msg, coach, players)


def _default_teams12() -> list:
    return [TeamV12(), TeamV12()]


@dataclass
class GcV12:
    packetNumber: int = 0
    playersPerTeam: int = 0
    gameType: int = 0
    state: int = 0
    firstHalf: int = 1
    kickOffTeam: int = NO_TEAM
    secondaryState: int = 0
    secondaryStateInfo: list = field(default_factory=lambda: [0, 0, 0, 0])
    dropInTeam: int = 0
    dropInTime: int = 0xFFFF
    secsRemaining: int = 0
    secondaryTime: int = 0
    teams: list = field(default_factory=_default_teams12)

    def pack(self) -> bytes:
        info = [_u8(v) for v in (list(self.secondaryStateInfo) + [0, 0, 0, 0])[:4]]
        # SAFETY: the Zoomlion brain indexes a 3-element array with info[1].
        if info[1] > 2:
            info[1] = 0
        head = _GC12_HEAD.pack(
            HEADER, 12, _u8(self.packetNumber), _u8(self.playersPerTeam), _u8(self.gameType),
            _u8(self.state), _u8(self.firstHalf), _u8(self.kickOffTeam), _u8(self.secondaryState),
            bytes(info), _u8(self.dropInTeam), self.dropInTime & 0xFFFF,
            self.secsRemaining & 0xFFFF, self.secondaryTime & 0xFFFF)
        teams = list(self.teams)[:2]
        teams += [TeamV12() for _ in range(2 - len(teams))]
        return head + b"".join(t.pack() for t in teams)

    @classmethod
    def unpack(cls, data: bytes) -> "GcV12":
        data = bytes(data)
        _check(data, V12_SIZE, HEADER, 12, "<H", "GcV12")
        (_, _ver, pn, ppt, gt, state, fh, kot, sec, info, dit, dtime, secs, sect) = _GC12_HEAD.unpack_from(data, 0)
        teams = [TeamV12.unpack(data[24 + i * V12_TEAM_SIZE: 24 + (i + 1) * V12_TEAM_SIZE]) for i in range(2)]
        return cls(pn, ppt, gt, state, fh, kot, sec, list(info), dit, dtime, secs, sect, teams)


# ---------------------------------------------------------------------------
# Return packets
# ---------------------------------------------------------------------------
@dataclass
class ReturnV4:
    playerNum: int = 0
    teamNum: int = 0
    fallen: int = 255
    pose: tuple = (0.0, 0.0, 0.0)
    ballAge: float = -1.0
    ball: tuple = (0.0, 0.0)

    def pack(self) -> bytes:
        return _RET4.pack(RETURN_HEADER, 4, _u8(self.playerNum), _u8(self.teamNum), _u8(self.fallen),
                          *self.pose, self.ballAge, *self.ball)

    @classmethod
    def unpack(cls, data: bytes) -> "ReturnV4":
        data = bytes(data)
        _check(data, RET4_SIZE, RETURN_HEADER, 4, "<B", "ReturnV4")
        v = _RET4.unpack(data)
        return cls(v[2], v[3], v[4], tuple(v[5:8]), v[8], tuple(v[9:11]))


@dataclass
class ReturnV2:
    team: int = 0
    player: int = 0
    message: int = 2  # 0 MAN_PENALISE, 1 MAN_UNPENALISE, 2 ALIVE

    def pack(self) -> bytes:
        return _RET2.pack(RETURN_HEADER, 2, _u8(self.team), _u8(self.player), _u8(self.message))

    @classmethod
    def unpack(cls, data: bytes) -> "ReturnV2":
        data = bytes(data)
        _check(data, RET2_SIZE, RETURN_HEADER, 2, "<B", "ReturnV2")
        v = _RET2.unpack(data)
        return cls(v[2], v[3], v[4])


def detect_version(packet: bytes) -> Optional[int]:
    """12 or 20 for GameController control packets, None otherwise."""
    if len(packet) == V20_SIZE and packet[:4] == HEADER and packet[4] == 20:
        return 20
    if len(packet) == V12_SIZE and packet[:4] == HEADER and struct.unpack_from("<H", packet, 4)[0] == 12:
        return 12
    return None


def detect_return_version(packet: bytes) -> Optional[int]:
    """4 or 2 for return packets, None otherwise."""
    if len(packet) == RET4_SIZE and packet[:4] == RETURN_HEADER and packet[4] == 4:
        return 4
    if len(packet) == RET2_SIZE and packet[:4] == RETURN_HEADER and packet[4] == 2:
        return 2
    return None


# ---------------------------------------------------------------------------
# Translation
# ---------------------------------------------------------------------------
def _name(names: list, i: int) -> str:
    return names[i] if 0 <= i < len(names) else str(i)


class V20ToV12:
    """Stateful v20 -> v12 translator (stateful because of set-play timing)."""

    MODES = ("timeline", "get-ready", "normal")

    def __init__(self, freekick_mode: str = "timeline", get_ready_secs: float = 5.0,
                 set_secs: float = 2.0):
        if freekick_mode not in self.MODES:
            raise ValueError(f"freekick_mode must be one of {self.MODES}")
        self.freekick_mode = freekick_mode
        self.get_ready_secs = float(get_ready_secs)
        self.set_secs = float(set_secs)
        self._episode = None
        self._t0: Optional[float] = None

    def _reset(self) -> None:
        self._episode = None
        self._t0 = None

    def _set_play_info(self, pkt: GcV20, now: float):
        """Return (secondary, info) for an active set play during PLAYING."""
        key = (pkt.setPlay, pkt.kickingTeam)
        if key != self._episode:
            self._episode = key
            self._t0 = None
        secondary = SETPLAY_V20_TO_V12[pkt.setPlay]
        taker = pkt.kickingTeam
        mode = self.freekick_mode
        if pkt.stopped:
            self._t0 = None
            return secondary, [taker, 0, 0, 0]
        if mode == "get-ready":
            return secondary, [taker, 1, 0, 0]
        if mode == "normal":
            return SEC_NORMAL, [0, 0, 0, 0]
        if self._t0 is None:
            self._t0 = now
        elapsed = now - self._t0
        if elapsed < self.get_ready_secs:
            return secondary, [taker, 1, 0, 0]
        if elapsed < self.get_ready_secs + self.set_secs:
            return secondary, [taker, 2, 0, 0]
        return SEC_NORMAL, [0, 0, 0, 0]

    def translate(self, pkt: GcV20, now: float) -> GcV12:
        secondary, info = SEC_NORMAL, [0, 0, 0, 0]
        active = pkt.setPlay in SETPLAY_V20_TO_V12 and pkt.state == STATE_PLAYING
        if pkt.gamePhase == PHASE_TIMEOUT:
            secondary = SEC_TIMEOUT
            self._reset()
        elif pkt.gamePhase == PHASE_PSO:
            secondary = SEC_PENALTYSHOOT
            info = [pkt.kickingTeam if pkt.kickingTeam != NO_TEAM else 0, 0, 0, 0]
            self._reset()
        elif active:
            secondary, info = self._set_play_info(pkt, now)
        else:
            self._reset()

        out = GcV12(
            packetNumber=pkt.packetNumber, playersPerTeam=pkt.playersPerTeam,
            gameType=1 if pkt.competitionType == 2 else 0, state=pkt.state, firstHalf=pkt.firstHalf,
            kickOffTeam=pkt.kickingTeam, secondaryState=secondary, secondaryStateInfo=info,
            dropInTeam=0, dropInTime=0xFFFF, secsRemaining=max(0, pkt.secsRemaining),
            secondaryTime=max(0, pkt.secondaryTime), teams=[])
        for t in pkt.teams[:2]:
            players = []
            for i in range(11):
                p = t.players[i] if i < len(t.players) else RobotV20()
                players.append(RobotV12(
                    penalty=V20_TO_V12_PENALTY.get(p.penalty, 15),
                    secsTillUnpenalised=p.secsTillUnpenalised, yellowCardCount=p.cautions,
                    redCardCount=1 if p.penalty == V20_SENT_OFF else 0,
                    goalKeeper=1 if i + 1 == t.goalkeeper else 0))
            out.teams.append(TeamV12(
                teamNumber=t.teamNumber, fieldPlayerColour=t.fieldPlayerColour, score=t.score,
                penaltyShot=t.penaltyShot, singleShots=t.singleShots, players=players))
        return out


def v12_to_v20(pkt: GcV12) -> GcV20:
    sec = pkt.secondaryState
    info = list(pkt.secondaryStateInfo) + [0, 0, 0, 0]
    out = GcV20(packetNumber=pkt.packetNumber, playersPerTeam=pkt.playersPerTeam,
                competitionType=2 if pkt.gameType == 1 else 0, state=pkt.state,
                firstHalf=pkt.firstHalf, setPlay=0, stopped=0, gamePhase=PHASE_NORMAL,
                kickingTeam=pkt.kickOffTeam,
                secsRemaining=min(32767, pkt.secsRemaining),
                secondaryTime=min(32767, pkt.secondaryTime), teams=[])
    if sec in SETPLAY_V12_TO_V20:
        out.setPlay = SETPLAY_V12_TO_V20[sec]
        out.stopped = 1 if info[1] == 0 else 0
        out.kickingTeam = info[0]
    elif sec == SEC_TIMEOUT:
        out.gamePhase = PHASE_TIMEOUT
    elif sec == SEC_PENALTYSHOOT:
        out.gamePhase = PHASE_PSO
    elif sec == SEC_OVERTIME:
        out.gamePhase = PHASE_EXTRA
    for t in pkt.teams[:2]:
        players = []
        for i in range(20):
            if i < 11:
                p = t.players[i] if i < len(t.players) else RobotV12()
                pen = 0 if p.penalty == 0 else V12_TO_V20_PENALTY.get(p.penalty, 6)
                players.append(RobotV20(pen, p.secsTillUnpenalised, p.yellowCardCount))
            else:
                players.append(RobotV20(V20_SUBSTITUTE, 0, 0))
        gk = next((i + 1 for i, p in enumerate(t.players[:11]) if p.goalKeeper), 1)
        out.teams.append(TeamV20(
            teamNumber=t.teamNumber, fieldPlayerColour=t.fieldPlayerColour,
            goalkeeperColour=t.fieldPlayerColour, goalkeeper=gk, score=t.score,
            penaltyShot=t.penaltyShot, singleShots=t.singleShots, messageBudget=1200,
            players=players))
    return out


def return_v2_to_v4(r: ReturnV2) -> ReturnV4:
    return ReturnV4(playerNum=r.player, teamNum=r.team, fallen=255, pose=(0.0, 0.0, 0.0),
                    ballAge=-1.0, ball=(0.0, 0.0))


def return_v4_to_v2(r: ReturnV4) -> ReturnV2:
    return ReturnV2(team=r.teamNum, player=r.playerNum, message=2)


def describe(gc) -> str:
    """One-line human summary of a GcV12 or GcV20."""
    if isinstance(gc, GcV12):
        info = list(gc.secondaryStateInfo)
        sec = _name(SECONDARY_NAMES, gc.secondaryState)
        sub = ""
        if gc.secondaryState >= 4:
            sub = f" taker={info[0]} sub={_name(SUBPHASE_NAMES, info[1])}"
        elif gc.secondaryState == 1:
            sub = f" shooter={info[0]}"
        return (f"v12 state={_name(STATE_NAMES, gc.state)} secondary={sec}{sub} "
                f"kickoff={gc.kickOffTeam} score={gc.teams[0].score}-{gc.teams[1].score} "
                f"secs={gc.secsRemaining}")
    sp = _name(SETPLAY_NAMES, gc.setPlay)
    return (f"v20 state={_name(STATE_NAMES, gc.state)} phase={_name(PHASE_NAMES, gc.gamePhase)} "
            f"setPlay={sp} stopped={gc.stopped} kicking={gc.kickingTeam} "
            f"score={gc.teams[0].score}-{gc.teams[1].score} secs={gc.secsRemaining}")


def _describe_summary(gc) -> str:
    """describe() without the volatile seconds field, for change detection."""
    return describe(gc).rsplit(" secs=", 1)[0]


# ---------------------------------------------------------------------------
# Relay
# ---------------------------------------------------------------------------
class Relay:
    MODES = ("v20-to-v12", "v12-to-v20", "auto-to-v12", "auto-to-v20", "passthrough")

    def __init__(self, mode: str, out_host: str, out_port: int, listen_host: str = "0.0.0.0",
                 listen_port: int = 3838, broadcast: bool = False,
                 freekick_mode: str = "timeline", get_ready_secs: float = 5.0, set_secs: float = 2.0,
                 return_listen_port: Optional[int] = None, return_out_port: int = 3939):
        if mode not in self.MODES:
            raise ValueError(f"mode must be one of {self.MODES}")
        self.mode = mode
        self.out_addr = (out_host, out_port)
        self.return_out_port = return_out_port
        self.translator = V20ToV12(freekick_mode, get_ready_secs, set_secs)
        self.received = 0
        self.forwarded = 0
        self.dropped = 0
        self.return_received = 0
        self.return_forwarded = 0
        self.last_control_ip: Optional[str] = None
        self._last_summary: Optional[str] = None
        self._last_drop_log = -1e9
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self.rx = self._bind(listen_host, listen_port)
        self.listen_port = self.rx.getsockname()[1]
        self.tx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if broadcast or out_host.endswith(".255") or out_host == "255.255.255.255":
            self.tx.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self.ret_rx = None
        self.return_listen_port = None
        if return_listen_port is not None:
            self.ret_rx = self._bind(listen_host, return_listen_port)
            self.return_listen_port = self.ret_rx.getsockname()[1]

    @staticmethod
    def _bind(host: str, port: int) -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, port))
        return s

    # -- control path
    def _convert(self, data: bytes, now: float) -> Optional[bytes]:
        ver = detect_version(data)
        if ver is None:
            return None
        if self.mode == "passthrough":
            return data
        if self.mode in ("v20-to-v12", "auto-to-v12"):
            if ver == 12:
                return data if self.mode == "auto-to-v12" else None
            gc12 = self.translator.translate(GcV20.unpack(data), now)
            self._note(gc12)
            return gc12.pack()
        if ver == 20:
            return data if self.mode == "auto-to-v20" else None
        gc20 = v12_to_v20(GcV12.unpack(data))
        self._note(gc20)
        return gc20.pack()

    def _note(self, gc) -> None:
        s = _describe_summary(gc)
        if s != self._last_summary:
            self._last_summary = s
            log.info("%s", describe(gc))

    def _drop(self, n: int, what: str) -> None:
        self.dropped += 1
        now = time.monotonic()
        if now - self._last_drop_log >= 5.0:
            self._last_drop_log = now
            log.warning("dropped %s packet (%d bytes); %d dropped so far", what, n, self.dropped)

    def _handle_control(self, data: bytes, addr) -> None:
        self.received += 1
        out = self._convert(data, time.monotonic())
        if out is None:
            self._drop(len(data), "unknown/unsupported control")
            return
        self.last_control_ip = addr[0]
        self.tx.sendto(out, self.out_addr)
        self.forwarded += 1
        log.debug("control %d -> %d bytes from %s", len(data), len(out), addr[0])

    # -- return path
    def _handle_return(self, data: bytes, addr) -> None:
        self.return_received += 1
        ver = detect_return_version(data)
        if ver is None:
            self._drop(len(data), "unknown return")
            return
        if self.mode in ("v20-to-v12", "auto-to-v12"):
            target = 4
        elif self.mode in ("v12-to-v20", "auto-to-v20"):
            target = 2
        else:
            target = ver
        if self.mode in ("v20-to-v12", "v12-to-v20") and ver == target:
            self._drop(len(data), "wrong-direction return")
            return
        if ver == target:
            out = data
        elif target == 4:
            out = return_v2_to_v4(ReturnV2.unpack(data)).pack()
        else:
            out = return_v4_to_v2(ReturnV4.unpack(data)).pack()
        if self.last_control_ip is None:
            self._drop(len(data), "return (no GC address known yet)")
            return
        self.tx.sendto(out, (self.last_control_ip, self.return_out_port))
        self.return_forwarded += 1

    def serve_once(self, timeout: float = 0.2) -> bool:
        """Handle at most one pending datagram per socket; True if any handled."""
        socks = [self.rx] + ([self.ret_rx] if self.ret_rx else [])
        ready, _, _ = select.select(socks, [], [], timeout)
        for s in ready:
            try:
                data, addr = s.recvfrom(2048)
            except OSError:
                continue
            if s is self.rx:
                self._handle_control(data, addr)
            else:
                self._handle_return(data, addr)
        return bool(ready)

    def run(self) -> None:
        log.info("relay %s: listening on %d -> %s:%d", self.mode, self.listen_port, *self.out_addr)
        while not self._stop.is_set():
            self.serve_once(0.2)

    def start(self) -> threading.Thread:
        self._stop.clear()
        self._thread = threading.Thread(target=self.run, name="gc-relay", daemon=True)
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def close(self) -> None:
        self.stop()
        for s in (self.rx, self.tx, self.ret_rx):
            if s is not None:
                s.close()

    @property
    def counters(self) -> dict:
        return {"received": self.received, "forwarded": self.forwarded, "dropped": self.dropped}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _cmd_relay(a) -> int:
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    relay = Relay(a.mode, a.out_host, a.out_port, listen_port=a.listen_port, broadcast=a.broadcast,
                  freekick_mode=a.freekick_mode, get_ready_secs=a.get_ready_secs, set_secs=a.set_secs,
                  return_listen_port=a.return_listen_port, return_out_port=a.return_out_port)
    try:
        relay.run()
    except KeyboardInterrupt:
        pass
    finally:
        log.info("counters: %s", relay.counters)
        relay.close()
    return 0


def _cmd_sniff(a) -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", a.port))
    s.settimeout(1.0)
    print(f"sniffing UDP port {a.port} (Ctrl-C to stop)", flush=True)
    last = None
    try:
        while True:
            try:
                data, addr = s.recvfrom(2048)
            except socket.timeout:
                continue
            ver = detect_version(data)
            if ver == 20:
                line = f"GC v20 from {addr[0]}: {describe(GcV20.unpack(data))}"
            elif ver == 12:
                line = f"GC v12 from {addr[0]}: {describe(GcV12.unpack(data))}"
            else:
                line = f"unknown packet from {addr[0]}: {len(data)} bytes, head={data[:6]!r}"
            key = line.rsplit(" secs=", 1)[0]
            if a.all or key != last:
                print(line, flush=True)
            last = key
    except KeyboardInterrupt:
        pass
    finally:
        s.close()
    return 0


def build_fake_v20(a, packet_number: int, secs: int) -> GcV20:
    teams = []
    for tn in a.teams:
        teams.append(TeamV20(teamNumber=tn, fieldPlayerColour=0, goalkeeperColour=1, goalkeeper=1,
                             messageBudget=1200,
                             players=[RobotV20() if i < a.players else RobotV20(V20_SUBSTITUTE)
                                      for i in range(20)]))
    return GcV20(packetNumber=packet_number, playersPerTeam=a.players, competitionType=0,
                 stopped=a.stopped, gamePhase=0, state=STATE_NAMES.index(a.state),
                 setPlay=SETPLAY_NAMES.index(a.set_play), firstHalf=1,
                 kickingTeam=a.kicking_team, secsRemaining=secs, secondaryTime=0, teams=teams)


def _cmd_send(a) -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    if a.broadcast or a.host.endswith(".255") or a.host == "255.255.255.255":
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    # --version 12: build a v20 packet, then convert with the "get-ready" freekick mode so an
    # active set play stays visible (never released to NORMAL) and info[1] is STOP or GET_READY.
    tr = V20ToV12("get-ready")
    n = 0
    start = time.monotonic()
    try:
        while a.count is None or n < a.count:
            gc20 = build_fake_v20(a, n & 0xFF, a.secs)
            data = gc20.pack() if a.version == 20 else tr.translate(gc20, time.monotonic()).pack()
            s.sendto(data, (a.host, a.port))
            n += 1
            if a.count is not None and n >= a.count:
                break
            time.sleep(max(0.0, start + n / a.rate - time.monotonic()))
    except KeyboardInterrupt:
        pass
    finally:
        s.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="gc_translate", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("relay", help="UDP relay translating GC packets")
    r.add_argument("--mode", choices=Relay.MODES, required=True)
    r.add_argument("--listen-port", type=int, default=3838)
    r.add_argument("--out-host", default="127.0.0.1")
    r.add_argument("--out-port", type=int, default=3840)
    r.add_argument("--broadcast", action="store_true")
    r.add_argument("--freekick-mode", choices=V20ToV12.MODES, default="timeline")
    r.add_argument("--get-ready-secs", type=float, default=5.0)
    r.add_argument("--set-secs", type=float, default=2.0)
    r.add_argument("--return-listen-port", type=int, default=None)
    r.add_argument("--return-out-port", type=int, default=3939)
    r.add_argument("-v", "--verbose", action="store_true")
    r.set_defaults(func=_cmd_relay)

    sn = sub.add_parser("sniff", help="print detected GC version and state changes")
    sn.add_argument("--port", type=int, default=3838)
    sn.add_argument("--all", action="store_true", help="print every packet")
    sn.set_defaults(func=_cmd_sniff)

    se = sub.add_parser("send", help="fake GC sender for smoke tests")
    se.add_argument("--version", type=int, choices=(20, 12), default=20)
    se.add_argument("--host", default="127.0.0.1")
    se.add_argument("--port", type=int, default=3838)
    se.add_argument("--broadcast", action="store_true")
    se.add_argument("--rate", type=float, default=2.0)
    se.add_argument("--teams", type=int, nargs=2, default=[29, 30])
    se.add_argument("--players", type=int, default=3)
    se.add_argument("--state", choices=STATE_NAMES, default="PLAYING")
    se.add_argument("--set-play", choices=SETPLAY_NAMES, default="NONE")
    se.add_argument("--kicking-team", type=int, default=29)
    se.add_argument("--stopped", type=int, choices=(0, 1), default=0)
    se.add_argument("--secs", type=int, default=600)
    se.add_argument("--count", type=int, default=None)
    se.set_defaults(func=_cmd_send)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
