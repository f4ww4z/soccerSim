# Z01 3v3 in simulation (Option A)

Goal: play GameController-driven Z01 3v3 matches on this machine, so we can test our brain and our trap/kick
policies during the competition. We run Zoomlion's own stack rather than re-creating the Z01 in soccerSim's MuJoCo:
their walking, get-up and kick policies only ship inside their closed control runtime, and that runtime only runs on
ROS 2 Humble.

## What runs where

```
host (Ubuntu 24.04, no system ROS)
├── soccerSim (pixi, ROS Kilted)        launcher, GC logic, stats, replays, gc_translate.py
└── docker: ros:humble  (--network host, headless by default)
    ├── zl_robocup_sim                  MuJoCo 3.1.1, 6 x Z01, ground-truth relay, domain bridge (DDS domain 10 ↔ 100)
    ├── zl_robot 1.2.26 (/opt/zl_robot) control stack per robot: walk, recovery, t4_kicking, external commands
    ├── zl_robocup_brain_demo           brain_node x 6 (their tree) — later our brain on their zl_io
    ├── game_controller_node (port 3840) ← gc_translate.py relay (auto-to-v12) ← GC on :3838 (v20 or v12)
    └── z01_policy_bridge (ours)        our trap / kick ONNX → /<robot>/external/desired_commands
```

Inputs we already have:
- Repos in `~/GitHub/Robotedge/`: `zl_robocup_sim`, `zl_robocup_brain_demo`, `zl_robot_lite_public`.
- Runtime 1.2.26 extracted at `~/.cache/zl_robot/1.2.26/x/zl_robot-1.2.26-linux-amd64` (checksum verified).
- Docker 29, 16 cores, 29 GB RAM, RTX 4070 Ti.

## Milestones

**M0: GC translator (done on this branch).** `soccer_sim/gc_translate.py` with `relay`, `sniff` and `send`;
see [gc_translator.md](gc_translator.md). It decouples us from the GC version question: `auto-to-v12` accepts
either version.

**M1: container + 1v1.**
- `docker/z01/Dockerfile` from `ros:humble`. It needs:
  - ROS packages: `rmw-cyclonedds-cpp`, `domain-bridge`, `eigen3-cmake-module`, `cv-bridge`, `behaviortree-cpp`,
    `backward-ros`, `image-transport` and `tf2`.
  - System libraries: OpenCV, PCL, yaml-cpp, Eigen and Boost.
  - Python: `numpy<2` (1.2.26 needs it for `cv_bridge`), PyYAML, `onnxruntime`.
  - The bundled ONNX Runtime C++ tarball for the brain's `build_no_cuda.sh`.
- Bind mounts: the three repos read-write, so they build in place into their own `install/`; the runtime at
  `/opt/zl_robot`, read-only. `--network host`, `--memory 20g` (the OOM killer has taken Claude Code down before).
- Exit criterion: `./robocup_sim doctor` is clean, and their default 1v1 roster stands up, walks and kicks under
  their own referee UI.

**M2: 3v3 under their referee.** `roster.local.yaml` with all six robots enabled (A = 29, B = 30; goalkeeper and
2 strikers each). Run headless, then check:
- real-time factor and CPU with 6 control stacks + 6 brains (their docs say 8 cores is not enough);
- that a whole game plays out through kickoff, goals, out-of-bounds restarts and both halves.

**M3: modern GC path.**
- Feed their brain through `gc_translate.py relay --mode auto-to-v12`, with their node moved to port 3840.
- First drive it from `gc_translate.py send` (scripted states), then from a real v20 GC:
  - A small node in the container runs soccerSim's `GameController` (`soccer_sim/game_controller.py`, pure
    Python) on their ground-truth ball topic (`/sim/ball_pose`). It emits v20 UDP, so soccerSim's referee rules,
    clock and restarts drive the match.
  - Their `match_manager` linesman and their own GC are switched off.
- Try the official GameController app too, if it runs here.

**M4: our policies.** A spike on one robot first. Open questions to settle by reading their docs and running it:
- does the router accept a full-body `TYPE_EXTERNAL` command while the walk model is active, or do we switch the
  RL model away first;
- how hand-over back to walking works (`rl_manager/finish_loop`, `switch_model`);
- latency at 50 Hz through DDS.

The bridge rebuilds our observation from `imu/nav_all`, `control/hardware_states` and the ground-truth ball, using
the layout in each export's `.meta.json`. It then publishes position targets (default + 0.25·a) with our PD gains.
The brain triggers it the way their brain triggers `t4_kicking` (an intent, then wait for the model to switch back).

**M5: soccerSim front end.**
- A "Z01 (docker)" backend in `soccer_launcher`: start/stop the container stack and pick the roster and GC mode.
- Record ground-truth ball and robot poses into the trace format `game_stats.py` / `render_replay.py` already read.
- Batch matches like `batch_matches.py`.

## Decisions still open
- **GC version at the competition.** Unknown; the translator's auto modes cover both, and `sniff` at the venue tells us.
- **Which brain we field.** Either their brain plus our trap/pass behaviours, or our RCAP brain ported onto their
  `zl_io` topics. To decide after M2, once we have seen their brain play 3v3.
- **Licence.** The runtime's EULA forbids modifying or reverse-engineering it and using its weights for training.
  The plan only uses its documented interfaces.
