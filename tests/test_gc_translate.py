import ctypes
import importlib.util
import os
import random
import socket
import struct
from pathlib import Path

import pytest

import soccer_sim.gc_translate as gc


# ---------------------------------------------------------------- helpers
def populated_v12() -> gc.GcV12:
    g = gc.GcV12(packetNumber=7, playersPerTeam=3, gameType=1, state=3, firstHalf=0, kickOffTeam=30,
                 secondaryState=7, secondaryStateInfo=[29, 1, 0, 0], dropInTeam=0, dropInTime=0xFFFF,
                 secsRemaining=431, secondaryTime=9)
    for i, tn in enumerate((29, 30)):
        t = g.teams[i]
        t.teamNumber, t.fieldPlayerColour, t.score, t.penaltyShot, t.singleShots = tn, i + 1, 3 + i, 2, 0x0102
        t.players[0] = gc.RobotV12(0, 0, 0, 0, 0, 1)
        t.players[2] = gc.RobotV12(30, 17, 1, 2, 0, 0)
        t.players[10] = gc.RobotV12(14, 0, 0, 0, 0, 0)
    return g


def populated_v20() -> gc.GcV20:
    g = gc.GcV20(packetNumber=9, playersPerTeam=3, competitionType=0, stopped=0, gamePhase=0, state=3,
                 setPlay=0, firstHalf=1, kickingTeam=29, secsRemaining=500, secondaryTime=4)
    for i, tn in enumerate((29, 30)):
        t = g.teams[i]
        t.teamNumber, t.fieldPlayerColour, t.goalkeeperColour, t.goalkeeper = tn, i, i + 2, 1
        t.score, t.penaltyShot, t.singleShots, t.messageBudget = 2 + i, 1, 0x0304, 1200
        t.players[1] = gc.RobotV20(10, 20, 3)
        t.players[15] = gc.RobotV20(13, 0, 0)
    return g


def v20_play(set_play, kicking, stopped, state=3, **kw) -> gc.GcV20:
    g = populated_v20()
    g.setPlay, g.kickingTeam, g.stopped, g.state = set_play, kicking, stopped, state
    for k, v in kw.items():
        setattr(g, k, v)
    return g


# ---------------------------------------------------------------- 1. sizes / round trips
def test_sizes():
    assert len(gc.GcV20().pack()) == 158
    assert len(gc.GcV12().pack()) == 688
    assert len(gc.ReturnV4().pack()) == 32
    assert len(gc.ReturnV2().pack()) == 8


def test_roundtrip_v20():
    g = populated_v20()
    assert gc.GcV20.unpack(g.pack()) == g


def test_roundtrip_v12():
    g = populated_v12()
    g.teams[0].coachSequence = 4
    g.teams[0].coachMessage = bytes(range(253))
    g.teams[1].coach = gc.RobotV12(1, 2, 3, 4, 5, 6)
    assert gc.GcV12.unpack(g.pack()) == g


def test_roundtrip_returns():
    r4 = gc.ReturnV4(2, 29, 1, (1.5, -2.0, 0.25), 3.0, (4.0, 5.0))
    assert gc.ReturnV4.unpack(r4.pack()) == r4
    r2 = gc.ReturnV2(29, 2, 1)
    assert gc.ReturnV2.unpack(r2.pack()) == r2


@pytest.mark.parametrize("cls,good", [
    (gc.GcV20, gc.GcV20().pack()), (gc.GcV12, gc.GcV12().pack()),
    (gc.ReturnV4, gc.ReturnV4().pack()), (gc.ReturnV2, gc.ReturnV2().pack())])
def test_unpack_rejects_bad(cls, good):
    with pytest.raises(ValueError):
        cls.unpack(good[:-1])
    with pytest.raises(ValueError):
        cls.unpack(b"XXXX" + good[4:])
    bad_ver = bytearray(good)
    bad_ver[4] = 99
    with pytest.raises(ValueError):
        cls.unpack(bytes(bad_ver))


def test_detect_version():
    assert gc.detect_version(gc.GcV20().pack()) == 20
    assert gc.detect_version(gc.GcV12().pack()) == 12
    assert gc.detect_version(b"junk") is None
    assert gc.detect_version(gc.GcV12().pack()[:-1]) is None
    assert gc.detect_version(b"XXXX" + gc.GcV12().pack()[4:]) is None


