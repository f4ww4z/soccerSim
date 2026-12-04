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

## Watching in 3D

`docker/z01/z01.sh start` forwards `$DISPLAY` (and the Xwayland cookie) to the container. `z01_match.py --viewer`, the launcher's "MuJoCo viewer window" switch, or `sim up` without `--headless` opens their MuJoCo window on your screen.

The window renders on the NVIDIA GPU:
- `start` passes `/dev/nvidia*` and mounts the host driver's GLX/EGL libraries. That is what the NVIDIA container toolkit would do, without installing it and restarting dockerd.
- Check with `docker/z01/z01.sh exec 'glxinfo -B | grep renderer'`, which should print the RTX card rather than llvmpipe.
- Their viewer renders uncapped unless `ZL_ROBOT_UI_FPS` is set. Uncapped measured 100% GPU at about 190 W; `start` sets 60 FPS, which measured about 24 W.
- Overrides, applied at `start`: `Z01_UI_FPS=30`; `Z01_GPU=0` for software GL; `Z01_GUI=0` for no display.

The display settings only apply when the container is created, so after changing them run `docker/z01/z01.sh stop` and then `start`.

## Testing brain changes

Both teams run the brain built in `~/GitHub/Robotedge/zl_robocup_brain_demo`, which is mounted at `/ws/zl_robocup_brain_demo`:

| What to change | Where |
|---|---|
| Behaviour trees (role logic, kickoff, free kicks) | `src/brain/behavior_trees/game.xml` and `subtrees/*.xml` |
| BT node implementations, decisions, the `brain_strategy` JSON | `src/brain/src/brain_tree.cpp`, `brain.cpp`; `include/brain_tree.h` |
| Parameters (`field_type`, thresholds) | `src/brain/config/config.yaml`; sim overrides in `zl_robocup_sim/configs/brain/sim_profile.yaml` |

The loop:
```
# C++ edits only: rebuild just the brain (incremental). XML/YAML edits need nothing: the brain is built with
# --symlink-install, so install/ points at src/ and the next match picks them up.
docker/z01/z01.sh exec 'cd /ws/zl_robocup_brain_demo && NO_CUDA_BUILD=1 ./build.sh --packages-select brain'
python3 docker/z01/z01_match.py --players 3 --half-minutes 3 --matches 3 --viewer --tag mychange
pixi run python scripts/game_stats.py results/z01/mychange_*.trace.jsonl
```
Use a branch in the brain repo for each experiment. A new XML or YAML file, rather than an edit to an existing one, does need the build so that it gets a symlink.

**Limitation.** Both teams use the same brain workspace, so a match tests the change against itself; it does not compare new against old. A/B matches would need a second brain workspace installed for team B. Their inventory has a single `brain_ws` per host, so that means a per-team override. In the meantime, compare runs of the new brain against a baseline taken with the old one.

**Baseline caveat.** With identical brains, home (team A) has won or dominated every match so far: 1-1, 4-0, 2-0, and territory of 0.94 against 0.0 in a 0-0. Away robot_06 sits in "assist" about 92% of the time. Their brain never swaps ends, so A always plays the same direction. Compare changes against this asymmetry, not against an even 50/50.

## Load

Their sim runs locked to wall-clock time: there is no `/clock`, and the ball topic holds 200 Hz.

| Match | CPU | Memory | Biggest consumers |
|---|---|---|---|
| 1v1 | about 3 cores | 1.2 GB | `rl_manager` (about 0.75 core per robot) |
| 3v3 | about 10 cores | 1.9 GB | — |

This machine has 16 cores, so one 3v3 at a time.
