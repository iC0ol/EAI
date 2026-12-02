#!/usr/bin/env bash
set -euo pipefail
umask 077
shadow_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
pace_dir="$shadow_dir/../pace_robotwin"
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 TZ=Asia/Shanghai
cd "$shadow_dir"

case "${1:-status}" in
    start)
        if systemctl --user is-active --quiet eai-cac-shadow.service; then
            echo "The shadow collector is already running."
            exit 0
        fi
        exec systemd-run --user --collect --unit=eai-cac-shadow.service \
            --description="CAC geometry shadow collection" --property=TimeoutStopSec=30s \
            /bin/bash "$shadow_dir/run.sh" queue
        ;;
    queue)
        exec /usr/bin/python3 -u -B "$shadow_dir/collect_queue.py"
        ;;
    status)
        if [[ -f "$shadow_dir/raw/STATUS.json" ]]; then
            cat "$shadow_dir/raw/STATUS.json"
        else
            echo "The shadow collector has not written a status file."
        fi
        ;;
    policy)
        source "$pace_dir/policy/env.sh"
        shift
        shadow_runtime="$shadow_dir/logs/runtime/policy"
        export TMPDIR="$shadow_runtime/tmp" XDG_CACHE_HOME="$shadow_runtime/cache"
        export XDG_CONFIG_HOME="$shadow_runtime/config"
        export UV_CACHE_DIR="$shadow_runtime/uv" PIP_CACHE_DIR="$shadow_runtime/pip"
        export HF_HOME="$shadow_runtime/huggingface" HF_HUB_CACHE="$shadow_runtime/huggingface/hub"
        export HF_XET_CACHE="$shadow_runtime/huggingface/xet" HF_LEROBOT_HOME="$shadow_runtime/huggingface/lerobot"
        export OPENPI_DATA_HOME="$shadow_runtime/openpi" JAX_COMPILATION_CACHE_DIR="$shadow_runtime/jax"
        export CUDA_CACHE_PATH="$shadow_runtime/cuda" CUDA_VISIBLE_DEVICES=0 JAX_PLATFORMS=cuda
        export XLA_PYTHON_CLIENT_PREALLOCATE=false HF_HUB_OFFLINE=1
        mkdir -p -- "$TMPDIR" "$XDG_CACHE_HOME" "$XDG_CONFIG_HOME" "$OPENPI_DATA_HOME/big_vision" "$CUDA_CACHE_PATH"
        cp -p --remove-destination -- "$POLICY_ASSETS/tokenizer.model" "$OPENPI_DATA_HOME/big_vision/paligemma_tokenizer.model"
        [[ "$(git -C "$POLICY_SOURCE" rev-parse HEAD)" == "$POLICY_REVISION" ]]
        cd "$POLICY_SOURCE"
        exec "$UV_PROJECT_ENVIRONMENT/bin/python" -u -B "$POLICY_DIR/serve_policy.py" --task stack_blocks_three "$@"
        ;;
    sim)
        source "$pace_dir/sim/runtime.sh"
        shift
        shadow_runtime="$shadow_dir/logs/runtime/sim"
        export TMPDIR="$shadow_runtime/tmp" PIP_CACHE_DIR="$shadow_runtime/pip"
        export XDG_CACHE_HOME="$shadow_runtime/cache" XDG_CONFIG_HOME="$shadow_runtime/config"
        export XDG_RUNTIME_DIR="$shadow_runtime/xdg"
        export CUDA_CACHE_PATH="$XDG_CACHE_HOME/cuda" WARP_CACHE_PATH="$XDG_CACHE_HOME/warp"
        export TORCH_EXTENSIONS_DIR="$XDG_CACHE_HOME/torch_extensions"
        export __GL_SHADER_DISK_CACHE_PATH="$XDG_CACHE_HOME/nvidia"
        export HF_HOME="$XDG_CACHE_HOME/huggingface" MPLCONFIGDIR="$XDG_CACHE_HOME/matplotlib"
        mkdir -p -- "$TMPDIR" "$XDG_CONFIG_HOME" "$XDG_RUNTIME_DIR" "$CUDA_CACHE_PATH" "$WARP_CACHE_PATH"
        cd "$PACE_ROBOTWIN_ROOT"
        exec "$PACE_SIM_PYTHON" -u -B "$shadow_dir/collect_rollout.py" "$@"
        ;;
    *) echo "Unknown shadow collection command: $1" >&2; exit 2 ;;
esac
