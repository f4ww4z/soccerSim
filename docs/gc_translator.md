# GameController packet translator

`soccer_sim/gc_translate.py` converts RoboCup GameController packets between

- `RoboCupGameControlData` version 20 (158 bytes): modern official GC, our brain, soccerSim.
- `HlRoboCupGameControlData` version 12 (688 bytes): the only format Zoomlion's Z01 `game_controller`
  node accepts (it drops everything else).

It is one standard-library-only file (Python 3.10+, no ROS, no numpy), so it can be copied alone
into a `ros:humble` container. It contains the codecs, a UDP relay, a sniffer and a fake GC sender.
All wire data is little-endian.

## Mapping tables

### State, half, kicking team (copied)

`state` 0..4 (INITIAL, READY, SET, PLAYING, FINISHED), `packetNumber`, `playersPerTeam`, `firstHalf`
are copied. v20 `kickingTeam` <-> v12 `kickOffTeam` (255 = none / DROPBALL).
`competitionType` LARGE (2) <-> `gameType` ADULT (1); everything else is KID_SIZE (0) in v12 and
SMALL (0) in v20.

### Set play / secondary state

| v20 `setPlay` | v12 `secondaryState` |
|---|---|
| NONE (0) | NORMAL (0) |
| DIRECT_FREE_KICK (1) | DIRECT_FREEKICK (4) |
| INDIRECT_FREE_KICK (2) | INDIRECT_FREEKICK (5) |
| PENALTY_KICK (3) | PENALTYKICK (6) |
| THROW_IN (4) | THROW_IN (9) |
| GOAL_KICK (5) | GOAL_KICK (8) |
| CORNER_KICK (6) | CORNER_KICK (7) |

| v20 `gamePhase` | v12 `secondaryState` |
|---|---|
| TIMEOUT (3) | TIMEOUT (3) |
| PENALTY_SHOOT_OUT (1) | PENALTYSHOOT (1), info[0] = kicking team (0 if none) |
| EXTRA_TIME (2) | treated as NORMAL (their brain mishandles OVERTIME as a free kick) |

v12 `secondaryStateInfo`: `[0]` = team taking the set play, `[1]` = sub-phase (0 STOP, 1 GET_READY,
2 SET), `[2]`, `[3]` = 0. v12 -> v20: `stopped = 1` when `info[1] == 0`, `kickingTeam = info[0]`.
Set plays are only translated while `state == PLAYING`.

### Penalties

| v20 | v12 |
|---|---|
| 0 NONE | 0 NONE |
| 1 ILLEGAL_POSITIONING, 2 MOTION_IN_SET, 3 MOTION_IN_STOP, 4 LOCAL_GAME_STUCK, 11 CAUTIONED, 12 SENT_OFF | 15 MANUAL (12 also sets `redCardCount = 1`) |
| 5 INCAPABLE_ROBOT, 6 PICK_UP, 8 LEAVING_THE_FIELD | 34 HL_PICKUP_OR_INCAPABLE |
| 7 BALL_HOLDING, 9 PLAYING_WITH_ARMS_HANDS | 30 HL_BALL_MANIPULATION |
| 10 PUSHING | 31 HL_PHYSICAL_CONTACT |
| 13 SUBSTITUTE | 14 SUBSTITUTE |
| unknown | 15 MANUAL |

Other player fields: v20 `cautions` -> v12 `yellowCardCount`; `secsTillUnpenalised` copied;
v12 `goalKeeper` = 1 for the player index equal to v20 `team.goalkeeper`. Only players 1..11 are
kept (v12 has 11 slots); coach fields are zero.

v12 -> v20 penalties: 14 -> 13, 15 -> 6, 30 -> 7, 31 -> 10, 32 -> 1, 33 -> 1, 34 -> 6, 35 -> 5,
unknown nonzero -> 6. Players 12..20 are SUBSTITUTE. `goalkeeperColour = fieldPlayerColour`,
`messageBudget = 1200`, `goalkeeper` = first flagged player (default 1).

### Return packets

Return v4 (`RGrt`, 32 B) <-> return v2 (`RGrt`, 8 B). v2 -> v4: `fallen = 255`, pose zero,
`ballAge = -1`, ball zero. v4 -> v2: message ALIVE (2).