# ---------------------------------------------------------------- 2. offsets
def test_v12_offsets():
    g = populated_v12()
    b = g.pack()
    assert b[:4] == b"RGme" and struct.unpack_from("<H", b, 4)[0] == 12
    assert b[6] == 7 and b[7] == 3 and b[8] == 1
    assert b[9] == 3 and b[10] == 0 and b[11] == 30 and b[12] == 7
    assert list(b[13:17]) == [29, 1, 0, 0]
    assert struct.unpack_from("<H", b, 18)[0] == 0xFFFF
    assert struct.unpack_from("<H", b, 20)[0] == 431
    assert struct.unpack_from("<H", b, 22)[0] == 9
    assert b[24] == 29 and b[24 + 332] == 30
    assert b[24 + 2] == 3 and b[24 + 332 + 2] == 4
    assert struct.unpack_from("<H", b, 24 + 4)[0] == 0x0102
    p2 = 24 + 266 + 2 * 6
    assert list(b[p2:p2 + 6]) == [30, 17, 1, 2, 0, 0]
    assert b[24 + 266 + 5] == 1  # goalKeeper of player 0
    assert b[24 + 332 + 266 + 10 * 6] == 14


def test_v20_offsets():
    g = populated_v20()
    b = g.pack()
    assert b[:4] == b"RGme" and b[4] == 20
    assert b[5] == 9 and b[6] == 3 and b[10] == 3 and b[12] == 1 and b[13] == 29
    assert struct.unpack_from("<h", b, 14)[0] == 500
    assert struct.unpack_from("<h", b, 16)[0] == 4
    assert b[18] == 29 and b[88] == 30
    assert b[18 + 4] == 2 and b[88 + 4] == 3
    assert struct.unpack_from("<H", b, 18 + 6)[0] == 0x0304
    assert list(b[18 + 10 + 3:18 + 10 + 6]) == [10, 20, 3]
    assert b[18 + 10 + 15 * 3] == 13


