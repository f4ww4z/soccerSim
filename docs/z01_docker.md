# Z01 matches in docker (Zoomlion's stack, soccerSim's referee and analysis)

Zoomlion's Z01 RoboCup stack runs here unchanged:
- their MuJoCo sim, `zl_robocup_sim`;
- their closed control runtime, `zl_robot` 1.2.26 (walk, recovery and kick policies);
- their brain, `zl_robocup_brain_demo`.

It runs in a ROS 2 Humble container next to soccerSim. soccerSim adds three things on top:
- a **referee**: its GameController, speaking modern GameController **v20** UDP through `gc_translate` to their v12-only node;
- **recording** in soccerSim's trace format;
- **analysis** with `game_stats.py` and `render_replay.py`.

The plan and milestones are in [z01_option_a.md](z01_option_a.md); the translator is in [gc_translator.md](gc_translator.md).

## One-time setup

```
docker/z01/z01.sh image      # ros:humble + their apt/pip deps + ONNX Runtime C++ (about 5 GB)
docker/z01/z01.sh start      # long-lived container: host network, 20 GB memory cap, repos bind-mounted
docker/z01/z01.sh build-ws   # colcon-builds their brain (no CUDA, vision skipped) and sim in place
docker/z01/z01.sh sim doctor # should report 0 errors
```

The mounts are fixed. Override any of them with the env var shown:

| Host | Container | Mode | Env override |
|---|---|---|---|
| `~/GitHub/Robotedge/zl_robocup_sim` | `/ws/zl_robocup_sim` | read-write | `ZL_SIM` |
| `~/GitHub/Robotedge/zl_robocup_brain_demo` | `/ws/zl_robocup_brain_demo` | read-write | `ZL_BRAIN` |
| `~/.cache/zl_robot/1.2.26/x/zl_robot-1.2.26-linux-amd64` | `/opt/zl_robot` | read-only | `ZL_RUNTIME` |
| this repo | `/ws/soccerSim` | read-only | — |
| this repo's `results/` | `/ws/results` | read-write | — |

Two more details:
- The container user has the host user's uid, so the build trees in the repos stay owned by you.
- `z01.sh` writes `inventory.local.yaml` (container paths) into their sim repo. Their `.gitignore` covers it, and also `roster.local.yaml`.

## Play matches

```
python3 docker/z01/z01_match.py --players 3 --half-minutes 10 --matches 3 --tag z01_3v3
```

Each match runs these steps:
1. **Roster.** Writes `roster.local.yaml` for 1v1, 2v2 or 3v3. Team A is 29 and team B is 39; their launcher renumbers B to 39 whenever both teams play.
2. **Their stack.** Brings it up headless without their referee: `up --role control`, then `--role sim --no-match`, then `--role brain`.
3. **The GC chain.** Starts these processes:
   ```
   docker/z01/z01_gc.py ──v20 UDP :3838──> gc_translate relay auto-to-v12 ──v12 :3840──> their game_controller_node
                                                                            └─> /soccer/game_controller ─> brains
   ```
   - `z01_gc.py` runs `soccer_sim.game_controller` on the ground-truth ball and poses, on domain 10:
     - clock, two halves, kickoffs and goals;
     - throw-ins, goal kicks and corners.
   - It places the ball through `/sim/set_ball_pose`, the way their `match_manager` does.
   - With `--gc-version v12`, their node listens on 3838 itself, as it would at a v12 venue, and our v20 reaches it through the relay on 3841.
4. **Stand-up and recording.** Runs `standup`, then starts the recorder (`z01_recorder.py`), starts the match, waits for full time and tears everything down.

`--referee zl` uses their own referee UI and linesman instead. Their auto timeline is a 60-second demo loop with no halves, so the script sets READY → SET → PLAYING and plays `2 × half` minutes.

Outputs go to `results/z01/`:

| File | Contents |
|---|---|
| `<tag>_<n>.trace.jsonl` | 10 Hz rows during PLAYING, in the same schema `match_node` writes |
| `<tag>_<n>.json` | `meta` (goals, play time, field dims, team numbers) |
| `<tag>_<n>.gc.log` | referee events |
| `<tag>_<n>.relay.log`, `<tag>_<n>.zlgc.log` | the relay's and their node's logs |
| `z01_matches.csv` | one row per match |

## Analysis

```
pixi run python scripts/game_stats.py results/z01/*.trace.jsonl
pixi run python scripts/render_replay.py --left results/z01/z01_3v3_1.trace.jsonl --t0 0 --t1 60 --out clip.mp4
```

**Trace frame.** soccerSim's convention is that home defends −x. Home is team A, which attacks −x in their world. Rows are therefore team A's frame, the world rotated by 180°: x′ = −x, y′ = −y, θ′ = θ + π. That frame is fixed for the whole match, because their sim and brain never swap ends.

**Robot fields.**
- Each robot's `decision` and `player_role` come from their brain's `/soccer/brain_strategy/<robot>` JSON.
- soccerSim-only telemetry is present but empty: team links, fused ball and lead.

**Pitch.** `render_replay.py` takes the pitch from `meta.field`: 14 × 9 m, AdultSize markings.

## Manual control

```
docker/z01/z01.sh sim up --role all --headless   # their full stack incl. referee UI (http://127.0.0.1:8090)
docker/z01/z01.sh sim standup
docker/z01/z01.sh ref '{"cmd":"patch","patch":{"state":1}}'   # READY; 2 = SET, 3 = PLAYING
docker/z01/z01.sh record --out /ws/results/z01/manual --duration 120
docker/z01/z01.sh sim down
```

`Z01_GUI=1 docker/z01/z01.sh start` forwards `$DISPLAY` for their MuJoCo window, then use `up` without `--headless`. It renders with software GL, because the NVIDIA container runtime is not installed here.

## Load

Their sim runs locked to wall-clock time: there is no `/clock`, and the ball topic holds 200 Hz.

| Match | CPU | Memory | Biggest consumers |
|---|---|---|---|
| 1v1 | about 3 cores | 1.2 GB | `rl_manager` (about 0.75 core per robot) |
| 3v3 | about 10 cores | 1.9 GB | — |

This machine has 16 cores, so one 3v3 at a time.