## Set-play timeline (v20 -> v12)

Their behaviour tree only plays the ball in NORMAL secondary state, and v20 has one `stopped`
flag that cannot express SET. So by default the translator synthesizes the v12 sub-phases:

```
v20:  stopped=1 ------------| released (stopped=0), set play still open ......................
v12:  STOP (info[1]=0)      | GET_READY (5 s) | SET (2 s) | NORMAL (secondary 0, info zeros)
```

- While `stopped`: set-play secondary state, `info[1] = 0` (STOP). The release time is cleared.
- First unstopped packet of the episode = release time `t0`.
- `t0` .. `t0 + get_ready_secs`: GET_READY. Then `set_secs` of SET. After that the packet reads
  NORMAL so the kicker actually plays the ball while v20 still has the set play open.
- An episode is `(setPlay, kickingTeam)`. A change of either, `setPlay` going NONE, or `state`
  leaving PLAYING resets the timeline.

`--freekick-mode`:

- `timeline` (default): as above (`--get-ready-secs 5`, `--set-secs 2`).
- `get-ready`: STOP while stopped, otherwise GET_READY forever (never released).
- `normal`: STOP while stopped, otherwise NORMAL immediately.

## Safety invariant

The Zoomlion brain indexes a 3-element array with `secondaryStateInfo[1]`. Any value above 2 is an
out-of-bounds read. `GcV12.pack()` forces `info[1]` into {0, 1, 2} (values above 2 become 0), so
no packet leaving this module can violate it. A v12 packet in `auto-to-v12` mode is passed through
byte for byte, so that mode trusts the sender.

## Usage

All commands run from the repo root: `python3 soccer_sim/gc_translate.py ...` or
`python -m soccer_sim.gc_translate ...`.

### (a) v20 GC (official GameController or soccerSim) -> Zoomlion brain, same host

Their launch file hard-codes port 3838, so move their node to 3840 and relay:

```
python3 soccer_sim/gc_translate.py relay --mode auto-to-v12 --listen-port 3838 \
    --out-host 127.0.0.1 --out-port 3840
ros2 run game_controller game_controller_node --ros-args -p port:=3840
```

### (b) Zoomlion referee_ui (v12) -> our v20 brain

```
python3 soccer_sim/gc_translate.py relay --mode auto-to-v20 --listen-port 3838 \
    --out-host 127.0.0.1 --out-port <our brain GC port>
```

### (c) At the venue

Run `sniff` on the GC port to see which version the real GC sends, then pick a mode. The auto modes
work for either version (the matching format is passed through untouched).

```
python3 soccer_sim/gc_translate.py sniff --port 3838          # prints on change
python3 soccer_sim/gc_translate.py sniff --port 3838 --all    # every packet
```

Other modes: `v20-to-v12`, `v12-to-v20` (strict, drop the other version), `passthrough`.
Packets with an unknown header, version or size are dropped and counted (logged at most once per 5 s).
Use `--broadcast` (or an `--out-host` ending `.255`) to send to a broadcast address.

Fake GC for smoke tests:

```
python3 soccer_sim/gc_translate.py send --version 20 --port 3838 --state PLAYING \
    --set-play CORNER_KICK --kicking-team 29 --stopped 1 --rate 2
```

`send --version 12` builds a v20 packet and converts it with the `get-ready` freekick mode, so an
active set play stays visible and `info[1]` is STOP or GET_READY.

### (d) Return path

Both brains send their status to `game_control_ip:3939`. Enable the return relay only when the GC
is on another host or netns; on one host the ports collide with the GC's own listener.

```
... relay --mode auto-to-v12 ... --return-listen-port 3939 --return-out-port 3939
```

Returns are translated in the opposite direction of the control path (v2 -> v4 for a v12 brain
behind a v20 GC, v4 -> v2 the other way) and sent to the IP the last control packet came from.

## Limitations

- Penalty shoot-out is not supported by their tree; it is forwarded as PENALTYSHOOT only.
- v20's single `stopped` flag cannot express SET, so SET is synthesized by time.
- Team-specific packets are impossible when the GC broadcasts.
- v12 -> v20 loses coach data; v20 -> v12 loses players 12..20 and the message budget.
