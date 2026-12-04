#!/usr/bin/env bash
# Run Zoomlion's Z01 RoboCup stack (their sim, control runtime and brain) in a ROS 2 Humble container.
#
#   docker/z01/z01.sh image       build the image
#   docker/z01/z01.sh start       start the long-lived container (host network)
#   docker/z01/z01.sh build-ws    colcon-build zl_robocup_brain_demo and zl_robocup_sim inside it
#   docker/z01/z01.sh sim ARGS    run ./robocup_sim ARGS inside it (up / down / status / doctor / standup)
#   docker/z01/z01.sh exec CMD    run a bash command inside it (ROS sourced)
#   docker/z01/z01.sh shell       interactive shell
#   docker/z01/z01.sh stop        remove the container (the built workspaces stay in the repos)
#
# Paths (override with env vars):
#   ZL_SIM      zl_robocup_sim checkout       default ~/GitHub/Robotedge/zl_robocup_sim
#   ZL_BRAIN    zl_robocup_brain_demo checkout default ~/GitHub/Robotedge/zl_robocup_brain_demo
#   ZL_RUNTIME  extracted zl_robot release    default ~/.cache/zl_robot/1.2.26/x/zl_robot-1.2.26-linux-amd64
# Z01_GUI=1 forwards $DISPLAY so the MuJoCo window can open (software GL; there is no GPU runtime in docker here).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOCCERSIM="$(cd "$HERE/../.." && pwd)"
ZL_SIM="${ZL_SIM:-$HOME/GitHub/Robotedge/zl_robocup_sim}"
ZL_BRAIN="${ZL_BRAIN:-$HOME/GitHub/Robotedge/zl_robocup_brain_demo}"
ZL_RUNTIME="${ZL_RUNTIME:-$HOME/.cache/zl_robot/1.2.26/x/zl_robot-1.2.26-linux-amd64}"
IMAGE="${Z01_IMAGE:-soccersim-z01:humble}"
NAME="${Z01_CONTAINER:-soccersim-z01}"
MEM="${Z01_MEMORY:-20g}"

die() { echo "z01: $*" >&2; exit 1; }
running() { [ "$(docker inspect -f '{{.State.Running}}' "$NAME" 2>/dev/null || true)" = "true" ]; }
in_ctr() {  # run a bash command in the container with ROS sourced
  running || die "container $NAME is not running (z01.sh start)"
  local tty=(); [ -t 0 ] && [ -t 1 ] && tty=(-t)
  docker exec -i "${tty[@]}" -w /ws "$NAME" bash -lc "source /opt/ros/humble/setup.bash; $*"
}

run_env() {  # shell prefix that joins the active robocup_sim run's DDS setup on domain $1 (10 internal, 100 external)
  echo "source /ws/zl_robocup_sim/install/setup.bash;" \
       "RUN=/ws/zl_robocup_sim/runtime/\$(python3 -c 'import json;print(json.load(open(\"/ws/zl_robocup_sim/runtime/active.json\"))[\"run_id\"])');" \
       "export ROS_DOMAIN_ID=$1 RMW_IMPLEMENTATION=rmw_cyclonedds_cpp CYCLONEDDS_URI=file://\$RUN/dds/dds.xml;" \
       "unset ROS_LOCALHOST_ONLY;"
}

write_inventory() {
  # robocup_sim prefers inventory.local.yaml (gitignored in that repo) over inventory.yaml.
  cat > "$ZL_SIM/inventory.local.yaml" <<'EOF'
# Written by soccerSim docker/z01/z01.sh: container paths for the single-host Z01 stack.
version: 1
hosts:
  sim-host:
    address: 127.0.0.1
    dds_iface: auto
    roles: [sim, boundary, match, control, brain]
    zl_root: /opt/zl_robot
    brain_ws: /ws/zl_robocup_brain_demo
domains:
  internal: 10
  external: 100
dds:
  mode: local
  multicast: false
EOF
}

cmd="${1:-help}"; shift || true
case "$cmd" in
  image)
    [ -d "$ZL_BRAIN" ] || die "ZL_BRAIN not found: $ZL_BRAIN"
    docker build --build-arg UID="$(id -u)" --build-arg GID="$(id -g)" \
      --build-context brain="$ZL_BRAIN" -t "$IMAGE" "$HERE" ;;
  start)
    for d in "$ZL_SIM" "$ZL_BRAIN" "$ZL_RUNTIME"; do [ -d "$d" ] || die "missing: $d"; done
    [ -f "$ZL_RUNTIME/install/setup.bash" ] || die "$ZL_RUNTIME is not an extracted zl_robot release"
    running && { echo "z01: $NAME already running"; exit 0; }
    docker rm -f "$NAME" >/dev/null 2>&1 || true
    gui=()
    if [ "${Z01_GUI:-0}" = "1" ] && [ -n "${DISPLAY:-}" ]; then
      gui=(-e "DISPLAY=$DISPLAY" -v /tmp/.X11-unix:/tmp/.X11-unix:ro)
    fi
    # --init: PID 1 must reap. Without it their stopped processes stay zombies, robocup_sim's process-group liveness
    # check counts them as alive, and the next `up` "reuses" a dead run instead of starting a fresh one.
    docker run -d --init --name "$NAME" --network host --ipc host --memory "$MEM" --shm-size 2g \
      -v "$ZL_SIM":/ws/zl_robocup_sim \
      -v "$ZL_BRAIN":/ws/zl_robocup_brain_demo \
      -v "$ZL_RUNTIME":/opt/zl_robot:ro \
      -v "$SOCCERSIM":/ws/soccerSim:ro \
      -v "$SOCCERSIM/results":/ws/results \
      "${gui[@]}" "$IMAGE" >/dev/null
    echo "z01: started $NAME" ;;
  build-ws)
    write_inventory
    # Brain first (vision skipped: in sim the brain runs on ground truth and needs no camera model).
    in_ctr "cd /ws/zl_robocup_brain_demo && NO_CUDA_BUILD=1 ./build.sh --packages-skip vision $*"
    in_ctr "cd /ws/zl_robocup_sim && ./build.sh $*" ;;
  sim)
    write_inventory
    in_ctr "cd /ws/zl_robocup_sim && ./robocup_sim $(printf '%q ' "$@")" ;;
  record)
    # Record the live run as a soccerSim trace: z01.sh record --out /ws/results/NAME [--duration S] [--meta JSON]
    in_ctr "$(run_env 10) python3 /ws/soccerSim/docker/z01/z01_recorder.py $(printf '%q ' "$@")" ;;
  ref)
    # Send a command to their referee UI: z01.sh ref '{"cmd":"patch","patch":{"auto":true}}'
    curl -s -X POST -H 'Content-Type: application/json' -d "$1" http://127.0.0.1:8090/api/command; echo ;;
  ref-state) curl -s http://127.0.0.1:8090/api/snapshot; echo ;;
  exec)  in_ctr "$*" ;;
  shell) running || die "container $NAME is not running"; docker exec -it -w /ws "$NAME" bash ;;
  stop)  docker rm -f "$NAME" >/dev/null 2>&1 && echo "z01: removed $NAME" || true ;;
  help|-h|--help) sed -n '2,19p' "$0" ;;
  *) die "unknown command: $cmd (try help)" ;;
esac