# ---------------------------------------------------------------- 3. oracle
def _load_oracle():
    root = Path(os.environ.get("ZL_ROBOCUP_SIM", "~/GitHub/Robotedge/zl_robocup_sim")).expanduser()
    path = root / "referee_ui" / "app" / "referee_core.py"
    if not path.exists():
        pytest.skip(f"oracle not found: {path}")
    spec = importlib.util.spec_from_file_location("zl_referee_core", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_oracle_ours_to_theirs():
    core = _load_oracle()
    g = populated_v12()
    c = core.HlRoboCupGameControlData.from_buffer_copy(g.pack())
    assert ctypes.sizeof(c) == 688
    assert c.state == g.state and c.secondaryState == g.secondaryState
    assert list(c.secondaryStateInfo) == g.secondaryStateInfo
    assert c.secsRemaining == g.secsRemaining
    for i in range(2):
        assert c.teams[i].teamNumber == g.teams[i].teamNumber
        assert c.teams[i].score == g.teams[i].score
        for j in range(11):
            assert c.teams[i].players[j].penalty == g.teams[i].players[j].penalty
            assert c.teams[i].players[j].goalKeeper == g.teams[i].players[j].goalKeeper


def test_oracle_theirs_to_ours():
    core = _load_oracle()
    c = core.HlRoboCupGameControlData()
    c.header = b"RGme"
    c.version = 12
    c.state = 3
    c.secondaryState = 5
    c.secondaryStateInfo[0] = 30
    c.secondaryStateInfo[1] = 2
    c.secsRemaining = 123
    c.teams[1].teamNumber = 30
    c.teams[1].score = 4
    c.teams[1].players[4].penalty = 31
    c.teams[1].players[4].goalKeeper = 1
    g = gc.GcV12.unpack(bytes(c))
    assert g.state == 3 and g.secondaryState == 5 and g.secondaryStateInfo == [30, 2, 0, 0]
    assert g.secsRemaining == 123 and g.teams[1].teamNumber == 30 and g.teams[1].score == 4
    assert g.teams[1].players[4].penalty == 31 and g.teams[1].players[4].goalKeeper == 1


# ---------------------------------------------------------------- 4. timeline
def sec_info(g12):
    return g12.secondaryState, list(g12.secondaryStateInfo)


def test_timeline():
    tr = gc.V20ToV12()
    for t in (0, 3, 9.9):
        assert sec_info(tr.translate(v20_play(6, 29, 1), t)) == (7, [29, 0, 0, 0])
    assert sec_info(tr.translate(v20_play(6, 29, 0), 10.0)) == (7, [29, 1, 0, 0])
    assert sec_info(tr.translate(v20_play(6, 29, 0), 14.99)) == (7, [29, 1, 0, 0])
    assert sec_info(tr.translate(v20_play(6, 29, 0), 15.0)) == (7, [29, 2, 0, 0])
    assert sec_info(tr.translate(v20_play(6, 29, 0), 16.99)) == (7, [29, 2, 0, 0])
    assert sec_info(tr.translate(v20_play(6, 29, 0), 17.0)) == (0, [0, 0, 0, 0])
    assert sec_info(tr.translate(v20_play(6, 29, 0), 100.0)) == (0, [0, 0, 0, 0])
    # new episode
    assert sec_info(tr.translate(v20_play(5, 30, 1), 101.0)) == (8, [30, 0, 0, 0])
    assert sec_info(tr.translate(v20_play(5, 30, 0), 102.0)) == (8, [30, 1, 0, 0])
    assert sec_info(tr.translate(v20_play(5, 30, 0), 107.0)) == (8, [30, 2, 0, 0])
    # setPlay NONE resets; same set play again restarts the timeline
    assert sec_info(tr.translate(v20_play(0, 30, 0), 108.0)) == (0, [0, 0, 0, 0])
    assert sec_info(tr.translate(v20_play(5, 30, 0), 200.0)) == (8, [30, 1, 0, 0])
    assert sec_info(tr.translate(v20_play(5, 30, 0), 205.0)) == (8, [30, 2, 0, 0])
    # leaving PLAYING resets
    tr.translate(v20_play(5, 30, 0, state=1), 206.0)
    assert sec_info(tr.translate(v20_play(5, 30, 0), 300.0)) == (8, [30, 1, 0, 0])
    # re-stop clears the release time
    tr.translate(v20_play(5, 30, 1), 301.0)
    assert sec_info(tr.translate(v20_play(5, 30, 0), 400.0)) == (8, [30, 1, 0, 0])


def test_timeline_not_playing_is_normal():
    tr = gc.V20ToV12()
    assert sec_info(tr.translate(v20_play(6, 29, 1, state=2), 0.0)) == (0, [0, 0, 0, 0])


def test_get_ready_mode():
    tr = gc.V20ToV12("get-ready")
    assert sec_info(tr.translate(v20_play(1, 29, 1), 0)) == (4, [29, 0, 0, 0])
    for t in (1, 50, 5000):
        assert sec_info(tr.translate(v20_play(1, 29, 0), t)) == (4, [29, 1, 0, 0])


def test_normal_mode():
    tr = gc.V20ToV12("normal")
    assert sec_info(tr.translate(v20_play(2, 29, 1), 0)) == (5, [29, 0, 0, 0])
    assert sec_info(tr.translate(v20_play(2, 29, 0), 1)) == (0, [0, 0, 0, 0])


def test_info1_fuzz_safe():
    rng = random.Random(1234)
    translators = [gc.V20ToV12(m, rng.uniform(0, 8), rng.uniform(0, 4)) for m in gc.V20ToV12.MODES]
    now = 0.0
    for _ in range(2000):
        g = gc.GcV20(packetNumber=rng.randrange(256), playersPerTeam=rng.randrange(256),
                     competitionType=rng.randrange(256), stopped=rng.randrange(2),
                     gamePhase=rng.randrange(4), state=rng.randrange(5), setPlay=rng.randrange(8),
                     firstHalf=rng.randrange(2), kickingTeam=rng.choice([29, 30, 255, rng.randrange(256)]),
                     secsRemaining=rng.randrange(-300, 900), secondaryTime=rng.randrange(-30, 90))
        now += rng.uniform(0, 3)
        for tr in translators:
            out = tr.translate(g, now)
            assert out.secondaryStateInfo[1] in (0, 1, 2)
            assert len(out.pack()) == 688
            assert gc.GcV12.unpack(out.pack()).secondaryStateInfo[1] in (0, 1, 2)


def test_pack_clamps_info1():
    g = gc.GcV12(secondaryState=7, secondaryStateInfo=[29, 200, 0, 0])
    assert g.pack()[14] <= 2


# ---------------------------------------------------------------- 5. misc translation
def test_phases():
    tr = gc.V20ToV12()
    assert sec_info(tr.translate(v20_play(0, 29, 0, gamePhase=3), 0)) == (3, [0, 0, 0, 0])
    assert sec_info(tr.translate(v20_play(6, 29, 0, gamePhase=3), 0))[0] == 3
    assert sec_info(tr.translate(v20_play(0, 29, 0, gamePhase=2), 0)) == (0, [0, 0, 0, 0])
    assert sec_info(tr.translate(v20_play(0, 29, 0, gamePhase=1), 0)) == (1, [29, 0, 0, 0])
    assert sec_info(tr.translate(v20_play(0, 255, 0, gamePhase=1), 0)) == (1, [0, 0, 0, 0])


def test_fields_and_penalties():
    tr = gc.V20ToV12()
    g = populated_v20()
    g.kickingTeam = 255
    g.competitionType = 2
    g.secsRemaining = -5
    g.secondaryTime = -1
    g.teams[0].goalkeeper = 3
    g.teams[0].players[0] = gc.RobotV20(13, 0, 0)
    g.teams[0].players[1] = gc.RobotV20(12, 5, 2)
    g.teams[0].players[2] = gc.RobotV20(10, 30, 1)
    g.teams[0].players[3] = gc.RobotV20(77, 0, 0)
    g.teams[0].players[15] = gc.RobotV20(10, 0, 0)
    o = tr.translate(g, 0)
    assert o.kickOffTeam == 255 and o.gameType == 1
    assert o.secsRemaining == 0 and o.secondaryTime == 0
    assert o.dropInTeam == 0 and o.dropInTime == 0xFFFF
    p = o.teams[0].players
    assert p[0].penalty == 14
    assert (p[1].penalty, p[1].redCardCount, p[1].yellowCardCount, p[1].secsTillUnpenalised) == (15, 1, 2, 5)
    assert (p[2].penalty, p[2].redCardCount, p[2].goalKeeper) == (31, 0, 1)
    assert [x.goalKeeper for x in p] == [0, 0, 1] + [0] * 8
    assert p[3].penalty == 15
    assert len(p) == 11 and len(gc.GcV12.unpack(o.pack()).teams[0].players) == 11
    g2 = populated_v20()
    assert tr.translate(g2, 0).kickOffTeam == 29 and tr.translate(g2, 0).gameType == 0
    assert o.teams[0].coachSequence == 0 and o.teams[0].coachMessage == bytes(253)


# ---------------------------------------------------------------- 6. v12 -> v20
def test_v12_to_v20_mapping():
    g = populated_v12()
    for sec, sp in {4: 1, 5: 2, 6: 3, 9: 4, 8: 5, 7: 6}.items():
        g.secondaryState = sec
        g.secondaryStateInfo = [30, 0, 0, 0]
        o = gc.v12_to_v20(g)
        assert (o.setPlay, o.stopped, o.kickingTeam, o.gamePhase) == (sp, 1, 30, 0)
        g.secondaryStateInfo = [30, 2, 0, 0]
        assert gc.v12_to_v20(g).stopped == 0
    for sec, ph in {3: 3, 1: 1, 2: 2}.items():
        g.secondaryState = sec
        o = gc.v12_to_v20(g)
        assert o.gamePhase == ph and o.setPlay == 0
    g.secondaryState = 0
    g.kickOffTeam = 29
    o = gc.v12_to_v20(g)
    assert (o.setPlay, o.stopped, o.gamePhase, o.kickingTeam) == (0, 0, 0, 29)
    assert o.competitionType == 2
    g.secsRemaining = 60000
    assert gc.v12_to_v20(g).secsRemaining == 32767
    t = o.teams[0]
    assert t.messageBudget == 1200 and t.goalkeeperColour == t.fieldPlayerColour
    assert t.goalkeeper == 1
    assert t.players[2].penalty == 7 and t.players[2].cautions == 2 and t.players[10].penalty == 13
    assert all(p.penalty == 13 for p in t.players[11:]) and len(t.players) == 20
    assert gc.v12_to_v20(populated_v12()).pack()[:4] == b"RGme"


def test_roundtrip_v20_v12_v20():
    g = populated_v20()
    g.setPlay, g.kickingTeam, g.stopped = 4, 30, 1
    g.teams[0].goalkeeper = 2
    g.teams[0].players[4] = gc.RobotV20(13, 0, 0)
    g.teams[1].players[6] = gc.RobotV20(13, 0, 0)
    back = gc.v12_to_v20(gc.GcV12.unpack(gc.V20ToV12("normal").translate(g, 0).pack()))
    # "normal" mode: stopped set plays are still visible
    assert (back.state, back.setPlay, back.kickingTeam, back.stopped) == (3, 4, 30, 1)
    assert [t.score for t in back.teams] == [t.score for t in g.teams]
    assert back.teams[0].goalkeeper == 2
    assert back.teams[0].players[4].penalty == 13 and back.teams[1].players[6].penalty == 13
    assert all(p.penalty == 13 for p in back.teams[0].players[11:])


def test_return_conversion():
    r4 = gc.return_v2_to_v4(gc.ReturnV2(29, 3, 2))
    assert (r4.teamNum, r4.playerNum, r4.fallen, r4.ballAge) == (29, 3, 255, -1.0)
    assert r4.pose == (0.0, 0.0, 0.0) and r4.ball == (0.0, 0.0)
    r2 = gc.return_v4_to_v2(gc.ReturnV4(5, 30, 0, (1, 2, 3), 1.0, (1, 1)))
    assert (r2.team, r2.player, r2.message) == (30, 5, 2)


# ---------------------------------------------------------------- 7. relay
def _recv_sock():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    s.settimeout(2.0)
    return s


def _relay(mode, out_sock, **kw):
    return gc.Relay(mode, "127.0.0.1", out_sock.getsockname()[1], listen_host="127.0.0.1",
                    listen_port=0, **kw)


def _send(relay, data):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.sendto(data, ("127.0.0.1", relay.listen_port))
    s.close()


def test_relay_v20_to_v12():
    out = _recv_sock()
    relay = _relay("v20-to-v12", out)
    relay.start()
    try:
        _send(relay, v20_play(6, 29, 1).pack())
        data, _ = out.recvfrom(2048)
        assert len(data) == 688
        g = gc.GcV12.unpack(data)
        assert g.secondaryState == 7 and g.secondaryStateInfo == [29, 0, 0, 0]
        assert g.teams[0].teamNumber == 29
        _send(relay, b"garbage")
        _send(relay, gc.GcV12().pack())  # wrong direction for strict v20-to-v12
        for _ in range(100):
            if relay.dropped >= 2:
                break
            import time
            time.sleep(0.02)
        assert relay.dropped == 2 and relay.forwarded == 1 and relay.received == 3
    finally:
        relay.close()
        out.close()


def test_relay_auto_to_v12_passthrough_v12():
    out = _recv_sock()
    relay = _relay("auto-to-v12", out)
    relay.start()
    try:
        raw = populated_v12().pack()
        _send(relay, raw)
        data, _ = out.recvfrom(2048)
        assert data == raw
        _send(relay, populated_v20().pack())
        data, _ = out.recvfrom(2048)
        assert gc.detect_version(data) == 12
    finally:
        relay.close()
        out.close()


def test_relay_auto_to_v20_and_v12_to_v20():
    for mode in ("auto-to-v20", "v12-to-v20"):
        out = _recv_sock()
        relay = _relay(mode, out)
        try:
            _send(relay, populated_v12().pack())
            assert relay.serve_once(1.0)
            data, _ = out.recvfrom(2048)
            g = gc.GcV20.unpack(data)
            assert g.setPlay == 6 and g.kickingTeam == 29
            if mode == "auto-to-v20":
                raw = populated_v20().pack()
                _send(relay, raw)
                assert relay.serve_once(1.0)
                assert out.recvfrom(2048)[0] == raw
        finally:
            relay.close()
            out.close()


def test_relay_return_path():
    out = _recv_sock()
    relay = _relay("auto-to-v12", out, return_listen_port=0, return_out_port=0)
    gc_ret = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    gc_ret.bind(("127.0.0.1", 0))
    gc_ret.settimeout(2.0)
    relay.return_out_port = gc_ret.getsockname()[1]
    try:
        _send(relay, populated_v20().pack())
        assert relay.serve_once(1.0)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.sendto(gc.ReturnV2(29, 2, 2).pack(), ("127.0.0.1", relay.return_listen_port))
        s.close()
        assert relay.serve_once(1.0)
        r = gc.ReturnV4.unpack(gc_ret.recvfrom(2048)[0])
        assert (r.teamNum, r.playerNum) == (29, 2)
    finally:
        relay.close()
        out.close()
        gc_ret.close()


# ---------------------------------------------------------------- 8. CLI
def test_cli_help():
    with pytest.raises(SystemExit) as e:
        gc.main(["--help"])
    assert e.value.code == 0
    with pytest.raises(SystemExit) as e:
        gc.main(["relay", "--help"])
    assert e.value.code == 0


@pytest.mark.parametrize("version", [20, 12])
def test_cli_send(version):
    rx = _recv_sock()
    try:
        port = rx.getsockname()[1]
        rc = gc.main(["send", "--version", str(version), "--host", "127.0.0.1", "--port", str(port),
                      "--set-play", "CORNER_KICK", "--stopped", "1", "--kicking-team", "30", "--count", "1"])
        assert rc == 0
        data, _ = rx.recvfrom(2048)
        assert gc.detect_version(data) == version
        if version == 20:
            g = gc.GcV20.unpack(data)
            assert g.setPlay == 6 and g.kickingTeam == 30 and g.teams[0].teamNumber == 29
        else:
            g = gc.GcV12.unpack(data)
            assert g.secondaryState == 7 and g.secondaryStateInfo[:2] == [30, 0]
    finally:
        rx.close()
