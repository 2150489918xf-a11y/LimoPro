#!/usr/bin/env bash
# Run on this Foxy vehicle. Optional second argument: --allow-goal-pose.
set -e
source /opt/ros/foxy/setup.bash
source /home/agilex/limo_ros2_ws/install/setup.bash
export ROS_DOMAIN_ID=2 ROS_LOCALHOST_ONLY=0 RMW_IMPLEMENTATION=rmw_cyclonedds_cpp
export CYCLONEDDS_URI=file:///var/lib/theconstruct.rrl/cyclonedds.xml
viewer_deps=/home/agilex/limo_records_validation/bridge-20261201/dependency-root
viewer_prefix=$viewer_deps/opt/ros/foxy
export AMENT_PREFIX_PATH=$viewer_prefix:${AMENT_PREFIX_PATH:-}
export PYTHONPATH=$viewer_prefix/lib/python3.8/site-packages:$viewer_deps/usr/lib/python3/dist-packages:${PYTHONPATH:-}
export LD_LIBRARY_PATH=$viewer_prefix/lib:${LD_LIBRARY_PATH:-}
viewer_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
viewer_address=${1:-$(ip -4 route get 1.1.1.1 | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1);exit}}')}
viewer_options=()
if [[ ${2:-} == --allow-goal-pose ]]; then
  viewer_options+=(--allow-goal-pose)
elif [[ -n ${2:-} ]]; then
  echo 'Second argument must be --allow-goal-pose or omitted' >&2
  exit 2
fi
exec python3 -u "$viewer_root/tools/ros2_lite_ops/readonly_bridge.py" \
  --dependency-prefix "$viewer_prefix" --address "$viewer_address" --port 9090 \
  --log-dir "/home/agilex/limo_records_validation/live-view-$(date +%Y%m%d-%H%M%S)-$$" \
  "${viewer_options[@]}"
